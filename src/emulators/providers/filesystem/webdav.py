"""RFC 4918 WebDAV server routes (``/dav`` and ``/dav/{path:path}``) backed by :class:`VfsEngine`."""

from __future__ import annotations

import html
import posixpath
import re
import xml.etree.ElementTree as ET
from typing import Any
from urllib.parse import quote, unquote, urlparse

from fastapi import APIRouter, Request
from fastapi.responses import Response

from emulators.core.errors import EmulatorError
from emulators.core.provider import ProviderContext
from emulators.providers._vfs import PosixIdentity, VfsEngine, VfsError, normpath

from .auth import authenticate
from .http_utils import (
    check_write_preconditions,
    format_error_body,
    format_http_date,
    format_iso_date,
    make_vfs,
    raise_vfs_error,
    serve_file_response,
)
from .webhooks import emit_fs_event

DAV_NS = "DAV:"
XATTR_NS = "http://halcyonadvisory.example/ns/xattr"
DAV_XML_MEDIA_TYPE = 'application/xml; charset="utf-8"'
DAV_LOCKS_COLLECTION = "dav_locks"
DAV_METHODS = [
    "OPTIONS",
    "GET",
    "HEAD",
    "PUT",
    "DELETE",
    "MKCOL",
    "COPY",
    "MOVE",
    "PROPFIND",
    "PROPPATCH",
    "LOCK",
    "UNLOCK",
]
DAV_ALLOW = ", ".join(DAV_METHODS)
DAV_DEAD_PROP_PREFIX = "dav:"
LIVE_PROTECTED_PROPS = frozenset(
    {
        f"{{{DAV_NS}}}creationdate",
        f"{{{DAV_NS}}}displayname",
        f"{{{DAV_NS}}}getcontentlength",
        f"{{{DAV_NS}}}getcontenttype",
        f"{{{DAV_NS}}}getetag",
        f"{{{DAV_NS}}}getlastmodified",
        f"{{{DAV_NS}}}lockdiscovery",
        f"{{{DAV_NS}}}resourcetype",
        f"{{{DAV_NS}}}supportedlock",
    }
)

_LOCK_TOKEN_RE = re.compile(r"opaquelocktoken:[A-Za-z0-9\-_:.]+")
_TIMEOUT_SEC_RE = re.compile(r"Second-(\d+)", re.IGNORECASE)
_XML_TAG_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9._\-]*$")

ET.register_namespace("D", DAV_NS)
ET.register_namespace("X", XATTR_NS)


def _dav_tag(local: str) -> str:
    return f"{{{DAV_NS}}}{local}"


def _xml_response(
    elem: ET.Element, status_code: int = 200, headers: dict[str, str] | None = None
) -> Response:
    raw = ET.tostring(elem, encoding="utf-8", xml_declaration=True)
    return Response(content=raw, status_code=status_code, media_type=DAV_XML_MEDIA_TYPE, headers=headers)


def _dav_error_response(status_code: int, condition: str) -> Response:
    err = ET.Element(_dav_tag("error"))
    ET.SubElement(err, _dav_tag(condition))
    return _xml_response(err, status_code=status_code)


def _dav_vfs_path(path: str) -> str:
    cleaned = path.lstrip("/")
    return normpath("/" + cleaned) if cleaned else "/"


def _dav_prefix(request: Request) -> str:
    root_path = (request.scope.get("root_path") or "").rstrip("/")
    return f"{root_path}/dav"


def _dav_href(request: Request, vfs_path: str, *, is_dir: bool) -> str:
    prefix = _dav_prefix(request)
    if vfs_path == "/":
        return f"{prefix}/"
    encoded = "/".join(quote(seg, safe="") for seg in vfs_path.strip("/").split("/"))
    suffix = "/" if is_dir else ""
    return f"{prefix}/{encoded}{suffix}"


def _parse_destination(request: Request) -> str:
    dest_hdr = request.headers.get("destination")
    if not dest_hdr:
        raise EmulatorError(400, format_error_body(400, "EINVAL", "Missing Destination header."))
    parsed = urlparse(dest_hdr.strip())
    raw_path = unquote(parsed.path or "")
    prefix = _dav_prefix(request)
    if raw_path == prefix or raw_path == prefix + "/":
        return "/"
    if raw_path.startswith(prefix + "/"):
        return normpath(raw_path[len(prefix) :])
    # Also accept bare /dav/... even when reached through a gateway prefix.
    if raw_path == "/dav" or raw_path == "/dav/":
        return "/"
    if raw_path.startswith("/dav/"):
        return normpath(raw_path[4:])
    raise EmulatorError(
        502,
        format_error_body(502, "BadGateway", f"Destination '{dest_hdr}' is outside /dav namespace."),
    )


