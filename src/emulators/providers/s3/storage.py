"""S3 bucket/object state, versioning, multipart uploads, lazy world seeding, and notifications."""

from __future__ import annotations

import base64
import fnmatch
import hashlib
import ipaddress
import json
import re
from typing import Any
from urllib.parse import quote

from emulators.core.clock import isoformat_z
from emulators.core.ids import b64url, b64url_decode, stable_hash
from emulators.core.provider import ProviderContext
from emulators.core.webhooks import hmac_sha256_hex
from emulators.world.documents import EXTENSION_TO_MIME, render

from .xml_codec import s3_error, s3_iso_timestamp

BUCKETS_COLL = "buckets"
OBJECTS_COLL = "objects"
UPLOADS_COLL = "uploads"
NOTIFICATIONS_COLL = "notifications"

OWNER_DISPLAY_NAME = "Halcyon Advisory Group"
DEFAULT_OWNER_ID = "halcyon-advisory"

_BUCKET_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")


def object_record_id(bucket: str, key: str) -> str:
    return f"{bucket}/{key}"


def validate_bucket_name(name: str, *, request_id: str = "") -> None:
    """Validate Amazon S3 bucket naming rules (3–63 chars, DNS-compatible, not IPv4)."""
    if not _BUCKET_NAME_RE.match(name) or ".." in name or ".-" in name or "-." in name:
        raise s3_error(
            400,
            "InvalidBucketName",
            f"The specified bucket is not valid: '{name}'.",
            resource=f"/{name}",
            request_id=request_id,
        )
    try:
        ipaddress.IPv4Address(name)
    except ValueError:
        return
    raise s3_error(
        400,
        "InvalidBucketName",
        f"Bucket name '{name}' must not be formatted as an IP address.",
        resource=f"/{name}",
        request_id=request_id,
    )


def _store_seeded_blob(
    ctx: ProviderContext,
    *,
    bucket: str,
    key: str,
    data: bytes,
    content_type: str,
    last_modified: str,
    owner_id: str,
    versioned: bool,
    metadata: dict[str, str] | None = None,
    tags: dict[str, str] | None = None,
) -> None:
    blob_key = ctx.store.blobs.put(data)
    md5_hex = hashlib.md5(data).hexdigest()
    version_id = stable_hash("s3-ver", bucket, key, 1, length=24) if versioned else "null"
    record = {
        "id": object_record_id(bucket, key),
        "bucket": bucket,
        "key": key,
        "versions": [
            {
                "version_id": version_id,
                "is_delete_marker": False,
                "blob_key": blob_key,
                "lazy_doc_id": None,
                "size": len(data),
                "etag": f'"{md5_hex}"',
                "content_type": content_type,
                "last_modified": last_modified,
                "metadata": dict(metadata or {}),
                "tags": dict(tags or {}),
                "owner_id": owner_id,
                "owner_display_name": OWNER_DISPLAY_NAME,
                "storage_class": "STANDARD",
            }
        ],
    }
    ctx.store[OBJECTS_COLL].put(record)


def _store_lazy_world_doc(
    ctx: ProviderContext,
    *,
    bucket: str,
    key: str,
    doc: Any,
    owner_id: str,
    versioned: bool,
) -> None:
    version_id = stable_hash("s3-ver", bucket, key, doc.id, length=24) if versioned else "null"
    est_size = max(256, sum(len(p.encode("utf-8")) for p in doc.paragraphs) + len(doc.title.encode("utf-8")))
    placeholder_md5 = stable_hash("s3-lazy-etag", bucket, key, doc.id, doc.modified, length=32)
    mime = EXTENSION_TO_MIME.get(doc.kind.lower(), "application/octet-stream")
    record = {
        "id": object_record_id(bucket, key),
        "bucket": bucket,
        "key": key,
        "versions": [
            {
                "version_id": version_id,
                "is_delete_marker": False,
                "blob_key": None,
                "lazy_doc_id": doc.id,
                "size": est_size,
                "etag": f'"{placeholder_md5}"',
                "content_type": mime,
                "last_modified": s3_iso_timestamp(doc.modified),
                "metadata": {
                    "world-doc-id": doc.id,
                    "space-id": doc.space_id,
                    "owner-id": doc.owner_id,
                },
                "tags": {},
                "owner_id": owner_id,
                "owner_display_name": OWNER_DISPLAY_NAME,
                "storage_class": "STANDARD",
            }
        ],
    }
    ctx.store[OBJECTS_COLL].put(record)


