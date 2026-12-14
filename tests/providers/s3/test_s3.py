"""Comprehensive tests for the Amazon S3 / MinIO wire-compatible emulator provider."""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import time
import xml.etree.ElementTree as ET
from datetime import timedelta
from typing import Any
from urllib.parse import quote

import docx
import httpx
import pypdf

from emulators.core.hub import EmulatorHub
from emulators.core.webhooks import hmac_sha256_hex
from emulators.providers.s3 import (
    DEFAULT_ACCESS_KEY_ID,
    DEFAULT_SECRET_ACCESS_KEY,
    RO_ACCESS_KEY_ID,
    RO_SECRET_ACCESS_KEY,
    presign_url,
    sign_v4,
)
from emulators.testing.helpers import bearer, mint

S3_HOST = "https://s3.amazonaws.com"
S3_NS = {"s3": "http://s3.amazonaws.com/doc/2006-03-01/"}


def _sig_headers(
    method: str,
    url: str,
    *,
    body: bytes = b"",
    headers: dict[str, str] | None = None,
    access_key_id: str = DEFAULT_ACCESS_KEY_ID,
    secret_access_key: str = DEFAULT_SECRET_ACCESS_KEY,
    region: str = "us-east-1",
    unsigned_payload: bool = False,
) -> dict[str, str]:
    return sign_v4(
        method,
        url,
        access_key_id=access_key_id,
        secret_access_key=secret_access_key,
        region=region,
        headers=headers,
        body=body,
        unsigned_payload=unsigned_payload,
    )


def _xml(text: str) -> ET.Element:
    return ET.fromstring(text)


def _error_code(resp: httpx.Response) -> str:
    root = _xml(resp.text)
    assert root.tag == "Error"
    code = root.findtext("Code")
    assert code is not None
    return code


# ---------------------------------------------------------------------------
# 1. SigV4 Authentication, Read-Only Credentials, Presigned URLs, Bearer Auth
# ---------------------------------------------------------------------------


async def test_sigv4_auth_valid_tampered_unknown_and_sha_mismatch(make_client: Any) -> None:
    async with make_client("s3") as client:
        # Unauthenticated request -> 403 AccessDenied XML
        unauth = await client.get(f"{S3_HOST}/")
        assert unauth.status_code == 403
        assert "application/xml" in unauth.headers["content-type"]
        assert _error_code(unauth) == "AccessDenied"

        # Valid SigV4 request -> 200 ListAllMyBucketsResult
        url = f"{S3_HOST}/"
        r = await client.get(url, headers=_sig_headers("GET", url))
        assert r.status_code == 200
        assert "application/xml" in r.headers["content-type"]
        root = _xml(r.text)
        names = [el.text for el in root.findall(".//s3:Bucket/s3:Name", S3_NS)]
        assert set(names) == {
            "halcyon-documents",
            "halcyon-lab-reports",
            "halcyon-edi-drops",
            "halcyon-logistics-pod",
            "halcyon-archive",
        }

        # Tampered signature -> 403 SignatureDoesNotMatch
        bad_hdrs = _sig_headers("GET", url)
        bad_hdrs["Authorization"] = bad_hdrs["Authorization"][:-8] + "deadbeef"
        tampered = await client.get(url, headers=bad_hdrs)
        assert tampered.status_code == 403
        assert _error_code(tampered) == "SignatureDoesNotMatch"

        # Wrong secret key -> 403 SignatureDoesNotMatch
        wrong_sk = _sig_headers("GET", url, secret_access_key="wrong-secret-key")
        r_wrong = await client.get(url, headers=wrong_sk)
        assert r_wrong.status_code == 403
        assert _error_code(r_wrong) == "SignatureDoesNotMatch"

        # Unknown access key -> 403 InvalidAccessKeyId
        unknown_ak = _sig_headers("GET", url, access_key_id="AKIAUNKNOWNKEY000")
        r_unknown = await client.get(url, headers=unknown_ak)
        assert r_unknown.status_code == 403
        assert _error_code(r_unknown) == "InvalidAccessKeyId"

        # Payload hash mismatch -> 400 XAmzContentSHA256Mismatch
        put_url = f"{S3_HOST}/halcyon-edi-drops/mismatch.txt"
        hdrs = _sig_headers("PUT", put_url, body=b"expected")
        r_mismatch = await client.put(put_url, headers=hdrs, content=b"tampered")
        assert r_mismatch.status_code == 400
        assert _error_code(r_mismatch) == "XAmzContentSHA256Mismatch"

        # UNSIGNED-PAYLOAD works cleanly
        hdrs_unsigned = _sig_headers("PUT", put_url, body=b"hello", unsigned_payload=True)
        r_unsigned = await client.put(put_url, headers=hdrs_unsigned, content=b"hello")
        assert r_unsigned.status_code == 200


async def test_sigv4_custom_credentials_via_hub_settings() -> None:
    hub = EmulatorHub(
        providers=["s3"],
        anchor="2026-10-16",
        settings={
            "s3": {
                "ACCESS_KEY_ID": "AKIACUSTOMTEST",
                "SECRET_ACCESS_KEY": "custom-secret-value",
            }
        },
    )
    async with httpx.AsyncClient(transport=hub.async_transport()) as client:
        url = f"{S3_HOST}/"
        r_default = await client.get(url, headers=_sig_headers("GET", url))
        assert r_default.status_code == 403
        assert _error_code(r_default) == "InvalidAccessKeyId"

        r_custom = await client.get(
            url,
            headers=_sig_headers(
                "GET",
                url,
                access_key_id="AKIACUSTOMTEST",
                secret_access_key="custom-secret-value",
            ),
        )
        assert r_custom.status_code == 200


