"""Amazon S3 / MinIO wire-compatible REST XML API routes and bucket notifications."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qsl, unquote

from fastapi import APIRouter, Body, FastAPI, Request
from fastapi.responses import JSONResponse, Response

from emulators.core.clock import isoformat_z, parse_instant
from emulators.core.provider import ProviderContext, external_base

from .auth import S3Principal, authenticate_request, authorize
from .storage import (
    BUCKETS_COLL,
    DEFAULT_OWNER_ID,
    NOTIFICATIONS_COLL,
    OWNER_DISPLAY_NAME,
    UPLOADS_COLL,
    bucket_is_empty,
    complete_multipart_upload,
    decode_continuation_token,
    delete_object_version,
    emit_s3_event,
    encode_continuation_token,
    get_bucket_or_404,
    get_multipart_or_404,
    initiate_multipart_upload,
    list_bucket_objects,
    list_bucket_versions,
    materialize_version,
    put_object_version,
    resolve_object_version,
    upload_multipart_part,
    validate_bucket_name,
    verify_content_md5,
)
from .xml_codec import (
    http_date,
    parse_complete_multipart_xml,
    parse_create_bucket_region,
    parse_delete_objects_xml,
    parse_tagging_xml,
    parse_versioning_xml,
    render_complete_multipart,
    render_copy_object_result,
    render_delete_result,
    render_initiate_multipart,
    render_list_buckets,
    render_list_objects_v1,
    render_list_objects_v2,
    render_list_parts,
    render_list_versions,
    render_tagging,
    render_versioning_configuration,
    s3_error,
    s3_iso_timestamp,
)

_VHOST_SUFFIXES = (".s3.us-east-1.amazonaws.com", ".s3.amazonaws.com")
_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


def _new_request_id(ctx: ProviderContext) -> str:
    return ctx.ids.hex(16).upper()


def _extract_vhost_bucket(request: Request) -> str | None:
    host = (
        (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").lower().split(":")[0]
    )
    for suffix in _VHOST_SUFFIXES:
        if host.endswith(suffix):
            candidate = host[: -len(suffix)]
            if candidate:
                return candidate
    return None


def _split_bucket_and_key(request: Request) -> tuple[str | None, str | None]:
    """Resolve ``(bucket, key)`` for both virtual-hosted-style and path-style S3 requests."""
    vhost_bucket = _extract_vhost_bucket(request)
    path = request.scope.get("path") or "/"
    root = request.scope.get("root_path") or ""
    if root and path.startswith(root):
        path = path[len(root) :] or "/"
    rel = path[1:] if path.startswith("/") else path
    if vhost_bucket is not None:
        return vhost_bucket, (rel if rel else None)
    if not rel:
        return None, None
    bucket, _, rest = rel.partition("/")
    return bucket, (rest if rest else None)


def _extract_user_metadata(request: Request) -> dict[str, str]:
    meta: dict[str, str] = {}
    for k, v in request.headers.items():
        lk = k.lower()
        if lk.startswith("x-amz-meta-"):
            suffix = lk[len("x-amz-meta-") :]
            if suffix:
                meta[suffix] = v
    return meta


def _parse_amz_tagging_header(raw: str | None) -> dict[str, str]:
    if not raw:
        return {}
    return {k: v for k, v in parse_qsl(raw, keep_blank_values=True) if k}


def _xml_response(
    xml_body: str,
    *,
    status_code: int = 200,
    request_id: str,
    headers: dict[str, str] | None = None,
) -> Response:
    resp_headers = {"x-amz-request-id": request_id, **(headers or {})}
    return Response(
        content=xml_body, status_code=status_code, headers=resp_headers, media_type="application/xml"
    )


def _parse_etag_header(raw: str) -> set[str]:
    result: set[str] = set()
    for part in raw.split(","):
        val = part.strip()
        if val.startswith("W/"):
            val = val[2:].strip()
        if val == "*":
            result.add("*")
        elif val:
            result.add(val.strip('"'))
    return result


def _parse_byte_range(
    range_header: str, total: int, *, resource: str, request_id: str, head_only: bool
) -> tuple[int, int]:
    match = _RANGE_RE.match(range_header.strip())
    if not match or total <= 0:
        raise s3_error(
            416,
            "InvalidRange",
            "The requested range is not satisfiable.",
            resource=resource,
            request_id=request_id,
            headers={"Content-Range": f"bytes */{total}"},
            head_only=head_only,
        )
    start_s, end_s = match.groups()
    if not start_s and not end_s:
        raise s3_error(
            416,
            "InvalidRange",
            "The requested range is not satisfiable.",
            resource=resource,
            request_id=request_id,
            headers={"Content-Range": f"bytes */{total}"},
            head_only=head_only,
        )
    if not start_s:
        suffix = int(end_s)
        if suffix <= 0:
            raise s3_error(
                416,
                "InvalidRange",
                "The requested range is not satisfiable.",
                resource=resource,
                request_id=request_id,
                headers={"Content-Range": f"bytes */{total}"},
                head_only=head_only,
            )
        start = max(0, total - suffix)
        end = total - 1
    else:
        start = int(start_s)
        end = int(end_s) if end_s else (total - 1)
        if start >= total or end < start:
            raise s3_error(
                416,
                "InvalidRange",
                "The requested range is not satisfiable.",
                resource=resource,
                request_id=request_id,
                headers={"Content-Range": f"bytes */{total}"},
                head_only=head_only,
            )
        end = min(end, total - 1)
    return start, end


def _parse_copy_source(raw: str, *, request_id: str, resource: str) -> tuple[str, str, str | None]:
    path_part, _, query_part = raw.partition("?")
    version_id: str | None = None
    if query_part:
        qparams = dict(parse_qsl(query_part, keep_blank_values=True))
        version_id = qparams.get("versionId") or None
    decoded = unquote(path_part).lstrip("/")
    src_bucket, sep, src_key = decoded.partition("/")
    if not sep or not src_bucket or not src_key:
        raise s3_error(
            400,
            "InvalidArgument",
            f"Invalid x-amz-copy-source header '{raw}'.",
            resource=resource,
            request_id=request_id,
        )
    return src_bucket, src_key, version_id


def _parse_max_keys(raw: str | None, *, default: int = 1000, resource: str, request_id: str) -> int:
    if raw is None or raw == "":
        return default
    try:
        val = int(raw)
    except ValueError as exc:
        raise s3_error(
            400,
            "InvalidArgument",
            "Argument max-keys must be an integer.",
            resource=resource,
            request_id=request_id,
        ) from exc
    if val < 0:
        raise s3_error(
            400,
            "InvalidArgument",
            "Argument max-keys must be an integer between 0 and 1000.",
            resource=resource,
            request_id=request_id,
        )
    return min(val, 1000)


def _version_headers(
    bucket_rec: dict[str, Any], version: dict[str, Any], *, request_id: str
) -> dict[str, str]:
    dt = parse_instant(version["last_modified"])
    headers: dict[str, str] = {
        "ETag": version["etag"],
        "Last-Modified": http_date(dt),
        "Content-Type": version.get("content_type") or "application/octet-stream",
        "Accept-Ranges": "bytes",
        "x-amz-request-id": request_id,
    }
    if bucket_rec.get("versioning") in ("Enabled", "Suspended") or version["version_id"] != "null":
        headers["x-amz-version-id"] = version["version_id"]
    for mk, mv in sorted(version.get("metadata", {}).items()):
        headers[f"x-amz-meta-{mk}"] = str(mv)
    tags = version.get("tags") or {}
    if tags:
        headers["x-amz-tagging-count"] = str(len(tags))
    return headers


def register_routes(app: FastAPI, ctx: ProviderContext) -> None:
    """Register notification management routes and the S3 REST XML API on ``app``."""
    notif_router = APIRouter(prefix="/_s3", tags=["s3 notifications"])

    @notif_router.get("/notifications")
    async def list_notifications(request: Request) -> JSONResponse:
        req_id = _new_request_id(ctx)
        if request.headers.get("authorization") or "X-Amz-Signature" in request.query_params:
            authenticate_request(request, ctx, b"", request_id=req_id)
        return JSONResponse(
            {"notifications": ctx.store[NOTIFICATIONS_COLL].values()},
            headers={"x-amz-request-id": req_id},
        )

    @notif_router.post("/notifications", status_code=201)
    async def create_notification(request: Request, payload: dict[str, Any] = Body(...)) -> JSONResponse:
        req_id = _new_request_id(ctx)
        raw_body = await request.body()
        if request.headers.get("authorization") or "X-Amz-Signature" in request.query_params:
            principal = authenticate_request(request, ctx, raw_body, request_id=req_id)
            authorize(principal, "write", bucket=payload.get("bucket"), request_id=req_id)
        url = str(payload.get("url") or "").strip()
        if not url:
            raise s3_error(
                400,
                "InvalidArgument",
                "Notification 'url' is required.",
                resource="/_s3/notifications",
                request_id=req_id,
            )
        events = payload.get("events")
        if not events:
            events = [
                "s3:ObjectCreated:Put",
                "s3:ObjectCreated:CompleteMultipartUpload",
                "s3:ObjectRemoved:Delete",
            ]
        record = {
            "id": ctx.ids.prefixed("s3n", 16),
            "bucket": str(payload.get("bucket") or "*"),
            "url": url,
            "events": [str(e) for e in events],
            "prefix": str(payload.get("prefix") or ""),
            "suffix": str(payload.get("suffix") or ""),
            "secret": str(payload.get("secret") or ""),
            "created_at": isoformat_z(ctx.clock.now()),
        }
        ctx.store[NOTIFICATIONS_COLL].put(record)
        return JSONResponse(record, status_code=201, headers={"x-amz-request-id": req_id})

    @notif_router.delete("/notifications/{notification_id}")
    async def delete_notification(request: Request, notification_id: str) -> Response:
        req_id = _new_request_id(ctx)
        if request.headers.get("authorization") or "X-Amz-Signature" in request.query_params:
            principal = authenticate_request(request, ctx, b"", request_id=req_id)
            authorize(principal, "write", request_id=req_id)
        removed = ctx.store[NOTIFICATIONS_COLL].delete(notification_id)
        if removed is None:
            raise s3_error(
                404,
                "NoSuchConfiguration",
                f"Notification '{notification_id}' not found.",
                resource=f"/_s3/notifications/{notification_id}",
                request_id=req_id,
            )
        return Response(status_code=204, headers={"x-amz-request-id": req_id})

    app.include_router(notif_router)

    async def _handle_service(request: Request, principal: S3Principal, *, request_id: str) -> Response:
        method = request.method.upper()
        if method == "GET":
            authorize(principal, "read", request_id=request_id)
            buckets = sorted(ctx.store[BUCKETS_COLL].values(), key=lambda b: b["name"])
            xml = render_list_buckets(
                buckets,
                owner_id=DEFAULT_OWNER_ID,
                owner_name=OWNER_DISPLAY_NAME,
            )
            return _xml_response(xml, request_id=request_id)
        raise s3_error(
            405,
            "MethodNotAllowed",
            f"The specified method '{method}' is not allowed against the service root.",
            resource="/",
            request_id=request_id,
            head_only=(method == "HEAD"),
        )

    async def _handle_bucket(
        request: Request,
        principal: S3Principal,
        bucket: str,
        body: bytes,
        *,
        request_id: str,
    ) -> Response:
        method = request.method.upper()
        head_only = method == "HEAD"
        qp = request.query_params
        resource = f"/{bucket}"

        # CreateBucket
        if method == "PUT" and "versioning" not in qp:
            authorize(principal, "write", bucket=bucket, creating_bucket=True, request_id=request_id)
            validate_bucket_name(bucket, request_id=request_id)
            if ctx.store[BUCKETS_COLL].get(bucket) is not None:
                raise s3_error(
                    409,
                    "BucketAlreadyOwnedByYou",
                    "Your previous request to create the named bucket succeeded and you already own it.",
                    resource=resource,
                    request_id=request_id,
                )
            region = parse_create_bucket_region(body)
            owner_id = principal.user_id or DEFAULT_OWNER_ID
            ctx.store[BUCKETS_COLL].put(
                {
                    "id": bucket,
                    "name": bucket,
                    "region": region,
                    "creation_date": s3_iso_timestamp(ctx.clock.now()),
                    "versioning": "",
                    "owner_id": owner_id,
                    "owner_display_name": OWNER_DISPLAY_NAME,
                    "purpose": "",
                }
            )
            return Response(
                b"",
                status_code=200,
                headers={"Location": f"/{bucket}", "x-amz-request-id": request_id},
            )

        bucket_rec = get_bucket_or_404(ctx, bucket, request_id=request_id, head_only=head_only)

        # HeadBucket
        if method == "HEAD":
            authorize(principal, "read", bucket=bucket, request_id=request_id, head_only=True)
            return Response(
                b"",
                status_code=200,
                headers={
                    "x-amz-bucket-region": bucket_rec.get("region", "us-east-1"),
                    "x-amz-request-id": request_id,
                },
            )

        # DeleteBucket
        if method == "DELETE":
            authorize(
                principal,
                "write",
                bucket=bucket,
                bucket_owner_id=bucket_rec.get("owner_id"),
                request_id=request_id,
            )
            if not bucket_is_empty(ctx, bucket):
                raise s3_error(
                    409,
                    "BucketNotEmpty",
                    "The bucket you tried to delete is not empty.",
                    resource=resource,
                    request_id=request_id,
                )
            ctx.store[BUCKETS_COLL].delete(bucket)
            return Response(b"", status_code=204, headers={"x-amz-request-id": request_id})

        # GetBucketVersioning / PutBucketVersioning
        if "versioning" in qp:
            if method == "GET":
                authorize(principal, "read", bucket=bucket, request_id=request_id)
                return _xml_response(
                    render_versioning_configuration(bucket_rec.get("versioning", "")),
                    request_id=request_id,
                )
            if method == "PUT":
                authorize(
                    principal,
                    "write",
                    bucket=bucket,
                    bucket_owner_id=bucket_rec.get("owner_id"),
                    request_id=request_id,
                )
                status = parse_versioning_xml(body, request_id=request_id, resource=resource)
                bucket_rec["versioning"] = status
                return Response(b"", status_code=200, headers={"x-amz-request-id": request_id})

        # Batch DeleteObjects: POST /{bucket}?delete
        if method == "POST" and "delete" in qp:
            quiet, targets = parse_delete_objects_xml(body, request_id=request_id, resource=resource)
            deleted_results: list[dict[str, Any]] = []
            errors: list[dict[str, Any]] = []
            for key, vid in targets:
                try:
                    authorize(
                        principal,
                        "write",
                        bucket=bucket,
                        key=key,
                        bucket_owner_id=bucket_rec.get("owner_id"),
                        request_id=request_id,
                    )
                except Exception:
                    errors.append({"key": key, "code": "AccessDenied", "message": "Access Denied"})
                    continue
                res = delete_object_version(
                    ctx,
                    bucket_record=bucket_rec,
                    key=key,
                    version_id=vid,
                    owner_id=principal.user_id or principal.principal_id,
                )
                deleted_results.append(res)
                await emit_s3_event(
                    ctx,
                    event_type="s3:ObjectRemoved:Delete",
                    bucket=bucket,
                    key=key,
                    version_id=res.get("delete_marker_version_id") or res.get("version_id"),
                    principal_id=principal.principal_id,
                    region=bucket_rec.get("region", "us-east-1"),
                    bucket_owner_id=bucket_rec.get("owner_id", DEFAULT_OWNER_ID),
                )
            xml = render_delete_result(deleted_results, errors, quiet=quiet)
            return _xml_response(xml, request_id=request_id)

        # ListObjectVersions: GET /{bucket}?versions
        if method == "GET" and "versions" in qp:
            authorize(principal, "read", bucket=bucket, request_id=request_id)
            prefix = qp.get("prefix", "")
            delimiter = qp.get("delimiter", "")
            key_marker = qp.get("key-marker", "")
            version_id_marker = qp.get("version-id-marker", "")
            max_keys = _parse_max_keys(qp.get("max-keys"), resource=resource, request_id=request_id)
            entries, common_prefixes, is_truncated, next_key, next_vid = list_bucket_versions(
                ctx,
                bucket,
                prefix=prefix,
                delimiter=delimiter,
                max_keys=max_keys,
                key_marker=key_marker,
                version_id_marker=version_id_marker,
            )
            xml = render_list_versions(
                bucket=bucket,
                prefix=prefix,
                delimiter=delimiter,
                key_marker=key_marker,
                version_id_marker=version_id_marker,
                max_keys=max_keys,
                is_truncated=is_truncated,
                entries=entries,
                common_prefixes=common_prefixes,
                next_key_marker=next_key,
                next_version_id_marker=next_vid,
            )
            return _xml_response(xml, request_id=request_id)

        # ListObjectsV2 or ListObjects v1
        if method == "GET":
            authorize(principal, "read", bucket=bucket, request_id=request_id)
            prefix = qp.get("prefix", "")
            delimiter = qp.get("delimiter", "")
            encoding_type = qp.get("encoding-type") or None
            max_keys = _parse_max_keys(qp.get("max-keys"), resource=resource, request_id=request_id)
            if qp.get("list-type") == "2":
                cont_token = qp.get("continuation-token") or None
                start_after = qp.get("start-after") or None
                fetch_owner = (qp.get("fetch-owner") or "").lower() == "true"
                cursor = (
                    decode_continuation_token(cont_token, request_id=request_id, resource=resource)
                    if cont_token
                    else (start_after or "")
                )
                contents, common_prefixes, is_truncated, last_name = list_bucket_objects(
                    ctx,
                    bucket,
                    prefix=prefix,
                    delimiter=delimiter,
                    max_keys=max_keys,
                    cursor=cursor,
                )
                next_token = encode_continuation_token(last_name) if (is_truncated and last_name) else None
                xml = render_list_objects_v2(
                    bucket=bucket,
                    prefix=prefix,
                    delimiter=delimiter,
                    max_keys=max_keys,
                    is_truncated=is_truncated,
                    contents=contents,
                    common_prefixes=common_prefixes,
                    continuation_token=cont_token,
                    next_continuation_token=next_token,
                    start_after=start_after,
                    fetch_owner=fetch_owner,
                    encoding_type=encoding_type,
                )
                return _xml_response(xml, request_id=request_id)

            marker = qp.get("marker", "")
            contents, common_prefixes, is_truncated, last_name = list_bucket_objects(
                ctx,
                bucket,
                prefix=prefix,
                delimiter=delimiter,
                max_keys=max_keys,
                cursor=marker,
            )
            xml = render_list_objects_v1(
                bucket=bucket,
                prefix=prefix,
                delimiter=delimiter,
                marker=marker,
                max_keys=max_keys,
                is_truncated=is_truncated,
                contents=contents,
                common_prefixes=common_prefixes,
                next_marker=last_name if is_truncated else None,
                encoding_type=encoding_type,
            )
            return _xml_response(xml, request_id=request_id)

        raise s3_error(
            405,
            "MethodNotAllowed",
            f"The specified method '{method}' is not allowed against this bucket resource.",
            resource=resource,
            request_id=request_id,
            head_only=head_only,
        )

    async def _handle_object(
        request: Request,
        principal: S3Principal,
        bucket: str,
        key: str,
        body: bytes,
        *,
        request_id: str,
    ) -> Response:
        method = request.method.upper()
        head_only = method == "HEAD"
        qp = request.query_params
        resource = f"/{bucket}/{key}"
        bucket_rec = get_bucket_or_404(ctx, bucket, request_id=request_id, head_only=head_only)

        # --- Multipart Upload subresources ---
        if "uploads" in qp and method == "POST":
            authorize(
                principal,
                "write",
                bucket=bucket,
                key=key,
                bucket_owner_id=bucket_rec.get("owner_id"),
                request_id=request_id,
            )
            upload = initiate_multipart_upload(
                ctx,
                bucket=bucket,
                key=key,
                content_type=request.headers.get("content-type", "application/octet-stream"),
                metadata=_extract_user_metadata(request),
                owner_id=principal.user_id or principal.principal_id,
            )
            return _xml_response(
                render_initiate_multipart(bucket, key, upload["id"]),
                request_id=request_id,
            )

        if "uploadId" in qp:
            upload_id = qp["uploadId"]
            upload = get_multipart_or_404(ctx, bucket, key, upload_id, request_id=request_id)
            if method == "PUT" and "partNumber" in qp:
                authorize(
                    principal,
                    "write",
                    bucket=bucket,
                    key=key,
                    bucket_owner_id=bucket_rec.get("owner_id"),
                    request_id=request_id,
                )
                try:
                    part_number = int(qp["partNumber"])
                except ValueError as exc:
                    raise s3_error(
                        400,
                        "InvalidArgument",
                        "Part number must be an integer.",
                        resource=resource,
                        request_id=request_id,
                    ) from exc
                verify_content_md5(
                    request.headers.get("content-md5"), body, resource=resource, request_id=request_id
                )
                part_rec = upload_multipart_part(ctx, upload, part_number, body, request_id=request_id)
                return Response(
                    b"",
                    status_code=200,
                    headers={"ETag": part_rec["etag"], "x-amz-request-id": request_id},
                )
            if method == "GET":
                authorize(principal, "read", bucket=bucket, key=key, request_id=request_id)
                parts_list = sorted(upload["parts"].values(), key=lambda p: p["part_number"])
                return _xml_response(
                    render_list_parts(bucket=bucket, key=key, upload_id=upload_id, parts_list=parts_list),
                    request_id=request_id,
                )
            if method == "POST":
                authorize(
                    principal,
                    "write",
                    bucket=bucket,
                    key=key,
                    bucket_owner_id=bucket_rec.get("owner_id"),
                    request_id=request_id,
                )
                req_parts = parse_complete_multipart_xml(body, request_id=request_id, resource=resource)
                version = complete_multipart_upload(
                    ctx,
                    bucket_record=bucket_rec,
                    upload=upload,
                    requested_parts=req_parts,
                    request_id=request_id,
                )
                await emit_s3_event(
                    ctx,
                    event_type="s3:ObjectCreated:CompleteMultipartUpload",
                    bucket=bucket,
                    key=key,
                    size=version["size"],
                    etag=version["etag"],
                    version_id=version["version_id"],
                    principal_id=principal.principal_id,
                    region=bucket_rec.get("region", "us-east-1"),
                    bucket_owner_id=bucket_rec.get("owner_id", DEFAULT_OWNER_ID),
                )
                location = f"{external_base(request)}/{bucket}/{key}"
                if _extract_vhost_bucket(request) is not None:
                    location = f"{external_base(request)}/{key}"
                extra_hdrs: dict[str, str] = {}
                if bucket_rec.get("versioning") == "Enabled":
                    extra_hdrs["x-amz-version-id"] = version["version_id"]
                return _xml_response(
                    render_complete_multipart(location, bucket, key, version["etag"]),
                    request_id=request_id,
                    headers=extra_hdrs,
                )
            if method == "DELETE":
                authorize(
                    principal,
                    "write",
                    bucket=bucket,
                    key=key,
                    bucket_owner_id=bucket_rec.get("owner_id"),
                    request_id=request_id,
                )
                ctx.store[UPLOADS_COLL].delete(upload_id)
                return Response(b"", status_code=204, headers={"x-amz-request-id": request_id})

        # --- Object Tagging subresource ---
        if "tagging" in qp:
            vid = qp.get("versionId") or None
            if method == "GET":
                authorize(principal, "read", bucket=bucket, key=key, request_id=request_id)
                ver = resolve_object_version(ctx, bucket, key, version_id=vid, request_id=request_id)
                extra_hdrs = (
                    {"x-amz-version-id": ver["version_id"]}
                    if bucket_rec.get("versioning") in ("Enabled", "Suspended")
                    else {}
                )
                return _xml_response(
                    render_tagging(ver.get("tags") or {}), request_id=request_id, headers=extra_hdrs
                )
            if method == "PUT":
                authorize(
                    principal,
                    "write",
                    bucket=bucket,
                    key=key,
                    bucket_owner_id=bucket_rec.get("owner_id"),
                    request_id=request_id,
                )
                ver = resolve_object_version(ctx, bucket, key, version_id=vid, request_id=request_id)
                tags = parse_tagging_xml(body, request_id=request_id, resource=resource)
                ver["tags"] = tags
                hdrs = {"x-amz-request-id": request_id}
                if bucket_rec.get("versioning") in ("Enabled", "Suspended"):
                    hdrs["x-amz-version-id"] = ver["version_id"]
                return Response(b"", status_code=200, headers=hdrs)
            if method == "DELETE":
                authorize(
                    principal,
                    "write",
                    bucket=bucket,
                    key=key,
                    bucket_owner_id=bucket_rec.get("owner_id"),
                    request_id=request_id,
                )
                ver = resolve_object_version(ctx, bucket, key, version_id=vid, request_id=request_id)
                ver["tags"] = {}
                hdrs = {"x-amz-request-id": request_id}
                if bucket_rec.get("versioning") in ("Enabled", "Suspended"):
                    hdrs["x-amz-version-id"] = ver["version_id"]
                return Response(b"", status_code=204, headers=hdrs)

        # --- PutObject / CopyObject ---
        if method == "PUT":
            authorize(
                principal,
                "write",
                bucket=bucket,
                key=key,
                bucket_owner_id=bucket_rec.get("owner_id"),
                request_id=request_id,
            )
            copy_source = request.headers.get("x-amz-copy-source")
            if copy_source is not None:
                src_bucket, src_key, src_vid = _parse_copy_source(
                    copy_source, request_id=request_id, resource=resource
                )
                authorize(principal, "read", bucket=src_bucket, key=src_key, request_id=request_id)
                src_bucket_rec = get_bucket_or_404(ctx, src_bucket, request_id=request_id)
                src_ver = resolve_object_version(
                    ctx, src_bucket, src_key, version_id=src_vid, request_id=request_id
                )
                src_bytes = materialize_version(ctx, src_ver)
                directive = (request.headers.get("x-amz-metadata-directive") or "COPY").upper()
                if directive == "REPLACE":
                    dest_meta = _extract_user_metadata(request)
                    dest_ct = request.headers.get("content-type", "application/octet-stream")
                else:
                    dest_meta = dict(src_ver.get("metadata") or {})
                    dest_ct = src_ver.get("content_type", "application/octet-stream")
                tag_directive = (request.headers.get("x-amz-tagging-directive") or "COPY").upper()
                dest_tags = (
                    _parse_amz_tagging_header(request.headers.get("x-amz-tagging"))
                    if tag_directive == "REPLACE"
                    else dict(src_ver.get("tags") or {})
                )
                new_ver = put_object_version(
                    ctx,
                    bucket_record=bucket_rec,
                    key=key,
                    data=src_bytes,
                    content_type=dest_ct,
                    metadata=dest_meta,
                    tags=dest_tags,
                    owner_id=principal.user_id or principal.principal_id,
                )
                await emit_s3_event(
                    ctx,
                    event_type="s3:ObjectCreated:Copy",
                    bucket=bucket,
                    key=key,
                    size=new_ver["size"],
                    etag=new_ver["etag"],
                    version_id=new_ver["version_id"],
                    principal_id=principal.principal_id,
                    region=bucket_rec.get("region", "us-east-1"),
                    bucket_owner_id=bucket_rec.get("owner_id", DEFAULT_OWNER_ID),
                )
                extra_hdrs: dict[str, str] = {}
                if bucket_rec.get("versioning") == "Enabled":
                    extra_hdrs["x-amz-version-id"] = new_ver["version_id"]
                if src_bucket_rec.get("versioning") in ("Enabled", "Suspended"):
                    extra_hdrs["x-amz-copy-source-version-id"] = src_ver["version_id"]
                return _xml_response(
                    render_copy_object_result(new_ver["etag"], new_ver["last_modified"]),
                    request_id=request_id,
                    headers=extra_hdrs,
                )

            # Standard PutObject
            verify_content_md5(
                request.headers.get("content-md5"), body, resource=resource, request_id=request_id
            )
            version = put_object_version(
                ctx,
                bucket_record=bucket_rec,
                key=key,
                data=body,
                content_type=request.headers.get("content-type", "application/octet-stream"),
                metadata=_extract_user_metadata(request),
                tags=_parse_amz_tagging_header(request.headers.get("x-amz-tagging")),
                owner_id=principal.user_id or principal.principal_id,
            )
            await emit_s3_event(
                ctx,
                event_type="s3:ObjectCreated:Put",
                bucket=bucket,
                key=key,
                size=version["size"],
                etag=version["etag"],
                version_id=version["version_id"],
                principal_id=principal.principal_id,
                region=bucket_rec.get("region", "us-east-1"),
                bucket_owner_id=bucket_rec.get("owner_id", DEFAULT_OWNER_ID),
            )
            hdrs = {"ETag": version["etag"], "x-amz-request-id": request_id}
            if bucket_rec.get("versioning") == "Enabled":
                hdrs["x-amz-version-id"] = version["version_id"]
            return Response(b"", status_code=200, headers=hdrs)

        # --- GetObject & HeadObject ---
        if method in ("GET", "HEAD"):
            authorize(principal, "read", bucket=bucket, key=key, request_id=request_id, head_only=head_only)
            vid = qp.get("versionId") or None
            version = resolve_object_version(
                ctx, bucket, key, version_id=vid, request_id=request_id, head_only=head_only
            )
            data = materialize_version(ctx, version)
            headers = _version_headers(bucket_rec, version, request_id=request_id)
            clean_etag = version["etag"].strip('"')

            # Conditional headers (If-Match -> 412; If-None-Match -> 304).
            if_match = request.headers.get("if-match")
            if if_match is not None:
                wanted = _parse_etag_header(if_match)
                if "*" not in wanted and clean_etag not in wanted:
                    raise s3_error(
                        412,
                        "PreconditionFailed",
                        "At least one of the pre-conditions you specified did not hold.",
                        resource=resource,
                        request_id=request_id,
                        head_only=head_only,
                    )

            if_none_match = request.headers.get("if-none-match")
            if if_none_match is not None:
                excluded = _parse_etag_header(if_none_match)
                if "*" in excluded or clean_etag in excluded:
                    not_mod_hdrs = {
                        "ETag": version["etag"],
                        "Last-Modified": headers["Last-Modified"],
                        "x-amz-request-id": request_id,
                    }
                    if "x-amz-version-id" in headers:
                        not_mod_hdrs["x-amz-version-id"] = headers["x-amz-version-id"]
                    return Response(b"", status_code=304, headers=not_mod_hdrs)

            # Range request handling.
            range_hdr = request.headers.get("range")
            if range_hdr:
                start, end = _parse_byte_range(
                    range_hdr, len(data), resource=resource, request_id=request_id, head_only=head_only
                )
                chunk = data[start : end + 1]
                headers["Content-Range"] = f"bytes {start}-{end}/{len(data)}"
                headers["Content-Length"] = str(len(chunk))
                return Response(
                    b"" if head_only else chunk,
                    status_code=206,
                    headers=headers,
                    media_type=headers["Content-Type"],
                )

            headers["Content-Length"] = str(len(data))
            return Response(
                b"" if head_only else data,
                status_code=200,
                headers=headers,
                media_type=headers["Content-Type"],
            )

        # --- DeleteObject ---
        if method == "DELETE":
            authorize(
                principal,
                "write",
                bucket=bucket,
                key=key,
                bucket_owner_id=bucket_rec.get("owner_id"),
                request_id=request_id,
            )
            vid = qp.get("versionId") or None
            res = delete_object_version(
                ctx,
                bucket_record=bucket_rec,
                key=key,
                version_id=vid,
                owner_id=principal.user_id or principal.principal_id,
            )
            await emit_s3_event(
                ctx,
                event_type="s3:ObjectRemoved:Delete",
                bucket=bucket,
                key=key,
                version_id=res.get("delete_marker_version_id") or res.get("version_id"),
                principal_id=principal.principal_id,
                region=bucket_rec.get("region", "us-east-1"),
                bucket_owner_id=bucket_rec.get("owner_id", DEFAULT_OWNER_ID),
            )
            hdrs = {"x-amz-request-id": request_id}
            if res.get("delete_marker"):
                hdrs["x-amz-delete-marker"] = "true"
            if res.get("delete_marker_version_id"):
                hdrs["x-amz-version-id"] = str(res["delete_marker_version_id"])
            elif res.get("version_id"):
                hdrs["x-amz-version-id"] = str(res["version_id"])
            return Response(b"", status_code=204, headers=hdrs)

        raise s3_error(
            405,
            "MethodNotAllowed",
            f"The specified method '{method}' is not allowed against this object resource.",
            resource=resource,
            request_id=request_id,
            head_only=head_only,
        )

    @app.api_route("/", methods=["GET", "HEAD", "PUT", "POST", "DELETE"])
    @app.api_route("/{full_path:path}", methods=["GET", "HEAD", "PUT", "POST", "DELETE"])
    async def s3_dispatch(request: Request, full_path: str = "") -> Response:
        req_id = _new_request_id(ctx)
        body = await request.body()
        principal = authenticate_request(request, ctx, body, request_id=req_id)
        bucket, key = _split_bucket_and_key(request)
        if bucket is None:
            return await _handle_service(request, principal, request_id=req_id)
        if key is None:
            return await _handle_bucket(request, principal, bucket, body, request_id=req_id)
        return await _handle_object(request, principal, bucket, key, body, request_id=req_id)
