"""Authentication and authorization for the Amazon S3 / MinIO emulator.

Supports:
1. AWS Signature Version 4 ``Authorization: AWS4-HMAC-SHA256 ...`` headers.
2. AWS Signature Version 4 presigned URLs (``?X-Amz-Algorithm=AWS4-HMAC-SHA256&...``).
3. Legacy SigV2 query authentication for Boto3 downloads.
4. Control-plane Bearer tokens minted via ``POST /_emulator/tokens``.
"""

from __future__ import annotations

import base64
import hmac
from dataclasses import dataclass
from typing import Literal
from urllib.parse import parse_qsl

from fastapi import Request

from emulators.core.auth import bearer_token
from emulators.core.provider import ProviderContext

from .sigv4 import SigV4Error, verify_sigv4_header, verify_sigv4_presigned
from .xml_codec import s3_error

DEFAULT_ACCESS_KEY_ID = "AKIAHALCYONLOCAL"
DEFAULT_SECRET_ACCESS_KEY = "halcyon-secret-key-local"
RO_ACCESS_KEY_ID = "AKIAHALCYONRO"
RO_SECRET_ACCESS_KEY = "halcyon-ro-secret-local"

READONLY_DELEGATED_BUCKETS = frozenset({"halcyon-archive"})


@dataclass(frozen=True, slots=True)
class S3Principal:
    """Resolved caller identity and permission tier for an S3 request."""

    kind: Literal["sigv4", "presigned", "bearer"]
    principal_id: str
    access_key_id: str | None = None
    user_id: str | None = None
    username: str | None = None
    is_admin: bool = False
    readonly: bool = False


def primary_credentials(ctx: ProviderContext) -> tuple[str, str]:
    access_key = ctx.setting("ACCESS_KEY_ID", DEFAULT_ACCESS_KEY_ID) or DEFAULT_ACCESS_KEY_ID
    secret_key = ctx.setting("SECRET_ACCESS_KEY", DEFAULT_SECRET_ACCESS_KEY) or DEFAULT_SECRET_ACCESS_KEY
    return access_key, secret_key


def credentials_map(ctx: ProviderContext) -> dict[str, tuple[str, bool]]:
    """Return ``{access_key_id: (secret_access_key, readonly)}``."""
    ak, sk = primary_credentials(ctx)
    return {
        ak: (sk, False),
        RO_ACCESS_KEY_ID: (RO_SECRET_ACCESS_KEY, True),
    }


def _request_signing_path(request: Request) -> str:
    root = request.scope.get("root_path") or ""
    path = request.scope.get("emulators.original_path") or request.scope.get("path") or "/"
    if root and not path.startswith(root):
        return f"{root}{path}"
    return path


def _legacy_download(
    request: Request, ctx: ProviderContext, creds: dict[str, tuple[str, bool]], request_id: str
) -> S3Principal:
    """Verify Boto3's us-east-1 query-signed downloads without permitting unsigned subresources."""
    query = request.query_params
    key_id = query.get("AWSAccessKeyId", "")
    expires = query.get("Expires", "")
    signature = query.get("Signature", "")

    def denied(code: str, message: str) -> Exception:
        return s3_error(
            403,
            code,
            message,
            resource=request.url.path,
            request_id=request_id,
            head_only=request.method == "HEAD",
        )

    if (
        request.method not in {"GET", "HEAD"}
        or "authorization" in request.headers
        or len(query.multi_items()) != 3
        or not (key_id and signature and expires)
        or not expires.isascii()
        or not expires.isdecimal()
        or len(expires) > 12
    ):
        raise denied("AccessDenied", "Invalid query authentication.")
    if key_id not in creds:
        raise denied(
            "InvalidAccessKeyId", "The AWS access key ID you provided does not exist in our records."
        )
    if int(expires) <= ctx.clock.now().timestamp():
        raise denied("AccessDenied", "Request has expired.")
    secret, readonly = creds[key_id]
    path = request.scope.get("raw_path", b"").decode("latin-1") or _request_signing_path(request)
    # SigV2 signs the S3 resource, excluding the gateway mount prefix.
    root = request.scope.get("root_path", "")
    if root and path.startswith(root + "/"):
        path = path[len(root) :]
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host", "")).lower().split(":")[0]
    for suffix in (".s3.us-east-1.amazonaws.com", ".s3.amazonaws.com"):
        if host.endswith(suffix):
            path = "/" + host[: -len(suffix)] + path
            break
    headers = request.headers
    amz = "".join(
        f"{key}:{','.join(v.strip() for v in headers.getlist(key))}\n"
        for key in sorted(set(headers))
        if key.startswith("x-amz-")
    )
    canonical = "\n".join(
        [request.method, headers.get("content-md5", ""), headers.get("content-type", ""), expires, amz + path]
    )
    expected = base64.b64encode(hmac.digest(secret.encode(), canonical.encode(), "sha1"))
    if not hmac.compare_digest(expected, signature.encode()):
        raise denied("SignatureDoesNotMatch", "The request signature we calculated does not match.")
    return S3Principal(
        kind="presigned", principal_id=key_id, access_key_id=key_id, is_admin=not readonly, readonly=readonly
    )