async def test_readonly_credentials_allow_reads_block_writes(make_client: Any) -> None:
    async with make_client("s3") as client:
        list_url = f"{S3_HOST}/halcyon-edi-drops?list-type=2"
        r_list = await client.get(
            list_url,
            headers=_sig_headers(
                "GET", list_url, access_key_id=RO_ACCESS_KEY_ID, secret_access_key=RO_SECRET_ACCESS_KEY
            ),
        )
        assert r_list.status_code == 200

        put_url = f"{S3_HOST}/halcyon-edi-drops/ro-write.txt"
        r_put = await client.put(
            put_url,
            content=b"forbidden",
            headers=_sig_headers(
                "PUT",
                put_url,
                body=b"forbidden",
                access_key_id=RO_ACCESS_KEY_ID,
                secret_access_key=RO_SECRET_ACCESS_KEY,
            ),
        )
        assert r_put.status_code == 403
        assert _error_code(r_put) == "AccessDenied"

        del_url = f"{S3_HOST}/halcyon-edi-drops/manifests/daily-manifest.csv"
        r_del = await client.delete(
            del_url,
            headers=_sig_headers(
                "DELETE", del_url, access_key_id=RO_ACCESS_KEY_ID, secret_access_key=RO_SECRET_ACCESS_KEY
            ),
        )
        assert r_del.status_code == 403
        assert _error_code(r_del) == "AccessDenied"


async def test_presigned_get_put_and_clock_expiration(make_client: Any) -> None:
    async with make_client("s3") as client:
        hub = client.hub
        hub.clock.freeze()

        # Presigned PUT via control-plane action
        act_put = await client.post(
            f"{S3_HOST}/_emulator/actions/presign",
            json={
                "method": "PUT",
                "bucket": "halcyon-edi-drops",
                "key": "uploads/presigned file.txt",
                "expires": 120,
            },
        )
        assert act_put.status_code == 200
        put_presigned = act_put.json()["url"]

        r_put = await client.put(put_presigned, content=b"uploaded via presigned url")
        assert r_put.status_code == 200

        # Presigned GET via sigv4 helper (virtual-hosted-style!)
        vh_url = "https://halcyon-edi-drops.s3.amazonaws.com/uploads/presigned%20file.txt"
        get_presigned = presign_url(
            "GET",
            vh_url,
            access_key_id=DEFAULT_ACCESS_KEY_ID,
            secret_access_key=DEFAULT_SECRET_ACCESS_KEY,
            expires=60,
            amz_date=hub.clock.now(),
        )
        r_get = await client.get(get_presigned)
        assert r_get.status_code == 200
        assert r_get.content == b"uploaded via presigned url"

        # Tampered presigned URL -> 403 SignatureDoesNotMatch
        r_tampered = await client.get(get_presigned[:-4] + "0000")
        assert r_tampered.status_code == 403
        assert _error_code(r_tampered) == "SignatureDoesNotMatch"

        # Advance clock past 60s expiration -> 403 AccessDenied ("Request has expired")
        hub.clock.advance(timedelta(seconds=61))
        r_expired = await client.get(get_presigned)
        assert r_expired.status_code == 403
        assert _error_code(r_expired) == "AccessDenied"
        assert "expired" in r_expired.text.lower()


async def test_bearer_token_admin_and_delegated_permissions(make_client: Any) -> None:
    async with make_client("s3") as client:
        # Invalid bearer token -> 401 InvalidToken XML
        r_bad = await client.get(f"{S3_HOST}/", headers=bearer("not-a-valid-token"))
        assert r_bad.status_code == 401
        assert _error_code(r_bad) == "InvalidToken"

        # App-only token -> full access including halcyon-archive
        app_tok = await mint(client, S3_HOST)
        r_arch_app = await client.put(
            f"{S3_HOST}/halcyon-archive/audit/app-note.txt",
            content=b"app audit",
            headers=bearer(app_tok),
        )
        assert r_arch_app.status_code == 200

        # Delegated employee (maya.chen / p018, non-admin)
        maya_tok = await mint(client, S3_HOST, user="p018")
        # Read from halcyon-archive allowed
        r_read = await client.get(
            f"{S3_HOST}/halcyon-archive/compliance/retention-policy.json",
            headers=bearer(maya_tok),
        )
        assert r_read.status_code == 200
        # Write to halcyon-archive denied
        r_arch_write = await client.put(
            f"{S3_HOST}/halcyon-archive/maya.chen/nope.txt",
            content=b"blocked",
            headers=bearer(maya_tok),
        )
        assert r_arch_write.status_code == 403
        assert _error_code(r_arch_write) == "AccessDenied"

        # Write to own prefix in shared bucket allowed
        r_own_prefix = await client.put(
            f"{S3_HOST}/halcyon-documents/maya.chen/draft.txt",
            content=b"my draft",
            headers=bearer(maya_tok),
        )
        assert r_own_prefix.status_code == 200

        # Write outside own prefix in shared bucket denied
        r_other_prefix = await client.put(
            f"{S3_HOST}/halcyon-documents/other.user/secret.txt",
            content=b"nope",
            headers=bearer(maya_tok),
        )
        assert r_other_prefix.status_code == 403

        # Create own bucket and write arbitrarily inside it allowed
        r_mk = await client.put(f"{S3_HOST}/maya-workspace", headers=bearer(maya_tok))
        assert r_mk.status_code == 200
        r_own_bkt_put = await client.put(
            f"{S3_HOST}/maya-workspace/any/key.txt",
            content=b"mine",
            headers=bearer(maya_tok),
        )
        assert r_own_bkt_put.status_code == 200


# ---------------------------------------------------------------------------
# 2. Virtual-Hosted-Style & Path-Style Routing + Bucket CRUD
# ---------------------------------------------------------------------------


