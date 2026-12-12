"""Genuine AWS Signature Version 4 (``AWS4-HMAC-SHA256``) signing, presigning, and verification.

Implements the Amazon S3 REST API SigV4 specification for both ``Authorization`` headers
and presigned query-string URLs, using stdlib ``hashlib`` and ``hmac`` only.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qsl, quote, unquote, urlsplit, urlunsplit

ALGORITHM = "AWS4-HMAC-SHA256"
UNSIGNED_PAYLOAD = "UNSIGNED-PAYLOAD"
MAX_PRESIGN_EXPIRES = 604800  # 7 days (AWS SigV4 limit)

_AMZ_DATE_RE = re.compile(r"^\d{8}T\d{6}Z$")
_CREDENTIAL_RE = re.compile(r"^([^/]+)/(\d{8})/([^/]+)/([^/]+)/aws4_request$")


class SigV4Error(Exception):
    """Raised when SigV4 parsing, verification, or expiration fails."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(f"{status} {code}: {message}")
        self.status = status
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class VerifiedSigV4:
    """Result of successful SigV4 header or presigned URL verification."""

    access_key_id: str
    region: str
    service: str
    amz_date: datetime
    signed_headers: tuple[str, ...]
    presigned: bool


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _hmac_sha256(key: bytes, msg: str | bytes) -> bytes:
    payload = msg.encode("utf-8") if isinstance(msg, str) else msg
    return hmac.new(key, payload, hashlib.sha256).digest()


def derive_signing_key(secret_access_key: str, date_stamp: str, region: str, service: str = "s3") -> bytes:
    """Derive the SigV4 signing key via the 4-step HMAC-SHA256 chain."""
    k_date = _hmac_sha256(f"AWS4{secret_access_key}".encode(), date_stamp)
    k_region = _hmac_sha256(k_date, region)
    k_service = _hmac_sha256(k_region, service)
    return _hmac_sha256(k_service, "aws4_request")


def uri_encode(value: str, *, encode_slash: bool = True) -> str:
    """RFC 3986 percent-encoding required by AWS SigV4."""
    safe = "-_.~" if encode_slash else "-_.~/"
    return quote(value, safe=safe)


def canonical_uri(path: str) -> str:
    """Build the S3 SigV4 canonical URI without double-encoding."""
    if not path:
        return "/"
    decoded = unquote(path)
    if not decoded.startswith("/"):
        decoded = "/" + decoded
    return uri_encode(decoded, encode_slash=False)


def canonical_query_string(raw_query: str, *, exclude: set[str] | None = None) -> str:
    """Sort and RFC-3986-encode query parameters as required by AWS SigV4."""
    if not raw_query:
        return ""
    skip = exclude or set()
    pairs: list[tuple[str, str]] = []
    for key, value in parse_qsl(raw_query, keep_blank_values=True):
        if key in skip:
            continue
        pairs.append((uri_encode(key, encode_slash=True), uri_encode(value, encode_slash=True)))
    pairs.sort(key=lambda item: (item[0], item[1]))
    return "&".join(f"{k}={v}" for k, v in pairs)


def _normalize_header_value(value: str) -> str:
    return re.sub(r" +", " ", value.strip())


def canonical_headers(headers: Mapping[str, str], signed_headers: list[str]) -> str:
    """Build the canonical headers block for the declared ``signed_headers``."""
    lowered: dict[str, list[str]] = {}
    for key, val in headers.items():
        lowered.setdefault(key.lower(), []).append(_normalize_header_value(val))
    lines = []
    for name in signed_headers:
        vals = lowered.get(name, [""])
        lines.append(f"{name}:{','.join(vals)}\n")
    return "".join(lines)


def _format_amz_date(amz_date: datetime | str | None) -> tuple[str, str]:
    if amz_date is None:
        dt = datetime.now(UTC)
        stamp = dt.strftime("%Y%m%dT%H%M%SZ")
    elif isinstance(amz_date, datetime):
        dt = amz_date.astimezone(UTC) if amz_date.tzinfo else amz_date.replace(tzinfo=UTC)
        stamp = dt.strftime("%Y%m%dT%H%M%SZ")
    else:
        stamp = str(amz_date).strip()
        if not _AMZ_DATE_RE.match(stamp):
            raise SigV4Error(400, "AuthorizationHeaderMalformed", f"Invalid X-Amz-Date '{stamp}'.")
    return stamp, stamp[:8]