def seed_s3_state(ctx: ProviderContext) -> None:
    """Deterministically seed S3 buckets and objects from ``ctx.world`` (lazy doc rendering)."""
    world = ctx.world
    anchor_iso = s3_iso_timestamp(world.anchor)

    bucket_specs = list(world.object_buckets)
    for spec in bucket_specs:
        ctx.store[BUCKETS_COLL].put(
            {
                "id": spec.name,
                "name": spec.name,
                "region": spec.region,
                "creation_date": anchor_iso,
                "versioning": "Enabled" if spec.versioned else "",
                "owner_id": spec.owner_id,
                "owner_display_name": OWNER_DISPLAY_NAME,
                "purpose": spec.purpose,
            }
        )

    # 1. halcyon-documents: lazy mirror of all non-trashed world documents.
    docs_bucket = ctx.store[BUCKETS_COLL].get("halcyon-documents")
    if docs_bucket is not None:
        versioned = docs_bucket["versioning"] == "Enabled"
        spaces = {s.id: s for s in world.spaces}
        seen_keys: set[str] = set()
        for doc in world.documents:
            if doc.trashed:
                continue
            space = spaces.get(doc.space_id)
            prefix = space.slug if space is not None else doc.space_id
            key = f"{prefix}/{doc.path}".lstrip("/")
            if key in seen_keys:
                key = f"{prefix}/{doc.id}-{doc.path}".lstrip("/")
            seen_keys.add(key)
            _store_lazy_world_doc(
                ctx,
                bucket="halcyon-documents",
                key=key,
                doc=doc,
                owner_id=doc.owner_id,
                versioned=versioned,
            )

    # 2. halcyon-lab-reports: sample LIS JSON & HL7 reports from world.lab_orders.
    lab_bucket = ctx.store[BUCKETS_COLL].get("halcyon-lab-reports")
    if lab_bucket is not None:
        versioned = lab_bucket["versioning"] == "Enabled"
        for order in world.lab_orders[:8]:
            results = [r for r in world.lab_results if r.order_id == order.id]
            payload = {
                "order_id": order.id,
                "accession_number": order.accession_number,
                "patient_id": order.patient_id,
                "status": order.status,
                "priority": order.priority,
                "panel_codes": list(order.panel_codes),
                "results": [
                    {
                        "analyte_code": r.analyte_code,
                        "analyte_name": r.analyte_name,
                        "value": r.value,
                        "unit": r.unit,
                        "flag": r.flag,
                    }
                    for r in results
                ],
            }
            _store_seeded_blob(
                ctx,
                bucket="halcyon-lab-reports",
                key=f"reports/{order.accession_number}.json",
                data=json.dumps(payload, indent=2, sort_keys=True).encode("utf-8"),
                content_type="application/json",
                last_modified=s3_iso_timestamp(order.ordered_at),
                owner_id=lab_bucket["owner_id"],
                versioned=versioned,
                metadata={"accession": order.accession_number, "order-id": order.id},
            )
            hl7 = (
                f"MSH|^~\\&|HALCYON_LIS|HAG|S3_ARCHIVE|HAG|{order.ordered_at.strftime('%Y%m%d%H%M%S')}||"
                f"ORU^R01|{order.accession_number}|P|2.5.1\r"
                f"PID|1||{order.patient_id}\r"
                f"OBR|1|{order.accession_number}||{','.join(order.panel_codes)}\r"
            )
            _store_seeded_blob(
                ctx,
                bucket="halcyon-lab-reports",
                key=f"hl7/{order.accession_number}.hl7",
                data=hl7.encode("utf-8"),
                content_type="text/plain",
                last_modified=s3_iso_timestamp(order.ordered_at),
                owner_id=lab_bucket["owner_id"],
                versioned=versioned,
                metadata={"accession": order.accession_number, "format": "hl7v2"},
            )

    # 3. halcyon-edi-drops: sample WMS / EDI manifests from world.fulfillment_orders.
    edi_bucket = ctx.store[BUCKETS_COLL].get("halcyon-edi-drops")
    if edi_bucket is not None:
        versioned = edi_bucket["versioning"] == "Enabled"
        manifest_lines = ["order_number,client_id,warehouse_id,status,carrier,tracking_number"]
        for fo in world.fulfillment_orders[:8]:
            manifest_lines.append(
                f"{fo.order_number},{fo.client_id},{fo.warehouse_id},{fo.status},{fo.carrier},{fo.tracking_number}"
            )
            fo_doc = {
                "id": fo.id,
                "order_number": fo.order_number,
                "reference_id": fo.reference_id,
                "client_id": fo.client_id,
                "warehouse_id": fo.warehouse_id,
                "status": fo.status,
                "carrier": fo.carrier,
                "tracking_number": fo.tracking_number,
                "lines": [
                    {"sku": ln.sku, "quantity": ln.quantity, "unit_price": ln.unit_price} for ln in fo.lines
                ],
            }
            _store_seeded_blob(
                ctx,
                bucket="halcyon-edi-drops",
                key=f"outbound/{fo.order_number}.json",
                data=json.dumps(fo_doc, indent=2, sort_keys=True).encode("utf-8"),
                content_type="application/json",
                last_modified=s3_iso_timestamp(fo.created_at),
                owner_id=edi_bucket["owner_id"],
                versioned=versioned,
                metadata={"order-number": fo.order_number, "client-id": fo.client_id},
            )
        _store_seeded_blob(
            ctx,
            bucket="halcyon-edi-drops",
            key="manifests/daily-manifest.csv",
            data=("\r\n".join(manifest_lines) + "\r\n").encode("utf-8"),
            content_type="text/csv",
            last_modified=anchor_iso,
            owner_id=edi_bucket["owner_id"],
            versioned=versioned,
            metadata={"manifest-type": "fulfillment"},
        )

    # 4. halcyon-logistics-pod: sample POD & telemetry from world.dispatch_stops.
    pod_bucket = ctx.store[BUCKETS_COLL].get("halcyon-logistics-pod")
    if pod_bucket is not None:
        versioned = pod_bucket["versioning"] == "Enabled"
        for stop in world.dispatch_stops[:8]:
            pod_doc = {
                "stop_id": stop.id,
                "job_number": stop.job_number,
                "client_id": stop.client_id,
                "depot_id": stop.depot_id,
                "driver_id": stop.driver_id,
                "state": stop.state,
                "tracking_code": stop.tracking_code,
                "coordinates": {"lat": stop.latitude, "lon": stop.longitude},
                "address": stop.address.one_line(),
            }
            _store_seeded_blob(
                ctx,
                bucket="halcyon-logistics-pod",
                key=f"pod/{stop.job_number}.json",
                data=json.dumps(pod_doc, indent=2, sort_keys=True).encode("utf-8"),
                content_type="application/json",
                last_modified=s3_iso_timestamp(stop.created_at),
                owner_id=pod_bucket["owner_id"],
                versioned=versioned,
                metadata={"job-number": stop.job_number, "stop-id": stop.id},
            )
        routes_doc = {
            "organization": world.org.name,
            "route_count": len(world.route_plans),
            "routes": [
                {
                    "id": rp.id,
                    "name": rp.name,
                    "depot_id": rp.depot_id,
                    "state": rp.state,
                    "total_distance_km": rp.total_distance_km,
                }
                for rp in world.route_plans
            ],
        }
        _store_seeded_blob(
            ctx,
            bucket="halcyon-logistics-pod",
            key="telemetry/routes-summary.json",
            data=json.dumps(routes_doc, indent=2, sort_keys=True).encode("utf-8"),
            content_type="application/json",
            last_modified=anchor_iso,
            owner_id=pod_bucket["owner_id"],
            versioned=versioned,
        )

    # 5. halcyon-archive: compliance archive metadata + lazy snapshots of first 5 world docs.
    arch_bucket = ctx.store[BUCKETS_COLL].get("halcyon-archive")
    if arch_bucket is not None:
        versioned = arch_bucket["versioning"] == "Enabled"
        policy_doc = {
            "organization": world.org.legal_name,
            "bucket": "halcyon-archive",
            "retention_days": 2555,
            "mode": "COMPLIANCE",
            "owner_id": arch_bucket["owner_id"],
        }
        _store_seeded_blob(
            ctx,
            bucket="halcyon-archive",
            key="compliance/retention-policy.json",
            data=json.dumps(policy_doc, indent=2, sort_keys=True).encode("utf-8"),
            content_type="application/json",
            last_modified=anchor_iso,
            owner_id=arch_bucket["owner_id"],
            versioned=versioned,
            tags={"classification": "compliance", "retention": "7y"},
        )
        non_trashed = [d for d in world.documents if not d.trashed]
        for doc in non_trashed[:5]:
            _store_lazy_world_doc(
                ctx,
                bucket="halcyon-archive",
                key=f"snapshots/{doc.id}-{doc.name}",
                doc=doc,
                owner_id=arch_bucket["owner_id"],
                versioned=versioned,
            )


