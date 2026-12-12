"""S3 REST XML serialization, parsing, and error envelope helpers."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import datetime
from email.utils import format_datetime
from typing import Any
from urllib.parse import quote
from xml.sax.saxutils import escape

from emulators.core.clock import utc
from emulators.core.errors import EmulatorError

S3_XMLNS = "http://s3.amazonaws.com/doc/2006-03-01/"
XML_HEADER = '<?xml version="1.0" encoding="UTF-8"?>\n'


def xml_escape(value: object) -> str:
    return escape(str(value))


def s3_iso_timestamp(dt: datetime) -> str:
    """S3 XML timestamp format: ``2026-10-16T00:00:00.000Z``."""
    return utc(dt).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def http_date(dt: datetime) -> str:
    """RFC 7231 HTTP-date format for ``Last-Modified`` headers."""
    return format_datetime(utc(dt), usegmt=True)


def render_error_xml(
    code: str,
    message: str,
    *,
    resource: str = "",
    request_id: str = "",
) -> str:
    """Build an Amazon S3 ``<Error>`` XML document."""
    parts = [
        f"<Code>{xml_escape(code)}</Code>",
        f"<Message>{xml_escape(message)}</Message>",
    ]
    if resource:
        parts.append(f"<Resource>{xml_escape(resource)}</Resource>")
    parts.append(f"<RequestId>{xml_escape(request_id or 'EMULATORS-REQ-0000')}</RequestId>")
    return f"{XML_HEADER}<Error>{''.join(parts)}</Error>"


def s3_error(
    status: int,
    code: str,
    message: str,
    *,
    resource: str = "",
    request_id: str = "",
    headers: dict[str, str] | None = None,
    head_only: bool = False,
) -> EmulatorError:
    """Raise an :class:`EmulatorError` carrying an S3 XML error envelope."""
    req_id = request_id or "EMULATORS-REQ-0000"
    resp_headers = {"x-amz-request-id": req_id, **(headers or {})}
    body: str | bytes = (
        b"" if head_only else render_error_xml(code, message, resource=resource, request_id=req_id)
    )
    return EmulatorError(status, body, headers=resp_headers, media_type="application/xml")


def _encode_key(key: str, encoding_type: str | None) -> str:
    if encoding_type == "url":
        return quote(key, safe="/-_.~")
    return key


def render_list_buckets(buckets: list[dict[str, Any]], *, owner_id: str, owner_name: str) -> str:
    items = "".join(
        f"<Bucket><Name>{xml_escape(b['name'])}</Name>"
        f"<CreationDate>{xml_escape(b['creation_date'])}</CreationDate></Bucket>"
        for b in buckets
    )
    return (
        f'{XML_HEADER}<ListAllMyBucketsResult xmlns="{S3_XMLNS}">'
        f"<Owner><ID>{xml_escape(owner_id)}</ID><DisplayName>{xml_escape(owner_name)}</DisplayName></Owner>"
        f"<Buckets>{items}</Buckets>"
        "</ListAllMyBucketsResult>"
    )


def render_list_objects_v2(
    *,
    bucket: str,
    prefix: str,
    delimiter: str,
    max_keys: int,
    is_truncated: bool,
    contents: list[dict[str, Any]],
    common_prefixes: list[str],
    continuation_token: str | None = None,
    next_continuation_token: str | None = None,
    start_after: str | None = None,
    fetch_owner: bool = False,
    encoding_type: str | None = None,
) -> str:
    key_count = len(contents) + len(common_prefixes)
    parts = [
        f"<Name>{xml_escape(bucket)}</Name>",
        f"<Prefix>{xml_escape(_encode_key(prefix, encoding_type))}</Prefix>",
        f"<KeyCount>{key_count}</KeyCount>",
        f"<MaxKeys>{max_keys}</MaxKeys>",
    ]
    if delimiter:
        parts.append(f"<Delimiter>{xml_escape(_encode_key(delimiter, encoding_type))}</Delimiter>")
    if encoding_type == "url":
        parts.append("<EncodingType>url</EncodingType>")
    if continuation_token:
        parts.append(f"<ContinuationToken>{xml_escape(continuation_token)}</ContinuationToken>")
    if start_after:
        parts.append(f"<StartAfter>{xml_escape(_encode_key(start_after, encoding_type))}</StartAfter>")
    parts.append(f"<IsTruncated>{'true' if is_truncated else 'false'}</IsTruncated>")
    if next_continuation_token:
        parts.append(f"<NextContinuationToken>{xml_escape(next_continuation_token)}</NextContinuationToken>")

    for obj in contents:
        owner_xml = ""
        if fetch_owner:
            owner_xml = (
                f"<Owner><ID>{xml_escape(obj.get('owner_id', 'halcyon-advisory'))}</ID>"
                f"<DisplayName>{xml_escape(obj.get('owner_display_name', 'Halcyon Advisory Group'))}</DisplayName></Owner>"
            )
        parts.append(
            f"<Contents>"
            f"<Key>{xml_escape(_encode_key(obj['key'], encoding_type))}</Key>"
            f"<LastModified>{xml_escape(obj['last_modified'])}</LastModified>"
            f"<ETag>{xml_escape(obj['etag'])}</ETag>"
            f"<Size>{obj['size']}</Size>"
            f"<StorageClass>{xml_escape(obj.get('storage_class', 'STANDARD'))}</StorageClass>"
            f"{owner_xml}"
            f"</Contents>"
        )
    for cp in common_prefixes:
        parts.append(
            f"<CommonPrefixes><Prefix>{xml_escape(_encode_key(cp, encoding_type))}</Prefix></CommonPrefixes>"
        )
    return f'{XML_HEADER}<ListBucketResult xmlns="{S3_XMLNS}">{"".join(parts)}</ListBucketResult>'


def render_list_objects_v1(
    *,
    bucket: str,
    prefix: str,
    delimiter: str,
    marker: str,
    max_keys: int,
    is_truncated: bool,
    contents: list[dict[str, Any]],
    common_prefixes: list[str],
    next_marker: str | None = None,
    encoding_type: str | None = None,
) -> str:
    parts = [
        f"<Name>{xml_escape(bucket)}</Name>",
        f"<Prefix>{xml_escape(_encode_key(prefix, encoding_type))}</Prefix>",
        f"<Marker>{xml_escape(_encode_key(marker, encoding_type))}</Marker>",
        f"<MaxKeys>{max_keys}</MaxKeys>",
    ]
    if delimiter:
        parts.append(f"<Delimiter>{xml_escape(_encode_key(delimiter, encoding_type))}</Delimiter>")
    if encoding_type == "url":
        parts.append("<EncodingType>url</EncodingType>")
    parts.append(f"<IsTruncated>{'true' if is_truncated else 'false'}</IsTruncated>")
    if next_marker:
        parts.append(f"<NextMarker>{xml_escape(_encode_key(next_marker, encoding_type))}</NextMarker>")
    for obj in contents:
        parts.append(
            f"<Contents>"
            f"<Key>{xml_escape(_encode_key(obj['key'], encoding_type))}</Key>"
            f"<LastModified>{xml_escape(obj['last_modified'])}</LastModified>"
            f"<ETag>{xml_escape(obj['etag'])}</ETag>"
            f"<Size>{obj['size']}</Size>"
            f"<Owner><ID>{xml_escape(obj.get('owner_id', 'halcyon-advisory'))}</ID>"
            f"<DisplayName>{xml_escape(obj.get('owner_display_name', 'Halcyon Advisory Group'))}</DisplayName></Owner>"
            f"<StorageClass>{xml_escape(obj.get('storage_class', 'STANDARD'))}</StorageClass>"
            f"</Contents>"
        )
    for cp in common_prefixes:
        parts.append(
            f"<CommonPrefixes><Prefix>{xml_escape(_encode_key(cp, encoding_type))}</Prefix></CommonPrefixes>"
        )
    return f'{XML_HEADER}<ListBucketResult xmlns="{S3_XMLNS}">{"".join(parts)}</ListBucketResult>'


def render_list_versions(
    *,
    bucket: str,
    prefix: str,
    delimiter: str,
    key_marker: str,
    version_id_marker: str,
    max_keys: int,
    is_truncated: bool,
    entries: list[dict[str, Any]],
    common_prefixes: list[str],
    next_key_marker: str | None = None,
    next_version_id_marker: str | None = None,
) -> str:
    parts = [
        f"<Name>{xml_escape(bucket)}</Name>",
        f"<Prefix>{xml_escape(prefix)}</Prefix>",
        f"<KeyMarker>{xml_escape(key_marker)}</KeyMarker>",
        f"<VersionIdMarker>{xml_escape(version_id_marker)}</VersionIdMarker>",
        f"<MaxKeys>{max_keys}</MaxKeys>",
        f"<IsTruncated>{'true' if is_truncated else 'false'}</IsTruncated>",
    ]
    if delimiter:
        parts.append(f"<Delimiter>{xml_escape(delimiter)}</Delimiter>")
    if next_key_marker:
        parts.append(f"<NextKeyMarker>{xml_escape(next_key_marker)}</NextKeyMarker>")
    if next_version_id_marker:
        parts.append(f"<NextVersionIdMarker>{xml_escape(next_version_id_marker)}</NextVersionIdMarker>")

    for item in entries:
        owner = (
            f"<Owner><ID>{xml_escape(item.get('owner_id', 'halcyon-advisory'))}</ID>"
            f"<DisplayName>{xml_escape(item.get('owner_display_name', 'Halcyon Advisory Group'))}</DisplayName></Owner>"
        )
        is_latest = "true" if item["is_latest"] else "false"
        if item["is_delete_marker"]:
            parts.append(
                f"<DeleteMarker>"
                f"<Key>{xml_escape(item['key'])}</Key>"
                f"<VersionId>{xml_escape(item['version_id'])}</VersionId>"
                f"<IsLatest>{is_latest}</IsLatest>"
                f"<LastModified>{xml_escape(item['last_modified'])}</LastModified>"
                f"{owner}"
                f"</DeleteMarker>"
            )
        else:
            parts.append(
                f"<Version>"
                f"<Key>{xml_escape(item['key'])}</Key>"
                f"<VersionId>{xml_escape(item['version_id'])}</VersionId>"
                f"<IsLatest>{is_latest}</IsLatest>"
                f"<LastModified>{xml_escape(item['last_modified'])}</LastModified>"
                f"<ETag>{xml_escape(item['etag'])}</ETag>"
                f"<Size>{item['size']}</Size>"
                f"<StorageClass>{xml_escape(item.get('storage_class', 'STANDARD'))}</StorageClass>"
                f"{owner}"
                f"</Version>"
            )
    for cp in common_prefixes:
        parts.append(f"<CommonPrefixes><Prefix>{xml_escape(cp)}</Prefix></CommonPrefixes>")
    return f'{XML_HEADER}<ListVersionsResult xmlns="{S3_XMLNS}">{"".join(parts)}</ListVersionsResult>'


def render_versioning_configuration(status: str) -> str:
    if status in ("Enabled", "Suspended"):
        return (
            f'{XML_HEADER}<VersioningConfiguration xmlns="{S3_XMLNS}">'
            f"<Status>{xml_escape(status)}</Status></VersioningConfiguration>"
        )
    return f'{XML_HEADER}<VersioningConfiguration xmlns="{S3_XMLNS}"/>'


def render_copy_object_result(etag: str, last_modified: str) -> str:
    return (
        f'{XML_HEADER}<CopyObjectResult xmlns="{S3_XMLNS}">'
        f"<ETag>{xml_escape(etag)}</ETag>"
        f"<LastModified>{xml_escape(last_modified)}</LastModified>"
        "</CopyObjectResult>"
    )


def render_delete_result(deleted: list[dict[str, Any]], errors: list[dict[str, Any]], *, quiet: bool) -> str:
    parts: list[str] = []
    if not quiet:
        for item in deleted:
            inner = [f"<Key>{xml_escape(item['key'])}</Key>"]
            if item.get("version_id"):
                inner.append(f"<VersionId>{xml_escape(item['version_id'])}</VersionId>")
            if item.get("delete_marker"):
                inner.append("<DeleteMarker>true</DeleteMarker>")
            if item.get("delete_marker_version_id"):
                inner.append(
                    f"<DeleteMarkerVersionId>{xml_escape(item['delete_marker_version_id'])}</DeleteMarkerVersionId>"
                )
            parts.append(f"<Deleted>{''.join(inner)}</Deleted>")
    for err in errors:
        parts.append(
            f"<Error><Key>{xml_escape(err['key'])}</Key>"
            f"<Code>{xml_escape(err['code'])}</Code>"
            f"<Message>{xml_escape(err['message'])}</Message></Error>"
        )
    return f'{XML_HEADER}<DeleteResult xmlns="{S3_XMLNS}">{"".join(parts)}</DeleteResult>'


def render_tagging(tags: dict[str, str]) -> str:
    tag_xml = "".join(
        f"<Tag><Key>{xml_escape(k)}</Key><Value>{xml_escape(v)}</Value></Tag>"
        for k, v in sorted(tags.items())
    )
    return f'{XML_HEADER}<Tagging xmlns="{S3_XMLNS}"><TagSet>{tag_xml}</TagSet></Tagging>'


def render_initiate_multipart(bucket: str, key: str, upload_id: str) -> str:
    return (
        f'{XML_HEADER}<InitiateMultipartUploadResult xmlns="{S3_XMLNS}">'
        f"<Bucket>{xml_escape(bucket)}</Bucket>"
        f"<Key>{xml_escape(key)}</Key>"
        f"<UploadId>{xml_escape(upload_id)}</UploadId>"
        "</InitiateMultipartUploadResult>"
    )


def render_list_parts(
    *,
    bucket: str,
    key: str,
    upload_id: str,
    parts_list: list[dict[str, Any]],
    max_parts: int = 1000,
    is_truncated: bool = False,
) -> str:
    part_xml = "".join(
        f"<Part>"
        f"<PartNumber>{p['part_number']}</PartNumber>"
        f"<LastModified>{xml_escape(p['last_modified'])}</LastModified>"
        f"<ETag>{xml_escape(p['etag'])}</ETag>"
        f"<Size>{p['size']}</Size>"
        f"</Part>"
        for p in parts_list
    )
    return (
        f'{XML_HEADER}<ListPartsResult xmlns="{S3_XMLNS}">'
        f"<Bucket>{xml_escape(bucket)}</Bucket>"
        f"<Key>{xml_escape(key)}</Key>"
        f"<UploadId>{xml_escape(upload_id)}</UploadId>"
        f"<StorageClass>STANDARD</StorageClass>"
        f"<PartNumberMarker>0</PartNumberMarker>"
        f"<MaxParts>{max_parts}</MaxParts>"
        f"<IsTruncated>{'true' if is_truncated else 'false'}</IsTruncated>"
        f"{part_xml}"
        "</ListPartsResult>"
    )


def render_complete_multipart(location: str, bucket: str, key: str, etag: str) -> str:
    return (
        f'{XML_HEADER}<CompleteMultipartUploadResult xmlns="{S3_XMLNS}">'
        f"<Location>{xml_escape(location)}</Location>"
        f"<Bucket>{xml_escape(bucket)}</Bucket>"
        f"<Key>{xml_escape(key)}</Key>"
        f"<ETag>{xml_escape(etag)}</ETag>"
        "</CompleteMultipartUploadResult>"
    )


def _strip_ns(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _parse_xml(body: bytes, *, request_id: str = "", resource: str = "") -> ET.Element:
    try:
        return ET.fromstring(body)
    except ET.ParseError as exc:
        raise s3_error(
            400,
            "MalformedXML",
            "The XML you provided was not well-formed or did not validate against our published schema.",
            resource=resource,
            request_id=request_id,
        ) from exc


def parse_versioning_xml(body: bytes, *, request_id: str = "", resource: str = "") -> str:
    root = _parse_xml(body, request_id=request_id, resource=resource)
    if _strip_ns(root.tag) != "VersioningConfiguration":
        raise s3_error(
            400,
            "MalformedXML",
            "Expected root element VersioningConfiguration.",
            resource=resource,
            request_id=request_id,
        )
    status = ""
    for child in root:
        if _strip_ns(child.tag) == "Status":
            status = (child.text or "").strip()
    if status not in ("Enabled", "Suspended"):
        raise s3_error(
            400,
            "IllegalVersioningConfigurationException",
            "Versioning Status must be 'Enabled' or 'Suspended'.",
            resource=resource,
            request_id=request_id,
        )
    return status


def parse_delete_objects_xml(
    body: bytes, *, request_id: str = "", resource: str = ""
) -> tuple[bool, list[tuple[str, str | None]]]:
    root = _parse_xml(body, request_id=request_id, resource=resource)
    if _strip_ns(root.tag) != "Delete":
        raise s3_error(
            400,
            "MalformedXML",
            "Expected root element Delete.",
            resource=resource,
            request_id=request_id,
        )
    quiet = False
    objects: list[tuple[str, str | None]] = []
    for child in root:
        name = _strip_ns(child.tag)
        if name == "Quiet":
            quiet = (child.text or "").strip().lower() == "true"
        elif name == "Object":
            key = ""
            version_id: str | None = None
            for field in child:
                fname = _strip_ns(field.tag)
                if fname == "Key":
                    key = field.text or ""
                elif fname == "VersionId":
                    version_id = (field.text or "").strip() or None
            if not key:
                raise s3_error(
                    400,
                    "MalformedXML",
                    "Every <Object> element must include a non-empty <Key>.",
                    resource=resource,
                    request_id=request_id,
                )
            objects.append((key, version_id))
    if not objects or len(objects) > 1000:
        raise s3_error(
            400,
            "MalformedXML",
            "Delete request must contain between 1 and 1000 objects.",
            resource=resource,
            request_id=request_id,
        )
    return quiet, objects


def parse_tagging_xml(body: bytes, *, request_id: str = "", resource: str = "") -> dict[str, str]:
    root = _parse_xml(body, request_id=request_id, resource=resource)
    if _strip_ns(root.tag) != "Tagging":
        raise s3_error(
            400,
            "MalformedXML",
            "Expected root element Tagging.",
            resource=resource,
            request_id=request_id,
        )
    tags: dict[str, str] = {}
    for child in root:
        if _strip_ns(child.tag) == "TagSet":
            for tag_el in child:
                if _strip_ns(tag_el.tag) != "Tag":
                    continue
                k = ""
                v = ""
                for f in tag_el:
                    fname = _strip_ns(f.tag)
                    if fname == "Key":
                        k = f.text or ""
                    elif fname == "Value":
                        v = f.text or ""
                if not k:
                    raise s3_error(
                        400,
                        "InvalidTag",
                        "Tag key cannot be empty.",
                        resource=resource,
                        request_id=request_id,
                    )
                if k in tags:
                    raise s3_error(
                        400,
                        "InvalidTag",
                        f"Cannot provide multiple Tags with the same key '{k}'.",
                        resource=resource,
                        request_id=request_id,
                    )
                tags[k] = v
    if len(tags) > 10:
        raise s3_error(
            400,
            "BadRequest",
            "Object tags cannot be greater than 10.",
            resource=resource,
            request_id=request_id,
        )
    return tags


def parse_complete_multipart_xml(
    body: bytes, *, request_id: str = "", resource: str = ""
) -> list[tuple[int, str]]:
    root = _parse_xml(body, request_id=request_id, resource=resource)
    if _strip_ns(root.tag) != "CompleteMultipartUpload":
        raise s3_error(
            400,
            "MalformedXML",
            "Expected root element CompleteMultipartUpload.",
            resource=resource,
            request_id=request_id,
        )
    parts: list[tuple[int, str]] = []
    for child in root:
        if _strip_ns(child.tag) != "Part":
            continue
        part_num_raw = ""
        etag = ""
        for f in child:
            fname = _strip_ns(f.tag)
            if fname == "PartNumber":
                part_num_raw = (f.text or "").strip()
            elif fname == "ETag":
                etag = (f.text or "").strip()
        try:
            part_num = int(part_num_raw)
        except ValueError as exc:
            raise s3_error(
                400,
                "MalformedXML",
                f"Invalid PartNumber '{part_num_raw}'.",
                resource=resource,
                request_id=request_id,
            ) from exc
        parts.append((part_num, etag))
    if not parts:
        raise s3_error(
            400,
            "MalformedXML",
            "CompleteMultipartUpload must specify at least one part.",
            resource=resource,
            request_id=request_id,
        )
    return parts


def parse_create_bucket_region(body: bytes, default_region: str = "us-east-1") -> str:
    if not body or not body.strip():
        return default_region
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        return default_region
    for child in root:
        if _strip_ns(child.tag) == "LocationConstraint" and child.text and child.text.strip():
            return child.text.strip()
    return default_region
