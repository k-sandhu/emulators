"""Native MCP server specifications for Supply Chain, Logistics & Storage providers.

Covers 9 providers:
- ``filesystem`` (official-matched ``@modelcontextprotocol/server-filesystem`` + mount extensions)
- ``s3`` (official-matched AWS S3 MCP tools signed with genuine SigV4)
- ``sftp`` (custom-full SFTPGo Admin & WebClient API)
- ``shipbob`` (custom-full ShipBob WMS & Inventory API v1.0/v2.0)
- ``cin7`` (custom-full Cin7 Core / DEAR External API v2)
- ``onfleet`` (custom-full Onfleet Dispatch & Routing API v2)
- ``samsara`` (custom-full Samsara Fleet & Telematics API)
- ``project44`` (custom-full Project44 Multimodal Visibility API v4)
- ``easypost`` (custom-full EasyPost Parcel Tracking API v2)
"""

from __future__ import annotations

import base64
import difflib
import fnmatch
import json
import xml.etree.ElementTree as ET
from datetime import timedelta
from typing import Any
from urllib.parse import quote, urlencode

from emulators.core.clock import isoformat_z
from emulators.mcp.protocol import (
    McpCallContext,
    McpPrompt,
    McpPromptArgument,
    McpResource,
    McpServerSpec,
    McpTool,
)
from emulators.mcp.servers._tools import tool
from emulators.providers.s3.auth import primary_credentials
from emulators.providers.s3.sigv4 import presign_url as sigv4_presign_url
from emulators.providers.s3.sigv4 import sign_v4

SERVER_VERSION = "1.0.0"


def _schema(
    properties: dict[str, Any] | None = None,
    required: list[str] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {"type": "object", "properties": properties or {}}
    if required:
        out["required"] = required
    return out


def _csv_param(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        parts = [str(v).strip() for v in value if str(v).strip()]
        return ",".join(parts) if parts else None
    text = str(value).strip()
    return text or None


def _prompt_msg(text: str) -> list[dict[str, Any]]:
    return [{"role": "user", "content": {"type": "text", "text": text}}]


def _json_resource(data: Any) -> str:
    return json.dumps(data, indent=2, default=str, ensure_ascii=False)


# =============================================================================
# 1. FILESYSTEM (@modelcontextprotocol/server-filesystem + mount extensions)
# =============================================================================


def _fs_file_path(path: str) -> str:
    clean = path.lstrip("/")
    return f"/v1/files/{quote(clean, safe='/')}"


def _fs_convert_tree(node: dict[str, Any]) -> dict[str, Any]:
    is_dir = node.get("kind") == "dir"
    entry: dict[str, Any] = {
        "name": node.get("name", ""),
        "type": "directory" if is_dir else "file",
    }
    if is_dir and "children" in node:
        entry["children"] = [_fs_convert_tree(c) for c in node.get("children") or []]
    return entry


async def _fs_read_file(call: McpCallContext, args: dict[str, Any]) -> str:
    path = str(args["path"])
    resp = await call.request("GET", _fs_file_path(path), use_bearer=True)
    if resp.status_code >= 400:
        raise RuntimeError(f"HTTP {resp.status_code} reading '{path}': {resp.text[:400]}")
    text = resp.content.decode("utf-8", errors="replace")
    head = args.get("head")
    tail = args.get("tail")
    if head is not None and tail is not None:
        raise ValueError("Cannot specify both 'head' and 'tail'.")
    if head is not None:
        lines = text.splitlines()
        return "\n".join(lines[: int(head)])
    if tail is not None:
        lines = text.splitlines()
        n = int(tail)
        return "\n".join(lines[-n:] if n > 0 else [])
    return text


async def _fs_read_multiple_files(call: McpCallContext, args: dict[str, Any]) -> str:
    paths = args["paths"]
    if not isinstance(paths, list):
        raise ValueError("'paths' must be a list of file paths.")
    sections: list[str] = []
    for raw_path in paths:
        path = str(raw_path)
        resp = await call.request("GET", _fs_file_path(path), use_bearer=True)
        if resp.status_code >= 400:
            sections.append(f"{path}: Error - HTTP {resp.status_code}: {resp.text[:200]}")
        else:
            content = resp.content.decode("utf-8", errors="replace")
            sections.append(f"{path}:\n{content}")
    return "\n---\n".join(sections)


async def _fs_write_file(call: McpCallContext, args: dict[str, Any]) -> dict[str, Any]:
    path = str(args["path"])
    content = str(args["content"]).encode("utf-8")
    return await call.api_json("PUT", _fs_file_path(path), content=content, use_bearer=True)


async def _fs_edit_file(call: McpCallContext, args: dict[str, Any]) -> str:
    path = str(args["path"])
    edits = args["edits"]
    dry_run = bool(args.get("dryRun", False))
    if not isinstance(edits, list) or not edits:
        raise ValueError("'edits' must be a non-empty list of {oldText, newText} objects.")

    resp = await call.request("GET", _fs_file_path(path), use_bearer=True)
    if resp.status_code >= 400:
        raise RuntimeError(f"HTTP {resp.status_code} reading '{path}': {resp.text[:400]}")
    original = resp.content.decode("utf-8", errors="replace")
    updated = original

    for edit in edits:
        old_text = str(edit["oldText"])
        new_text = str(edit["newText"])
        if old_text in updated:
            updated = updated.replace(old_text, new_text, 1)
            continue
        # Line-trimmed fallback matching @modelcontextprotocol/server-filesystem behavior.
        old_lines = old_text.splitlines()
        cur_lines = updated.splitlines()
        matched_idx: int | None = None
        for idx in range(len(cur_lines) - len(old_lines) + 1):
            window = cur_lines[idx : idx + len(old_lines)]
            if all(a.strip() == b.strip() for a, b in zip(window, old_lines, strict=True)):
                matched_idx = idx
                break
        if matched_idx is None:
            raise RuntimeError(f"Could not find exact match for edit target in '{path}': {old_text!r}")
        replacement_lines = new_text.splitlines()
        cur_lines[matched_idx : matched_idx + len(old_lines)] = replacement_lines
        updated = "\n".join(cur_lines) + ("\n" if original.endswith("\n") else "")

    diff_lines = list(
        difflib.unified_diff(
            original.splitlines(keepends=True),
            updated.splitlines(keepends=True),
            fromfile=f"a{path if path.startswith('/') else '/' + path}",
            tofile=f"b{path if path.startswith('/') else '/' + path}",
        )
    )
    diff_text = "".join(diff_lines) or "(no changes)"
    if not dry_run:
        await call.api_json(
            "PUT",
            _fs_file_path(path),
            content=updated.encode("utf-8"),
            use_bearer=True,
        )
    return diff_text


async def _fs_create_directory(call: McpCallContext, args: dict[str, Any]) -> dict[str, Any]:
    path = str(args["path"])
    resp = await call.request(
        "POST",
        "/v1/mkdir",
        json_body={"path": path, "parents": True},
        use_bearer=True,
    )
    if resp.status_code == 409:
        st = await call.api_json("GET", "/v1/stat", params={"path": path}, use_bearer=True)
        if st.get("kind") == "dir":
            return st
    if resp.status_code >= 400:
        raise RuntimeError(f"HTTP {resp.status_code} on POST /v1/mkdir: {resp.text[:400]}")
    return resp.json()


async def _fs_list_directory(call: McpCallContext, args: dict[str, Any]) -> str:
    path = str(args["path"])
    data = await call.api_json("GET", "/v1/ls", params={"path": path, "limit": 1000}, use_bearer=True)
    lines: list[str] = []
    for entry in data.get("entries", []):
        prefix = "[DIR]" if entry.get("kind") == "dir" else "[FILE]"
        lines.append(f"{prefix} {entry.get('name', '')}")
    return "\n".join(lines)


async def _fs_directory_tree(call: McpCallContext, args: dict[str, Any]) -> dict[str, Any]:
    path = str(args["path"])
    depth = int(args.get("depth", 5))
    raw = await call.api_json("GET", "/v1/tree", params={"path": path, "depth": depth}, use_bearer=True)
    return _fs_convert_tree(raw)


async def _fs_move_file(call: McpCallContext, args: dict[str, Any]) -> dict[str, Any]:
    return await call.api_json(
        "POST",
        "/v1/rename",
        json_body={
            "src": str(args["source"]),
            "dst": str(args["destination"]),
            "replace": True,
            "allow_cross_mount": True,
        },
        use_bearer=True,
    )


async def _fs_search_files(call: McpCallContext, args: dict[str, Any]) -> list[str]:
    path = str(args["path"])
    raw_pattern = str(args["pattern"])
    glob_pattern = raw_pattern if any(ch in raw_pattern for ch in "*?[") else f"*{raw_pattern}*"
    excludes = [str(p) for p in (args.get("excludePatterns") or [])]
    data = await call.api_json(
        "GET",
        "/v1/search",
        params={"path": path, "pattern": glob_pattern, "limit": 1000},
        use_bearer=True,
    )
    matches: list[str] = []
    for item in data.get("results", []):
        item_path = str(item.get("path", ""))
        item_name = str(item.get("name", ""))
        if any(fnmatch.fnmatch(item_path, ex) or fnmatch.fnmatch(item_name, ex) for ex in excludes):
            continue
        matches.append(item_path)
    return matches


async def _fs_get_file_info(call: McpCallContext, args: dict[str, Any]) -> dict[str, Any]:
    st = await call.api_json("GET", "/v1/stat", params={"path": str(args["path"])}, use_bearer=True)
    return {
        "path": st.get("path"),
        "name": st.get("name"),
        "size": st.get("size"),
        "created": st.get("ctime"),
        "modified": st.get("mtime"),
        "accessed": st.get("atime"),
        "isDirectory": st.get("kind") == "dir",
        "isFile": st.get("kind") == "file",
        "permissions": st.get("mode_str"),
        "mode": st.get("mode"),
        "uid": st.get("uid"),
        "gid": st.get("gid"),
        "owner": st.get("owner"),
        "group": st.get("group"),
        "mount_id": st.get("mount_id"),
        "readonly": st.get("readonly"),
        "etag": st.get("etag"),
        "mime_type": st.get("mime_type"),
    }


async def _fs_list_allowed_directories(call: McpCallContext, _args: dict[str, Any]) -> dict[str, Any]:
    data = await call.api_json("GET", "/v1/mounts", use_bearer=True)
    targets = sorted({str(m["target"]) for m in data.get("mounts", []) if m.get("target")})
    return {"allowedDirectories": targets}


async def _fs_list_mounts(call: McpCallContext, _args: dict[str, Any]) -> dict[str, Any]:
    return await call.api_json("GET", "/v1/mounts", use_bearer=True)


async def _fs_mount_volume(call: McpCallContext, args: dict[str, Any]) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "target": str(args["target"]),
        "fstype": str(args.get("fstype", "memfs")),
        "create_target": bool(args.get("create_target", True)),
    }
    for key in ("source", "readonly", "noexec", "nosuid", "quota_bytes", "quota_inodes", "subroot"):
        if args.get(key) is not None:
            payload[key] = args[key]
    return await call.api_json("POST", "/v1/mounts", json_body=payload, use_bearer=True)


async def _fs_unmount_volume(call: McpCallContext, args: dict[str, Any]) -> dict[str, Any]:
    mount_ref = str(args["mount_id"])
    force = bool(args.get("force", False))
    mount_id = mount_ref
    if mount_ref.startswith("/"):
        mounts = await call.api_json("GET", "/v1/mounts", use_bearer=True)
        for m in mounts.get("mounts", []):
            if m.get("target") == mount_ref:
                mount_id = str(m["id"])
                break
    return await call.api_json(
        "DELETE",
        f"/v1/mounts/{quote(mount_id, safe='')}",
        params={"force": str(force).lower()},
        use_bearer=True,
    )


async def _fs_disk_usage(call: McpCallContext, args: dict[str, Any]) -> dict[str, Any]:
    params = {"path": str(args["path"])} if args.get("path") else None
    return await call.api_json("GET", "/v1/df", params=params, use_bearer=True)


async def _fs_mounts_resource(call: McpCallContext) -> str:
    data = await call.api_json("GET", "/v1/mounts", use_bearer=True)
    return _json_resource(data)


FILESYSTEM_SPEC = McpServerSpec(
    provider="filesystem",
    server_name="filesystem-mcp",
    server_version=SERVER_VERSION,
    matches_official=True,
    official_status="official-matched",
    official_reference=(
        "https://github.com/modelcontextprotocol/servers/tree/main/src/filesystem "
        "(@modelcontextprotocol/server-filesystem)"
    ),
    official_notes=(
        "Implements all 11 official @modelcontextprotocol/server-filesystem tools "
        "(read_file, read_multiple_files, write_file, edit_file, create_directory, "
        "list_directory, directory_tree, move_file, search_files, get_file_info, "
        "list_allowed_directories) with matching names, input schemas, and behavior, "
        "plus 4 virtual POSIX mount-management extensions (list_mounts, mount_volume, "
        "unmount_volume, disk_usage) backed by the /v1 REST API."
    ),
    instructions=(
        "Virtual POSIX filesystem MCP server for Halcyon Advisory Group. Supports all "
        "official @modelcontextprotocol/server-filesystem tools plus mount/quota extensions."
    ),
    tools=[
        McpTool(
            name="read_file",
            description="Read the complete contents of a file from the virtual POSIX filesystem.",
            input_schema=_schema(
                {
                    "path": {"type": "string", "description": "Absolute POSIX path to read."},
                    "head": {"type": "integer", "description": "Optional: return only first N lines."},
                    "tail": {"type": "integer", "description": "Optional: return only last N lines."},
                },
                required=["path"],
            ),
            handler=_fs_read_file,
        ),
        McpTool(
            name="read_multiple_files",
            description="Read multiple files simultaneously and return each file's contents.",
            input_schema=_schema(
                {
                    "paths": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "List of file paths to read.",
                    }
                },
                required=["paths"],
            ),
            handler=_fs_read_multiple_files,
        ),
        McpTool(
            name="write_file",
            description="Create a new file or overwrite an existing file with UTF-8 content.",
            input_schema=_schema(
                {
                    "path": {"type": "string", "description": "Absolute POSIX destination path."},
                    "content": {"type": "string", "description": "Text content to write."},
                },
                required=["path", "content"],
            ),
            handler=_fs_write_file,
        ),
        McpTool(
            name="edit_file",
            description="Apply selective text edits to a file and return a unified diff.",
            input_schema=_schema(
                {
                    "path": {"type": "string", "description": "Absolute POSIX path to edit."},
                    "edits": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "oldText": {"type": "string"},
                                "newText": {"type": "string"},
                            },
                            "required": ["oldText", "newText"],
                        },
                        "description": "Ordered list of {oldText, newText} replacements.",
                    },
                    "dryRun": {
                        "type": "boolean",
                        "description": "Preview unified diff without writing changes.",
                    },
                },
                required=["path", "edits"],
            ),
            handler=_fs_edit_file,
        ),
        McpTool(
            name="create_directory",
            description="Create a directory (and missing parent directories).",
            input_schema=_schema(
                {"path": {"type": "string", "description": "Directory path to create."}},
                required=["path"],
            ),
            handler=_fs_create_directory,
        ),
        McpTool(
            name="list_directory",
            description="List files and subdirectories in a directory with [FILE]/[DIR] prefixes.",
            input_schema=_schema(
                {"path": {"type": "string", "description": "Directory path to list."}},
                required=["path"],
            ),
            handler=_fs_list_directory,
        ),
        McpTool(
            name="directory_tree",
            description="Return a recursive JSON tree of files and directories.",
            input_schema=_schema(
                {
                    "path": {"type": "string", "description": "Root directory path."},
                    "depth": {"type": "integer", "description": "Maximum traversal depth (default 5)."},
                },
                required=["path"],
            ),
            handler=_fs_directory_tree,
        ),
        McpTool(
            name="move_file",
            description="Move or rename a file or directory.",
            input_schema=_schema(
                {
                    "source": {"type": "string", "description": "Source POSIX path."},
                    "destination": {"type": "string", "description": "Destination POSIX path."},
                },
                required=["source", "destination"],
            ),
            handler=_fs_move_file,
        ),
        McpTool(
            name="search_files",
            description="Recursively search for files matching a glob or substring pattern.",
            input_schema=_schema(
                {
                    "path": {"type": "string", "description": "Root directory to search."},
                    "pattern": {"type": "string", "description": "Filename pattern or substring."},
                    "excludePatterns": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional glob patterns to exclude.",
                    },
                },
                required=["path", "pattern"],
            ),
            handler=_fs_search_files,
        ),
        McpTool(
            name="get_file_info",
            description="Retrieve detailed POSIX metadata for a file or directory.",
            input_schema=_schema(
                {"path": {"type": "string", "description": "Absolute POSIX path."}},
                required=["path"],
            ),
            handler=_fs_get_file_info,
        ),
        McpTool(
            name="list_allowed_directories",
            description="List the mounted root directories accessible to this server.",
            input_schema=_schema(),
            handler=_fs_list_allowed_directories,
        ),
        McpTool(
            name="list_mounts",
            description="Extension: list all active VFS mounts with statvfs usage summaries.",
            input_schema=_schema(),
            handler=_fs_list_mounts,
        ),
        McpTool(
            name="mount_volume",
            description="Extension: mount a memfs, tmpfs, worldfs, bind, or overlay volume (admin).",
            input_schema=_schema(
                {
                    "target": {"type": "string", "description": "Target mountpoint path."},
                    "fstype": {"type": "string", "description": "Filesystem type (default memfs)."},
                    "source": {"type": "string", "description": "Optional backing source volume or path."},
                    "readonly": {"type": "boolean", "description": "Mount read-only."},
                    "quota_bytes": {"type": "integer", "description": "Optional byte quota."},
                    "quota_inodes": {"type": "integer", "description": "Optional inode quota."},
                    "create_target": {"type": "boolean", "description": "Create target dir if missing."},
                },
                required=["target"],
            ),
            handler=_fs_mount_volume,
        ),
        McpTool(
            name="unmount_volume",
            description="Extension: unmount an active mount by mount_id or mountpoint path (admin).",
            input_schema=_schema(
                {
                    "mount_id": {"type": "string", "description": "Mount ID or mountpoint path."},
                    "force": {"type": "boolean", "description": "Force unmount child mounts."},
                },
                required=["mount_id"],
            ),
            handler=_fs_unmount_volume,
        ),
        McpTool(
            name="disk_usage",
            description="Extension: report statvfs disk/inode usage for all mounts or one path.",
            input_schema=_schema({"path": {"type": "string", "description": "Optional path to inspect."}}),
            handler=_fs_disk_usage,
        ),
    ],
    resources=[
        McpResource(
            uri="filesystem://mounts",
            name="Active VFS mounts",
            description="Current virtual POSIX mount table with statvfs summaries.",
            mime_type="application/json",
            reader=_fs_mounts_resource,
        )
    ],
    prompts=[
        McpPrompt(
            name="inspect_directory",
            description="Inspect a directory tree, permissions, and disk quota usage.",
            arguments=[
                McpPromptArgument(name="path", description="Directory path to inspect.", required=False)
            ],
            renderer=lambda _c, a: _prompt_msg(
                f"Inspect '{a.get('path', '/')}' using list_directory, directory_tree, and disk_usage. "
                "Summarize key files, permissions, and available quota."
            ),
        )
    ],
)