def materialize_version(ctx: ProviderContext, version: dict[str, Any]) -> bytes:
    """Return raw object bytes, rendering lazily from ``ctx.world.documents`` on first access."""
    blob_key = version.get("blob_key")
    if blob_key is not None:
        return ctx.store.blobs.get(blob_key)

    lazy_doc_id = version.get("lazy_doc_id")
    if not lazy_doc_id:
        return b""

    doc = ctx.world.document(lazy_doc_id)
    author = ""
    try:
        author = ctx.world.person(doc.owner_id).display_name
    except KeyError:
        author = OWNER_DISPLAY_NAME
    table = [list(row) for row in doc.table] if doc.table is not None else None
    content, mime = render(
        doc.kind,
        doc.title,
        list(doc.paragraphs),
        author=author,
        created=doc.created,
        table=table,
    )
    new_blob_key = ctx.store.blobs.put(content)
    md5_hex = hashlib.md5(content).hexdigest()
    version["blob_key"] = new_blob_key
    version["size"] = len(content)
    version["etag"] = f'"{md5_hex}"'
    version["content_type"] = mime
    return content


def get_bucket_or_404(
    ctx: ProviderContext, bucket: str, *, request_id: str = "", head_only: bool = False
) -> dict[str, Any]:
    record = ctx.store[BUCKETS_COLL].get(bucket)
    if record is None:
        raise s3_error(
            404,
            "NoSuchBucket",
            "The specified bucket does not exist.",
            resource=f"/{bucket}",
            request_id=request_id,
            head_only=head_only,
        )
    return record