def _parse_timeout(header: str | None) -> int | None:
    """Parse WebDAV ``Timeout`` header; returns seconds or None for Infinite."""
    if not header:
        return 3600
    for part in header.split(","):
        token = part.strip()
        match = _TIMEOUT_SEC_RE.fullmatch(token)
        if match:
            return max(1, min(int(match.group(1)), 86400 * 30))
        if token.lower() == "infinite":
            return None
    return 3600


def _submitted_lock_tokens(request: Request) -> set[str]:
    tokens: set[str] = set()
    for hdr_name in ("if", "lock-token"):
        val = request.headers.get(hdr_name)
        if val:
            tokens.update(_LOCK_TOKEN_RE.findall(val))
    return tokens


def _now_ts(ctx: ProviderContext) -> float:
    return ctx.clock.now().timestamp()


def _purge_expired_locks(ctx: ProviderContext) -> list[dict[str, Any]]:
    now = _now_ts(ctx)
    coll = ctx.store.collection(DAV_LOCKS_COLLECTION)
    active: list[dict[str, Any]] = []
    for rec in list(coll.values()):
        exp = rec.get("expires_at")
        if exp is not None and float(exp) <= now:
            coll.delete(str(rec["id"]))
        else:
            active.append(rec)
    return active


def _locks_covering(
    ctx: ProviderContext,
    vfs_path: str,
    *,
    include_descendants: bool = False,
) -> list[dict[str, Any]]:
    """Return active locks that cover ``vfs_path`` (exact, ancestor depth=infinity, or descendants)."""
    active = _purge_expired_locks(ctx)
    target = normpath(vfs_path)
    matched: list[dict[str, Any]] = []
    for lock in active:
        lpath = normpath(str(lock["path"]))
        if lpath == target:
            matched.append(lock)
            continue
        if lock.get("depth") == "infinity" and (lpath == "/" or target.startswith(lpath + "/")):
            matched.append(lock)
            continue
        if include_descendants and (target == "/" or lpath.startswith(target + "/")):
            matched.append(lock)
    return matched


def _check_locks(
    request: Request,
    ctx: ProviderContext,
    vfs_path: str,
    *,
    include_descendants: bool = False,
) -> Response | None:
    """Return a 423 Locked response if ``vfs_path`` is locked and no matching token was presented."""
    covering = _locks_covering(ctx, vfs_path, include_descendants=include_descendants)
    if not covering:
        return None
    submitted = _submitted_lock_tokens(request)
    for lock in covering:
        if str(lock["token"]) not in submitted:
            return _dav_error_response(423, "lock-token-submitted")
    return None


def _remove_locks_under(ctx: ProviderContext, vfs_path: str) -> None:
    target = normpath(vfs_path)
    coll = ctx.store.collection(DAV_LOCKS_COLLECTION)
    for rec in list(coll.values()):
        lpath = normpath(str(rec["path"]))
        if lpath == target or lpath.startswith(target + "/"):
            coll.delete(str(rec["id"]))


def _activelock_element(lock: dict[str, Any], ctx: ProviderContext) -> ET.Element:
    al = ET.Element(_dav_tag("activelock"))
    lt = ET.SubElement(al, _dav_tag("locktype"))
    ET.SubElement(lt, _dav_tag(str(lock.get("type", "write"))))
    ls = ET.SubElement(al, _dav_tag("lockscope"))
    ET.SubElement(ls, _dav_tag(str(lock.get("scope", "exclusive"))))
    depth_el = ET.SubElement(al, _dav_tag("depth"))
    depth_el.text = str(lock.get("depth", "0"))
    owner_el = ET.SubElement(al, _dav_tag("owner"))
    owner_el.text = str(lock.get("owner") or lock.get("owner_username") or "")
    timeout_el = ET.SubElement(al, _dav_tag("timeout"))
    exp = lock.get("expires_at")
    if exp is None:
        timeout_el.text = "Infinite"
    else:
        remaining = max(0, int(float(exp) - _now_ts(ctx)))
        timeout_el.text = f"Second-{remaining}"
    tok_el = ET.SubElement(al, _dav_tag("locktoken"))
    href_el = ET.SubElement(tok_el, _dav_tag("href"))
    href_el.text = str(lock["token"])
    return al


def _xattr_key_from_tag(tag: str) -> str:
    return f"{DAV_DEAD_PROP_PREFIX}{tag}"