async def test_virtual_hosted_and_path_style_routing(make_client: Any) -> None:
    async with make_client("s3") as client:
        # Put via virtual-hosted-style on *.s3.amazonaws.com
        vh_obj = "https://halcyon-edi-drops.s3.amazonaws.com/routing/vhost-test.txt"
        r_put = await client.put(
            vh_obj, content=b"via-vhost", headers=_sig_headers("PUT", vh_obj, body=b"via-vhost")
        )
        assert r_put.status_code == 200

        # Read back via path-style on s3.us-east-1.amazonaws.com
        ps_obj = "https://s3.us-east-1.amazonaws.com/halcyon-edi-drops/routing/vhost-test.txt"
        r_get = await client.get(ps_obj, headers=_sig_headers("GET", ps_obj))
        assert r_get.status_code == 200
        assert r_get.content == b"via-vhost"

        # Read back via virtual-hosted regional host *.s3.us-east-1.amazonaws.com
        vh_reg = "https://halcyon-edi-drops.s3.us-east-1.amazonaws.com/routing/vhost-test.txt"
        r_get2 = await client.get(vh_reg, headers=_sig_headers("GET", vh_reg))
        assert r_get2.status_code == 200
        assert r_get2.content == b"via-vhost"

        # List bucket via virtual-hosted root `/`
        vh_list = "https://halcyon-edi-drops.s3.amazonaws.com/?list-type=2&prefix=routing/"
        r_list = await client.get(vh_list, headers=_sig_headers("GET", vh_list))
        assert r_list.status_code == 200
        keys = [el.text for el in _xml(r_list.text).findall(".//s3:Contents/s3:Key", S3_NS)]
        assert keys == ["routing/vhost-test.txt"]

        # Read via Halcyon custom MinIO host s3.halcyonadvisory.example
        custom_url = "https://s3.halcyonadvisory.example/halcyon-edi-drops/routing/vhost-test.txt"
        r_custom = await client.get(custom_url, headers=_sig_headers("GET", custom_url))
        assert r_custom.status_code == 200
        assert r_custom.content == b"via-vhost"


async def test_bucket_crud_validation_and_not_empty(make_client: Any) -> None:
    async with make_client("s3") as client:
        # Invalid bucket names -> 400 InvalidBucketName
        for bad in ("ab", "UpperCase", "192.168.1.1", "bad..dots", "-leading-dash"):
            u = f"{S3_HOST}/{bad}"
            r = await client.put(u, headers=_sig_headers("PUT", u))
            assert r.status_code == 400, f"expected 400 for {bad}"
            assert _error_code(r) == "InvalidBucketName"

        # Create bucket
        b_url = f"{S3_HOST}/halcyon-scratch-test"
        r_create = await client.put(b_url, headers=_sig_headers("PUT", b_url))
        assert r_create.status_code == 200

        # Duplicate create -> 409 BucketAlreadyOwnedByYou
        r_dup = await client.put(b_url, headers=_sig_headers("PUT", b_url))
        assert r_dup.status_code == 409
        assert _error_code(r_dup) == "BucketAlreadyOwnedByYou"

        # HeadBucket existing vs missing
        r_head = await client.head(b_url, headers=_sig_headers("HEAD", b_url))
        assert r_head.status_code == 200
        assert r_head.headers["x-amz-bucket-region"] == "us-east-1"

        miss_url = f"{S3_HOST}/does-not-exist-bucket"
        r_miss = await client.head(miss_url, headers=_sig_headers("HEAD", miss_url))
        assert r_miss.status_code == 404
        assert r_miss.content == b""

        # Put object, attempt DeleteBucket -> 409 BucketNotEmpty
        o_url = f"{b_url}/item.txt"
        await client.put(o_url, content=b"data", headers=_sig_headers("PUT", o_url, body=b"data"))
        r_del_fail = await client.delete(b_url, headers=_sig_headers("DELETE", b_url))
        assert r_del_fail.status_code == 409
        assert _error_code(r_del_fail) == "BucketNotEmpty"

        # Delete object then DeleteBucket -> 204
        await client.delete(o_url, headers=_sig_headers("DELETE", o_url))
        r_del_ok = await client.delete(b_url, headers=_sig_headers("DELETE", b_url))
        assert r_del_ok.status_code == 204


# ---------------------------------------------------------------------------
# 3. ListObjectsV2 & ListObjects v1 (prefix, delimiter, pagination)
# ---------------------------------------------------------------------------


async def test_list_objects_v2_and_v1_prefix_delimiter_pagination(make_client: Any) -> None:
    async with make_client("s3") as client:
        b = f"{S3_HOST}/list-demo"
        await client.put(b, headers=_sig_headers("PUT", b))
        sample_keys = [
            "a/1.txt",
            "a/2.txt",
            "b/sub/3.txt",
            "root-1.txt",
            "root-2.txt",
            "root-3.txt",
        ]
        for k in sample_keys:
            u = f"{b}/{k}"
            await client.put(u, content=k.encode(), headers=_sig_headers("PUT", u, body=k.encode()))

        # Delimiter='/' at root -> CommonPrefixes ['a/', 'b/'] + 3 root objects
        u_delim = f"{b}?list-type=2&delimiter=/"
        r = await client.get(u_delim, headers=_sig_headers("GET", u_delim))
        assert r.status_code == 200
        root = _xml(r.text)
        keys = [el.text for el in root.findall(".//s3:Contents/s3:Key", S3_NS)]
        prefixes = [el.text for el in root.findall(".//s3:CommonPrefixes/s3:Prefix", S3_NS)]
        assert keys == ["root-1.txt", "root-2.txt", "root-3.txt"]
        assert prefixes == ["a/", "b/"]
        assert root.findtext("s3:KeyCount", namespaces=S3_NS) == "5"
        assert root.findtext("s3:IsTruncated", namespaces=S3_NS) == "false"

        # Paginate with max-keys=2 and continuation-token
        collected: list[str] = []
        token: str | None = None
        pages = 0
        while True:
            pages += 1
            qs = "list-type=2&max-keys=2"
            if token:
                qs += f"&continuation-token={quote(token, safe='')}"
            u_page = f"{b}?{qs}"
            rp = await client.get(u_page, headers=_sig_headers("GET", u_page))
            assert rp.status_code == 200
            xmlp = _xml(rp.text)
            collected.extend(el.text or "" for el in xmlp.findall(".//s3:Contents/s3:Key", S3_NS))
            truncated = xmlp.findtext("s3:IsTruncated", namespaces=S3_NS) == "true"
            token = xmlp.findtext("s3:NextContinuationToken", namespaces=S3_NS)
            if not truncated:
                break
        assert pages == 3
        assert collected == sorted(sample_keys)

        # ListObjects v1 with prefix & marker
        u_v1 = f"{b}?prefix=root-&max-keys=2"
        rv1 = await client.get(u_v1, headers=_sig_headers("GET", u_v1))
        assert rv1.status_code == 200
        x1 = _xml(rv1.text)
        assert [el.text for el in x1.findall(".//s3:Contents/s3:Key", S3_NS)] == ["root-1.txt", "root-2.txt"]
        assert x1.findtext("s3:IsTruncated", namespaces=S3_NS) == "true"
        next_marker = x1.findtext("s3:NextMarker", namespaces=S3_NS)
        assert next_marker == "root-2.txt"

        u_v1_p2 = f"{b}?prefix=root-&max-keys=2&marker={quote(next_marker, safe='')}"
        rv1_2 = await client.get(u_v1_p2, headers=_sig_headers("GET", u_v1_p2))
        x2 = _xml(rv1_2.text)
        assert [el.text for el in x2.findall(".//s3:Contents/s3:Key", S3_NS)] == ["root-3.txt"]
        assert x2.findtext("s3:IsTruncated", namespaces=S3_NS) == "false"