def _parse_amz_date(stamp: str) -> datetime:
    if not _AMZ_DATE_RE.match(stamp):
        raise SigV4Error(400, "AuthorizationHeaderMalformed", f"Invalid X-Amz-Date '{stamp}'.")
    try:
        return datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    except ValueError as exc:
        raise SigV4Error(400, "AuthorizationHeaderMalformed", f"Invalid X-Amz-Date '{stamp}'.") from exc


def compute_signature(
    *,
    method: str,
    path: str,
    raw_query: str,
    headers: Mapping[str, str],
    signed_headers: list[str],
    payload_hash: str,
    amz_date: str,
    date_stamp: str,
    region: str,
    service: str,
    secret_access_key: str,
    exclude_query: set[str] | None = None,
) -> str:
    """Compute the lowercase hex AWS4-HMAC-SHA256 signature for a canonical request."""
    canon_uri = canonical_uri(path)
    canon_qs = canonical_query_string(raw_query, exclude=exclude_query)
    canon_hdrs = canonical_headers(headers, signed_headers)
    signed_hdrs_str = ";".join(signed_headers)

    canonical_request = (
        f"{method.upper()}\n{canon_uri}\n{canon_qs}\n{canon_hdrs}\n{signed_hdrs_str}\n{payload_hash}"
    )
    scope = f"{date_stamp}/{region}/{service}/aws4_request"
    string_to_sign = f"{ALGORITHM}\n{amz_date}\n{scope}\n{_sha256_hex(canonical_request.encode('utf-8'))}"
    signing_key = derive_signing_key(secret_access_key, date_stamp, region, service)
    return _hmac_sha256(signing_key, string_to_sign).hex()


def _default_host_header(scheme: str, netloc: str) -> str:
    if scheme == "https" and netloc.endswith(":443"):
        return netloc[:-4]
    if scheme == "http" and netloc.endswith(":80"):
        return netloc[:-3]
    return netloc


def sign_v4(
    method: str,
    url: str,
    *,
    access_key_id: str,
    secret_access_key: str,
    region: str = "us-east-1",
    service: str = "s3",
    headers: Mapping[str, str] | None = None,
    body: bytes = b"",
    amz_date: datetime | str | None = None,
    unsigned_payload: bool = False,
) -> dict[str, str]:
    """Sign an HTTP request with AWS SigV4 and return headers ready for ``httpx``."""
    parts = urlsplit(url)
    amz_stamp, date_stamp = _format_amz_date(amz_date)
    payload_hash = UNSIGNED_PAYLOAD if unsigned_payload else _sha256_hex(body)

    out_headers: dict[str, str] = {str(k): str(v) for k, v in (headers or {}).items()}
    lower_keys = {k.lower() for k in out_headers}
    if "host" not in lower_keys:
        out_headers["Host"] = _default_host_header(parts.scheme, parts.netloc)
    out_headers["x-amz-date"] = amz_stamp
    out_headers["x-amz-content-sha256"] = payload_hash

    signed_headers = sorted({k.lower() for k in out_headers})
    signature = compute_signature(
        method=method,
        path=parts.path or "/",
        raw_query=parts.query,
        headers=out_headers,
        signed_headers=signed_headers,
        payload_hash=payload_hash,
        amz_date=amz_stamp,
        date_stamp=date_stamp,
        region=region,
        service=service,
        secret_access_key=secret_access_key,
    )
    credential = f"{access_key_id}/{date_stamp}/{region}/{service}/aws4_request"
    out_headers["Authorization"] = (
        f"{ALGORITHM} Credential={credential}, "
        f"SignedHeaders={';'.join(signed_headers)}, "
        f"Signature={signature}"
    )
    return out_headers


def presign_url(
    method: str,
    url: str,
    *,
    access_key_id: str,
    secret_access_key: str,
    expires: int = 3600,
    region: str = "us-east-1",
    service: str = "s3",
    headers: Mapping[str, str] | None = None,
    amz_date: datetime | str | None = None,
) -> str:
    """Create a genuine AWS SigV4 presigned URL for ``method`` and ``url``."""
    parts = urlsplit(url)
    amz_stamp, date_stamp = _format_amz_date(amz_date)
    encoded_path = canonical_uri(parts.path or "/")

    sign_headers: dict[str, str] = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    sign_headers.setdefault("host", _default_host_header(parts.scheme, parts.netloc))
    signed_headers = sorted(sign_headers)

    credential = f"{access_key_id}/{date_stamp}/{region}/{service}/aws4_request"
    existing_params = parse_qsl(parts.query, keep_blank_values=True)
    amz_params = [
        ("X-Amz-Algorithm", ALGORITHM),
        ("X-Amz-Credential", credential),
        ("X-Amz-Date", amz_stamp),
        ("X-Amz-Expires", str(int(expires))),
        ("X-Amz-SignedHeaders", ";".join(signed_headers)),
    ]
    all_params = existing_params + amz_params
    unsigned_query = "&".join(
        f"{uri_encode(k, encode_slash=True)}={uri_encode(v, encode_slash=True)}" for k, v in all_params
    )

    signature = compute_signature(
        method=method,
        path=encoded_path,
        raw_query=unsigned_query,
        headers=sign_headers,
        signed_headers=signed_headers,
        payload_hash=UNSIGNED_PAYLOAD,
        amz_date=amz_stamp,
        date_stamp=date_stamp,
        region=region,
        service=service,
        secret_access_key=secret_access_key,
    )
    final_query = f"{unsigned_query}&X-Amz-Signature={signature}"
    return urlunsplit((parts.scheme, parts.netloc, encoded_path, final_query, ""))