def _dead_props_from_xattrs(xattrs: dict[str, str]) -> dict[str, str]:
    """Map VFS xattrs into Clark-notation XML tags -> string values."""
    props: dict[str, str] = {}
    for k, v in xattrs.items():
        if k.startswith(DAV_DEAD_PROP_PREFIX):
            tag = k[len(DAV_DEAD_PROP_PREFIX) :]
            if tag:
                props[tag] = v
        elif _XML_TAG_NAME_RE.match(k):
            props[f"{{{XATTR_NS}}}{k}"] = v
    return props


def _build_live_props(
    st: dict[str, Any],
    ctx: ProviderContext,
    *,
    propname_only: bool = False,
) -> dict[str, ET.Element]:
    """Build RFC 4918 live property elements keyed by Clark-notation tag name."""
    is_dir = st["kind"] == "dir"
    props: dict[str, ET.Element] = {}

    def _make(local: str, text: str | None = None) -> ET.Element:
        el = ET.Element(_dav_tag(local))
        if not propname_only and text is not None:
            el.text = text
        return el

    props[_dav_tag("displayname")] = _make("displayname", str(st["name"]))

    rt = ET.Element(_dav_tag("resourcetype"))
    if not propname_only and is_dir:
        ET.SubElement(rt, _dav_tag("collection"))
    props[_dav_tag("resourcetype")] = rt

    props[_dav_tag("creationdate")] = _make("creationdate", format_iso_date(int(st["ctime"])))
    props[_dav_tag("getlastmodified")] = _make("getlastmodified", format_http_date(int(st["mtime"])))
    props[_dav_tag("getetag")] = _make("getetag", str(st["etag"]))

    if not is_dir:
        props[_dav_tag("getcontentlength")] = _make("getcontentlength", str(int(st["size"])))
        props[_dav_tag("getcontenttype")] = _make("getcontenttype", str(st["mime_type"]))
    else:
        props[_dav_tag("getcontenttype")] = _make("getcontenttype", "httpd/unix-directory")

    sl = ET.Element(_dav_tag("supportedlock"))
    if not propname_only:
        for scope_name in ("exclusive", "shared"):
            entry = ET.SubElement(sl, _dav_tag("lockentry"))
            ls = ET.SubElement(entry, _dav_tag("lockscope"))
            ET.SubElement(ls, _dav_tag(scope_name))
            lt = ET.SubElement(entry, _dav_tag("locktype"))
            ET.SubElement(lt, _dav_tag("write"))
    props[_dav_tag("supportedlock")] = sl

    ld = ET.Element(_dav_tag("lockdiscovery"))
    if not propname_only:
        for lock in _locks_covering(ctx, str(st["path"])):
            ld.append(_activelock_element(lock, ctx))
    props[_dav_tag("lockdiscovery")] = ld
    return props


def _build_propfind_response(
    request: Request,
    ctx: ProviderContext,
    st: dict[str, Any],
    *,
    mode: str,
    requested_tags: list[str],
) -> ET.Element:
    resp_el = ET.Element(_dav_tag("response"))
    href_el = ET.SubElement(resp_el, _dav_tag("href"))
    href_el.text = _dav_href(request, str(st["path"]), is_dir=st["kind"] == "dir")

    propname_only = mode == "propname"
    live = _build_live_props(st, ctx, propname_only=propname_only)
    dead = _dead_props_from_xattrs(dict(st.get("xattrs", {})))

    found_prop = ET.Element(_dav_tag("prop"))
    missing_prop = ET.Element(_dav_tag("prop"))

    if mode in ("allprop", "propname"):
        for el in live.values():
            found_prop.append(el)
        for tag, val in dead.items():
            el = ET.Element(tag)
            if not propname_only:
                el.text = val
            found_prop.append(el)
    else:
        for tag in requested_tags:
            if tag in live:
                found_prop.append(live[tag])
            elif tag in dead:
                el = ET.Element(tag)
                el.text = dead[tag]
                found_prop.append(el)
            else:
                ET.SubElement(missing_prop, tag)

    if len(found_prop):
        ps_ok = ET.SubElement(resp_el, _dav_tag("propstat"))
        ps_ok.append(found_prop)
        st_el = ET.SubElement(ps_ok, _dav_tag("status"))
        st_el.text = "HTTP/1.1 200 OK"

    if len(missing_prop):
        ps_404 = ET.SubElement(resp_el, _dav_tag("propstat"))
        ps_404.append(missing_prop)
        st_el = ET.SubElement(ps_404, _dav_tag("status"))
        st_el.text = "HTTP/1.1 404 Not Found"

    return resp_el