# =============================================================================
# 2. S3 (AWS S3 MCP Server — genuine SigV4 signing)
# =============================================================================


def _xml_strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _xml_child_text(elem: ET.Element, name: str) -> str | None:
    for child in elem:
        if _xml_strip_ns(child.tag) == name:
            return child.text or ""
    return None


def _s3_encode_key(key: str) -> str:
    return quote(key.lstrip("/"), safe="/")


async def _s3_signed_request(
    call: McpCallContext,
    method: str,
    path: str,
    *,
    query: dict[str, Any] | None = None,
    extra_headers: dict[str, str] | None = None,
    body: bytes = b"",
    region: str = "us-east-1",
) -> Any:
    ak, sk = primary_credentials(call.ctx)
    clean_pairs: list[tuple[str, str]] = []
    for k, v in (query or {}).items():
        if v is None:
            continue
        clean_pairs.append((str(k), str(v)))
    qs = urlencode(clean_pairs) if clean_pairs else ""
    rel = f"{path}?{qs}" if qs else path
    full_url = call.url(rel)
    signed = sign_v4(
        method.upper(),
        full_url,
        access_key_id=ak,
        secret_access_key=sk,
        region=region,
        headers=extra_headers,
        body=body,
        amz_date=call.ctx.clock.now(),
    )
    cli = await call.client()
    resp = await cli.request(method.upper(), full_url, headers=signed, content=body)
    if resp.status_code >= 400:
        raise RuntimeError(f"S3 HTTP {resp.status_code} on {method.upper()} {rel}: {resp.text[:500]}")
    return resp


async def _s3_list_buckets(call: McpCallContext, _args: dict[str, Any]) -> dict[str, Any]:
    resp = await _s3_signed_request(call, "GET", "/")
    root = ET.fromstring(resp.text)
    owner_name: str | None = None
    buckets: list[dict[str, Any]] = []
    for child in root:
        tag = _xml_strip_ns(child.tag)
        if tag == "Owner":
            owner_name = _xml_child_text(child, "DisplayName")
        elif tag == "Buckets":
            for b in child:
                if _xml_strip_ns(b.tag) == "Bucket":
                    buckets.append(
                        {
                            "name": _xml_child_text(b, "Name"),
                            "creation_date": _xml_child_text(b, "CreationDate"),
                        }
                    )
    return {"owner": owner_name, "buckets": buckets}


async def _s3_create_bucket(call: McpCallContext, args: dict[str, Any]) -> dict[str, Any]:
    bucket = str(args["bucket"]).strip()
    region = str(args.get("region") or "us-east-1")
    body = b""
    headers: dict[str, str] = {}
    if region != "us-east-1":
        body = (
            '<CreateBucketConfiguration xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
            f"<LocationConstraint>{region}</LocationConstraint>"
            "</CreateBucketConfiguration>"
        ).encode()
        headers["Content-Type"] = "application/xml"
    resp = await _s3_signed_request(
        call, "PUT", f"/{quote(bucket, safe='')}", extra_headers=headers, body=body
    )
    return {
        "bucket": bucket,
        "region": region,
        "location": resp.headers.get("location", f"/{bucket}"),
        "request_id": resp.headers.get("x-amz-request-id"),
    }


async def _s3_list_objects(call: McpCallContext, args: dict[str, Any]) -> dict[str, Any]:
    bucket = str(args["bucket"]).strip()
    query: dict[str, Any] = {"list-type": "2"}
    if args.get("prefix") is not None:
        query["prefix"] = str(args["prefix"])
    if args.get("delimiter") is not None:
        query["delimiter"] = str(args["delimiter"])
    if args.get("max_keys") is not None:
        query["max-keys"] = int(args["max_keys"])
    if args.get("continuation_token"):
        query["continuation-token"] = str(args["continuation_token"])
    if args.get("start_after"):
        query["start-after"] = str(args["start_after"])

    resp = await _s3_signed_request(call, "GET", f"/{quote(bucket, safe='')}", query=query)
    root = ET.fromstring(resp.text)
    contents: list[dict[str, Any]] = []
    common_prefixes: list[str] = []
    for child in root:
        tag = _xml_strip_ns(child.tag)
        if tag == "Contents":
            size_raw = _xml_child_text(child, "Size")
            contents.append(
                {
                    "key": _xml_child_text(child, "Key"),
                    "last_modified": _xml_child_text(child, "LastModified"),
                    "etag": _xml_child_text(child, "ETag"),
                    "size": int(size_raw) if size_raw and size_raw.isdigit() else 0,
                    "storage_class": _xml_child_text(child, "StorageClass"),
                }
            )
        elif tag == "CommonPrefixes":
            pref = _xml_child_text(child, "Prefix")
            if pref is not None:
                common_prefixes.append(pref)
    return {
        "bucket": _xml_child_text(root, "Name") or bucket,
        "prefix": _xml_child_text(root, "Prefix") or "",
        "is_truncated": (_xml_child_text(root, "IsTruncated") or "").lower() == "true",
        "key_count": len(contents),
        "next_continuation_token": _xml_child_text(root, "NextContinuationToken"),
        "contents": contents,
        "common_prefixes": common_prefixes,
    }


async def _s3_get_object(call: McpCallContext, args: dict[str, Any]) -> dict[str, Any]:
    bucket = str(args["bucket"]).strip()
    key = str(args["key"]).lstrip("/")
    query = {"versionId": str(args["version_id"])} if args.get("version_id") else None
    headers = {"Range": str(args["range"])} if args.get("range") else None
    resp = await _s3_signed_request(
        call,
        "GET",
        f"/{quote(bucket, safe='')}/{_s3_encode_key(key)}",
        query=query,
        extra_headers=headers,
    )
    meta = {k[11:]: v for k, v in resp.headers.items() if k.lower().startswith("x-amz-meta-")}
    encoding = str(args.get("encoding") or "utf-8").lower()
    out: dict[str, Any] = {
        "bucket": bucket,
        "key": key,
        "content_type": resp.headers.get("content-type"),
        "content_length": len(resp.content),
        "etag": resp.headers.get("etag"),
        "version_id": resp.headers.get("x-amz-version-id"),
        "last_modified": resp.headers.get("last-modified"),
        "metadata": meta,
    }
    if encoding == "base64":
        out["content_base64"] = base64.b64encode(resp.content).decode("ascii")
    else:
        try:
            out["content"] = resp.content.decode("utf-8")
        except UnicodeDecodeError:
            out["content_base64"] = base64.b64encode(resp.content).decode("ascii")
    return out


async def _s3_put_object(call: McpCallContext, args: dict[str, Any]) -> dict[str, Any]:
    bucket = str(args["bucket"]).strip()
    key = str(args["key"]).lstrip("/")
    if args.get("content_base64") is not None:
        raw_bytes = base64.b64decode(str(args["content_base64"]))
        default_ct = "application/octet-stream"
    else:
        raw_bytes = str(args.get("content", "")).encode("utf-8")
        default_ct = "text/plain; charset=utf-8"

    headers: dict[str, str] = {"Content-Type": str(args.get("content_type") or default_ct)}
    for mk, mv in (args.get("metadata") or {}).items():
        headers[f"x-amz-meta-{str(mk).lower()}"] = str(mv)
    if args.get("tags"):
        headers["x-amz-tagging"] = urlencode([(str(k), str(v)) for k, v in args["tags"].items()])

    resp = await _s3_signed_request(
        call,
        "PUT",
        f"/{quote(bucket, safe='')}/{_s3_encode_key(key)}",
        extra_headers=headers,
        body=raw_bytes,
    )
    return {
        "bucket": bucket,
        "key": key,
        "size": len(raw_bytes),
        "etag": resp.headers.get("etag"),
        "version_id": resp.headers.get("x-amz-version-id"),
    }


async def _s3_delete_object(call: McpCallContext, args: dict[str, Any]) -> dict[str, Any]:
    bucket = str(args["bucket"]).strip()
    key = str(args["key"]).lstrip("/")
    query = {"versionId": str(args["version_id"])} if args.get("version_id") else None
    resp = await _s3_signed_request(
        call,
        "DELETE",
        f"/{quote(bucket, safe='')}/{_s3_encode_key(key)}",
        query=query,
    )
    return {
        "deleted": True,
        "bucket": bucket,
        "key": key,
        "version_id": resp.headers.get("x-amz-version-id"),
        "delete_marker": resp.headers.get("x-amz-delete-marker") == "true",
    }