def bucket_is_empty(ctx: ProviderContext, bucket: str) -> bool:
    return all(not (obj["bucket"] == bucket and obj.get("versions")) for obj in ctx.store[OBJECTS_COLL])


def put_object_version(
    ctx: ProviderContext,
    *,
    bucket_record: dict[str, Any],
    key: str,
    data: bytes,
    content_type: str,
    metadata: dict[str, str] | None = None,
    tags: dict[str, str] | None = None,
    owner_id: str = DEFAULT_OWNER_ID,
    etag: str | None = None,
) -> dict[str, Any]:
    """Write a new object or version respecting the bucket's versioning status."""
    bucket = bucket_record["name"]
    versioning = bucket_record.get("versioning", "")
    blob_key = ctx.store.blobs.put(data)
    computed_etag = etag or f'"{hashlib.md5(data).hexdigest()}"'
    now_iso = s3_iso_timestamp(ctx.clock.now())

    version_id = ctx.ids.urlsafe(24) if versioning == "Enabled" else "null"

    version = {
        "version_id": version_id,
        "is_delete_marker": False,
        "blob_key": blob_key,
        "lazy_doc_id": None,
        "size": len(data),
        "etag": computed_etag,
        "content_type": content_type or "application/octet-stream",
        "last_modified": now_iso,
        "metadata": dict(metadata or {}),
        "tags": dict(tags or {}),
        "owner_id": owner_id,
        "owner_display_name": OWNER_DISPLAY_NAME,
        "storage_class": "STANDARD",
    }

    with ctx.store.lock:
        rec_id = object_record_id(bucket, key)
        existing = ctx.store[OBJECTS_COLL].get(rec_id)
        if existing is None:
            ctx.store[OBJECTS_COLL].put({"id": rec_id, "bucket": bucket, "key": key, "versions": [version]})
        elif versioning == "Enabled":
            existing["versions"].insert(0, version)
        elif versioning == "Suspended":
            # Replace any existing 'null' version at head, preserving historical versions.
            versions = [v for v in existing["versions"] if v["version_id"] != "null"]
            versions.insert(0, version)
            existing["versions"] = versions
        else:
            existing["versions"] = [version]
    return version