def build_webdav_router(ctx: ProviderContext) -> APIRouter:
    """Create the RFC 4918 WebDAV router mounted under ``/dav``."""
    router = APIRouter(tags=["webdav"])

    async def _handle_dav(request: Request, path: str = "") -> Response:
        ident = authenticate(request, ctx)
        vfs = make_vfs(ctx)
        method = request.method.upper()
        vfs_path = _dav_vfs_path(path)

        if method == "OPTIONS":
            return Response(
                content=b"",
                status_code=200,
                headers={
                    "DAV": "1, 2",
                    "MS-Author-Via": "DAV",
                    "Allow": DAV_ALLOW,
                    "Content-Length": "0",
                },
            )

        if method in ("GET", "HEAD"):
            return await _dav_get_or_head(request, vfs, vfs_path, ident, head_only=(method == "HEAD"))
        if method == "PUT":
            return await _dav_put(request, ctx, vfs, vfs_path, ident)
        if method == "DELETE":
            return await _dav_delete(request, ctx, vfs, vfs_path, ident)
        if method == "MKCOL":
            return await _dav_mkcol(request, ctx, vfs, vfs_path, ident)
        if method == "PROPFIND":
            return await _dav_propfind(request, ctx, vfs, vfs_path, ident)
        if method == "PROPPATCH":
            return await _dav_proppatch(request, ctx, vfs, vfs_path, ident)
        if method == "COPY":
            return await _dav_copy(request, ctx, vfs, vfs_path, ident)
        if method == "MOVE":
            return await _dav_move(request, ctx, vfs, vfs_path, ident)
        if method == "LOCK":
            return await _dav_lock(request, ctx, vfs, vfs_path, ident)
        if method == "UNLOCK":
            return await _dav_unlock(request, ctx, vfs_path, ident)
        raise EmulatorError(
            405, format_error_body(405, "MethodNotAllowed", f"Unsupported method '{method}'.")
        )

    @router.api_route("/dav", methods=DAV_METHODS)
    async def dav_root(request: Request) -> Response:
        return await _handle_dav(request, "")

    @router.api_route("/dav/{path:path}", methods=DAV_METHODS)
    async def dav_path(request: Request, path: str) -> Response:
        return await _handle_dav(request, path)

    return router


async def _dav_get_or_head(
    request: Request,
    vfs: VfsEngine,
    vfs_path: str,
    ident: PosixIdentity,
    *,
    head_only: bool,
) -> Response:
    try:
        st = vfs.stat(vfs_path, ident, follow_symlinks=True)
        if st["kind"] == "dir":
            entries = vfs.readdir(vfs_path, ident)
            links = "".join(
                f'<li><a href="{html.escape(_dav_href(request, e["path"], is_dir=e["kind"] == "dir"))}">'
                f"{html.escape(str(e['name']))}{'/' if e['kind'] == 'dir' else ''}</a></li>"
                for e in entries
            )
            body = (
                f"<!doctype html><html><body><h1>Index of {html.escape(vfs_path)}</h1>"
                f"<ul>{links}</ul></body></html>"
            ).encode()
            return Response(
                content=b"" if head_only else body,
                status_code=200,
                media_type='text/html; charset="utf-8"',
                headers={
                    "ETag": str(st["etag"]),
                    "Last-Modified": format_http_date(int(st["mtime"])),
                    "Content-Length": str(len(body)),
                },
            )
        return serve_file_response(request, vfs, vfs_path, ident, head_only=head_only)
    except VfsError as err:
        raise_vfs_error(err)


async def _dav_put(
    request: Request,
    ctx: ProviderContext,
    vfs: VfsEngine,
    vfs_path: str,
    ident: PosixIdentity,
) -> Response:
    locked = _check_locks(request, ctx, vfs_path)
    if locked is not None:
        return locked

    existing_etag: str | None = None
    existed = False
    try:
        cur = vfs.stat(vfs_path, ident, follow_symlinks=True)
        existed = True
        existing_etag = str(cur["etag"])
    except VfsError:
        existed = False

    check_write_preconditions(request, existing_etag)
    data = await request.body()

    try:
        st = vfs.write_bytes(vfs_path, data, ident, truncate=True, create=True)
    except VfsError as err:
        if err.code in ("ENOSPC", "EDQUOT"):
            await emit_fs_event(
                ctx,
                "fs.quota_exceeded",
                {"path": vfs_path, "code": err.code, "message": err.message},
                actor=ident.username,
            )
            raise_vfs_error(err)
        if err.code == "ENOENT":
            raise_vfs_error(err, status_override=409)
        raise_vfs_error(err)

    event_type = "fs.modified" if existed else "fs.created"
    await emit_fs_event(ctx, event_type, {"path": st["path"], "stat": st}, actor=ident.username)
    return Response(
        content=b"",
        status_code=204 if existed else 201,
        headers={
            "ETag": str(st["etag"]),
            "Last-Modified": format_http_date(int(st["mtime"])),
        },
    )