# ---------------------------------------------------------------------------
# 4. Object Put/Get/Head/Copy/Delete + Metadata + Range + Conditionals
# ---------------------------------------------------------------------------


async def test_object_crud_metadata_range_conditionals_and_copy(make_client: Any) -> None:
    async with make_client("s3") as client:
        payload = b"0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        md5_b64 = base64.b64encode(hashlib.md5(payload).digest()).decode()
        expected_etag = f'"{hashlib.md5(payload).hexdigest()}"'
        obj_url = f"{S3_HOST}/halcyon-edi-drops/test/payload.bin"

        # Bad Content-MD5 -> 400 BadDigest
        bad_md5_hdrs = _sig_headers(
            "PUT", obj_url, body=payload, headers={"Content-MD5": "AAAAAAAAAAAAAAAAAAAAAA=="}
        )
        r_bad = await client.put(obj_url, content=payload, headers=bad_md5_hdrs)
        assert r_bad.status_code == 400
        assert _error_code(r_bad) == "BadDigest"

        # PutObject with metadata, Content-Type, Content-MD5
        put_hdrs = _sig_headers(
            "PUT",
            obj_url,
            body=payload,
            headers={
                "Content-Type": "application/octet-stream",
                "Content-MD5": md5_b64,
                "x-amz-meta-Author": "Maya Chen",
                "x-amz-meta-Department": "Audit",
            },
        )
        r_put = await client.put(obj_url, content=payload, headers=put_hdrs)
        assert r_put.status_code == 200
        assert r_put.headers["etag"] == expected_etag

        # HeadObject verifies metadata, ETag, Content-Length, empty body
        r_head = await client.head(obj_url, headers=_sig_headers("HEAD", obj_url))
        assert r_head.status_code == 200
        assert r_head.content == b""
        assert r_head.headers["etag"] == expected_etag
        assert r_head.headers["content-length"] == str(len(payload))
        assert r_head.headers["x-amz-meta-author"] == "Maya Chen"
        assert r_head.headers["x-amz-meta-department"] == "Audit"
        assert "last-modified" in r_head.headers

        # Range requests (206 Partial Content & 416 InvalidRange)
        r_range = await client.get(
            obj_url, headers=_sig_headers("GET", obj_url, headers={"Range": "bytes=10-15"})
        )
        assert r_range.status_code == 206
        assert r_range.content == b"ABCDEF"
        assert r_range.headers["content-range"] == f"bytes 10-15/{len(payload)}"

        r_suffix = await client.get(
            obj_url, headers=_sig_headers("GET", obj_url, headers={"Range": "bytes=-4"})
        )
        assert r_suffix.status_code == 206
        assert r_suffix.content == b"WXYZ"

        r_invalid_range = await client.get(
            obj_url, headers=_sig_headers("GET", obj_url, headers={"Range": "bytes=999-1000"})
        )
        assert r_invalid_range.status_code == 416
        assert _error_code(r_invalid_range) == "InvalidRange"

        # Conditional headers: If-None-Match -> 304, If-Match -> 412
        r_304 = await client.get(
            obj_url, headers=_sig_headers("GET", obj_url, headers={"If-None-Match": expected_etag})
        )
        assert r_304.status_code == 304
        assert r_304.content == b""

        r_412 = await client.get(
            obj_url, headers=_sig_headers("GET", obj_url, headers={"If-Match": '"wrong-etag"'})
        )
        assert r_412.status_code == 412
        assert _error_code(r_412) == "PreconditionFailed"

        # CopyObject (metadata COPY + metadata REPLACE)
        copy_url = f"{S3_HOST}/halcyon-logistics-pod/copied/payload.bin"
        r_copy = await client.put(
            copy_url,
            headers=_sig_headers(
                "PUT",
                copy_url,
                headers={"x-amz-copy-source": "/halcyon-edi-drops/test/payload.bin"},
            ),
        )
        assert r_copy.status_code == 200
        copy_xml = _xml(r_copy.text)
        assert copy_xml.findtext("s3:ETag", namespaces=S3_NS) == expected_etag

        r_copied_get = await client.get(copy_url, headers=_sig_headers("GET", copy_url))
        assert r_copied_get.status_code == 200
        assert r_copied_get.content == payload
        assert r_copied_get.headers["x-amz-meta-author"] == "Maya Chen"

        copy_replace_url = f"{S3_HOST}/halcyon-logistics-pod/copied/replaced.bin"
        r_copy2 = await client.put(
            copy_replace_url,
            headers=_sig_headers(
                "PUT",
                copy_replace_url,
                headers={
                    "x-amz-copy-source": "/halcyon-edi-drops/test/payload.bin",
                    "x-amz-metadata-directive": "REPLACE",
                    "Content-Type": "text/plain",
                    "x-amz-meta-replaced": "yes",
                },
            ),
        )
        assert r_copy2.status_code == 200
        r_rep = await client.head(copy_replace_url, headers=_sig_headers("HEAD", copy_replace_url))
        assert r_rep.headers["x-amz-meta-replaced"] == "yes"
        assert "x-amz-meta-author" not in r_rep.headers


