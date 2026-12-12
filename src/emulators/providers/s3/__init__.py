"""Amazon S3 / MinIO wire-compatible Object Storage emulator provider."""

from __future__ import annotations

import base64
import json
from datetime import timedelta
from typing import Any

from fastapi import FastAPI

from emulators.core.clock import isoformat_z
from emulators.core.middleware import FaultRule
from emulators.core.provider import FAULT_DEFAULTS, Provider, ProviderContext, ctx_url_for_host

from .api import register_routes
from .auth import (
    DEFAULT_ACCESS_KEY_ID,
    DEFAULT_SECRET_ACCESS_KEY,
    RO_ACCESS_KEY_ID,
    RO_SECRET_ACCESS_KEY,
    primary_credentials,
)
from .sigv4 import presign_url, sign_v4
from .storage import (
    BUCKETS_COLL,
    DEFAULT_OWNER_ID,
    OWNER_DISPLAY_NAME,
    emit_s3_event,
    get_bucket_or_404,
    put_object_version,
    seed_s3_state,
    validate_bucket_name,
)
from .xml_codec import render_error_xml, s3_error, s3_iso_timestamp

__all__ = [
    "DEFAULT_ACCESS_KEY_ID",
    "DEFAULT_SECRET_ACCESS_KEY",
    "PROVIDER",
    "RO_ACCESS_KEY_ID",
    "RO_SECRET_ACCESS_KEY",
    "S3Provider",
    "presign_url",
    "sign_v4",
]