def authenticate_request(
    request: Request,
    ctx: ProviderContext,
    body: bytes,
    *,
    request_id: str,
) -> S3Principal:
    """Authenticate an incoming S3 request via presigned URL, SigV4 header, or Bearer token."""
    raw_query = request.scope.get("query_string", b"").decode("latin-1")
    query_keys = {k for k, _ in parse_qsl(raw_query, keep_blank_values=True)}
    head_only = request.method.upper() == "HEAD"
    resource = request.url.path

    creds = credentials_map(ctx)

    def lookup_secret(key_id: str) -> str | None:
        entry = creds.get(key_id)
        return entry[0] if entry is not None else None

    # 1. Presigned URL query-string authentication.
    if "X-Amz-Algorithm" in query_keys or "X-Amz-Signature" in query_keys:
        try:
            verified = verify_sigv4_presigned(
                method=request.method,
                path=_request_signing_path(request),
                raw_query=raw_query,
                headers=request.headers,
                now=ctx.clock.now(),
                secret_lookup=lookup_secret,
            )
        except SigV4Error as exc:
            raise s3_error(
                exc.status,
                exc.code,
                exc.message,
                resource=resource,
                request_id=request_id,
                head_only=head_only,
            ) from exc
        _, is_ro = creds[verified.access_key_id]
        return S3Principal(
            kind="presigned",
            principal_id=verified.access_key_id,
            access_key_id=verified.access_key_id,
            is_admin=not is_ro,
            readonly=is_ro,
        )

    if "AWSAccessKeyId" in query_keys or "Signature" in query_keys:
        return _legacy_download(request, ctx, creds, request_id)

    # 2. AWS SigV4 Authorization header.
    auth_header = request.headers.get("authorization", "")
    if auth_header.startswith("AWS4-HMAC-SHA256"):
        try:
            verified = verify_sigv4_header(
                method=request.method,
                path=_request_signing_path(request),
                raw_query=raw_query,
                headers=request.headers,
                body=body,
                secret_lookup=lookup_secret,
            )
        except SigV4Error as exc:
            raise s3_error(
                exc.status,
                exc.code,
                exc.message,
                resource=resource,
                request_id=request_id,
                head_only=head_only,
            ) from exc
        _, is_ro = creds[verified.access_key_id]
        return S3Principal(
            kind="sigv4",
            principal_id=verified.access_key_id,
            access_key_id=verified.access_key_id,
            is_admin=not is_ro,
            readonly=is_ro,
        )

    # 3. Control-plane Bearer token (POST /_emulator/tokens).
    token = bearer_token(request)
    if token is not None:
        grant = ctx.tokens.resolve(token)
        if grant is None:
            code = "ExpiredToken" if ctx.tokens.is_expired(token) else "InvalidToken"
            raise s3_error(
                401,
                code,
                "The provided bearer token is invalid or has expired.",
                resource=resource,
                request_id=request_id,
                head_only=head_only,
            )
        if grant.app_only or not grant.user_id:
            return S3Principal(
                kind="bearer",
                principal_id=grant.client_id or "app",
                is_admin=True,
                readonly=False,
            )
        person = ctx.world.person_by_email(grant.user_id)
        if person is None:
            try:
                person = ctx.world.person(grant.user_id)
            except KeyError:
                person = None
        if person is not None:
            return S3Principal(
                kind="bearer",
                principal_id=person.id,
                user_id=person.id,
                username=person.username,
                is_admin=person.is_admin,
                readonly=False,
            )
        return S3Principal(
            kind="bearer",
            principal_id=grant.user_id,
            user_id=grant.user_id,
            username=grant.user_id,
            is_admin=False,
            readonly=False,
        )

    raise s3_error(
        403,
        "AccessDenied",
        "Access Denied",
        resource=resource,
        request_id=request_id,
        head_only=head_only,
    )


def authorize(
    principal: S3Principal,
    action: Literal["read", "write"],
    *,
    bucket: str | None = None,
    key: str | None = None,
    bucket_owner_id: str | None = None,
    creating_bucket: bool = False,
    request_id: str = "",
    head_only: bool = False,
) -> None:
    """Enforce read-only key and delegated employee bucket/prefix permissions."""
    resource = f"/{bucket}/{key}" if bucket and key else (f"/{bucket}" if bucket else "/")
    if action == "read":
        return

    if principal.readonly:
        raise s3_error(
            403,
            "AccessDenied",
            "Access Denied: read-only credentials are not permitted to perform write operations.",
            resource=resource,
            request_id=request_id,
            head_only=head_only,
        )

    if principal.is_admin:
        return

    # Delegated non-admin employee via Bearer token.
    if bucket in READONLY_DELEGATED_BUCKETS:
        raise s3_error(
            403,
            "AccessDenied",
            f"Access Denied: bucket '{bucket}' is read-only for delegated users.",
            resource=resource,
            request_id=request_id,
            head_only=head_only,
        )

    if creating_bucket:
        return

    if bucket_owner_id and principal.user_id and bucket_owner_id == principal.user_id:
        return

    if key is not None:
        allowed_prefixes: list[str] = []
        if principal.username:
            allowed_prefixes.extend([f"{principal.username}/", f"users/{principal.username}/"])
        if principal.user_id:
            allowed_prefixes.extend([f"{principal.user_id}/", f"personal-{principal.user_id}/"])
        if any(key.startswith(pref) for pref in allowed_prefixes):
            return

    raise s3_error(
        403,
        "AccessDenied",
        "Access Denied: delegated users may only write to their own buckets or user prefixes.",
        resource=resource,
        request_id=request_id,
        head_only=head_only,
    )