# ---------------------------------------------------------------------------
# 5. Object Versioning (Versions, DeleteMarkers, ?versionId=, ListVersions)
# ---------------------------------------------------------------------------


async def test_object_versioning_and_delete_markers(make_client: Any) -> None:
    async with make_client("s3") as client:
        b = f"{S3_HOST}/ver-bucket"
        await client.put(b, headers=_sig_headers("PUT", b))

        # Initially unversioned
        ver_cfg_url = f"{b}?versioning"
        r_v0 = await client.get(ver_cfg_url, headers=_sig_headers("GET", ver_cfg_url))
        assert r_v0.status_code == 200
        assert _xml(r_v0.text).findtext("s3:Status", namespaces=S3_NS) is None

        # Enable versioning
        enable_xml = (
            b'<VersioningConfiguration xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
            b"<Status>Enabled</Status></VersioningConfiguration>"
        )
        r_en = await client.put(
            ver_cfg_url, content=enable_xml, headers=_sig_headers("PUT", ver_cfg_url, body=enable_xml)
        )
        assert r_en.status_code == 200
        r_v1 = await client.get(ver_cfg_url, headers=_sig_headers("GET", ver_cfg_url))
        assert _xml(r_v1.text).findtext("s3:Status", namespaces=S3_NS) == "Enabled"

        # Put two versions
        obj = f"{b}/doc.txt"
        p1 = await client.put(
            obj, content=b"version-one", headers=_sig_headers("PUT", obj, body=b"version-one")
        )
        vid1 = p1.headers["x-amz-version-id"]
        p2 = await client.put(
            obj, content=b"version-two", headers=_sig_headers("PUT", obj, body=b"version-two")
        )
        vid2 = p2.headers["x-amz-version-id"]
        assert vid1 != vid2

        # Latest returns v2; ?versionId=vid1 returns v1
        g_latest = await client.get(obj, headers=_sig_headers("GET", obj))
        assert g_latest.content == b"version-two"
        assert g_latest.headers["x-amz-version-id"] == vid2

        u_v1 = f"{obj}?versionId={vid1}"
        g_v1 = await client.get(u_v1, headers=_sig_headers("GET", u_v1))
        assert g_v1.content == b"version-one"

        # Delete without versionId creates a DeleteMarker
        d_dm = await client.delete(obj, headers=_sig_headers("DELETE", obj))
        assert d_dm.status_code == 204
        assert d_dm.headers["x-amz-delete-marker"] == "true"
        dm_vid = d_dm.headers["x-amz-version-id"]

        # GET now returns 404 NoSuchKey with x-amz-delete-marker
        g_after = await client.get(obj, headers=_sig_headers("GET", obj))
        assert g_after.status_code == 404
        assert _error_code(g_after) == "NoSuchKey"
        assert g_after.headers["x-amz-delete-marker"] == "true"

        # ListObjectsV2 hides deleted object, but ListVersionsResult shows both Versions & DeleteMarker
        lv2_url = f"{b}?list-type=2"
        r_lv2 = await client.get(lv2_url, headers=_sig_headers("GET", lv2_url))
        assert _xml(r_lv2.text).findall(".//s3:Contents", S3_NS) == []

        vers_url = f"{b}?versions"
        r_vers = await client.get(vers_url, headers=_sig_headers("GET", vers_url))
        assert r_vers.status_code == 200
        vroot = _xml(r_vers.text)
        version_ids = [el.text for el in vroot.findall(".//s3:Version/s3:VersionId", S3_NS)]
        marker_ids = [el.text for el in vroot.findall(".//s3:DeleteMarker/s3:VersionId", S3_NS)]
        assert set(version_ids) == {vid1, vid2}
        assert marker_ids == [dm_vid]

        # Delete the DeleteMarker -> restores v2!
        del_dm_url = f"{obj}?versionId={dm_vid}"
        r_undel = await client.delete(del_dm_url, headers=_sig_headers("DELETE", del_dm_url))
        assert r_undel.status_code == 204
        g_restored = await client.get(obj, headers=_sig_headers("GET", obj))
        assert g_restored.status_code == 200
        assert g_restored.content == b"version-two"


# ---------------------------------------------------------------------------
# 6. Multipart Upload (Initiate, UploadPart, ListParts, Complete, Abort)
# ---------------------------------------------------------------------------