def resolve_object_version(
    ctx: ProviderContext,
    bucket: str,
    key: str,
    *,
    version_id: str | None = None,
    request_id: str = "",
    head_only: bool = False,
) -> dict[str, Any]:
    """Fetch a live object version or raise ``NoSuchKey`` / ``NoSuchVersion`` / ``405`` on delete marker."""
    resource = f"/{bucket}/{key}"
    record = ctx.store[OBJECTS_COLL].get(object_record_id(bucket, key))
    if record is None or not record.get("versions"):
        if version_id is not None:
            raise s3_error(
                404,
                "NoSuchVersion",
                "The specified version does not exist.",
                resource=resource,
                request_id=request_id,
                head_only=head_only,
            )
        raise s3_error(
            404,
            "NoSuchKey",
            "The specified key does not exist.",
            resource=resource,
            request_id=request_id,
            head_only=head_only,
        )

    if version_id is not None:
        target = next((v for v in record["versions"] if v["version_id"] == version_id), None)
        if target is None:
            raise s3_error(
                404,
                "NoSuchVersion",
                "The specified version does not exist.",
                resource=resource,
                request_id=request_id,
                head_only=head_only,
            )
        if target.get("is_delete_marker"):
            raise s3_error(
                405,
                "MethodNotAllowed",
                "The specified method is not allowed against this resource.",
                resource=resource,
                request_id=request_id,
                headers={
                    "x-amz-delete-marker": "true",
                    "x-amz-version-id": target["version_id"],
                },
                head_only=head_only,
            )
        return target

    latest = record["versions"][0]
    if latest.get("is_delete_marker"):
        raise s3_error(
            404,
            "NoSuchKey",
            "The specified key does not exist.",
            resource=resource,
            request_id=request_id,
            headers={
                "x-amz-delete-marker": "true",
                "x-amz-version-id": latest["version_id"],
            },
            head_only=head_only,
        )
    return latest


def delete_object_version(
    ctx: ProviderContext,
    *,
    bucket_record: dict[str, Any],
    key: str,
    version_id: str | None = None,
    owner_id: str = DEFAULT_OWNER_ID,
) -> dict[str, Any]:
    """Delete an object or specific version, creating a DeleteMarker when versioning is enabled."""
    bucket = bucket_record["name"]
    versioning = bucket_record.get("versioning", "")
    rec_id = object_record_id(bucket, key)
    now_iso = s3_iso_timestamp(ctx.clock.now())

    with ctx.store.lock:
        record = ctx.store[OBJECTS_COLL].get(rec_id)
        if version_id is not None:
            deleted_marker = False
            if record is not None:
                remaining = []
                for v in record["versions"]:
                    if v["version_id"] == version_id:
                        deleted_marker = bool(v.get("is_delete_marker"))
                    else:
                        remaining.append(v)
                if remaining:
                    record["versions"] = remaining
                else:
                    ctx.store[OBJECTS_COLL].delete(rec_id)
            return {
                "key": key,
                "version_id": version_id,
                "delete_marker": deleted_marker,
                "delete_marker_version_id": version_id if deleted_marker else None,
            }

        if versioning == "Enabled":
            marker_vid = ctx.ids.urlsafe(24)
            marker = {
                "version_id": marker_vid,
                "is_delete_marker": True,
                "blob_key": None,
                "lazy_doc_id": None,
                "size": 0,
                "etag": "",
                "content_type": "",
                "last_modified": now_iso,
                "metadata": {},
                "tags": {},
                "owner_id": owner_id,
                "owner_display_name": OWNER_DISPLAY_NAME,
                "storage_class": "STANDARD",
            }
            if record is None:
                ctx.store[OBJECTS_COLL].put(
                    {"id": rec_id, "bucket": bucket, "key": key, "versions": [marker]}
                )
            else:
                record["versions"].insert(0, marker)
            return {
                "key": key,
                "version_id": None,
                "delete_marker": True,
                "delete_marker_version_id": marker_vid,
            }

        if versioning == "Suspended":
            marker = {
                "version_id": "null",
                "is_delete_marker": True,
                "blob_key": None,
                "lazy_doc_id": None,
                "size": 0,
                "etag": "",
                "content_type": "",
                "last_modified": now_iso,
                "metadata": {},
                "tags": {},
                "owner_id": owner_id,
                "owner_display_name": OWNER_DISPLAY_NAME,
                "storage_class": "STANDARD",
            }
            if record is None:
                ctx.store[OBJECTS_COLL].put(
                    {"id": rec_id, "bucket": bucket, "key": key, "versions": [marker]}
                )
            else:
                versions = [v for v in record["versions"] if v["version_id"] != "null"]
                versions.insert(0, marker)
                record["versions"] = versions
            return {
                "key": key,
                "version_id": None,
                "delete_marker": True,
                "delete_marker_version_id": "null",
            }

        # Unversioned bucket: permanently remove object.
        ctx.store[OBJECTS_COLL].delete(rec_id)
        return {
            "key": key,
            "version_id": None,
            "delete_marker": False,
            "delete_marker_version_id": None,
        }