async def _s3_copy_object(call: McpCallContext, args: dict[str, Any]) -> dict[str, Any]:
    src_bucket = str(args["source_bucket"]).strip()
    src_key = str(args["source_key"]).lstrip("/")
    dst_bucket = str(args["destination_bucket"]).strip()
    dst_key = str(args["destination_key"]).lstrip("/")
    copy_source = f"/{quote(src_bucket, safe='')}/{_s3_encode_key(src_key)}"
    if args.get("source_version_id"):
        copy_source += f"?versionId={quote(str(args['source_version_id']), safe='')}"
    resp = await _s3_signed_request(
        call,
        "PUT",
        f"/{quote(dst_bucket, safe='')}/{_s3_encode_key(dst_key)}",
        extra_headers={"x-amz-copy-source": copy_source},
    )
    root = ET.fromstring(resp.text)
    return {
        "source_bucket": src_bucket,
        "source_key": src_key,
        "destination_bucket": dst_bucket,
        "destination_key": dst_key,
        "etag": _xml_child_text(root, "ETag"),
        "last_modified": _xml_child_text(root, "LastModified"),
        "version_id": resp.headers.get("x-amz-version-id"),
    }


async def _s3_head_object(call: McpCallContext, args: dict[str, Any]) -> dict[str, Any]:
    bucket = str(args["bucket"]).strip()
    key = str(args["key"]).lstrip("/")
    query = {"versionId": str(args["version_id"])} if args.get("version_id") else None
    resp = await _s3_signed_request(
        call,
        "HEAD",
        f"/{quote(bucket, safe='')}/{_s3_encode_key(key)}",
        query=query,
    )
    meta = {k[11:]: v for k, v in resp.headers.items() if k.lower().startswith("x-amz-meta-")}
    cl_raw = resp.headers.get("content-length")
    return {
        "bucket": bucket,
        "key": key,
        "content_type": resp.headers.get("content-type"),
        "content_length": int(cl_raw) if cl_raw and cl_raw.isdigit() else 0,
        "etag": resp.headers.get("etag"),
        "last_modified": resp.headers.get("last-modified"),
        "version_id": resp.headers.get("x-amz-version-id"),
        "tagging_count": int(resp.headers["x-amz-tagging-count"])
        if resp.headers.get("x-amz-tagging-count", "").isdigit()
        else 0,
        "metadata": meta,
    }


async def _s3_list_object_versions(call: McpCallContext, args: dict[str, Any]) -> dict[str, Any]:
    bucket = str(args["bucket"]).strip()
    query: dict[str, Any] = {"versions": ""}
    if args.get("prefix") is not None:
        query["prefix"] = str(args["prefix"])
    if args.get("delimiter") is not None:
        query["delimiter"] = str(args["delimiter"])
    if args.get("max_keys") is not None:
        query["max-keys"] = int(args["max_keys"])

    resp = await _s3_signed_request(call, "GET", f"/{quote(bucket, safe='')}", query=query)
    root = ET.fromstring(resp.text)
    versions: list[dict[str, Any]] = []
    delete_markers: list[dict[str, Any]] = []
    common_prefixes: list[str] = []
    for child in root:
        tag = _xml_strip_ns(child.tag)
        if tag == "Version":
            size_raw = _xml_child_text(child, "Size")
            versions.append(
                {
                    "key": _xml_child_text(child, "Key"),
                    "version_id": _xml_child_text(child, "VersionId"),
                    "is_latest": (_xml_child_text(child, "IsLatest") or "").lower() == "true",
                    "last_modified": _xml_child_text(child, "LastModified"),
                    "etag": _xml_child_text(child, "ETag"),
                    "size": int(size_raw) if size_raw and size_raw.isdigit() else 0,
                }
            )
        elif tag == "DeleteMarker":
            delete_markers.append(
                {
                    "key": _xml_child_text(child, "Key"),
                    "version_id": _xml_child_text(child, "VersionId"),
                    "is_latest": (_xml_child_text(child, "IsLatest") or "").lower() == "true",
                    "last_modified": _xml_child_text(child, "LastModified"),
                }
            )
        elif tag == "CommonPrefixes":
            pref = _xml_child_text(child, "Prefix")
            if pref is not None:
                common_prefixes.append(pref)
    return {
        "bucket": bucket,
        "prefix": _xml_child_text(root, "Prefix") or "",
        "is_truncated": (_xml_child_text(root, "IsTruncated") or "").lower() == "true",
        "versions": versions,
        "delete_markers": delete_markers,
        "common_prefixes": common_prefixes,
    }


async def _s3_presign_url(call: McpCallContext, args: dict[str, Any]) -> dict[str, Any]:
    bucket = str(args["bucket"]).strip()
    key = str(args["key"]).lstrip("/")
    method = str(args.get("method") or "GET").upper()
    expires = int(args.get("expires", 3600))
    virtual_hosted = bool(args.get("virtual_hosted", False))
    region = str(args.get("region") or "us-east-1")
    ak, sk = primary_credentials(call.ctx)

    if virtual_hosted and not call.remote_base_url:
        target_url = f"https://{bucket}.s3.amazonaws.com/{_s3_encode_key(key)}"
    else:
        target_url = call.url(f"/{quote(bucket, safe='')}/{_s3_encode_key(key)}")

    now = call.ctx.clock.now()
    url = sigv4_presign_url(
        method,
        target_url,
        access_key_id=ak,
        secret_access_key=sk,
        expires=expires,
        region=region,
        amz_date=now,
    )
    return {
        "url": url,
        "method": method,
        "bucket": bucket,
        "key": key,
        "expires": expires,
        "expires_at": isoformat_z(now + timedelta(seconds=expires)),
    }


async def _s3_buckets_resource(call: McpCallContext) -> str:
    return _json_resource(await _s3_list_buckets(call, {}))


S3_SPEC = McpServerSpec(
    provider="s3",
    server_name="aws-s3-mcp",
    server_version=SERVER_VERSION,
    matches_official=True,
    official_status="official-matched",
    official_reference="AWS S3 MCP Server (awslabs/mcp S3 tools)",
    official_notes=(
        "Matches AWS S3 MCP server tool semantics (list_buckets, create_bucket, list_objects, "
        "get_object, put_object, delete_object, copy_object, head_object, list_object_versions, "
        "presign_url) backed by real AWS4-HMAC-SHA256 SigV4 signing against the emulated S3 XML API."
    ),
    instructions=(
        "Amazon S3 / MinIO MCP server using genuine SigV4 authentication against the Halcyon "
        "S3 object storage buckets."
    ),
    tools=[
        McpTool(
            name="list_buckets",
            description="List all S3 buckets owned by the account.",
            input_schema=_schema(),
            handler=_s3_list_buckets,
        ),
        McpTool(
            name="create_bucket",
            description="Create a new S3 bucket.",
            input_schema=_schema(
                {
                    "bucket": {"type": "string", "description": "DNS-compliant bucket name."},
                    "region": {"type": "string", "description": "AWS region (default us-east-1)."},
                },
                required=["bucket"],
            ),
            handler=_s3_create_bucket,
        ),
        McpTool(
            name="list_objects",
            description="List objects in an S3 bucket using ListObjectsV2.",
            input_schema=_schema(
                {
                    "bucket": {"type": "string", "description": "Target bucket name."},
                    "prefix": {"type": "string", "description": "Optional key prefix filter."},
                    "delimiter": {"type": "string", "description": "Optional grouping delimiter (e.g. '/')."},
                    "max_keys": {"type": "integer", "description": "Maximum keys to return (1-1000)."},
                    "continuation_token": {"type": "string", "description": "Pagination continuation token."},
                    "start_after": {"type": "string", "description": "Start listing after this key."},
                },
                required=["bucket"],
            ),
            handler=_s3_list_objects,
        ),
        McpTool(
            name="get_object",
            description="Download an object and its metadata from S3.",
            input_schema=_schema(
                {
                    "bucket": {"type": "string", "description": "Bucket name."},
                    "key": {"type": "string", "description": "Object key."},
                    "version_id": {"type": "string", "description": "Optional object version ID."},
                    "range": {"type": "string", "description": "Optional HTTP byte range (e.g. bytes=0-99)."},
                    "encoding": {
                        "type": "string",
                        "description": "Output encoding: 'utf-8' (default) or 'base64'.",
                    },
                },
                required=["bucket", "key"],
            ),
            handler=_s3_get_object,
        ),
        McpTool(
            name="put_object",
            description="Upload an object (UTF-8 text or base64 bytes) with optional metadata and tags.",
            input_schema=_schema(
                {
                    "bucket": {"type": "string", "description": "Bucket name."},
                    "key": {"type": "string", "description": "Object key."},
                    "content": {"type": "string", "description": "UTF-8 string content."},
                    "content_base64": {"type": "string", "description": "Base64-encoded binary content."},
                    "content_type": {"type": "string", "description": "MIME content type."},
                    "metadata": {"type": "object", "description": "User metadata key-value pairs."},
                    "tags": {"type": "object", "description": "Object tags key-value pairs."},
                },
                required=["bucket", "key"],
            ),
            handler=_s3_put_object,
        ),
        McpTool(
            name="delete_object",
            description="Delete an object or specific object version from S3.",
            input_schema=_schema(
                {
                    "bucket": {"type": "string", "description": "Bucket name."},
                    "key": {"type": "string", "description": "Object key."},
                    "version_id": {"type": "string", "description": "Optional version ID to remove."},
                },
                required=["bucket", "key"],
            ),
            handler=_s3_delete_object,
        ),
        McpTool(
            name="copy_object",
            description="Server-side copy an object between buckets or keys.",
            input_schema=_schema(
                {
                    "source_bucket": {"type": "string", "description": "Source bucket."},
                    "source_key": {"type": "string", "description": "Source object key."},
                    "destination_bucket": {"type": "string", "description": "Destination bucket."},
                    "destination_key": {"type": "string", "description": "Destination object key."},
                    "source_version_id": {"type": "string", "description": "Optional source version ID."},
                },
                required=["source_bucket", "source_key", "destination_bucket", "destination_key"],
            ),
            handler=_s3_copy_object,
        ),
        McpTool(
            name="head_object",
            description="Retrieve object metadata and headers without downloading its body.",
            input_schema=_schema(
                {
                    "bucket": {"type": "string", "description": "Bucket name."},
                    "key": {"type": "string", "description": "Object key."},
                    "version_id": {"type": "string", "description": "Optional object version ID."},
                },
                required=["bucket", "key"],
            ),
            handler=_s3_head_object,
        ),
        McpTool(
            name="list_object_versions",
            description="List all object versions and delete markers in a versioned bucket.",
            input_schema=_schema(
                {
                    "bucket": {"type": "string", "description": "Bucket name."},
                    "prefix": {"type": "string", "description": "Optional key prefix filter."},
                    "delimiter": {"type": "string", "description": "Optional delimiter."},
                    "max_keys": {"type": "integer", "description": "Maximum versions to return."},
                },
                required=["bucket"],
            ),
            handler=_s3_list_object_versions,
        ),
        McpTool(
            name="presign_url",
            description="Generate a SigV4 presigned URL for GET, PUT, HEAD, or DELETE.",
            input_schema=_schema(
                {
                    "bucket": {"type": "string", "description": "Bucket name."},
                    "key": {"type": "string", "description": "Object key."},
                    "method": {"type": "string", "description": "HTTP method (default GET)."},
                    "expires": {"type": "integer", "description": "Expiration in seconds (default 3600)."},
                    "virtual_hosted": {
                        "type": "boolean",
                        "description": "Use virtual-hosted-style URL when true.",
                    },
                },
                required=["bucket", "key"],
            ),
            handler=_s3_presign_url,
        ),
    ],
    resources=[
        McpResource(
            uri="s3://buckets",
            name="S3 buckets",
            description="Live SigV4 listing of all S3 buckets in the emulator.",
            mime_type="application/json",
            reader=_s3_buckets_resource,
        )
    ],
    prompts=[
        McpPrompt(
            name="audit_bucket_objects",
            description="Audit objects, versioning, and metadata inside an S3 bucket.",
            arguments=[
                McpPromptArgument(
                    name="bucket",
                    description="Bucket name to audit (default halcyon-documents).",
                    required=False,
                )
            ],
            renderer=lambda _c, a: _prompt_msg(
                f"List objects and versions in S3 bucket '{a.get('bucket', 'halcyon-documents')}' "
                "using list_objects and list_object_versions, then summarize storage layout and metadata."
            ),
        )
    ],
)


# =============================================================================
# 3. SFTP (SFTPGo v2 Admin & WebClient API — custom-full)
# =============================================================================


def _sftp_admin_kwargs(call: McpCallContext) -> dict[str, Any]:
    if call.user is not None:
        return {"use_bearer": True}
    api_key = call.ctx.setting("API_KEY", "sftpgo_test_key_local") or "sftpgo_test_key_local"
    return {"headers": {"X-SFTPGO-API-KEY": api_key}}


async def _sftp_user_headers(call: McpCallContext, args: dict[str, Any]) -> dict[str, str]:
    username = str(args.get("username") or call.user or "maya.chen")
    password = args.get("password")
    if password:
        resp = await call.api_json("GET", "/api/v2/user/token", auth=(username, str(password)))
        return {"Authorization": f"Bearer {resp['access_token']}"}
    tok = await call.bearer_token(user=username, app_only=False)
    return {"Authorization": f"Bearer {tok}"}


async def _sftp_get_server_status(call: McpCallContext, _args: dict[str, Any]) -> Any:
    return await call.api_json("GET", "/api/v2/status", **_sftp_admin_kwargs(call))


async def _sftp_list_host_keys(call: McpCallContext, _args: dict[str, Any]) -> Any:
    return await call.api_json("GET", "/api/v2/hostkeys", **_sftp_admin_kwargs(call))