def _parse_auth_header(auth_header: str) -> tuple[str, list[str], str]:
    scheme, _, rest = auth_header.partition(" ")
    if scheme != ALGORITHM or not rest.strip():
        raise SigV4Error(
            400,
            "AuthorizationHeaderMalformed",
            "The authorization header is malformed; expected AWS4-HMAC-SHA256.",
        )
    params: dict[str, str] = {}
    for part in rest.split(","):
        part = part.strip()
        if not part:
            continue
        k, sep, v = part.partition("=")
        if not sep:
            raise SigV4Error(400, "AuthorizationHeaderMalformed", "Malformed Authorization parameter.")
        params[k.strip()] = v.strip()
    credential = params.get("Credential", "")
    signed_raw = params.get("SignedHeaders", "")
    signature = params.get("Signature", "")
    if not credential or not signed_raw or not signature:
        raise SigV4Error(
            400,
            "AuthorizationHeaderMalformed",
            "The authorization header is missing Credential, SignedHeaders, or Signature.",
        )
    signed_headers = [h.strip().lower() for h in signed_raw.split(";") if h.strip()]
    if not signed_headers:
        raise SigV4Error(400, "AuthorizationHeaderMalformed", "SignedHeaders cannot be empty.")
    return credential, signed_headers, signature


def _parse_credential(credential: str) -> tuple[str, str, str, str]:
    match = _CREDENTIAL_RE.match(credential)
    if not match:
        raise SigV4Error(
            400,
            "AuthorizationHeaderMalformed",
            f"The authorization credential '{credential}' is malformed.",
        )
    access_key, date_stamp, region, service = match.groups()
    return access_key, date_stamp, region, service


def verify_sigv4_header(
    *,
    method: str,
    path: str,
    raw_query: str,
    headers: Mapping[str, str],
    body: bytes,
    secret_lookup: Callable[[str], str | None],
) -> VerifiedSigV4:
    """Verify an ``Authorization: AWS4-HMAC-SHA256 ...`` request."""
    lower_headers = {k.lower(): v for k, v in headers.items()}
    auth_header = lower_headers.get("authorization", "")
    credential, signed_headers, provided_sig = _parse_auth_header(auth_header)
    access_key_id, date_stamp, region, service = _parse_credential(credential)

    secret = secret_lookup(access_key_id)
    if secret is None:
        raise SigV4Error(
            403,
            "InvalidAccessKeyId",
            "The AWS Access Key Id you provided does not exist in our records.",
        )

    amz_date_str = lower_headers.get("x-amz-date", "")
    if not amz_date_str:
        raise SigV4Error(
            403,
            "AccessDenied",
            "AWS authentication requires a valid Date or x-amz-date header.",
        )
    amz_dt = _parse_amz_date(amz_date_str)
    if amz_date_str[:8] != date_stamp:
        raise SigV4Error(
            400,
            "AuthorizationHeaderMalformed",
            f"The date in Credential '{date_stamp}' does not match x-amz-date '{amz_date_str}'.",
        )

    content_sha = lower_headers.get("x-amz-content-sha256")
    if content_sha is None:
        payload_hash = _sha256_hex(body)
    elif content_sha in (UNSIGNED_PAYLOAD, "STREAMING-AWS4-HMAC-SHA256-PAYLOAD"):
        payload_hash = content_sha
    else:
        actual_hash = _sha256_hex(body)
        if not hmac.compare_digest(content_sha.lower(), actual_hash):
            raise SigV4Error(
                400,
                "XAmzContentSHA256Mismatch",
                "The provided 'x-amz-content-sha256' header does not match what was computed.",
            )
        payload_hash = content_sha

    expected_sig = compute_signature(
        method=method,
        path=path,
        raw_query=raw_query,
        headers=lower_headers,
        signed_headers=signed_headers,
        payload_hash=payload_hash,
        amz_date=amz_date_str,
        date_stamp=date_stamp,
        region=region,
        service=service,
        secret_access_key=secret,
    )
    if not hmac.compare_digest(expected_sig, provided_sig.lower()):
        raise SigV4Error(
            403,
            "SignatureDoesNotMatch",
            "The request signature we calculated does not match the signature you provided. "
            "Check your key and signing method.",
        )

    return VerifiedSigV4(
        access_key_id=access_key_id,
        region=region,
        service=service,
        amz_date=amz_dt,
        signed_headers=tuple(signed_headers),
        presigned=False,
    )