def list_bucket_objects(
    ctx: ProviderContext,
    bucket: str,
    *,
    prefix: str = "",
    delimiter: str = "",
    max_keys: int = 1000,
    cursor: str = "",
) -> tuple[list[dict[str, Any]], list[str], bool, str | None]:
    """List current (non-delete-marker) objects with ``prefix``, ``delimiter``, and cursor pagination."""
    if max_keys <= 0:
        return [], [], False, None

    direct_items: dict[str, dict[str, Any]] = {}
    prefix_set: set[str] = set()

    for rec in ctx.store[OBJECTS_COLL]:
        if rec["bucket"] != bucket or not rec.get("versions"):
            continue
        latest = rec["versions"][0]
        if latest.get("is_delete_marker"):
            continue
        key = rec["key"]
        if prefix and not key.startswith(prefix):
            continue
        if delimiter:
            rest = key[len(prefix) :]
            idx = rest.find(delimiter)
            if idx != -1:
                prefix_set.add(prefix + rest[: idx + len(delimiter)])
                continue
        direct_items[key] = {
            "key": key,
            "last_modified": latest["last_modified"],
            "etag": latest["etag"],
            "size": latest["size"],
            "owner_id": latest.get("owner_id", DEFAULT_OWNER_ID),
            "owner_display_name": latest.get("owner_display_name", OWNER_DISPLAY_NAME),
            "storage_class": latest.get("storage_class", "STANDARD"),
        }

    combined: list[tuple[str, str, Any]] = [(k, "obj", v) for k, v in direct_items.items()] + [
        (cp, "prefix", cp) for cp in prefix_set
    ]
    combined.sort(key=lambda item: item[0])

    if cursor:
        combined = [item for item in combined if item[0] > cursor]

    page = combined[:max_keys]
    is_truncated = len(combined) > max_keys
    last_name = page[-1][0] if (is_truncated and page) else None

    contents = [item[2] for item in page if item[1] == "obj"]
    common_prefixes = [item[2] for item in page if item[1] == "prefix"]
    return contents, common_prefixes, is_truncated, last_name


def encode_continuation_token(cursor: str) -> str:
    return b64url(cursor.encode("utf-8"))


def decode_continuation_token(token: str, *, request_id: str = "", resource: str = "") -> str:
    try:
        return b64url_decode(token).decode("utf-8")
    except Exception as exc:
        raise s3_error(
            400,
            "InvalidArgument",
            "The continuation token provided is incorrect.",
            resource=resource,
            request_id=request_id,
        ) from exc


def list_bucket_versions(
    ctx: ProviderContext,
    bucket: str,
    *,
    prefix: str = "",
    delimiter: str = "",
    max_keys: int = 1000,
    key_marker: str = "",
    version_id_marker: str = "",
) -> tuple[list[dict[str, Any]], list[str], bool, str | None, str | None]:
    """List all versions and delete markers in ``bucket``."""
    if max_keys <= 0:
        return [], [], False, None, None

    records = [r for r in ctx.store[OBJECTS_COLL] if r["bucket"] == bucket and r.get("versions")]
    records.sort(key=lambda r: r["key"])

    entries: list[tuple[str, str, Any]] = []
    seen_prefixes: set[str] = set()

    for rec in records:
        key = rec["key"]
        if prefix and not key.startswith(prefix):
            continue
        if delimiter:
            rest = key[len(prefix) :]
            idx = rest.find(delimiter)
            if idx != -1:
                cp = prefix + rest[: idx + len(delimiter)]
                if cp not in seen_prefixes:
                    seen_prefixes.add(cp)
                    entries.append((cp, "prefix", cp))
                continue
        for pos, ver in enumerate(rec["versions"]):
            entries.append(
                (
                    key,
                    "ver",
                    {
                        "key": key,
                        "version_id": ver["version_id"],
                        "is_latest": pos == 0,
                        "is_delete_marker": bool(ver.get("is_delete_marker")),
                        "last_modified": ver["last_modified"],
                        "etag": ver.get("etag", ""),
                        "size": ver.get("size", 0),
                        "owner_id": ver.get("owner_id", DEFAULT_OWNER_ID),
                        "owner_display_name": ver.get("owner_display_name", OWNER_DISPLAY_NAME),
                        "storage_class": ver.get("storage_class", "STANDARD"),
                    },
                )
            )

    entries.sort(key=lambda item: item[0])

    if key_marker:
        filtered: list[tuple[str, str, Any]] = []
        past_marker = False
        for item in entries:
            if past_marker:
                filtered.append(item)
                continue
            name, kind, payload = item
            if name > key_marker:
                past_marker = True
                filtered.append(item)
            elif name == key_marker and version_id_marker and kind == "ver":
                if payload["version_id"] == version_id_marker:
                    past_marker = True
        entries = filtered

    page = entries[:max_keys]
    is_truncated = len(entries) > max_keys
    next_key: str | None = None
    next_vid: str | None = None
    if is_truncated and page:
        last_name, last_kind, last_payload = page[-1]
        next_key = last_name
        if last_kind == "ver":
            next_vid = last_payload["version_id"]

    versions = [item[2] for item in page if item[1] == "ver"]
    common_prefixes = [item[2] for item in page if item[1] == "prefix"]
    return versions, common_prefixes, is_truncated, next_key, next_vid