async def test_multipart_upload_complete_validation_and_abort(make_client: Any) -> None:
    async with make_client("s3") as client:
        key_url = f"{S3_HOST}/halcyon-edi-drops/big/archive.bin"

        # Initiate
        init_url = f"{key_url}?uploads"
        r_init = await client.post(
            init_url,
            headers=_sig_headers(
                "POST",
                init_url,
                headers={"Content-Type": "application/octet-stream", "x-amz-meta-batch": "mp-1"},
            ),
        )
        assert r_init.status_code == 200
        upload_id = _xml(r_init.text).findtext("s3:UploadId", namespaces=S3_NS)
        assert upload_id

        # Upload 3 parts
        p1_data = b"A" * 1024
        p2_data = b"B" * 2048
        p3_data = b"C" * 512
        etags: list[str] = []
        for idx, chunk in enumerate((p1_data, p2_data, p3_data), start=1):
            u_part = f"{key_url}?partNumber={idx}&uploadId={upload_id}"
            rp = await client.put(u_part, content=chunk, headers=_sig_headers("PUT", u_part, body=chunk))
            assert rp.status_code == 200
            etags.append(rp.headers["etag"])

        # ListParts
        list_url = f"{key_url}?uploadId={upload_id}"
        r_lp = await client.get(list_url, headers=_sig_headers("GET", list_url))
        assert r_lp.status_code == 200
        lp_nums = [int(el.text or "0") for el in _xml(r_lp.text).findall(".//s3:Part/s3:PartNumber", S3_NS)]
        assert lp_nums == [1, 2, 3]

        # Out-of-order complete fails with 400 InvalidPartOrder
        bad_order_xml = (
            f"<CompleteMultipartUpload>"
            f"<Part><PartNumber>2</PartNumber><ETag>{etags[1]}</ETag></Part>"
            f"<Part><PartNumber>1</PartNumber><ETag>{etags[0]}</ETag></Part>"
            f"</CompleteMultipartUpload>"
        ).encode()
        r_bad_ord = await client.post(
            list_url, content=bad_order_xml, headers=_sig_headers("POST", list_url, body=bad_order_xml)
        )
        assert r_bad_ord.status_code == 400
        assert _error_code(r_bad_ord) == "InvalidPartOrder"

        # Valid complete
        complete_xml = (
            "<CompleteMultipartUpload>"
            + "".join(
                f"<Part><PartNumber>{i}</PartNumber><ETag>{et}</ETag></Part>"
                for i, et in enumerate(etags, start=1)
            )
            + "</CompleteMultipartUpload>"
        ).encode()
        r_comp = await client.post(
            list_url, content=complete_xml, headers=_sig_headers("POST", list_url, body=complete_xml)
        )
        assert r_comp.status_code == 200
        comp_etag = _xml(r_comp.text).findtext("s3:ETag", namespaces=S3_NS)
        assert comp_etag is not None and comp_etag.endswith('-3"')
        expected_mp_md5 = hashlib.md5(
            b"".join(hashlib.md5(c).digest() for c in (p1_data, p2_data, p3_data))
        ).hexdigest()
        assert comp_etag == f'"{expected_mp_md5}-3"'

        # Downloaded object matches concatenated bytes & metadata
        r_get = await client.get(key_url, headers=_sig_headers("GET", key_url))
        assert r_get.status_code == 200
        assert r_get.content == p1_data + p2_data + p3_data
        assert r_get.headers["etag"] == comp_etag
        assert r_get.headers["x-amz-meta-batch"] == "mp-1"

        # Abort a second multipart upload
        r_init2 = await client.post(init_url, headers=_sig_headers("POST", init_url))
        uid2 = _xml(r_init2.text).findtext("s3:UploadId", namespaces=S3_NS)
        u_abort = f"{key_url}?uploadId={uid2}"
        r_ab = await client.delete(u_abort, headers=_sig_headers("DELETE", u_abort))
        assert r_ab.status_code == 204
        r_gone = await client.get(u_abort, headers=_sig_headers("GET", u_abort))
        assert r_gone.status_code == 404
        assert _error_code(r_gone) == "NoSuchUpload"


# ---------------------------------------------------------------------------
# 7. Batch DeleteObjects & Object Tagging XML
# ---------------------------------------------------------------------------


async def test_batch_delete_objects_and_tagging(make_client: Any) -> None:
    async with make_client("s3") as client:
        b = f"{S3_HOST}/halcyon-edi-drops"
        for name in ("batch/a.txt", "batch/b.txt", "batch/c.txt"):
            u = f"{b}/{name}"
            await client.put(u, content=name.encode(), headers=_sig_headers("PUT", u, body=name.encode()))

        # Put, Get, Delete Object Tagging on batch/c.txt
        tag_url = f"{b}/batch/c.txt?tagging"
        tag_xml = (
            b'<Tagging xmlns="http://s3.amazonaws.com/doc/2006-03-01/"><TagSet>'
            b"<Tag><Key>env</Key><Value>prod</Value></Tag>"
            b"<Tag><Key>team</Key><Value>ops</Value></Tag>"
            b"</TagSet></Tagging>"
        )
        r_tput = await client.put(
            tag_url, content=tag_xml, headers=_sig_headers("PUT", tag_url, body=tag_xml)
        )
        assert r_tput.status_code == 200

        r_head = await client.head(f"{b}/batch/c.txt", headers=_sig_headers("HEAD", f"{b}/batch/c.txt"))
        assert r_head.headers["x-amz-tagging-count"] == "2"

        r_tget = await client.get(tag_url, headers=_sig_headers("GET", tag_url))
        assert r_tget.status_code == 200
        tags = {
            t.findtext("s3:Key", namespaces=S3_NS): t.findtext("s3:Value", namespaces=S3_NS)
            for t in _xml(r_tget.text).findall(".//s3:Tag", S3_NS)
        }
        assert tags == {"env": "prod", "team": "ops"}

        r_tdel = await client.delete(tag_url, headers=_sig_headers("DELETE", tag_url))
        assert r_tdel.status_code == 204
        r_tget2 = await client.get(tag_url, headers=_sig_headers("GET", tag_url))
        assert _xml(r_tget2.text).findall(".//s3:Tag", S3_NS) == []

        # Batch DeleteObjects XML
        del_url = f"{b}?delete"
        del_xml = (
            b"<Delete><Object><Key>batch/a.txt</Key></Object><Object><Key>batch/b.txt</Key></Object></Delete>"
        )
        r_del = await client.post(
            del_url, content=del_xml, headers=_sig_headers("POST", del_url, body=del_xml)
        )
        assert r_del.status_code == 200
        deleted_keys = [el.text for el in _xml(r_del.text).findall(".//s3:Deleted/s3:Key", S3_NS)]
        assert deleted_keys == ["batch/a.txt", "batch/b.txt"]

        r_check = await client.get(f"{b}/batch/a.txt", headers=_sig_headers("GET", f"{b}/batch/a.txt"))
        assert r_check.status_code == 404


# ---------------------------------------------------------------------------
# 8. Lazy World Document Rendering (Real PDF/DOCX) & Fast Seeding
# ---------------------------------------------------------------------------