async def _dav_delete(
    request: Request,
    ctx: ProviderContext,
    vfs: VfsEngine,
    vfs_path: str,
    ident: PosixIdentity,
) -> Response:
    locked = _check_locks(request, ctx, vfs_path, include_descendants=True)
    if locked is not None:
        return locked
    try:
        vfs.rm_tree(vfs_path, ident)
    except VfsError as err:
        raise_vfs_error(err)
    _remove_locks_under(ctx, vfs_path)
    await emit_fs_event(ctx, "fs.deleted", {"path": vfs_path, "recursive": True}, actor=ident.username)
    return Response(content=b"", status_code=204)


async def _dav_mkcol(
    request: Request,
    ctx: ProviderContext,
    vfs: VfsEngine,
    vfs_path: str,
    ident: PosixIdentity,
) -> Response:
    body = await request.body()
    if body.strip():
        raise EmulatorError(
            415, format_error_body(415, "UnsupportedMediaType", "MKCOL request body is not supported.")
        )
    locked = _check_locks(request, ctx, vfs_path)
    if locked is not None:
        return locked
    try:
        st = vfs.mkdir(vfs_path, ident, parents=False)
    except VfsError as err:
        if err.code == "EEXIST":
            raise_vfs_error(err, status_override=405)
        if err.code in ("ENOENT", "ENOTDIR"):
            raise_vfs_error(err, status_override=409)
        if err.code in ("ENOSPC", "EDQUOT"):
            await emit_fs_event(
                ctx,
                "fs.quota_exceeded",
                {"path": vfs_path, "code": err.code, "message": err.message},
                actor=ident.username,
            )
        raise_vfs_error(err)
    await emit_fs_event(ctx, "fs.created", {"path": st["path"], "stat": st}, actor=ident.username)
    return Response(content=b"", status_code=201)


async def _dav_propfind(
    request: Request,
    ctx: ProviderContext,
    vfs: VfsEngine,
    vfs_path: str,
    ident: PosixIdentity,
) -> Response:
    depth_hdr = (request.headers.get("depth") or "infinity").strip().lower()
    if depth_hdr not in ("0", "1", "infinity"):
        raise EmulatorError(400, format_error_body(400, "EINVAL", f"Invalid Depth header '{depth_hdr}'."))

    body = await request.body()
    mode = "allprop"
    requested_tags: list[str] = []
    if body.strip():
        try:
            root_xml = ET.fromstring(body)
        except ET.ParseError as exc:
            raise EmulatorError(
                400, format_error_body(400, "EINVAL", f"Malformed PROPFIND XML: {exc}")
            ) from exc
        if root_xml.find(_dav_tag("propname")) is not None:
            mode = "propname"
        elif root_xml.find(_dav_tag("allprop")) is not None:
            mode = "allprop"
        else:
            prop_el = root_xml.find(_dav_tag("prop"))
            if prop_el is not None:
                mode = "prop"
                requested_tags = [child.tag for child in prop_el]

    try:
        root_stat = vfs.stat(vfs_path, ident, follow_symlinks=True)
    except VfsError as err:
        raise_vfs_error(err)

    collected: list[dict[str, Any]] = [root_stat]

    def _collect(cur_stat: dict[str, Any], remaining: int, *, strict: bool) -> None:
        if cur_stat["kind"] != "dir" or remaining <= 0:
            return
        try:
            children = vfs.readdir(cur_stat["path"], ident)
        except VfsError:
            if strict:
                raise
            return
        for child in children:
            collected.append(child)
            if child["kind"] == "dir" and remaining > 1:
                _collect(child, remaining - 1, strict=False)

    try:
        if depth_hdr == "1":
            _collect(root_stat, 1, strict=True)
        elif depth_hdr == "infinity":
            _collect(root_stat, 20, strict=True)
    except VfsError as err:
        raise_vfs_error(err)

    ms = ET.Element(_dav_tag("multistatus"))
    for st in collected:
        ms.append(_build_propfind_response(request, ctx, st, mode=mode, requested_tags=requested_tags))
    return _xml_response(ms, status_code=207)