def initiate_multipart_upload(
    ctx: ProviderContext,
    *,
    bucket: str,
    key: str,
    content_type: str,
    metadata: dict[str, str],
    owner_id: str,
) -> dict[str, Any]:
    upload_id = ctx.ids.urlsafe(32)
    record = {
        "id": upload_id,
        "bucket": bucket,
        "key": key,
        "initiated": s3_iso_timestamp(ctx.clock.now()),
        "content_type": content_type or "application/octet-stream",
        "metadata": dict(metadata),
        "owner_id": owner_id,
        "parts": {},
    }
    ctx.store[UPLOADS_COLL].put(record)
    return record


def get_multipart_or_404(
    ctx: ProviderContext, bucket: str, key: str, upload_id: str, *, request_id: str = ""
) -> dict[str, Any]:
    upload = ctx.store[UPLOADS_COLL].get(upload_id)
    if upload is None or upload["bucket"] != bucket or upload["key"] != key:
        raise s3_error(
            404,
            "NoSuchUpload",
            "The specified multipart upload does not exist. The upload ID might be invalid, "
            "or the multipart upload might have been aborted or completed.",
            resource=f"/{bucket}/{key}",
            request_id=request_id,
        )
    return upload


def upload_multipart_part(
    ctx: ProviderContext,
    upload: dict[str, Any],
    part_number: int,
    data: bytes,
    *,
    request_id: str = "",
) -> dict[str, Any]:
    if part_number < 1 or part_number > 10000:
        raise s3_error(
            400,
            "InvalidArgument",
            "Part number must be an integer between 1 and 10000, inclusive.",
            resource=f"/{upload['bucket']}/{upload['key']}",
            request_id=request_id,
        )
    blob_key = ctx.store.blobs.put(data)
    md5_hex = hashlib.md5(data).hexdigest()
    part_rec = {
        "part_number": part_number,
        "blob_key": blob_key,
        "size": len(data),
        "md5_hex": md5_hex,
        "etag": f'"{md5_hex}"',
        "last_modified": s3_iso_timestamp(ctx.clock.now()),
    }
    upload["parts"][str(part_number)] = part_rec
    return part_rec


def complete_multipart_upload(
    ctx: ProviderContext,
    *,
    bucket_record: dict[str, Any],
    upload: dict[str, Any],
    requested_parts: list[tuple[int, str]],
    request_id: str = "",
) -> dict[str, Any]:
    """Validate part order & ETags, concatenate bytes, compute S3 multipart ETag, and commit."""
    resource = f"/{upload['bucket']}/{upload['key']}"
    prev_num = 0
    ordered_parts: list[dict[str, Any]] = []
    for part_num, req_etag in requested_parts:
        if part_num <= prev_num:
            raise s3_error(
                400,
                "InvalidPartOrder",
                "The list of parts was not in ascending order. Parts list must be specified in order by part number.",
                resource=resource,
                request_id=request_id,
            )
        prev_num = part_num
        stored = upload["parts"].get(str(part_num))
        if stored is None:
            raise s3_error(
                400,
                "InvalidPart",
                f"One or more of the specified parts could not be found (part {part_num}).",
                resource=resource,
                request_id=request_id,
            )
        clean_req = req_etag.strip().strip('"')
        clean_stored = stored["etag"].strip('"')
        if clean_req != clean_stored:
            raise s3_error(
                400,
                "InvalidPart",
                f"Part {part_num} ETag mismatch.",
                resource=resource,
                request_id=request_id,
            )
        ordered_parts.append(stored)

    combined = bytearray()
    md5_digests = bytearray()
    for part in ordered_parts:
        combined.extend(ctx.store.blobs.get(part["blob_key"]))
        md5_digests.extend(bytes.fromhex(part["md5_hex"]))

    multipart_etag = f'"{hashlib.md5(bytes(md5_digests)).hexdigest()}-{len(ordered_parts)}"'
    version = put_object_version(
        ctx,
        bucket_record=bucket_record,
        key=upload["key"],
        data=bytes(combined),
        content_type=upload["content_type"],
        metadata=upload["metadata"],
        owner_id=upload["owner_id"],
        etag=multipart_etag,
    )
    ctx.store[UPLOADS_COLL].delete(upload["id"])
    return version