async def test_lazy_world_document_rendering_and_seed_speed(make_client: Any) -> None:
    async with make_client("s3") as client:
        ctx = client.hub.context("s3")
        t0 = time.perf_counter()
        ctx.store.clear()
        ctx.provider.seed(ctx)
        elapsed = time.perf_counter() - t0
        assert elapsed < 0.4, f"S3 seed took {elapsed:.3f}s (expected < 0.4s)"

        # List halcyon-documents to find a PDF and a DOCX
        list_url = f"{S3_HOST}/halcyon-documents?list-type=2"
        r_list = await client.get(list_url, headers=_sig_headers("GET", list_url))
        assert r_list.status_code == 200
        all_keys = [el.text or "" for el in _xml(r_list.text).findall(".//s3:Contents/s3:Key", S3_NS)]
        pdf_key = next(k for k in all_keys if k.lower().endswith(".pdf"))
        docx_key = next(k for k in all_keys if k.lower().endswith(".docx"))

        # Download PDF and parse with pypdf
        pdf_url = f"{S3_HOST}/halcyon-documents/{quote(pdf_key, safe='/')}"
        r_pdf = await client.get(pdf_url, headers=_sig_headers("GET", pdf_url))
        assert r_pdf.status_code == 200
        assert r_pdf.headers["content-type"] == "application/pdf"
        reader = pypdf.PdfReader(io.BytesIO(r_pdf.content))
        assert len(reader.pages) >= 1
        extracted = "".join(page.extract_text() or "" for page in reader.pages)
        assert len(extracted.strip()) > 10

        # Download DOCX and parse with python-docx
        docx_url = f"{S3_HOST}/halcyon-documents/{quote(docx_key, safe='/')}"
        r_docx = await client.get(docx_url, headers=_sig_headers("GET", docx_url))
        assert r_docx.status_code == 200
        parsed_docx = docx.Document(io.BytesIO(r_docx.content))
        assert len(parsed_docx.paragraphs) >= 1
        assert any(p.text.strip() for p in parsed_docx.paragraphs)

        # Verify operational buckets have seeded content
        for bkt in ("halcyon-lab-reports", "halcyon-edi-drops", "halcyon-logistics-pod", "halcyon-archive"):
            lu = f"{S3_HOST}/{bkt}?list-type=2"
            rl = await client.get(lu, headers=_sig_headers("GET", lu))
            assert rl.status_code == 200
            assert len(_xml(rl.text).findall(".//s3:Contents/s3:Key", S3_NS)) >= 1


# ---------------------------------------------------------------------------
# 9. Webhooks, seed_object Action, Faults, and Reset
# ---------------------------------------------------------------------------


async def test_webhooks_seed_action_faults_and_reset(make_client: Any) -> None:
    received: list[tuple[dict[str, str], bytes]] = []

    async def webhook_sink(request: httpx.Request) -> httpx.Response:
        received.append((dict(request.headers), request.content))
        return httpx.Response(200, json={"ok": True})

    async with make_client("s3") as client:
        client.hub.webhook_transport = httpx.MockTransport(webhook_sink)

        # Register notification subscription
        secret = "s3-webhook-secret"
        r_sub = await client.post(
            f"{S3_HOST}/_s3/notifications",
            json={
                "bucket": "halcyon-edi-drops",
                "url": "https://hooks.halcyon.example/s3",
                "events": [
                    "s3:ObjectCreated:Put",
                    "s3:ObjectCreated:CompleteMultipartUpload",
                    "s3:ObjectRemoved:Delete",
                ],
                "prefix": "events/",
                "secret": secret,
            },
        )
        assert r_sub.status_code == 201
        notif_id = r_sub.json()["id"]

        # Trigger via seed_object action -> fires s3:ObjectCreated:Put
        r_seed = await client.post(
            f"{S3_HOST}/_emulator/actions/seed_object",
            json={
                "bucket": "halcyon-edi-drops",
                "key": "events/drop.json",
                "content": '{"ok":true}',
                "content_type": "application/json",
            },
        )
        assert r_seed.status_code == 200
        assert len(received) == 1
        hdrs, raw = received[0]
        assert hdrs["x-s3-event"] == "s3:ObjectCreated:Put"
        assert hdrs["x-s3-signature"] == hmac_sha256_hex(secret, raw)
        payload = json.loads(raw)
        assert payload["Records"][0]["eventName"] == "ObjectCreated:Put"
        assert payload["Records"][0]["s3"]["bucket"]["name"] == "halcyon-edi-drops"
        assert payload["Records"][0]["s3"]["object"]["key"] == "events/drop.json"

        # Delete object -> fires s3:ObjectRemoved:Delete
        del_url = f"{S3_HOST}/halcyon-edi-drops/events/drop.json"
        r_del = await client.delete(del_url, headers=_sig_headers("DELETE", del_url))
        assert r_del.status_code == 204
        assert len(received) == 2
        assert received[1][0]["x-s3-event"] == "s3:ObjectRemoved:Delete"

        # Remove notification
        r_rm = await client.delete(f"{S3_HOST}/_s3/notifications/{notif_id}")
        assert r_rm.status_code == 204

        # Fault injection returns S3 XML error
        r_fault_add = await client.post(
            f"{S3_HOST}/_emulator/faults",
            json={"path": "/halcyon-edi-drops", "status": 503, "times": 1},
        )
        assert r_fault_add.status_code == 200
        lu = f"{S3_HOST}/halcyon-edi-drops?list-type=2"
        r_503 = await client.get(lu, headers=_sig_headers("GET", lu))
        assert r_503.status_code == 503
        assert "application/xml" in r_503.headers["content-type"]
        assert _error_code(r_503) == "ServiceUnavailable"

        # Create an extra bucket, then reset and confirm it disappears
        extra = f"{S3_HOST}/ephemeral-reset-bucket"
        await client.put(extra, headers=_sig_headers("PUT", extra))
        assert (await client.head(extra, headers=_sig_headers("HEAD", extra))).status_code == 200

        r_reset = await client.post(f"{S3_HOST}/_emulator/reset")
        assert r_reset.status_code == 200
        assert (await client.head(extra, headers=_sig_headers("HEAD", extra))).status_code == 404


# ---------------------------------------------------------------------------
# 10. Official AWS SigV4 Vector, Multipart Webhook, Suspended Versioning, Prefix Mode
# ---------------------------------------------------------------------------