async def _dav_proppatch(
    request: Request,
    ctx: ProviderContext,
    vfs: VfsEngine,
    vfs_path: str,
    ident: PosixIdentity,
) -> Response:
    locked = _check_locks(request, ctx, vfs_path)
    if locked is not None:
        return locked

    body = await request.body()
    if not body.strip():
        raise EmulatorError(400, format_error_body(400, "EINVAL", "Empty PROPPATCH body."))
    try:
        root_xml = ET.fromstring(body)
    except ET.ParseError as exc:
        raise EmulatorError(400, format_error_body(400, "EINVAL", f"Malformed PROPPATCH XML: {exc}")) from exc

    try:
        st = vfs.stat(vfs_path, ident, follow_symlinks=True)
    except VfsError as err:
        raise_vfs_error(err)

    ok_tags: list[str] = []
    forbidden_tags: list[str] = []

    for op in root_xml:
        is_set = op.tag == _dav_tag("set")
        is_remove = op.tag == _dav_tag("remove")
        if not (is_set or is_remove):
            continue
        prop_el = op.find(_dav_tag("prop"))
        if prop_el is None:
            continue
        for item in prop_el:
            tag = item.tag
            if tag in LIVE_PROTECTED_PROPS:
                forbidden_tags.append(tag)
                continue
            xkey = _xattr_key_from_tag(tag)
            try:
                if is_set:
                    vfs.setxattr(vfs_path, xkey, item.text or "", ident)
                else:
                    try:
                        vfs.removexattr(vfs_path, xkey, ident)
                    except VfsError as rm_err:
                        if rm_err.code != "ENODATA":
                            raise
                ok_tags.append(tag)
            except VfsError as err:
                raise_vfs_error(err)

    ms = ET.Element(_dav_tag("multistatus"))
    resp_el = ET.SubElement(ms, _dav_tag("response"))
    href_el = ET.SubElement(resp_el, _dav_tag("href"))
    href_el.text = _dav_href(request, str(st["path"]), is_dir=st["kind"] == "dir")

    if ok_tags:
        ps_ok = ET.SubElement(resp_el, _dav_tag("propstat"))
        p_ok = ET.SubElement(ps_ok, _dav_tag("prop"))
        for tag in ok_tags:
            ET.SubElement(p_ok, tag)
        s_ok = ET.SubElement(ps_ok, _dav_tag("status"))
        s_ok.text = "HTTP/1.1 200 OK"

    if forbidden_tags:
        ps_403 = ET.SubElement(resp_el, _dav_tag("propstat"))
        p_403 = ET.SubElement(ps_403, _dav_tag("prop"))
        for tag in forbidden_tags:
            ET.SubElement(p_403, tag)
        s_403 = ET.SubElement(ps_403, _dav_tag("status"))
        s_403.text = "HTTP/1.1 403 Forbidden"

    return _xml_response(ms, status_code=207)


async def _dav_copy(
    request: Request,
    ctx: ProviderContext,
    vfs: VfsEngine,
    vfs_path: str,
    ident: PosixIdentity,
) -> Response:
    dst_path = _parse_destination(request)
    if dst_path == vfs_path:
        raise EmulatorError(403, format_error_body(403, "EPERM", "Source and destination are identical."))

    overwrite_hdr = (request.headers.get("overwrite") or "T").strip().upper()
    if overwrite_hdr not in ("T", "F"):
        raise EmulatorError(400, format_error_body(400, "EINVAL", f"Invalid Overwrite '{overwrite_hdr}'."))
    overwrite = overwrite_hdr == "T"

    depth_hdr = (request.headers.get("depth") or "infinity").strip().lower()
    if depth_hdr not in ("0", "infinity"):
        raise EmulatorError(400, format_error_body(400, "EINVAL", f"Invalid Depth '{depth_hdr}'."))

    locked = _check_locks(request, ctx, dst_path, include_descendants=True)
    if locked is not None:
        return locked

    try:
        src_stat = vfs.stat(vfs_path, ident, follow_symlinks=True)
    except VfsError as err:
        raise_vfs_error(err)

    dst_parent = posixpath.dirname(dst_path)
    try:
        vfs.stat(dst_parent, ident, follow_symlinks=True)
    except VfsError as err:
        raise_vfs_error(err, status_override=409 if err.code == "ENOENT" else None)

    dst_exists = False
    try:
        vfs.lstat(dst_path, ident)
        dst_exists = True
    except VfsError as err:
        if err.code != "ENOENT":
            raise_vfs_error(err)

    if dst_exists and not overwrite:
        raise EmulatorError(412, format_error_body(412, "PreconditionFailed", "Destination already exists."))

    try:
        if dst_exists and overwrite:
            vfs.rm_tree(dst_path, ident)
        if src_stat["kind"] == "dir" and depth_hdr == "0":
            created = vfs.mkdir(dst_path, ident, mode=int(src_stat["mode"]))
            for k, v in (src_stat.get("xattrs") or {}).items():
                vfs.setxattr(dst_path, k, v, ident)
        else:
            created = vfs.copy(vfs_path, dst_path, ident, recursive=True, overwrite=True)
    except VfsError as err:
        if err.code in ("ENOSPC", "EDQUOT"):
            await emit_fs_event(
                ctx,
                "fs.quota_exceeded",
                {"path": dst_path, "code": err.code, "message": err.message},
                actor=ident.username,
            )
        raise_vfs_error(err)

    await emit_fs_event(ctx, "fs.created", {"path": created["path"], "stat": created}, actor=ident.username)
    return Response(content=b"", status_code=204 if dst_exists else 201)