async def _sftp_list_users(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = {
        "limit": args.get("limit"),
        "offset": args.get("offset"),
        "username": args.get("username"),
    }
    return await call.api_json("GET", "/api/v2/users", params=params, **_sftp_admin_kwargs(call))


async def _sftp_create_user(call: McpCallContext, args: dict[str, Any]) -> Any:
    payload: dict[str, Any] = {"username": str(args["username"])}
    for key in (
        "password",
        "home_dir",
        "email",
        "description",
        "status",
        "permissions",
        "virtual_folders",
        "public_keys",
        "quota_size",
        "quota_files",
    ):
        if args.get(key) is not None:
            payload[key] = args[key]
    return await call.api_json("POST", "/api/v2/users", json_body=payload, **_sftp_admin_kwargs(call))


async def _sftp_list_folders(call: McpCallContext, _args: dict[str, Any]) -> Any:
    return await call.api_json("GET", "/api/v2/folders", **_sftp_admin_kwargs(call))


async def _sftp_create_folder(call: McpCallContext, args: dict[str, Any]) -> Any:
    payload: dict[str, Any] = {
        "name": str(args["name"]),
        "mapped_path": str(args["mapped_path"]),
    }
    for key in ("description", "readonly", "source_provider"):
        if args.get(key) is not None:
            payload[key] = args[key]
    return await call.api_json("POST", "/api/v2/folders", json_body=payload, **_sftp_admin_kwargs(call))


async def _sftp_list_user_files(call: McpCallContext, args: dict[str, Any]) -> Any:
    headers = await _sftp_user_headers(call, args)
    path = str(args.get("path") or "/")
    return await call.api_json("GET", "/api/v2/user/files", params={"path": path}, headers=headers)


async def _sftp_upload_user_file(call: McpCallContext, args: dict[str, Any]) -> Any:
    headers = await _sftp_user_headers(call, args)
    path = str(args["path"])
    if args.get("content_base64") is not None:
        raw_bytes = base64.b64decode(str(args["content_base64"]))
    else:
        raw_bytes = str(args.get("content", "")).encode("utf-8")
    return await call.api_json(
        "POST",
        "/api/v2/user/files/upload",
        params={"path": path},
        content=raw_bytes,
        headers=headers,
    )


async def _sftp_download_user_file(call: McpCallContext, args: dict[str, Any]) -> dict[str, Any]:
    headers = await _sftp_user_headers(call, args)
    path = str(args["path"])
    resp = await call.request("GET", "/api/v2/user/files/download", params={"path": path}, headers=headers)
    if resp.status_code >= 400:
        raise RuntimeError(f"HTTP {resp.status_code} downloading '{path}': {resp.text[:400]}")
    encoding = str(args.get("encoding") or "utf-8").lower()
    out: dict[str, Any] = {
        "path": path,
        "size": len(resp.content),
        "content_type": resp.headers.get("content-type"),
    }
    if encoding == "base64":
        out["content_base64"] = base64.b64encode(resp.content).decode("ascii")
    else:
        try:
            out["content"] = resp.content.decode("utf-8")
        except UnicodeDecodeError:
            out["content_base64"] = base64.b64encode(resp.content).decode("ascii")
    return out


async def _sftp_list_events(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = {
        "username": args.get("username"),
        "action": args.get("action"),
        "limit": args.get("limit"),
    }
    return await call.api_json("GET", "/api/v2/events", params=params, **_sftp_admin_kwargs(call))


async def _sftp_status_resource(call: McpCallContext) -> str:
    return _json_resource(await _sftp_get_server_status(call, {}))


SFTP_SPEC = McpServerSpec(
    provider="sftp",
    server_name="sftp-mcp",
    server_version=SERVER_VERSION,
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "Custom full-coverage MCP server for the SFTPGo v2 Admin and WebClient API "
        "(status, host keys, users, virtual folders, user file transfers, and audit events)."
    ),
    instructions=(
        "SFTPGo v2 MCP server for managing SFTP users, virtual folders, SSH host keys, "
        "audit events, and chrooted user file transfers."
    ),
    tools=[
        McpTool(
            name="get_server_status",
            description="Get SFTP server health, active SSH connections, user count, and folder count.",
            input_schema=_schema(),
            handler=_sftp_get_server_status,
        ),
        McpTool(
            name="list_host_keys",
            description="List current SSH Ed25519 and RSA host public keys and fingerprints.",
            input_schema=_schema(),
            handler=_sftp_list_host_keys,
        ),
        McpTool(
            name="list_users",
            description="List SFTP user accounts with optional username substring filter.",
            input_schema=_schema(
                {
                    "limit": {"type": "integer", "description": "Maximum users to return (1-500)."},
                    "offset": {"type": "integer", "description": "Offset for pagination."},
                    "username": {"type": "string", "description": "Optional username filter."},
                }
            ),
            handler=_sftp_list_users,
        ),
        McpTool(
            name="create_user",
            description="Create a new SFTP user account with home directory and permissions.",
            input_schema=_schema(
                {
                    "username": {"type": "string", "description": "Unique SFTP username."},
                    "password": {"type": "string", "description": "Optional password."},
                    "home_dir": {"type": "string", "description": "Optional home directory path."},
                    "email": {"type": "string", "description": "Optional email address."},
                    "description": {"type": "string", "description": "Optional description."},
                    "status": {"type": "integer", "description": "1 = enabled, 0 = disabled."},
                    "permissions": {"type": "object", "description": "Path permissions map."},
                    "virtual_folders": {"type": "array", "description": "Attached virtual folders."},
                    "public_keys": {"type": "array", "items": {"type": "string"}},
                },
                required=["username"],
            ),
            handler=_sftp_create_user,
        ),
        McpTool(
            name="list_folders",
            description="List configured SFTP virtual folders.",
            input_schema=_schema(),
            handler=_sftp_list_folders,
        ),
        McpTool(
            name="create_folder",
            description="Create a new SFTP virtual folder.",
            input_schema=_schema(
                {
                    "name": {"type": "string", "description": "Unique virtual folder name."},
                    "mapped_path": {"type": "string", "description": "Backing VFS directory path."},
                    "description": {"type": "string", "description": "Optional description."},
                    "readonly": {"type": "boolean", "description": "Mount read-only when true."},
                    "source_provider": {"type": "string", "description": "Optional cross-hub provider."},
                },
                required=["name", "mapped_path"],
            ),
            handler=_sftp_create_folder,
        ),
        McpTool(
            name="list_user_files",
            description="List files inside an SFTP user's chroot and virtual folders.",
            input_schema=_schema(
                {
                    "username": {"type": "string", "description": "SFTP username (default maya.chen)."},
                    "path": {"type": "string", "description": "Chroot-relative path (default '/')."},
                }
            ),
            handler=_sftp_list_user_files,
        ),
        McpTool(
            name="upload_user_file",
            description="Upload a file into an SFTP user's chroot via WebClient API.",
            input_schema=_schema(
                {
                    "path": {"type": "string", "description": "Destination chroot path (e.g. /report.txt)."},
                    "content": {"type": "string", "description": "UTF-8 text content."},
                    "content_base64": {"type": "string", "description": "Base64-encoded binary content."},
                    "username": {"type": "string", "description": "SFTP username (default maya.chen)."},
                },
                required=["path"],
            ),
            handler=_sftp_upload_user_file,
        ),
        McpTool(
            name="download_user_file",
            description="Download a file from an SFTP user's chroot via WebClient API.",
            input_schema=_schema(
                {
                    "path": {"type": "string", "description": "Source chroot path."},
                    "username": {"type": "string", "description": "SFTP username (default maya.chen)."},
                    "encoding": {"type": "string", "description": "'utf-8' (default) or 'base64'."},
                },
                required=["path"],
            ),
            handler=_sftp_download_user_file,
        ),
        McpTool(
            name="list_events",
            description="List SFTP audit log events (logins, uploads, downloads, deletes).",
            input_schema=_schema(
                {
                    "username": {"type": "string", "description": "Filter by username."},
                    "action": {"type": "string", "description": "Filter by action (e.g. upload, download)."},
                    "limit": {"type": "integer", "description": "Maximum events to return (default 100)."},
                }
            ),
            handler=_sftp_list_events,
        ),
    ],
    resources=[
        McpResource(
            uri="sftp://status",
            name="SFTP server status",
            description="Current SFTPGo server status, counts, and SSH listener state.",
            mime_type="application/json",
            reader=_sftp_status_resource,
        )
    ],
    prompts=[
        McpPrompt(
            name="provision_sftp_partner",
            description="Guide provisioning of a partner SFTP account and dedicated virtual folder.",
            arguments=[
                McpPromptArgument(
                    name="partner_name",
                    description="Partner identifier or company slug.",
                    required=False,
                )
            ],
            renderer=lambda _c, a: _prompt_msg(
                f"Provision SFTP access for partner '{a.get('partner_name', 'northwind')}' by "
                "inspecting existing folders (list_folders), creating a dedicated virtual folder "
                "(create_folder), creating a scoped user (create_user), and verifying audit logs."
            ),
        )
    ],
)


# =============================================================================
# 4. SHIPBOB (WMS & Inventory API v1.0 / v2.0 — custom-full)
# =============================================================================


def _shipbob_req_kwargs(call: McpCallContext, channel_id: int | None = None) -> dict[str, Any]:
    headers: dict[str, str] = {}
    if channel_id is not None:
        headers["shipbob_channel_id"] = str(channel_id)
    if call.user is not None:
        return {"use_bearer": True, "headers": headers}
    pat = call.ctx.setting("API_KEY", "sb_pat_local") or "sb_pat_local"
    headers["Authorization"] = f"Bearer {pat}"
    return {"headers": headers}


async def _sb_list_channels(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = {"Page": args.get("page"), "Limit": args.get("limit")}
    return await call.api_json("GET", "/1.0/channel", params=params, **_shipbob_req_kwargs(call))


async def _sb_list_fulfillment_centers(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = {"Page": args.get("page"), "Limit": args.get("limit")}
    return await call.api_json("GET", "/1.0/fulfillment-center", params=params, **_shipbob_req_kwargs(call))


async def _sb_list_products(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = {
        "Page": args.get("page"),
        "Limit": args.get("limit"),
        "Search": args.get("search"),
        "IDs": _csv_param(args.get("ids")),
        "ReferenceIds": _csv_param(args.get("reference_ids")),
    }
    return await call.api_json(
        "GET", "/1.0/product", params=params, **_shipbob_req_kwargs(call, args.get("channel_id"))
    )


async def _sb_list_inventory(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = {
        "Page": args.get("page"),
        "Limit": args.get("limit"),
        "Search": args.get("search"),
        "SKUs": _csv_param(args.get("skus")),
        "IDs": _csv_param(args.get("ids")),
        "FulfillmentCenterId": args.get("fulfillment_center_id"),
        "IsActive": args.get("is_active"),
    }
    return await call.api_json("GET", "/2.0/inventory-level", params=params, **_shipbob_req_kwargs(call))


async def _sb_adjust_inventory(call: McpCallContext, args: dict[str, Any]) -> Any:
    inventory_id = int(args["inventory_id"])
    payload: dict[str, Any] = {
        "fulfillment_center_id": int(args["fulfillment_center_id"]),
        "action": str(args["action"]),
        "quantity": int(args["quantity"]),
    }
    for key in ("bin_code", "lot_number", "expiration_date", "reason"):
        if args.get(key) is not None:
            payload[key] = args[key]
    return await call.api_json(
        "POST",
        f"/2.0/inventory-level/{inventory_id}/adjust",
        json_body=payload,
        **_shipbob_req_kwargs(call),
    )


async def _sb_list_receiving_orders(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = {
        "Page": args.get("page"),
        "Limit": args.get("limit"),
        "Status": args.get("status"),
        "PurchaseOrderNumber": args.get("purchase_order_number"),
        "FulfillmentCenterId": args.get("fulfillment_center_id"),
    }
    return await call.api_json(
        "GET", "/2.0/receiving", params=params, **_shipbob_req_kwargs(call, args.get("channel_id"))
    )


async def _sb_create_receiving_order(call: McpCallContext, args: dict[str, Any]) -> Any:
    payload: dict[str, Any] = {
        "fulfillment_center": {"id": int(args["fulfillment_center_id"])},
        "package_type": str(args.get("package_type") or "Package"),
        "box_packaging_type": str(args.get("box_packaging_type") or "OneSkuPerBox"),
    }
    if args.get("inventory_quantities") is not None:
        payload["inventory_quantities"] = args["inventory_quantities"]
    if args.get("boxes") is not None:
        payload["boxes"] = args["boxes"]
    for key in ("purchase_order_number", "expected_arrival_date"):
        if args.get(key) is not None:
            payload[key] = args[key]
    return await call.api_json(
        "POST", "/2.0/receiving", json_body=payload, **_shipbob_req_kwargs(call, args.get("channel_id"))
    )


async def _sb_list_orders(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = {
        "Page": args.get("page"),
        "Limit": args.get("limit"),
        "Status": args.get("status"),
        "IDs": _csv_param(args.get("ids")),
        "ReferenceIds": _csv_param(args.get("reference_ids")),
    }
    return await call.api_json(
        "GET", "/1.0/order", params=params, **_shipbob_req_kwargs(call, args.get("channel_id"))
    )


async def _sb_create_order(call: McpCallContext, args: dict[str, Any]) -> Any:
    payload: dict[str, Any] = {
        "reference_id": str(args["reference_id"]),
        "recipient": args["recipient"],
        "products": args["products"],
        "shipping_method": str(args.get("shipping_method") or "Standard"),
    }
    for key in ("order_number", "type"):
        if args.get(key) is not None:
            payload[key] = args[key]
    return await call.api_json(
        "POST", "/1.0/order", json_body=payload, **_shipbob_req_kwargs(call, args.get("channel_id"))
    )


async def _sb_estimate_order_shipping(call: McpCallContext, args: dict[str, Any]) -> Any:
    payload: dict[str, Any] = {"products": args["products"]}
    if args.get("recipient") is not None:
        payload["recipient"] = args["recipient"]
    if args.get("shipping_methods") is not None:
        payload["shipping_methods"] = args["shipping_methods"]
    return await call.api_json("POST", "/1.0/order/estimate", json_body=payload, **_shipbob_req_kwargs(call))


async def _sb_fcs_resource(call: McpCallContext) -> str:
    return _json_resource(await _sb_list_fulfillment_centers(call, {}))


SHIPBOB_SPEC = McpServerSpec(
    provider="shipbob",
    server_name="shipbob-mcp",
    server_version=SERVER_VERSION,
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "Custom full-coverage MCP server for the ShipBob WMS & Inventory API v1.0/v2.0 "
        "(channels, fulfillment centers, products, inventory adjustments, WROs, orders, and shipping estimates)."
    ),
    instructions=("ShipBob WMS & Inventory MCP server for Halcyon Advisory Group fulfillment operations."),
    tools=[
        McpTool(
            name="list_channels",
            description="List ShipBob sales channels.",
            input_schema=_schema({"page": {"type": "integer"}, "limit": {"type": "integer"}}),
            handler=_sb_list_channels,
        ),
        McpTool(
            name="list_fulfillment_centers",
            description="List ShipBob fulfillment centers with addresses and bin aisles.",
            input_schema=_schema({"page": {"type": "integer"}, "limit": {"type": "integer"}}),
            handler=_sb_list_fulfillment_centers,
        ),
        McpTool(
            name="list_products",
            description="List products in the ShipBob catalog.",
            input_schema=_schema(
                {
                    "page": {"type": "integer"},
                    "limit": {"type": "integer"},
                    "search": {"type": "string"},
                    "ids": {"type": "array", "items": {"type": "integer"}},
                    "reference_ids": {"type": "array", "items": {"type": "string"}},
                    "channel_id": {"type": "integer"},
                }
            ),
            handler=_sb_list_products,
        ),
        McpTool(
            name="list_inventory",
            description="List inventory levels with aggregate totals and per-FC bin/lot breakdowns.",
            input_schema=_schema(
                {
                    "page": {"type": "integer"},
                    "limit": {"type": "integer"},
                    "search": {"type": "string"},
                    "skus": {"type": "array", "items": {"type": "string"}},
                    "ids": {"type": "array", "items": {"type": "integer"}},
                    "fulfillment_center_id": {"type": "integer"},
                    "is_active": {"type": "boolean"},
                }
            ),
            handler=_sb_list_inventory,
        ),
        McpTool(
            name="adjust_inventory",
            description="Add, subtract, or set bin-level stock at a fulfillment center.",
            input_schema=_schema(
                {
                    "inventory_id": {"type": "integer", "description": "Inventory item ID (e.g. 50001)."},
                    "fulfillment_center_id": {"type": "integer", "description": "FC ID (1-4)."},
                    "action": {"type": "string", "enum": ["add", "subtract", "set"]},
                    "quantity": {"type": "integer", "description": "Quantity to adjust."},
                    "bin_code": {"type": "string", "description": "Bin code (default A-01-01)."},
                    "lot_number": {"type": "string"},
                    "expiration_date": {"type": "string"},
                    "reason": {"type": "string"},
                },
                required=["inventory_id", "fulfillment_center_id", "action", "quantity"],
            ),
            handler=_sb_adjust_inventory,
        ),
        McpTool(
            name="list_receiving_orders",
            description="List Warehouse Receiving Orders (WROs).",
            input_schema=_schema(
                {
                    "page": {"type": "integer"},
                    "limit": {"type": "integer"},
                    "status": {"type": "string"},
                    "purchase_order_number": {"type": "string"},
                    "fulfillment_center_id": {"type": "integer"},
                    "channel_id": {"type": "integer"},
                }
            ),
            handler=_sb_list_receiving_orders,
        ),
        McpTool(
            name="create_receiving_order",
            description="Create a new Warehouse Receiving Order (WRO).",
            input_schema=_schema(
                {
                    "fulfillment_center_id": {"type": "integer"},
                    "inventory_quantities": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "Items [{inventory_id, expected_quantity, lot_number?}].",
                    },
                    "boxes": {"type": "array", "items": {"type": "object"}},
                    "purchase_order_number": {"type": "string"},
                    "package_type": {"type": "string"},
                    "box_packaging_type": {"type": "string"},
                    "expected_arrival_date": {"type": "string"},
                    "channel_id": {"type": "integer"},
                },
                required=["fulfillment_center_id"],
            ),
            handler=_sb_create_receiving_order,
        ),
        McpTool(
            name="list_orders",
            description="List ShipBob fulfillment orders.",
            input_schema=_schema(
                {
                    "page": {"type": "integer"},
                    "limit": {"type": "integer"},
                    "status": {"type": "string"},
                    "ids": {"type": "array", "items": {"type": "integer"}},
                    "reference_ids": {"type": "array", "items": {"type": "string"}},
                    "channel_id": {"type": "integer"},
                }
            ),
            handler=_sb_list_orders,
        ),
        McpTool(
            name="create_order",
            description="Create a new ShipBob order and allocate stock.",
            input_schema=_schema(
                {
                    "reference_id": {"type": "string", "description": "Unique order reference ID."},
                    "recipient": {
                        "type": "object",
                        "description": "Recipient {name, address: {address1, city, state, zip_code, country}}.",
                    },
                    "products": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "Product lines [{id|sku|reference_id|inventory_id, quantity}].",
                    },
                    "shipping_method": {"type": "string"},
                    "order_number": {"type": "string"},
                    "type": {"type": "string", "enum": ["DTC", "B2B"]},
                    "channel_id": {"type": "integer"},
                },
                required=["reference_id", "recipient", "products"],
            ),
            handler=_sb_create_order,
        ),
        McpTool(
            name="estimate_order_shipping",
            description="Calculate Standard, Expedited, and Overnight shipping estimates for products.",
            input_schema=_schema(
                {
                    "products": {"type": "array", "items": {"type": "object"}},
                    "recipient": {"type": "object"},
                    "shipping_methods": {"type": "array", "items": {"type": "string"}},
                },
                required=["products"],
            ),
            handler=_sb_estimate_order_shipping,
        ),
    ],
    resources=[
        McpResource(
            uri="shipbob://fulfillment-centers",
            name="ShipBob fulfillment centers",
            description="Seeded ShipBob fulfillment center network.",
            mime_type="application/json",
            reader=_sb_fcs_resource,
        )
    ],
    prompts=[
        McpPrompt(
            name="fulfillment_health_check",
            description="Check inventory levels, open WROs, and exception orders across fulfillment centers.",
            arguments=[
                McpPromptArgument(
                    name="fulfillment_center_id",
                    description="Optional fulfillment center ID filter.",
                    required=False,
                )
            ],
            renderer=lambda _c, a: _prompt_msg(
                "Run a ShipBob fulfillment health check"
                + (f" for FC {a['fulfillment_center_id']}" if a.get("fulfillment_center_id") else "")
                + " using list_inventory, list_receiving_orders, and list_orders (status=Exception)."
            ),
        )
    ],
)


# =============================================================================
# 5. CIN7 (Cin7 Core / DEAR External API v2 — custom-full)
# =============================================================================


def _cin7_req_kwargs(call: McpCallContext) -> dict[str, Any]:
    if call.user is not None:
        return {"use_bearer": True}
    acct = call.ctx.setting("ACCOUNT_ID", "halcyon-cin7-acct") or "halcyon-cin7-acct"
    app_key = call.ctx.setting("APP_KEY", "cin7_app_key_local") or "cin7_app_key_local"
    return {"headers": {"api-auth-accountid": acct, "api-auth-applicationkey": app_key}}


async def _cin7_list_locations(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = {"Page": args.get("page"), "Limit": args.get("limit"), "Name": args.get("name")}
    return await call.api_json("GET", "/ExternalApi/v2/ref/location", params=params, **_cin7_req_kwargs(call))


async def _cin7_list_products(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = {
        "Page": args.get("page"),
        "Limit": args.get("limit"),
        "Sku": args.get("sku"),
        "Name": args.get("name"),
        "ID": args.get("id"),
    }
    return await call.api_json("GET", "/ExternalApi/v2/product", params=params, **_cin7_req_kwargs(call))


async def _cin7_get_product_availability(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = {
        "Page": args.get("page"),
        "Limit": args.get("limit"),
        "ID": args.get("id"),
        "SKU": args.get("sku"),
        "Name": args.get("name"),
        "Location": args.get("location"),
        "Bin": args.get("bin"),
        "Batch": args.get("batch"),
    }
    return await call.api_json(
        "GET", "/ExternalApi/v2/ref/productavailability", params=params, **_cin7_req_kwargs(call)
    )


async def _cin7_create_stock_adjustment(call: McpCallContext, args: dict[str, Any]) -> Any:
    payload: dict[str, Any] = {
        "Status": str(args.get("status") or "COMPLETED"),
    }
    if args.get("location") is not None:
        payload["Location"] = str(args["location"])
    if args.get("reference") is not None:
        payload["Reference"] = str(args["reference"])
    if args.get("account") is not None:
        payload["Account"] = str(args["account"])
    if args.get("effective_date") is not None:
        payload["EffectiveDate"] = str(args["effective_date"])
    if args.get("lines") is not None:
        payload["Lines"] = args["lines"]
    if args.get("existing_stock_lines") is not None:
        payload["ExistingStockLines"] = args["existing_stock_lines"]
    if args.get("new_stock_lines") is not None:
        payload["NewStockLines"] = args["new_stock_lines"]
    return await call.api_json(
        "POST", "/ExternalApi/v2/stockadjustment", json_body=payload, **_cin7_req_kwargs(call)
    )


async def _cin7_list_stock_transfers(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = {
        "Page": args.get("page"),
        "Limit": args.get("limit"),
        "Status": args.get("status"),
        "FromLocation": args.get("from_location"),
        "ToLocation": args.get("to_location"),
        "Number": args.get("number"),
        "TaskID": args.get("task_id"),
    }
    return await call.api_json(
        "GET", "/ExternalApi/v2/stocktransfer", params=params, **_cin7_req_kwargs(call)
    )


async def _cin7_create_stock_transfer(call: McpCallContext, args: dict[str, Any]) -> Any:
    payload: dict[str, Any] = {
        "From": str(args["from_location"]),
        "To": str(args["to_location"]),
        "Status": str(args.get("status") or "DRAFT"),
        "Lines": args["lines"],
    }
    if args.get("reference") is not None:
        payload["Reference"] = str(args["reference"])
    if args.get("departure_date") is not None:
        payload["DepartureDate"] = str(args["departure_date"])
    if args.get("required_by_date") is not None:
        payload["RequiredByDate"] = str(args["required_by_date"])
    return await call.api_json(
        "POST", "/ExternalApi/v2/stocktransfer", json_body=payload, **_cin7_req_kwargs(call)
    )


async def _cin7_list_purchases(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = {
        "Page": args.get("page"),
        "Limit": args.get("limit"),
        "Status": args.get("status"),
        "Supplier": args.get("supplier"),
        "OrderNumber": args.get("order_number"),
        "ID": args.get("id"),
    }
    return await call.api_json("GET", "/ExternalApi/v2/purchase", params=params, **_cin7_req_kwargs(call))


async def _cin7_list_sales(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = {
        "Page": args.get("page"),
        "Limit": args.get("limit"),
        "Status": args.get("status"),
        "Customer": args.get("customer"),
        "OrderNumber": args.get("order_number"),
        "ID": args.get("id"),
    }
    return await call.api_json("GET", "/ExternalApi/v2/sale", params=params, **_cin7_req_kwargs(call))


async def _cin7_locations_resource(call: McpCallContext) -> str:
    return _json_resource(await _cin7_list_locations(call, {}))


CIN7_SPEC = McpServerSpec(
    provider="cin7",
    server_name="cin7-mcp",
    server_version=SERVER_VERSION,
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "Custom full-coverage MCP server for Cin7 Core / DEAR External API v2 "
        "(locations, products, product availability, stock adjustments, stock transfers, purchases, sales)."
    ),
    instructions=(
        "Cin7 Core (DEAR Inventory) MCP server for warehouse stock availability, adjustments, "
        "inter-warehouse transfers, purchasing, and sales."
    ),
    tools=[
        McpTool(
            name="list_locations",
            description="List warehouse locations and nested bins.",
            input_schema=_schema(
                {"page": {"type": "integer"}, "limit": {"type": "integer"}, "name": {"type": "string"}}
            ),
            handler=_cin7_list_locations,
        ),
        McpTool(
            name="list_products",
            description="List Cin7 / DEAR inventory SKUs and catalog metadata.",
            input_schema=_schema(
                {
                    "page": {"type": "integer"},
                    "limit": {"type": "integer"},
                    "sku": {"type": "string"},
                    "name": {"type": "string"},
                    "id": {"type": "string"},
                }
            ),
            handler=_cin7_list_products,
        ),
        McpTool(
            name="get_product_availability",
            description="Query real-time OnHand, Allocated, Available, OnOrder, and InTransit stock.",
            input_schema=_schema(
                {
                    "page": {"type": "integer"},
                    "limit": {"type": "integer"},
                    "id": {"type": "string"},
                    "sku": {"type": "string"},
                    "name": {"type": "string"},
                    "location": {"type": "string"},
                    "bin": {"type": "string"},
                    "batch": {"type": "string"},
                }
            ),
            handler=_cin7_get_product_availability,
        ),
        McpTool(
            name="create_stock_adjustment",
            description="Create a DRAFT or COMPLETED stock adjustment.",
            input_schema=_schema(
                {
                    "status": {"type": "string", "enum": ["DRAFT", "COMPLETED", "VOIDED"]},
                    "location": {"type": "string", "description": "Default warehouse location name or ID."},
                    "reference": {"type": "string"},
                    "account": {"type": "string"},
                    "effective_date": {"type": "string"},
                    "lines": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "Generic adjustment lines [{SKU, Location?, Adjustment}].",
                    },
                    "existing_stock_lines": {"type": "array", "items": {"type": "object"}},
                    "new_stock_lines": {"type": "array", "items": {"type": "object"}},
                }
            ),
            handler=_cin7_create_stock_adjustment,
        ),
        McpTool(
            name="list_stock_transfers",
            description="List stock transfers between warehouses.",
            input_schema=_schema(
                {
                    "page": {"type": "integer"},
                    "limit": {"type": "integer"},
                    "status": {"type": "string"},
                    "from_location": {"type": "string"},
                    "to_location": {"type": "string"},
                    "number": {"type": "string"},
                    "task_id": {"type": "string"},
                }
            ),
            handler=_cin7_list_stock_transfers,
        ),
        McpTool(
            name="create_stock_transfer",
            description="Create a stock transfer from one warehouse location to another.",
            input_schema=_schema(
                {
                    "from_location": {"type": "string", "description": "Source warehouse name or ID."},
                    "to_location": {"type": "string", "description": "Destination warehouse name or ID."},
                    "lines": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "Transfer lines [{SKU, TransferQuantity}].",
                    },
                    "status": {
                        "type": "string",
                        "enum": ["DRAFT", "ORDERED", "IN TRANSIT", "COMPLETED", "VOIDED"],
                    },
                    "reference": {"type": "string"},
                    "departure_date": {"type": "string"},
                    "required_by_date": {"type": "string"},
                },
                required=["from_location", "to_location", "lines"],
            ),
            handler=_cin7_create_stock_transfer,
        ),
        McpTool(
            name="list_purchases",
            description="List purchase orders and receiving tasks.",
            input_schema=_schema(
                {
                    "page": {"type": "integer"},
                    "limit": {"type": "integer"},
                    "status": {"type": "string"},
                    "supplier": {"type": "string"},
                    "order_number": {"type": "string"},
                    "id": {"type": "string"},
                }
            ),
            handler=_cin7_list_purchases,
        ),
        McpTool(
            name="list_sales",
            description="List sales orders and fulfillment statuses.",
            input_schema=_schema(
                {
                    "page": {"type": "integer"},
                    "limit": {"type": "integer"},
                    "status": {"type": "string"},
                    "customer": {"type": "string"},
                    "order_number": {"type": "string"},
                    "id": {"type": "string"},
                }
            ),
            handler=_cin7_list_sales,
        ),
    ],
    resources=[
        McpResource(
            uri="cin7://locations",
            name="Cin7 warehouse locations",
            description="Seeded Cin7 Core / DEAR warehouses and bins.",
            mime_type="application/json",
            reader=_cin7_locations_resource,
        )
    ],
    prompts=[
        McpPrompt(
            name="reconcile_warehouse_stock",
            description="Review SKU availability at a warehouse and propose stock adjustments or transfers.",
            arguments=[
                McpPromptArgument(
                    name="location",
                    description="Warehouse name (default Toronto (HQ) Fulfillment Center).",
                    required=False,
                )
            ],
            renderer=lambda _c, a: _prompt_msg(
                f"Check stock availability at '{a.get('location', 'Toronto (HQ) Fulfillment Center')}' "
                "using get_product_availability and list_stock_transfers, highlighting low-stock SKUs."
            ),
        )
    ],
)


# =============================================================================
# 6. ONFLEET (Dispatch & Routing API v2 — custom-full)
# =============================================================================


def _onfleet_req_kwargs(call: McpCallContext) -> dict[str, Any]:
    if call.user is not None:
        return {"use_bearer": True}
    api_key = call.ctx.setting("API_KEY", "onfleet_test_key_local") or "onfleet_test_key_local"
    return {"auth": (api_key, "")}


async def _onfleet_test_auth(call: McpCallContext, _args: dict[str, Any]) -> Any:
    return await call.api_json("GET", "/api/v2/auth/test", **_onfleet_req_kwargs(call))


async def _onfleet_list_hubs(call: McpCallContext, _args: dict[str, Any]) -> Any:
    return await call.api_json("GET", "/api/v2/hubs", **_onfleet_req_kwargs(call))


async def _onfleet_list_teams(call: McpCallContext, _args: dict[str, Any]) -> Any:
    return await call.api_json("GET", "/api/v2/teams", **_onfleet_req_kwargs(call))


async def _onfleet_list_workers(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = {
        "teams": _csv_param(args.get("teams")),
        "states": _csv_param(args.get("states")),
        "phones": _csv_param(args.get("phones")),
    }
    return await call.api_json("GET", "/api/v2/workers", params=params, **_onfleet_req_kwargs(call))


async def _onfleet_find_workers_by_location(call: McpCallContext, args: dict[str, Any]) -> Any:
    params: dict[str, Any] = {
        "longitude": float(args["longitude"]),
        "latitude": float(args["latitude"]),
    }
    if args.get("radius") is not None:
        params["radius"] = float(args["radius"])
    return await call.api_json("GET", "/api/v2/workers/location", params=params, **_onfleet_req_kwargs(call))


async def _onfleet_list_tasks(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = {
        "from": int(args.get("from_ms", 0)),
        "to": args.get("to_ms"),
        "state": _csv_param(args.get("state")),
        "worker": args.get("worker"),
        "lastId": args.get("last_id"),
        "limit": args.get("limit"),
    }
    return await call.api_json("GET", "/api/v2/tasks/all", params=params, **_onfleet_req_kwargs(call))


async def _onfleet_create_task(call: McpCallContext, args: dict[str, Any]) -> Any:
    payload: dict[str, Any] = {"destination": args["destination"]}
    mapping = {
        "recipients": "recipients",
        "notes": "notes",
        "pickup_task": "pickupTask",
        "quantity": "quantity",
        "service_time": "serviceTime",
        "complete_after": "completeAfter",
        "complete_before": "completeBefore",
        "dependencies": "dependencies",
        "container": "container",
        "auto_assign": "autoAssign",
        "requirements": "requirements",
        "metadata": "metadata",
    }
    for src_key, wire_key in mapping.items():
        if args.get(src_key) is not None:
            payload[wire_key] = args[src_key]
    return await call.api_json("POST", "/api/v2/tasks", json_body=payload, **_onfleet_req_kwargs(call))


async def _onfleet_auto_dispatch_team(call: McpCallContext, args: dict[str, Any]) -> Any:
    team_id = str(args["team_id"])
    payload: dict[str, Any] = {}
    if args.get("tasks") is not None:
        payload["tasks"] = args["tasks"]
    if args.get("workers") is not None:
        payload["workers"] = args["workers"]
    if args.get("max_tasks_per_route") is not None:
        payload["maxTasksPerRoute"] = int(args["max_tasks_per_route"])
    if args.get("route_end") is not None:
        payload["routeEnd"] = str(args["route_end"])
    return await call.api_json(
        "POST",
        f"/api/v2/teams/{quote(team_id, safe='')}/dispatch",
        json_body=payload,
        **_onfleet_req_kwargs(call),
    )


async def _onfleet_optimize_route(call: McpCallContext, args: dict[str, Any]) -> Any:
    payload: dict[str, Any] = {}
    mapping = {
        "tasks": "tasks",
        "worker": "worker",
        "team": "team",
        "route_plan": "routePlan",
        "hub": "hub",
        "origin": "origin",
        "apply": "apply",
        "return_to_origin": "returnToOrigin",
        "start_time": "startTime",
    }
    for src_key, wire_key in mapping.items():
        if args.get(src_key) is not None:
            payload[wire_key] = args[src_key]
    return await call.api_json("POST", "/api/v2/optimize", json_body=payload, **_onfleet_req_kwargs(call))


async def _onfleet_list_route_plans(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = {
        "worker": args.get("worker"),
        "team": args.get("team"),
        "state": args.get("state"),
    }
    return await call.api_json("GET", "/api/v2/routePlans", params=params, **_onfleet_req_kwargs(call))


async def _onfleet_teams_resource(call: McpCallContext) -> str:
    return _json_resource(await _onfleet_list_teams(call, {}))


ONFLEET_SPEC = McpServerSpec(
    provider="onfleet",
    server_name="onfleet-mcp",
    server_version=SERVER_VERSION,
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "Custom full-coverage MCP server for Onfleet REST API v2 "
        "(auth test, hubs, teams, workers, geospatial lookup, tasks, auto-dispatch, 2-opt route optimization, route plans)."
    ),
    instructions=(
        "Onfleet Dispatch & Routing MCP server for managing regional fleets, drivers, tasks, "
        "auto-dispatch, and route optimization."
    ),
    tools=[
        McpTool(
            name="test_auth",
            description="Verify Onfleet API credentials and organization identity.",
            input_schema=_schema(),
            handler=_onfleet_test_auth,
        ),
        McpTool(
            name="list_hubs",
            description="List Onfleet depot hubs with GeoJSON [lng, lat] coordinates.",
            input_schema=_schema(),
            handler=_onfleet_list_hubs,
        ),
        McpTool(
            name="list_teams",
            description="List regional dispatch teams.",
            input_schema=_schema(),
            handler=_onfleet_list_teams,
        ),
        McpTool(
            name="list_workers",
            description="List Onfleet drivers/workers with optional team, state, or phone filters.",
            input_schema=_schema(
                {
                    "teams": {"type": "array", "items": {"type": "string"}},
                    "states": {"type": "array", "items": {"type": "integer"}},
                    "phones": {"type": "array", "items": {"type": "string"}},
                }
            ),
            handler=_onfleet_list_workers,
        ),
        McpTool(
            name="find_workers_by_location",
            description="Find nearby workers within a haversine radius (meters) of [longitude, latitude].",
            input_schema=_schema(
                {
                    "longitude": {"type": "number"},
                    "latitude": {"type": "number"},
                    "radius": {"type": "number", "description": "Search radius in meters (default 1000)."},
                },
                required=["longitude", "latitude"],
            ),
            handler=_onfleet_find_workers_by_location,
        ),
        McpTool(
            name="list_tasks",
            description="List tasks created at or after from_ms with optional state/worker filters.",
            input_schema=_schema(
                {
                    "from_ms": {"type": "integer", "description": "Epoch ms lower bound (default 0)."},
                    "to_ms": {"type": "integer", "description": "Optional epoch ms upper bound."},
                    "state": {"type": "string", "description": "Comma-separated states: 0,1,2,3."},
                    "worker": {"type": "string"},
                    "last_id": {"type": "string"},
                    "limit": {"type": "integer", "description": "1-64 (default 64)."},
                }
            ),
            handler=_onfleet_list_tasks,
        ),
        McpTool(
            name="create_task",
            description="Create a pickup or dropoff dispatch task.",
            input_schema=_schema(
                {
                    "destination": {"description": "Destination object ({address, location?}) or ID string."},
                    "recipients": {"type": "array", "description": "List of recipient objects or IDs."},
                    "notes": {"type": "string"},
                    "pickup_task": {"type": "boolean"},
                    "quantity": {"type": "integer"},
                    "service_time": {"type": "integer"},
                    "complete_after": {"type": "integer"},
                    "complete_before": {"type": "integer"},
                    "dependencies": {"type": "array", "items": {"type": "string"}},
                    "container": {"type": "object"},
                    "auto_assign": {"type": "object"},
                    "requirements": {"type": "object"},
                    "metadata": {"type": "array"},
                },
                required=["destination"],
            ),
            handler=_onfleet_create_task,
        ),
        McpTool(
            name="auto_dispatch_team",
            description="Run capacity-, window-, and distance-aware auto-dispatch for a team.",
            input_schema=_schema(
                {
                    "team_id": {"type": "string", "description": "Onfleet team ID."},
                    "tasks": {"type": "array", "items": {"type": "string"}},
                    "workers": {"type": "array", "items": {"type": "string"}},
                    "max_tasks_per_route": {"type": "integer"},
                    "route_end": {"type": "string"},
                },
                required=["team_id"],
            ),
            handler=_onfleet_auto_dispatch_team,
        ),
        McpTool(
            name="optimize_route",
            description="Optimize stop order using nearest-neighbor + 2-opt haversine routing.",
            input_schema=_schema(
                {
                    "tasks": {"type": "array", "items": {"type": "string"}},
                    "worker": {"type": "string"},
                    "team": {"type": "string"},
                    "route_plan": {"type": "string"},
                    "hub": {"type": "string"},
                    "origin": {"type": "array", "items": {"type": "number"}},
                    "apply": {"type": "boolean"},
                    "return_to_origin": {"type": "boolean"},
                    "start_time": {"type": "integer"},
                }
            ),
            handler=_onfleet_optimize_route,
        ),
        McpTool(
            name="list_route_plans",
            description="List Onfleet route plans with task states and distance/duration metrics.",
            input_schema=_schema(
                {
                    "worker": {"type": "string"},
                    "team": {"type": "string"},
                    "state": {"type": "string"},
                }
            ),
            handler=_onfleet_list_route_plans,
        ),
    ],
    resources=[
        McpResource(
            uri="onfleet://teams",
            name="Onfleet dispatch teams",
            description="Regional Onfleet dispatch teams and assigned drivers.",
            mime_type="application/json",
            reader=_onfleet_teams_resource,
        )
    ],
    prompts=[
        McpPrompt(
            name="plan_regional_dispatch",
            description="Review unassigned tasks and on-duty workers for a team, then optimize dispatch.",
            arguments=[
                McpPromptArgument(
                    name="team_name",
                    description="Team name (default Toronto Metro Fleet).",
                    required=False,
                )
            ],
            renderer=lambda _c, a: _prompt_msg(
                f"Plan dispatch for Onfleet team '{a.get('team_name', 'Toronto Metro Fleet')}' using "
                "list_teams, list_workers, list_tasks (state='0'), and optimize_route."
            ),
        )
    ],
)


# =============================================================================
# 7. SAMSARA (Fleet & Telematics API — custom-full)
# =============================================================================


def _samsara_req_kwargs(call: McpCallContext) -> dict[str, Any]:
    if call.user is not None:
        return {"use_bearer": True}
    api_key = call.ctx.setting("API_KEY", "samsara_api_local") or "samsara_api_local"
    return {"headers": {"Authorization": f"Bearer {api_key}"}}


async def _samsara_list_vehicles(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = {
        "limit": args.get("limit"),
        "after": args.get("after"),
        "tagIds": _csv_param(args.get("tag_ids")),
        "createdAfterTime": args.get("created_after_time"),
        "updatedAfterTime": args.get("updated_after_time"),
    }
    return await call.api_json("GET", "/fleet/vehicles", params=params, **_samsara_req_kwargs(call))


async def _samsara_get_vehicle_locations(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = {
        "limit": args.get("limit"),
        "after": args.get("after"),
        "vehicleIds": _csv_param(args.get("vehicle_ids")),
        "tagIds": _csv_param(args.get("tag_ids")),
    }
    return await call.api_json("GET", "/fleet/vehicles/locations", params=params, **_samsara_req_kwargs(call))


async def _samsara_get_vehicle_stats(call: McpCallContext, args: dict[str, Any]) -> Any:
    types_val = _csv_param(args.get("types")) or "gps,obdOdometerMeters,fuelPercents,engineStates"
    params = {
        "types": types_val,
        "limit": args.get("limit"),
        "after": args.get("after"),
        "vehicleIds": _csv_param(args.get("vehicle_ids")),
        "tagIds": _csv_param(args.get("tag_ids")),
    }
    return await call.api_json("GET", "/fleet/vehicles/stats", params=params, **_samsara_req_kwargs(call))


async def _samsara_list_drivers(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = {
        "limit": args.get("limit"),
        "after": args.get("after"),
        "driverActivationStatus": args.get("driver_activation_status"),
        "tagIds": _csv_param(args.get("tag_ids")),
    }
    return await call.api_json("GET", "/fleet/drivers", params=params, **_samsara_req_kwargs(call))


async def _samsara_get_hos_clocks(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = {
        "limit": args.get("limit"),
        "after": args.get("after"),
        "driverIds": _csv_param(args.get("driver_ids")),
        "tagIds": _csv_param(args.get("tag_ids")),
    }
    return await call.api_json("GET", "/fleet/hos/clocks", params=params, **_samsara_req_kwargs(call))


async def _samsara_list_addresses(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = {
        "limit": args.get("limit"),
        "after": args.get("after"),
        "tagIds": _csv_param(args.get("tag_ids")),
        "createdAfterTime": args.get("created_after_time"),
    }
    return await call.api_json("GET", "/addresses", params=params, **_samsara_req_kwargs(call))


async def _samsara_list_routes(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = {
        "limit": args.get("limit"),
        "after": args.get("after"),
        "startTime": args.get("start_time"),
        "endTime": args.get("end_time"),
        "tagIds": _csv_param(args.get("tag_ids")),
    }
    return await call.api_json("GET", "/fleet/routes", params=params, **_samsara_req_kwargs(call))


async def _samsara_create_route(call: McpCallContext, args: dict[str, Any]) -> Any:
    payload: dict[str, Any] = {
        "name": str(args["name"]),
        "stops": args["stops"],
    }
    mapping = {
        "driver_id": "driverId",
        "vehicle_id": "vehicleId",
        "tag_ids": "tagIds",
        "scheduled_route_start_time": "scheduledRouteStartTime",
        "scheduled_route_end_time": "scheduledRouteEndTime",
        "notes": "notes",
        "external_ids": "externalIds",
    }
    for src_key, wire_key in mapping.items():
        if args.get(src_key) is not None:
            payload[wire_key] = args[src_key]
    return await call.api_json("POST", "/fleet/routes", json_body=payload, **_samsara_req_kwargs(call))


async def _samsara_vehicles_resource(call: McpCallContext) -> str:
    return _json_resource(await _samsara_list_vehicles(call, {}))


SAMSARA_SPEC = McpServerSpec(
    provider="samsara",
    server_name="samsara-mcp",
    server_version=SERVER_VERSION,
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "Custom full-coverage MCP server for Samsara Fleet, Telematics & Dispatch API "
        "(vehicles, GPS locations, telematics stats, drivers, HOS clocks, addresses/geofences, dispatch routes)."
    ),
    instructions=(
        "Samsara Fleet & Dispatch MCP server for inspecting vehicles, live GPS/telematics stats, "
        "driver HOS clocks, geofenced addresses, and dispatch routes."
    ),
    tools=[
        McpTool(
            name="list_vehicles",
            description="List fleet vehicles with depot tags and driver assignments.",
            input_schema=_schema(
                {
                    "limit": {"type": "integer"},
                    "after": {"type": "string"},
                    "tag_ids": {"type": "array", "items": {"type": "string"}},
                    "created_after_time": {"type": "string"},
                    "updated_after_time": {"type": "string"},
                }
            ),
            handler=_samsara_list_vehicles,
        ),
        McpTool(
            name="get_vehicle_locations",
            description="Get current GPS location snapshot for fleet vehicles.",
            input_schema=_schema(
                {
                    "limit": {"type": "integer"},
                    "after": {"type": "string"},
                    "vehicle_ids": {"type": "array", "items": {"type": "string"}},
                    "tag_ids": {"type": "array", "items": {"type": "string"}},
                }
            ),
            handler=_samsara_get_vehicle_locations,
        ),
        McpTool(
            name="get_vehicle_stats",
            description="Get vehicle telematics stats (gps, obdOdometerMeters, fuelPercents, engineStates, faultCodes).",
            input_schema=_schema(
                {
                    "types": {
                        "description": "Comma-separated string or array of stat types.",
                    },
                    "limit": {"type": "integer"},
                    "after": {"type": "string"},
                    "vehicle_ids": {"type": "array", "items": {"type": "string"}},
                    "tag_ids": {"type": "array", "items": {"type": "string"}},
                }
            ),
            handler=_samsara_get_vehicle_stats,
        ),
        McpTool(
            name="list_drivers",
            description="List fleet drivers with ELD settings and assigned vehicles.",
            input_schema=_schema(
                {
                    "limit": {"type": "integer"},
                    "after": {"type": "string"},
                    "driver_activation_status": {"type": "string", "enum": ["active", "deactivated"]},
                    "tag_ids": {"type": "array", "items": {"type": "string"}},
                }
            ),
            handler=_samsara_list_drivers,
        ),
        McpTool(
            name="get_hos_clocks",
            description="Retrieve current Hours of Service (HOS) duty status and remaining clocks.",
            input_schema=_schema(
                {
                    "limit": {"type": "integer"},
                    "after": {"type": "string"},
                    "driver_ids": {"type": "array", "items": {"type": "string"}},
                    "tag_ids": {"type": "array", "items": {"type": "string"}},
                }
            ),
            handler=_samsara_get_hos_clocks,
        ),
        McpTool(
            name="list_addresses",
            description="List depot yards and client geofenced addresses.",
            input_schema=_schema(
                {
                    "limit": {"type": "integer"},
                    "after": {"type": "string"},
                    "tag_ids": {"type": "array", "items": {"type": "string"}},
                    "created_after_time": {"type": "string"},
                }
            ),
            handler=_samsara_list_addresses,
        ),
        McpTool(
            name="list_routes",
            description="List dispatch routes with stops, windows, and ETAs.",
            input_schema=_schema(
                {
                    "limit": {"type": "integer"},
                    "after": {"type": "string"},
                    "start_time": {"type": "string"},
                    "end_time": {"type": "string"},
                    "tag_ids": {"type": "array", "items": {"type": "string"}},
                }
            ),
            handler=_samsara_list_routes,
        ),
        McpTool(
            name="create_route",
            description="Create a new dispatch route with stops and optional driver/vehicle assignment.",
            input_schema=_schema(
                {
                    "name": {"type": "string", "description": "Route name."},
                    "stops": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "Stops [{addressId | singleUseLocation, name?, scheduledArrivalTime?}].",
                    },
                    "driver_id": {"type": "string"},
                    "vehicle_id": {"type": "string"},
                    "tag_ids": {"type": "array", "items": {"type": "string"}},
                    "scheduled_route_start_time": {"type": "string"},
                    "scheduled_route_end_time": {"type": "string"},
                    "notes": {"type": "string"},
                    "external_ids": {"type": "object"},
                },
                required=["name", "stops"],
            ),
            handler=_samsara_create_route,
        ),
    ],
    resources=[
        McpResource(
            uri="samsara://vehicles",
            name="Samsara fleet vehicles",
            description="Fleet vehicles seeded from Halcyon Advisory Group depots.",
            mime_type="application/json",
            reader=_samsara_vehicles_resource,
        )
    ],
    prompts=[
        McpPrompt(
            name="fleet_compliance_briefing",
            description="Summarize live vehicle telemetry, driver HOS clocks, and active dispatch routes.",
            arguments=[
                McpPromptArgument(
                    name="depot_tag",
                    description="Optional Samsara depot tag ID.",
                    required=False,
                )
            ],
            renderer=lambda _c, a: _prompt_msg(
                "Prepare a Samsara fleet compliance briefing"
                + (f" for depot tag '{a['depot_tag']}'" if a.get("depot_tag") else "")
                + " using get_vehicle_stats, get_hos_clocks, and list_routes."
            ),
        )
    ],
)


# =============================================================================
# 8. PROJECT44 (Multimodal Visibility API v4 — custom-full)
# =============================================================================


def _p44_req_kwargs(call: McpCallContext) -> dict[str, Any]:
    if call.user is not None:
        return {"use_bearer": True}
    cid = call.ctx.setting("CLIENT_ID", "p44_client_local") or "p44_client_local"
    csec = call.ctx.setting("CLIENT_SECRET", "p44_secret_local") or "p44_secret_local"
    return {"auth": (cid, csec)}


async def _p44_list_shipments(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = {
        "page": args.get("page"),
        "size": args.get("size"),
        "mode": args.get("mode"),
        "status": args.get("status"),
        "carrierScac": args.get("carrier_scac"),
        "warehouseId": args.get("warehouse_id"),
        "clientId": args.get("client_id"),
        "billOfLading": args.get("bill_of_lading"),
        "orderNumber": args.get("order_number"),
        "proNumber": args.get("pro_number"),
        "containerId": args.get("container_id"),
        "identifierType": args.get("identifier_type"),
        "identifierValue": args.get("identifier_value"),
    }
    return await call.api_json("GET", "/api/v4/shipments", params=params, **_p44_req_kwargs(call))


async def _p44_get_shipment_tracking(call: McpCallContext, args: dict[str, Any]) -> Any:
    sid = quote(str(args["shipment_id"]), safe="")
    return await call.api_json("GET", f"/api/v4/shipments/{sid}/tracking", **_p44_req_kwargs(call))


async def _p44_get_shipment_eta(call: McpCallContext, args: dict[str, Any]) -> Any:
    sid = quote(str(args["shipment_id"]), safe="")
    return await call.api_json("GET", f"/api/v4/shipments/{sid}/eta", **_p44_req_kwargs(call))


async def _p44_post_tracking_event(call: McpCallContext, args: dict[str, Any]) -> Any:
    sid = quote(str(args["shipment_id"]), safe="")
    payload: dict[str, Any] = {"eventType": str(args["event_type"])}
    mapping = {
        "timestamp": "timestamp",
        "description": "description",
        "latitude": "latitude",
        "longitude": "longitude",
        "geo_coordinates": "geoCoordinates",
        "delay_minutes": "delayMinutes",
        "stop_number": "stopNumber",
        "signed_by": "signedBy",
        "location": "location",
    }
    for src_key, wire_key in mapping.items():
        if args.get(src_key) is not None:
            payload[wire_key] = args[src_key]
    return await call.api_json(
        "POST", f"/api/v4/shipments/{sid}/events", json_body=payload, **_p44_req_kwargs(call)
    )


async def _p44_query_ltl_rates(call: McpCallContext, args: dict[str, Any]) -> Any:
    payload: dict[str, Any] = {
        "originAddress": args["origin_address"],
        "destinationAddress": args["destination_address"],
        "lineItems": args["line_items"],
    }
    mapping = {
        "accessorial_services": "accessorialServices",
        "pickup_date": "pickupDate",
        "warehouse_id": "warehouseId",
        "client_id": "clientId",
    }
    for src_key, wire_key in mapping.items():
        if args.get(src_key) is not None:
            payload[wire_key] = args[src_key]
    return await call.api_json(
        "POST", "/api/v4/ltl/quotes/rates/query", json_body=payload, **_p44_req_kwargs(call)
    )


async def _p44_list_appointments(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = {
        "page": args.get("page"),
        "size": args.get("size"),
        "warehouseId": args.get("warehouse_id"),
        "dockDoor": args.get("dock_door"),
        "status": args.get("status"),
        "shipmentId": args.get("shipment_id"),
        "fromDateTime": args.get("from_date_time"),
        "toDateTime": args.get("to_date_time"),
    }
    return await call.api_json("GET", "/api/v4/appointments", params=params, **_p44_req_kwargs(call))


async def _p44_create_appointment(call: McpCallContext, args: dict[str, Any]) -> Any:
    payload: dict[str, Any] = {
        "warehouseId": str(args["warehouse_id"]),
        "dockDoor": str(args["dock_door"]),
        "startDateTime": str(args["start_date_time"]),
        "endDateTime": str(args["end_date_time"]),
        "appointmentType": str(args.get("appointment_type") or "OUTBOUND"),
    }
    mapping = {
        "shipment_id": "shipmentId",
        "carrier_scac": "carrierScac",
        "carrier_identifier": "carrierIdentifier",
        "driver_name": "driverName",
        "trailer_number": "trailerNumber",
        "notes": "notes",
    }
    for src_key, wire_key in mapping.items():
        if args.get(src_key) is not None:
            payload[wire_key] = args[src_key]
    return await call.api_json("POST", "/api/v4/appointments", json_body=payload, **_p44_req_kwargs(call))


async def _p44_shipments_resource(call: McpCallContext) -> str:
    return _json_resource(await _p44_list_shipments(call, {}))


PROJECT44_SPEC = McpServerSpec(
    provider="project44",
    server_name="project44-mcp",
    server_version=SERVER_VERSION,
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "Custom full-coverage MCP server for Project44 Movement / Visibility REST API v4 "
        "(multimodal shipments, tracking, predicted ETAs, telemetry events, LTL rate quotes, dock appointments)."
    ),
    instructions=(
        "Project44 Multimodal TMS & Visibility MCP server for tracking TL/LTL/Parcel/Ocean/Air "
        "shipments, quoting LTL freight rates, and scheduling warehouse dock appointments."
    ),
    tools=[
        McpTool(
            name="list_shipments",
            description="List multimodal shipments with optional mode, status, carrier, or identifier filters.",
            input_schema=_schema(
                {
                    "page": {"type": "integer"},
                    "size": {"type": "integer"},
                    "mode": {"type": "string", "enum": ["TL", "LTL", "PARCEL", "OCEAN", "AIR"]},
                    "status": {"type": "string"},
                    "carrier_scac": {"type": "string"},
                    "warehouse_id": {"type": "string"},
                    "client_id": {"type": "string"},
                    "bill_of_lading": {"type": "string"},
                    "order_number": {"type": "string"},
                    "pro_number": {"type": "string"},
                    "container_id": {"type": "string"},
                }
            ),
            handler=_p44_list_shipments,
        ),
        McpTool(
            name="get_shipment_tracking",
            description="Retrieve full tracking view (stops, latest status, predicted ETA, and event history).",
            input_schema=_schema(
                {"shipment_id": {"type": "string", "description": "Shipment UUID."}},
                required=["shipment_id"],
            ),
            handler=_p44_get_shipment_tracking,
        ),
        McpTool(
            name="get_shipment_eta",
            description="Retrieve predicted ETA, delay risk, remaining distance, and latest GPS coordinates.",
            input_schema=_schema(
                {"shipment_id": {"type": "string", "description": "Shipment UUID."}},
                required=["shipment_id"],
            ),
            handler=_p44_get_shipment_eta,
        ),
        McpTool(
            name="post_tracking_event",
            description="Post a carrier milestone, GPS telemetry, or delay exception event for a shipment.",
            input_schema=_schema(
                {
                    "shipment_id": {"type": "string"},
                    "event_type": {
                        "type": "string",
                        "description": "e.g. IN_TRANSIT, DELAYED_TRAFFIC, DELIVERED.",
                    },
                    "timestamp": {"type": "string"},
                    "description": {"type": "string"},
                    "latitude": {"type": "number"},
                    "longitude": {"type": "number"},
                    "geo_coordinates": {"type": "object"},
                    "delay_minutes": {"type": "integer"},
                    "stop_number": {"type": "integer"},
                    "signed_by": {"type": "string"},
                    "location": {"type": "object"},
                },
                required=["shipment_id", "event_type"],
            ),
            handler=_p44_post_tracking_event,
        ),
        McpTool(
            name="query_ltl_rates",
            description="Request multi-carrier LTL/TL freight rate quotes by origin, destination, and freight class.",
            input_schema=_schema(
                {
                    "origin_address": {
                        "type": "object",
                        "description": "{postalCode?, city?, state?, country?}.",
                    },
                    "destination_address": {
                        "type": "object",
                        "description": "{postalCode?, city?, state?, country?}.",
                    },
                    "line_items": {
                        "type": "array",
                        "items": {"type": "object"},
                        "description": "Items [{totalWeight, freightClass, packagingType?, packageUnits?}].",
                    },
                    "accessorial_services": {"type": "array", "items": {"type": "string"}},
                    "pickup_date": {"type": "string"},
                    "warehouse_id": {"type": "string"},
                    "client_id": {"type": "string"},
                },
                required=["origin_address", "destination_address", "line_items"],
            ),
            handler=_p44_query_ltl_rates,
        ),
        McpTool(
            name="list_appointments",
            description="List warehouse dock appointments.",
            input_schema=_schema(
                {
                    "page": {"type": "integer"},
                    "size": {"type": "integer"},
                    "warehouse_id": {"type": "string"},
                    "dock_door": {"type": "string"},
                    "status": {"type": "string"},
                    "shipment_id": {"type": "string"},
                    "from_date_time": {"type": "string"},
                    "to_date_time": {"type": "string"},
                }
            ),
            handler=_p44_list_appointments,
        ),
        McpTool(
            name="create_appointment",
            description="Schedule a warehouse dock appointment with automatic dock-slot conflict detection.",
            input_schema=_schema(
                {
                    "warehouse_id": {"type": "string", "description": "Warehouse ID (e.g. wh-01)."},
                    "dock_door": {"type": "string", "description": "Dock door (DOCK-01..DOCK-08)."},
                    "start_date_time": {"type": "string", "description": "ISO-8601 start timestamp."},
                    "end_date_time": {"type": "string", "description": "ISO-8601 end timestamp."},
                    "appointment_type": {"type": "string", "enum": ["INBOUND", "OUTBOUND"]},
                    "shipment_id": {"type": "string"},
                    "carrier_scac": {"type": "string"},
                    "driver_name": {"type": "string"},
                    "trailer_number": {"type": "string"},
                    "notes": {"type": "string"},
                },
                required=["warehouse_id", "dock_door", "start_date_time", "end_date_time"],
            ),
            handler=_p44_create_appointment,
        ),
    ],
    resources=[
        McpResource(
            uri="project44://shipments",
            name="Project44 shipments",
            description="Multimodal shipments tracked in Project44 v4.",
            mime_type="application/json",
            reader=_p44_shipments_resource,
        )
    ],
    prompts=[
        McpPrompt(
            name="shipment_exception_triage",
            description="Triage at-risk or delayed multimodal shipments and coordinate dock appointments.",
            arguments=[
                McpPromptArgument(
                    name="mode",
                    description="Optional mode filter (TL, LTL, PARCEL, OCEAN, AIR).",
                    required=False,
                )
            ],
            renderer=lambda _c, a: _prompt_msg(
                "Triage Project44 shipments"
                + (f" for mode {a['mode']}" if a.get("mode") else "")
                + " using list_shipments, get_shipment_eta, and list_appointments."
            ),
        )
    ],
)


# =============================================================================
# 9. EASYPOST (Parcel Tracking API v2 — custom-full)
# =============================================================================


def _easypost_req_kwargs(call: McpCallContext) -> dict[str, Any]:
    if call.user is not None:
        return {"use_bearer": True}
    api_key = call.ctx.setting("API_KEY", "EZTK_local") or "EZTK_local"
    return {"auth": (api_key, "")}


async def _ep_list_trackers(call: McpCallContext, args: dict[str, Any]) -> Any:
    params = {
        "carrier": args.get("carrier"),
        "tracking_code": args.get("tracking_code"),
        "page_size": args.get("page_size"),
        "before_id": args.get("before_id"),
        "after_id": args.get("after_id"),
        "start_datetime": args.get("start_datetime"),
        "end_datetime": args.get("end_datetime"),
    }
    return await call.api_json("GET", "/v2/trackers", params=params, **_easypost_req_kwargs(call))


async def _ep_create_tracker(call: McpCallContext, args: dict[str, Any]) -> Any:
    tracker: dict[str, Any] = {"tracking_code": str(args["tracking_code"])}
    if args.get("carrier") is not None:
        tracker["carrier"] = str(args["carrier"])
    if args.get("is_return") is not None:
        tracker["options"] = {"is_return": bool(args["is_return"])}
    return await call.api_json(
        "POST", "/v2/trackers", json_body={"tracker": tracker}, **_easypost_req_kwargs(call)
    )


async def _ep_get_tracker(call: McpCallContext, args: dict[str, Any]) -> Any:
    tid = quote(str(args["tracker_id"]), safe="")
    return await call.api_json("GET", f"/v2/trackers/{tid}", **_easypost_req_kwargs(call))


async def _ep_delete_tracker(call: McpCallContext, args: dict[str, Any]) -> Any:
    tid = quote(str(args["tracker_id"]), safe="")
    return await call.api_json("DELETE", f"/v2/trackers/{tid}", **_easypost_req_kwargs(call))


async def _ep_list_webhooks(call: McpCallContext, _args: dict[str, Any]) -> Any:
    return await call.api_json("GET", "/v2/webhooks", **_easypost_req_kwargs(call))


async def _ep_trackers_resource(call: McpCallContext) -> str:
    return _json_resource(await _ep_list_trackers(call, {}))


EASYPOST_SPEC = McpServerSpec(
    provider="easypost",
    server_name="easypost-mcp",
    server_version=SERVER_VERSION,
    matches_official=False,
    official_status="custom-full",
    official_reference=None,
    official_notes=(
        "Custom full-coverage MCP server for EasyPost Parcel Tracking REST API v2 "
        "(list, create, retrieve, and delete trackers, plus webhook inspection)."
    ),
    instructions=("EasyPost Parcel Tracking MCP server for managing test-mode parcel trackers and webhooks."),
    tools=[
        McpTool(
            name="list_trackers",
            description="List parcel trackers with optional carrier, tracking code, and pagination filters.",
            input_schema=_schema(
                {
                    "carrier": {"type": "string"},
                    "tracking_code": {"type": "string"},
                    "page_size": {"type": "integer", "description": "1-100 (default 20)."},
                    "before_id": {"type": "string"},
                    "after_id": {"type": "string"},
                    "start_datetime": {"type": "string"},
                    "end_datetime": {"type": "string"},
                }
            ),
            handler=_ep_list_trackers,
        ),
        McpTool(
            name="create_tracker",
            description="Create (or reuse) a parcel tracker for a tracking code and optional carrier.",
            input_schema=_schema(
                {
                    "tracking_code": {"type": "string", "description": "e.g. EZ2000000002 or 1Z..."},
                    "carrier": {"type": "string", "description": "Optional carrier (USPS, UPS, FedEx...)."},
                    "is_return": {"type": "boolean", "description": "Mark tracker as a return shipment."},
                },
                required=["tracking_code"],
            ),
            handler=_ep_create_tracker,
        ),
        McpTool(
            name="get_tracker",
            description="Retrieve a single parcel tracker and its scan history.",
            input_schema=_schema(
                {"tracker_id": {"type": "string", "description": "Tracker ID (trk_...)."}},
                required=["tracker_id"],
            ),
            handler=_ep_get_tracker,
        ),
        McpTool(
            name="delete_tracker",
            description="Delete a parcel tracker to stop tracking.",
            input_schema=_schema(
                {"tracker_id": {"type": "string", "description": "Tracker ID (trk_...)."}},
                required=["tracker_id"],
            ),
            handler=_ep_delete_tracker,
        ),
        McpTool(
            name="list_webhooks",
            description="List configured EasyPost webhook subscriptions.",
            input_schema=_schema(),
            handler=_ep_list_webhooks,
        ),
    ],
    resources=[
        McpResource(
            uri="easypost://trackers",
            name="EasyPost trackers",
            description="Parcel trackers seeded for Halcyon Advisory Group clients.",
            mime_type="application/json",
            reader=_ep_trackers_resource,
        )
    ],
    prompts=[
        McpPrompt(
            name="track_parcel_exceptions",
            description="Inspect parcel tracker statuses and flag delayed or failed deliveries.",
            arguments=[
                McpPromptArgument(
                    name="carrier",
                    description="Optional carrier filter (default USPS).",
                    required=False,
                )
            ],
            renderer=lambda _c, a: _prompt_msg(
                f"List EasyPost parcel trackers for carrier '{a.get('carrier', 'USPS')}' using "
                "list_trackers and inspect any non-delivered parcels with get_tracker."
            ),
        )
    ],
)


async def _aws_s3_command(call: McpCallContext, args: dict[str, Any]) -> Any:
    """Parse a small subset of CLI syntax without invoking a shell or the real CLI."""
    import shlex

    words = shlex.split(args["cli_command"])
    if words[:2] != ["aws", "s3api"] or len(words) < 3:
        raise ValueError("Only local aws s3api reads are available.")
    if words[2:] == ["list-buckets"]:
        result = await _s3_list_buckets(call, {})
        return {
            "Buckets": [
                {"Name": b["name"], "CreationDate": b.get("creation_date")} for b in result["buckets"]
            ]
        }
    if words[2] == "list-objects-v2" and len(words[3:]) % 2 == 0:
        options = {}
        for field, value in zip(words[3::2], words[4::2], strict=True):
            if field not in ("--bucket", "--prefix", "--max-keys", "--delimiter", "--continuation-token"):
                raise ValueError("Unsupported S3 option.")
            options[field[2:].replace("-", "_")] = value
        return await _s3_list_objects(call, options)
    raise ValueError("Unsupported S3 operation.")


S3_SPEC.tools.append(
    tool(
        "aws___call_aws",
        "Read local S3 bucket or object lists.",
        _aws_s3_command,
        {"cli_command": {"type": "string"}},
        "cli_command",
    )
)
FILESYSTEM_SPEC.tools.append(
    tool(
        "read_text_file",
        "Read UTF-8 text from a permitted file.",
        _fs_read_file,
        {
            "path": {"type": "string"},
            "head": {"type": "integer", "minimum": 0},
            "tail": {"type": "integer", "minimum": 0},
        },
        "path",
    )
)

SPECS: dict[str, McpServerSpec] = {
    "filesystem": FILESYSTEM_SPEC,
    "s3": S3_SPEC,
    "sftp": SFTP_SPEC,
    "shipbob": SHIPBOB_SPEC,
    "cin7": CIN7_SPEC,
    "onfleet": ONFLEET_SPEC,
    "samsara": SAMSARA_SPEC,
    "project44": PROJECT44_SPEC,
    "easypost": EASYPOST_SPEC,
}