def verify_content_md5(header_value: str | None, data: bytes, *, resource: str, request_id: str) -> None:
    if not header_value:
        return
    expected = base64.b64encode(hashlib.md5(data).digest()).decode("ascii")
    if header_value.strip() != expected:
        raise s3_error(
            400,
            "BadDigest",
            "The Content-MD5 you specified did not match what we received.",
            resource=resource,
            request_id=request_id,
        )


def _event_matches(patterns: list[str], event_type: str) -> bool:
    short = event_type[3:] if event_type.startswith("s3:") else event_type
    for pat in patterns:
        if pat == "*" or fnmatch.fnmatch(event_type, pat) or fnmatch.fnmatch(short, pat):
            return True
    return False


async def emit_s3_event(
    ctx: ProviderContext,
    *,
    event_type: str,
    bucket: str,
    key: str,
    size: int = 0,
    etag: str = "",
    version_id: str | None = None,
    principal_id: str = DEFAULT_OWNER_ID,
    region: str = "us-east-1",
    bucket_owner_id: str = DEFAULT_OWNER_ID,
) -> None:
    """Deliver standard S3 Event Notification payloads to matching webhook subscriptions."""
    subs = [
        s
        for s in ctx.store[NOTIFICATIONS_COLL]
        if (s.get("bucket") in (bucket, "*", None, ""))
        and _event_matches(list(s.get("events") or ["*"]), event_type)
        and (not s.get("prefix") or key.startswith(str(s["prefix"])))
        and (not s.get("suffix") or key.endswith(str(s["suffix"])))
    ]
    if not subs:
        return

    event_time = isoformat_z(ctx.clock.now(), timespec="milliseconds")
    wire_event_name = event_type[3:] if event_type.startswith("s3:") else event_type
    sequencer = ctx.ids.hex(16).upper()

    for sub in subs:
        obj_info: dict[str, Any] = {
            "key": quote(key, safe="/-_.~"),
            "sequencer": sequencer,
        }
        if not event_type.startswith("s3:ObjectRemoved:"):
            obj_info["size"] = size
            obj_info["eTag"] = etag.strip('"')
        if version_id and version_id != "null":
            obj_info["versionId"] = version_id

        payload = {
            "Records": [
                {
                    "eventVersion": "2.1",
                    "eventSource": "aws:s3",
                    "awsRegion": region,
                    "eventTime": event_time,
                    "eventName": wire_event_name,
                    "userIdentity": {"principalId": principal_id},
                    "s3": {
                        "s3SchemaVersion": "1.0",
                        "configurationId": sub["id"],
                        "bucket": {
                            "name": bucket,
                            "ownerIdentity": {"principalId": bucket_owner_id},
                            "arn": f"arn:aws:s3:::{bucket}",
                        },
                        "object": obj_info,
                    },
                }
            ]
        }
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        secret = str(sub.get("secret") or "")

        def _sign(raw: bytes, _attempt: int, sec: str = secret, ev: str = event_type) -> dict[str, str]:
            hdrs = {"X-S3-Event": ev}
            if sec:
                hdrs["X-S3-Signature"] = hmac_sha256_hex(sec, raw)
            return hdrs

        await ctx.webhooks.deliver(
            sub["url"],
            body,
            event_type=event_type,
            content_type="application/json",
            metadata={"bucket": bucket, "key": key, "notification_id": sub["id"]},
            sign=_sign,
        )