async def _dav_move(
    request: Request,
    ctx: ProviderContext,
    vfs: VfsEngine,
    vfs_path: str,
    ident: PosixIdentity,
) -> Response:
    dst_path = _parse_destination(request)
    if dst_path == vfs_path:
        raise EmulatorError(403, format_error_body(403, "EPERM", "Source and destination are identical."))

    overwrite_hdr = (request.headers.get("overwrite") or "T").strip().upper()
    if overwrite_hdr not in ("T", "F"):
        raise EmulatorError(400, format_error_body(400, "EINVAL", f"Invalid Overwrite '{overwrite_hdr}'."))
    overwrite = overwrite_hdr == "T"

    src_locked = _check_locks(request, ctx, vfs_path, include_descendants=True)
    if src_locked is not None:
        return src_locked
    dst_locked = _check_locks(request, ctx, dst_path, include_descendants=True)
    if dst_locked is not None:
        return dst_locked

    try:
        vfs.lstat(vfs_path, ident)
    except VfsError as err:
        raise_vfs_error(err)

    dst_parent = posixpath.dirname(dst_path)
    try:
        vfs.stat(dst_parent, ident, follow_symlinks=True)
    except VfsError as err:
        raise_vfs_error(err, status_override=409 if err.code == "ENOENT" else None)

    dst_exists = False
    try:
        vfs.lstat(dst_path, ident)
        dst_exists = True
    except VfsError as err:
        if err.code != "ENOENT":
            raise_vfs_error(err)

    if dst_exists and not overwrite:
        raise EmulatorError(412, format_error_body(412, "PreconditionFailed", "Destination already exists."))

    try:
        if dst_exists and overwrite:
            vfs.rm_tree(dst_path, ident)
        moved = vfs.rename(vfs_path, dst_path, ident, replace=True, allow_cross_mount=True)
    except VfsError as err:
        raise_vfs_error(err)

    _remove_locks_under(ctx, vfs_path)
    await emit_fs_event(
        ctx,
        "fs.renamed",
        {"src": vfs_path, "dst": moved["path"], "path": moved["path"], "stat": moved},
        actor=ident.username,
    )
    return Response(content=b"", status_code=204 if dst_exists else 201)