def verify_sigv4_presigned(
    *,
    method: str,
    path: str,
    raw_query: str,
    headers: Mapping[str, str],
    now: datetime,
    secret_lookup: Callable[[str], str | None],
) -> VerifiedSigV4:
    """Verify a SigV4 presigned URL (including expiration against ``now``)."""
    params = dict(parse_qsl(raw_query, keep_blank_values=True))
    algorithm = params.get("X-Amz-Algorithm", "")
    if algorithm != ALGORITHM:
        raise SigV4Error(
            400,
            "AuthorizationQueryParametersError",
            f"X-Amz-Algorithm must be '{ALGORITHM}'.",
        )
    credential = params.get("X-Amz-Credential", "")
    amz_date_str = params.get("X-Amz-Date", "")
    expires_raw = params.get("X-Amz-Expires", "")
    signed_raw = params.get("X-Amz-SignedHeaders", "")
    provided_sig = params.get("X-Amz-Signature", "")
    if not all([credential, amz_date_str, expires_raw, signed_raw, provided_sig]):
        raise SigV4Error(
            400,
            "AuthorizationQueryParametersError",
            "Query-string authentication requires X-Amz-Algorithm, X-Amz-Credential, "
            "X-Amz-Date, X-Amz-Expires, X-Amz-SignedHeaders, and X-Amz-Signature.",
        )

    access_key_id, date_stamp, region, service = _parse_credential(credential)
    secret = secret_lookup(access_key_id)
    if secret is None:
        raise SigV4Error(
            403,
            "InvalidAccessKeyId",
            "The AWS Access Key Id you provided does not exist in our records.",
        )

    amz_dt = _parse_amz_date(amz_date_str)
    if amz_date_str[:8] != date_stamp:
        raise SigV4Error(
            400,
            "AuthorizationQueryParametersError",
            "X-Amz-Credential date does not match X-Amz-Date.",
        )

    try:
        expires_s = int(expires_raw)
    except ValueError as exc:
        raise SigV4Error(
            400, "AuthorizationQueryParametersError", "X-Amz-Expires must be an integer."
        ) from exc
    if expires_s < 0:
        raise SigV4Error(403, "AccessDenied", "Request has expired")
    if expires_s > MAX_PRESIGN_EXPIRES:
        raise SigV4Error(
            400,
            "AuthorizationQueryParametersError",
            f"X-Amz-Expires must be less than or equal to {MAX_PRESIGN_EXPIRES} seconds.",
        )

    now_utc = now.astimezone(UTC) if now.tzinfo else now.replace(tzinfo=UTC)
    if now_utc > amz_dt + timedelta(seconds=expires_s):
        raise SigV4Error(403, "AccessDenied", "Request has expired")

    signed_headers = [h.strip().lower() for h in signed_raw.split(";") if h.strip()]
    if not signed_headers:
        raise SigV4Error(400, "AuthorizationQueryParametersError", "X-Amz-SignedHeaders cannot be empty.")

    lower_headers = {k.lower(): v for k, v in headers.items()}
    expected_sig = compute_signature(
        method=method,
        path=path,
        raw_query=raw_query,
        headers=lower_headers,
        signed_headers=signed_headers,
        payload_hash=UNSIGNED_PAYLOAD,
        amz_date=amz_date_str,
        date_stamp=date_stamp,
        region=region,
        service=service,
        secret_access_key=secret,
        exclude_query={"X-Amz-Signature"},
    )
    if not hmac.compare_digest(expected_sig, provided_sig.lower()):
        raise SigV4Error(
            403,
            "SignatureDoesNotMatch",
            "The request signature we calculated does not match the signature you provided. "
            "Check your key and signing method.",
        )

    return VerifiedSigV4(
        access_key_id=access_key_id,
        region=region,
        service=service,
        amz_date=amz_dt,
        signed_headers=tuple(signed_headers),
        presigned=True,
    )