def test_sigv4_matches_official_aws_s3_reference_vector() -> None:
    """Verify exact byte-for-byte match against AWS S3 SigV4 GET Object documentation vector."""
    hdrs = sign_v4(
        "GET",
        "https://examplebucket.s3.amazonaws.com/test.txt",
        access_key_id="AKIAIOSFODNN7EXAMPLE",
        secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        region="us-east-1",
        service="s3",
        headers={"Range": "bytes=0-9"},
        body=b"",
        amz_date="20130524T000000Z",
    )
    assert (
        hdrs["Authorization"] == "AWS4-HMAC-SHA256 "
        "Credential=AKIAIOSFODNN7EXAMPLE/20130524/us-east-1/s3/aws4_request, "
        "SignedHeaders=host;range;x-amz-content-sha256;x-amz-date, "
        "Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41"
    )


async def test_multipart_webhook_and_invalid_etag(make_client: Any) -> None:
    events: list[str] = []

    async def sink(request: httpx.Request) -> httpx.Response:
        events.append(request.headers["x-s3-event"])
        return httpx.Response(200)

    async with make_client("s3") as client:
        client.hub.webhook_transport = httpx.MockTransport(sink)
        await client.post(
            f"{S3_HOST}/_s3/notifications",
            json={
                "bucket": "halcyon-edi-drops",
                "url": "https://hooks.halcyon.example/mp",
                "events": ["s3:ObjectCreated:CompleteMultipartUpload"],
            },
        )
        key_url = f"{S3_HOST}/halcyon-edi-drops/mp-event.bin"
        r_init = await client.post(f"{key_url}?uploads", headers=_sig_headers("POST", f"{key_url}?uploads"))
        uid = _xml(r_init.text).findtext("s3:UploadId", namespaces=S3_NS)
        assert uid
        p_url = f"{key_url}?partNumber=1&uploadId={uid}"
        r_p1 = await client.put(p_url, content=b"chunk1", headers=_sig_headers("PUT", p_url, body=b"chunk1"))
        etag1 = r_p1.headers["etag"]

        # Wrong ETag -> 400 InvalidPart
        c_url = f"{key_url}?uploadId={uid}"
        bad_xml = b'<CompleteMultipartUpload><Part><PartNumber>1</PartNumber><ETag>"wrong"</ETag></Part></CompleteMultipartUpload>'
        r_bad = await client.post(c_url, content=bad_xml, headers=_sig_headers("POST", c_url, body=bad_xml))
        assert r_bad.status_code == 400
        assert _error_code(r_bad) == "InvalidPart"

        # Valid complete triggers s3:ObjectCreated:CompleteMultipartUpload webhook
        ok_xml = f"<CompleteMultipartUpload><Part><PartNumber>1</PartNumber><ETag>{etag1}</ETag></Part></CompleteMultipartUpload>".encode()
        r_ok = await client.post(c_url, content=ok_xml, headers=_sig_headers("POST", c_url, body=ok_xml))
        assert r_ok.status_code == 200
        assert events == ["s3:ObjectCreated:CompleteMultipartUpload"]


async def test_suspended_versioning_and_gateway_prefix_mode(make_client: Any) -> None:
    async with make_client("s3") as client:
        # Suspend versioning on a new versioned bucket
        b = f"{S3_HOST}/suspend-demo"
        await client.put(b, headers=_sig_headers("PUT", b))
        en = b"<VersioningConfiguration><Status>Enabled</Status></VersioningConfiguration>"
        await client.put(
            f"{b}?versioning", content=en, headers=_sig_headers("PUT", f"{b}?versioning", body=en)
        )
        obj = f"{b}/f.txt"
        r1 = await client.put(obj, content=b"v1", headers=_sig_headers("PUT", obj, body=b"v1"))
        vid1 = r1.headers["x-amz-version-id"]

        susp = b"<VersioningConfiguration><Status>Suspended</Status></VersioningConfiguration>"
        await client.put(
            f"{b}?versioning", content=susp, headers=_sig_headers("PUT", f"{b}?versioning", body=susp)
        )
        r2 = await client.put(obj, content=b"v-null", headers=_sig_headers("PUT", obj, body=b"v-null"))
        assert r2.status_code == 200

        # Latest is v-null; v1 is still retrievable by versionId
        assert (await client.get(obj, headers=_sig_headers("GET", obj))).content == b"v-null"
        assert (
            await client.get(
                f"{obj}?versionId={vid1}", headers=_sig_headers("GET", f"{obj}?versionId={vid1}")
            )
        ).content == b"v1"

        # Gateway path-prefix routing works with SigV4
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=client.hub.gateway),
            base_url="http://localhost:44080",
        ) as gw:
            url = "http://localhost:44080/s3/halcyon-edi-drops/manifests/daily-manifest.csv"
            r_gw = await gw.get(url, headers=_sig_headers("GET", url))
            assert r_gw.status_code == 200
            assert b"order_number" in r_gw.content


async def test_signed_service_root_and_legacy_downloads() -> None:
    hub = EmulatorHub(providers=["s3"])
    hub.clock.freeze(hub.world.anchor)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=hub.gateway)) as client:
        endpoint = "http://localhost:44080/s3"
        response = await client.get(endpoint, headers=_sig_headers("GET", endpoint))
        assert response.status_code == 200
        path = "/halcyon-documents/presigned%20file.txt"
        url = endpoint + path
        put = await client.put(url, headers=_sig_headers("PUT", url, body=b"sample"), content=b"sample")
        assert put.status_code == 200
        expires = str(hub.clock.timestamp() + 30)
        canonical = f"GET\n\n\n{expires}\n{path}"
        signature = base64.b64encode(
            hmac.digest(DEFAULT_SECRET_ACCESS_KEY.encode(), canonical.encode(), "sha1")
        ).decode()
        params = {"AWSAccessKeyId": DEFAULT_ACCESS_KEY_ID, "Expires": expires, "Signature": signature}
        for base in (endpoint, S3_HOST):
            assert (await client.get(base + path, params=params)).content == b"sample"
            assert (await client.get(base + path + "other", params=params)).status_code == 403
            assert (
                await client.get(base + path, params={**params, "Signature": "invalid"})
            ).status_code == 403
        hub.clock.advance(timedelta(seconds=31))
        assert (await client.get(url, params=params)).status_code == 403