class S3Provider(Provider):
    name = "s3"
    title = "Amazon S3 / MinIO Object Storage"
    hosts = (
        "s3.amazonaws.com",
        "*.s3.amazonaws.com",
        "s3.us-east-1.amazonaws.com",
        "*.s3.us-east-1.amazonaws.com",
        "s3.halcyonadvisory.example",
    )
    default_port = 44156
    description = (
        "Amazon S3 / MinIO wire-compatible REST XML API with genuine AWS Signature Version 4 "
        "authentication, presigned URLs, virtual-hosted and path-style routing, object versioning, "
        "multipart uploads, tagging, lazy Halcyon document rendering, and S3 event webhooks."
    )
    credentials = {
        "access_key_id": DEFAULT_ACCESS_KEY_ID,
        "secret_access_key": DEFAULT_SECRET_ACCESS_KEY,
        "readonly_access_key_id": RO_ACCESS_KEY_ID,
        "readonly_secret_access_key": RO_SECRET_ACCESS_KEY,
        "region": "us-east-1",
        "env_overrides": [
            "EMULATORS_S3_ACCESS_KEY_ID",
            "EMULATORS_S3_SECRET_ACCESS_KEY",
        ],
    }

    def __init__(self) -> None:
        super().__init__()
        self._register_actions()

    def error_body(self, status: int, code: str, message: str) -> str:
        return render_error_xml(code, message)

    def error_headers_for(self, scope: dict[str, Any] | None, status: int) -> dict[str, str]:
        return {"x-amz-request-id": "EMULATORS-S3-ERR"}

    def fault_response(
        self, rule: FaultRule, scope: dict[str, Any] | None = None
    ) -> tuple[int, dict[str, str], bytes]:
        status = rule.status or 500
        headers = {
            "content-type": "application/xml",
            **self.error_headers_for(scope, status),
            **rule.headers,
        }
        if status == 429 and not any(k.lower() == "retry-after" for k in headers):
            headers["Retry-After"] = "2"
        resource = (scope or {}).get("path", "") if scope else ""
        if rule.body is not None:
            if isinstance(rule.body, (bytes, str)):
                body = rule.body
            else:
                headers["content-type"] = "application/json"
                body = json.dumps(rule.body)
        else:
            code, message = FAULT_DEFAULTS.get(status, ("InternalError", "Injected internal error."))
            body = render_error_xml(code, message, resource=resource, request_id="EMULATORS-FAULT")
        if scope and str(scope.get("method", "")).upper() == "HEAD":
            return status, headers, b""
        return status, headers, body.encode("utf-8") if isinstance(body, str) else body

    def seed(self, ctx: ProviderContext) -> None:
        seed_s3_state(ctx)

    def build(self, app: FastAPI, ctx: ProviderContext) -> None:
        register_routes(app, ctx)

    def _register_actions(self) -> None:
        @self.action("presign")
        async def presign_action(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
            """Generate a ready-to-use AWS SigV4 presigned URL for GET/PUT/HEAD/DELETE."""
            bucket = str(payload.get("bucket") or "").strip()
            if not bucket:
                raise s3_error(400, "InvalidArgument", "'bucket' is required.")
            key = str(payload.get("key") or "").lstrip("/")
            method = str(payload.get("method") or "GET").upper()
            expires = int(payload.get("expires", 3600))
            region = str(payload.get("region") or "us-east-1")
            virtual_hosted = bool(payload.get("virtual_hosted", False))
            base_host = str(payload.get("host") or "s3.amazonaws.com")

            default_ak, default_sk = primary_credentials(ctx)
            access_key_id = str(payload.get("access_key_id") or default_ak)
            secret_access_key = str(payload.get("secret_access_key") or default_sk)
            if access_key_id == RO_ACCESS_KEY_ID and "secret_access_key" not in payload:
                secret_access_key = RO_SECRET_ACCESS_KEY

            if virtual_hosted:
                target_host = f"{bucket}.{base_host}"
                target_path = f"/{key}" if key else "/"
                target_url = ctx_url_for_host(ctx, target_host, target_path)
            else:
                target_path = f"/{bucket}/{key}" if key else f"/{bucket}"
                target_url = ctx_url_for_host(ctx, base_host, target_path)

            now = ctx.clock.now()
            extra_headers = payload.get("headers")
            signed_url = presign_url(
                method,
                target_url,
                access_key_id=access_key_id,
                secret_access_key=secret_access_key,
                expires=expires,
                region=region,
                headers=extra_headers if isinstance(extra_headers, dict) else None,
                amz_date=now,
            )
            return {
                "url": signed_url,
                "method": method,
                "bucket": bucket,
                "key": key,
                "expires": expires,
                "expires_at": isoformat_z(now + timedelta(seconds=expires)),
            }

        @self.action("seed_object")
        async def seed_object_action(ctx: ProviderContext, payload: dict[str, Any]) -> dict[str, Any]:
            """Seed or drop an object directly into a bucket via the control plane."""
            bucket = str(payload.get("bucket") or "").strip()
            key = str(payload.get("key") or "").lstrip("/")
            if not bucket or not key:
                raise s3_error(400, "InvalidArgument", "'bucket' and 'key' are required.")

            bucket_rec = ctx.store[BUCKETS_COLL].get(bucket)
            if bucket_rec is None:
                if payload.get("create_bucket"):
                    validate_bucket_name(bucket)
                    bucket_rec = ctx.store[BUCKETS_COLL].put(
                        {
                            "id": bucket,
                            "name": bucket,
                            "region": str(payload.get("region") or "us-east-1"),
                            "creation_date": s3_iso_timestamp(ctx.clock.now()),
                            "versioning": "Enabled" if payload.get("versioned") else "",
                            "owner_id": DEFAULT_OWNER_ID,
                            "owner_display_name": OWNER_DISPLAY_NAME,
                            "purpose": "",
                        }
                    )
                else:
                    bucket_rec = get_bucket_or_404(ctx, bucket)

            if payload.get("content_base64") is not None:
                data = base64.b64decode(str(payload["content_base64"]))
            else:
                data = str(payload.get("content") or "").encode("utf-8")

            content_type = str(payload.get("content_type") or "application/octet-stream")
            metadata = {str(k).lower(): str(v) for k, v in (payload.get("metadata") or {}).items()}
            tags = {str(k): str(v) for k, v in (payload.get("tags") or {}).items()}

            version = put_object_version(
                ctx,
                bucket_record=bucket_rec,
                key=key,
                data=data,
                content_type=content_type,
                metadata=metadata,
                tags=tags,
                owner_id=DEFAULT_OWNER_ID,
            )
            if payload.get("notify", True):
                await emit_s3_event(
                    ctx,
                    event_type="s3:ObjectCreated:Put",
                    bucket=bucket,
                    key=key,
                    size=version["size"],
                    etag=version["etag"],
                    version_id=version["version_id"],
                    principal_id="control-plane",
                    region=bucket_rec.get("region", "us-east-1"),
                    bucket_owner_id=bucket_rec.get("owner_id", DEFAULT_OWNER_ID),
                )
            return {
                "bucket": bucket,
                "key": key,
                "etag": version["etag"],
                "size": version["size"],
                "version_id": version["version_id"],
            }


PROVIDER = S3Provider()