async def _dav_lock(
    request: Request,
    ctx: ProviderContext,
    vfs: VfsEngine,
    vfs_path: str,
    ident: PosixIdentity,
) -> Response:
    body = await request.body()
    timeout_s = _parse_timeout(request.headers.get("timeout"))
    now = _now_ts(ctx)
    expires_at = (now + timeout_s) if timeout_s is not None else None

    # Lock refresh when body is empty and an existing lock token is provided in If header.
    if not body.strip():
        tokens = _submitted_lock_tokens(request)
        if not tokens:
            raise EmulatorError(400, format_error_body(400, "EINVAL", "LOCK requires XML body or If token."))
        _purge_expired_locks(ctx)
        coll = ctx.store.collection(DAV_LOCKS_COLLECTION)
        for tok in tokens:
            rec = coll.get(tok)
            if rec is not None and normpath(str(rec["path"])) == vfs_path:
                rec["expires_at"] = expires_at
                rec["timeout_seconds"] = timeout_s
                prop = ET.Element(_dav_tag("prop"))
                ld = ET.SubElement(prop, _dav_tag("lockdiscovery"))
                ld.append(_activelock_element(rec, ctx))
                return _xml_response(prop, status_code=200, headers={"Lock-Token": f"<{tok}>"})
        raise EmulatorError(412, format_error_body(412, "PreconditionFailed", "Lock token not found."))

    try:
        root_xml = ET.fromstring(body)
    except ET.ParseError as exc:
        raise EmulatorError(400, format_error_body(400, "EINVAL", f"Malformed LOCK XML: {exc}")) from exc

    scope = "exclusive"
    ls_el = root_xml.find(_dav_tag("lockscope"))
    if ls_el is not None and ls_el.find(_dav_tag("shared")) is not None:
        scope = "shared"

    owner_str = ident.username
    owner_el = root_xml.find(_dav_tag("owner"))
    if owner_el is not None:
        owner_text = "".join(owner_el.itertext()).strip()
        if owner_text:
            owner_str = owner_text

    depth_hdr = (request.headers.get("depth") or "infinity").strip().lower()
    if depth_hdr not in ("0", "infinity"):
        raise EmulatorError(400, format_error_body(400, "EINVAL", f"Invalid LOCK Depth '{depth_hdr}'."))

    # Check lock conflicts on target (and descendants when depth=infinity).
    existing_locks = _locks_covering(ctx, vfs_path, include_descendants=(depth_hdr == "infinity"))
    for ex in existing_locks:
        if scope == "exclusive" or ex.get("scope") == "exclusive":
            return _dav_error_response(423, "lock-token-submitted")

    # Ensure resource exists (RFC 4918 §7.3 creates an empty resource if unmapped) and mount is writable.
    created_new = False
    try:
        st = vfs.stat(vfs_path, ident, follow_symlinks=True)
        if st["readonly"]:
            raise VfsError("EROFS", f"Read-only file system at '{st['mount_target']}'.", path=vfs_path)
        if not ident.is_root and ident.uid != 0:
            mode = int(st["mode"]) & 0o777
            if ident.uid == int(st["uid"]):
                bits = (mode >> 6) & 7
            elif int(st["gid"]) in ident.groups:
                bits = (mode >> 3) & 7
            else:
                bits = mode & 7
            if (bits & 2) != 2:
                raise VfsError("EACCES", f"Permission denied for '{ident.username}'.", path=vfs_path)
    except VfsError as err:
        if err.code == "ENOENT":
            try:
                vfs.write_bytes(vfs_path, b"", ident, truncate=True, create=True, exclusive=True)
                created_new = True
            except VfsError as create_err:
                if create_err.code == "ENOENT":
                    raise_vfs_error(create_err, status_override=409)
                raise_vfs_error(create_err)
        else:
            raise_vfs_error(err)

    token = f"opaquelocktoken:{ctx.ids.guid()}"
    lock_record: dict[str, Any] = {
        "id": token,
        "token": token,
        "path": vfs_path,
        "scope": scope,
        "type": "write",
        "depth": depth_hdr,
        "owner": owner_str,
        "owner_uid": ident.uid,
        "owner_username": ident.username,
        "timeout_seconds": timeout_s,
        "created_at": now,
        "expires_at": expires_at,
    }
    ctx.store.collection(DAV_LOCKS_COLLECTION).put(lock_record)

    prop = ET.Element(_dav_tag("prop"))
    ld = ET.SubElement(prop, _dav_tag("lockdiscovery"))
    ld.append(_activelock_element(lock_record, ctx))
    return _xml_response(
        prop,
        status_code=201 if created_new else 200,
        headers={"Lock-Token": f"<{token}>"},
    )


async def _dav_unlock(
    request: Request,
    ctx: ProviderContext,
    vfs_path: str,
    ident: PosixIdentity,
) -> Response:
    raw_hdr = (request.headers.get("lock-token") or "").strip()
    if not raw_hdr:
        raise EmulatorError(400, format_error_body(400, "EINVAL", "Missing Lock-Token header."))
    token = raw_hdr.strip("<>").strip()
    _purge_expired_locks(ctx)
    coll = ctx.store.collection(DAV_LOCKS_COLLECTION)
    rec = coll.get(token)
    if rec is None or normpath(str(rec["path"])) != vfs_path:
        return _dav_error_response(409, "lock-token-matches-request-uri")
    if not ident.is_root and int(rec["owner_uid"]) != ident.uid:
        raise EmulatorError(
            403, format_error_body(403, "EPERM", "Only the lock owner or root may unlock this resource.")
        )
    coll.delete(token)
    return Response(content=b"", status_code=204)
