# Virtual POSIX Filesystem & WebDAV

A wire-compatible virtual POSIX filesystem emulator with mount tables (`memfs`, `tmpfs`, `worldfs`,
`bind`, and copy-on-write `overlay`), byte/inode quotas, POSIX ownership and permissions (including
sticky bits), symlinks, hardlinks, extended attributes, a REST API under `/v1`, and an RFC 4918
WebDAV server under `/dav`.

* Provider name `filesystem`, gateway prefix `/filesystem`, dedicated port `44150`.
* All mutable state (volumes, inodes, mounts, events, webhooks, and WebDAV locks) lives inside the
  provider's `Store`, so `hub.reset()` and `/_emulator/snapshots` restore the entire filesystem
  instantaneously.

## Hosts

| Host | Used for |
| --- | --- |
| `fs.halcyonadvisory.example` | `/v1/...` POSIX REST API, mount/volume management, webhooks, and `/_emulator/*` control plane |
| `webdav.halcyonadvisory.example` | `/dav` and `/dav/{path}` RFC 4918 WebDAV server |

Both hostnames route to the same FastAPI application, so either host (or gateway prefix `/filesystem`)
can reach both `/v1` and `/dav`.

```python
import base64
import httpx
from emulators.core.hub import EmulatorHub

hub = EmulatorHub(providers=["filesystem"], anchor="2026-10-16", webhook_mode="sync")
auth = {"Authorization": "Basic " + base64.b64encode(b"maya.chen:halcyon").decode()}

async with httpx.AsyncClient(transport=hub.async_transport()) as client:
    mounts = await client.get("https://fs.halcyonadvisory.example/v1/mounts", headers=auth)
    readme = await client.get("https://fs.halcyonadvisory.example/v1/files/home/maya.chen/README.txt", headers=auth)
```

## Authentication and test credentials

Every `/v1` and `/dav` endpoint authenticates the caller into a deterministic `PosixIdentity`
(UID, primary GID, supplementary groups from Halcyon departments and groups, and `is_root` for
admins) and enforces POSIX permission checks (`R_OK`, `W_OK`, `X_OK`, sticky bit, read-only mounts).
Missing or invalid credentials return `401` with `WWW-Authenticate: Basic realm="Halcyon FS", Bearer`.

| Method | Credentials | POSIX Identity |
| --- | --- | --- |
| HTTP Basic (admin) | `admin:admin` (or `root:admin`; override password via `EMULATORS_FILESYSTEM_ADMIN_PASSWORD`) | `root` (`uid=0`, `gid=0`, `is_root=True`) |
| HTTP Basic (employee) | `<username>:halcyon` (e.g. `maya.chen:halcyon`) for any active Halcyon employee | Employee UID (`1001+`), department primary GID (`2001+`), `staff` (`100`), group GIDs (`3001+`) |
| Bearer token (delegated) | `POST /_emulator/tokens {"user": "p018"}` (person id, username, or email) | Matching employee's `PosixIdentity` |
| Bearer token (app-only) | `POST /_emulator/tokens {"app_only": true}` | `root` (`uid=0`, `is_root=True`) |

Departed (inactive) employees are rejected for HTTP Basic authentication.

## Seeded data

Seeded deterministically from the shared Halcyon Advisory Group world via `VfsEngine.seed_default_world()`:

| Mountpoint | Mount ID | Type | Flags / Quotas | Contents |
| --- | --- | --- | --- | --- |
| `/` | `mnt-root` | `memfs` | `rw` | Root hierarchy (`/home`, `/etc`, `/var`, `/var/log`, `/mnt`, `/srv`, `/srv/shared`, `/tmp`) |
| `/tmp` | `mnt-tmp` | `tmpfs` | `rw,noexec,nosuid`, mode `01777` (sticky), `10 MiB` byte quota, `500` inode quota | Shared temporary scratch space with sticky-bit deletion protection |
| `/mnt/world` | `mnt-world` | `worldfs` | `rw` | Team spaces and Halcyon documents (real DOCX/XLSX/PPTX/PDF/CSV/MD/PNG bytes rendered lazily on first read/stat; restricted docs are mode `0600`) |
| `/mnt/archive` | `mnt-archive` | `bind` | `ro` | Read-only bind mount of `/mnt/world` (writes fail with `403 EROFS`) |
| `/mnt/workspace` | `mnt-workspace` | `overlay` | `rw`, `upperdir=workspace-upper`, `lowerdir=world` | Copy-on-write overlay over `world` (edits copy-up, deletes create whiteouts, recreated deleted dirs become opaque) |

Additional seeded entries:

* **Home directories**: `/home/<username>` (mode `0750`, owned by the employee and their primary department group) with `README.txt` (`0640`) for all 45 active employees (e.g. `/home/maya.chen/README.txt`, `p018`).
* **System files**: `/etc/passwd`, `/etc/group`, `/etc/fstab`, and `/etc/hostname` (`halcyon-advisory-fs`).
* **Symlink**: `/srv/shared/docs -> /mnt/world`.

## REST API endpoints (`/v1`)

Errors use `{"error": {"code": "<POSIX code>", "message": "...", "errno": <int>, "path": "..."}}`.

### Mounts, volumes, and disk usage

| Method | Path | Notes |
| --- | --- | --- |
| `GET` | `/v1/mounts` | Active mounts with `statvfs` summary; `?format=mtab` returns `text/plain` `/proc/mounts` format |
| `POST` | `/v1/mounts` | Root/admin only (`403 EPERM` otherwise). Mount `memfs`, `tmpfs`, `worldfs`, `bind`, or `overlay` (`target`, `source`, `fstype`, `readonly`, `noexec`, `nosuid`, `quota_bytes`, `quota_inodes`, `upper_volume`, `lower_volumes`, `subroot`, `create_target`). Emits `fs.mounted` |
| `GET` | `/v1/mounts/{mount_id}` | Inspect one mount (by id or target) + `statvfs` |
| `PATCH` | `/v1/mounts/{mount_id}` | Root/admin only. Remount with updated `readonly`, `noexec`, `nosuid`, `quota_bytes`, or `quota_inodes` |
| `DELETE` | `/v1/mounts/{mount_id}` | Root/admin only. Unmount (`?force=true` unmounts child mounts; `409 EBUSY` for `/` or active child mounts). Emits `fs.unmounted` |
| `GET` | `/v1/volumes` | List backing volumes |
| `POST` | `/v1/volumes` | Root/admin only. Create a backing volume (`name`, `fstype`, `quota_bytes`, `quota_inodes`, `root_mode`) |
| `GET` | `/v1/volumes/{volume_id}` | Inspect backing volume |
| `DELETE` | `/v1/volumes/{volume_id}` | Root/admin only. Delete an unmounted volume (`409 EBUSY` if mounted) |
| `GET` | `/v1/df` | `statvfs` for every active mount, or `?path=/tmp` for a single path |

### POSIX filesystem operations

| Method | Path | Notes |
| --- | --- | --- |
| `GET` | `/v1/stat?path=...` | Stat following symlinks (full POSIX metadata, `etag`, `mime_type`, `xattrs`) |
| `GET` | `/v1/lstat?path=...` | Stat without following final symlink |
| `GET` | `/v1/realpath?path=...` | Resolve symlinks to canonical path (`400 ELOOP` on symlink cycles) |
| `GET` | `/v1/ls?path=/&limit=100&cursor=...` | Paginated directory listing with POSIX stat entries |
| `GET` | `/v1/tree?path=/&depth=3` | Recursive directory tree up to `depth` (0–20) |
| `GET`, `HEAD` | `/v1/files/{path}` | Download raw bytes with `Content-Type`, `ETag`, `Last-Modified`, `Accept-Ranges: bytes`, `Range` (`206`/`416`), `If-None-Match` (`304`), `If-Match` (`412`) |
| `PUT` | `/v1/files/{path}` | Write raw bytes; supports `?offset=&truncate=&create=&exclusive=&mode=`, `If-Match` / `If-None-Match` (`412`). Emits `fs.created` / `fs.modified`, and `fs.quota_exceeded` on `507 ENOSPC` |
| `POST` | `/v1/mkdir` | `{"path", "parents", "mode"}` -> `201` |
| `POST` | `/v1/symlink` | `{"target", "link_path"}` -> `201` |
| `GET` | `/v1/readlink?path=...` | Read symlink target |
| `POST` | `/v1/link` | `{"src", "dst"}` — POSIX hard link (`409 EXDEV` across mounts) |
| `POST` | `/v1/rename` | `{"src", "dst", "replace": true, "allow_cross_mount": false}` (`409 EXDEV` across mounts unless `allow_cross_mount=true`). Emits `fs.renamed` |
| `POST` | `/v1/copy` | `{"src", "dst", "recursive": false, "overwrite": true}` -> `201` |
| `DELETE` | `/v1/rm?path=...&recursive=false` | Remove file, symlink, empty directory (`409 ENOTEMPTY` if non-empty), or recursive tree. Emits `fs.deleted` |
| `POST` | `/v1/chmod` | `{"path", "mode": "0755" \| 493}` |
| `POST` | `/v1/chown` | `{"path", "uid", "gid"}` (root required to change owner; `403 EPERM` otherwise) |
| `POST` | `/v1/truncate` | `{"path", "size"}` — shrink or zero-extend file |
| `GET`, `PUT`, `DELETE` | `/v1/xattrs` | List (`?path=`), set (`{"path", "name", "value"}`), or delete (`?path=&name=`, `404 ENODATA` if unset) extended attributes |
| `GET` | `/v1/search` | `?path=/&pattern=*.pdf&kind=file&mount_id=&limit=100` |
| `GET` | `/v1/events` | `?since=0&limit=100` — bounded ring buffer of filesystem mutations |

## WebDAV RFC 4918 (`/dav` and `/dav/{path}`)

All WebDAV XML responses use `Content-Type: application/xml; charset="utf-8"`.

| Method | Path | Behavior |
| --- | --- | --- |
| `OPTIONS` | `/dav`, `/dav/{path}` | Returns `DAV: 1, 2`, `MS-Author-Via: DAV`, and `Allow` header |
| `PROPFIND` | `/dav`, `/dav/{path}` | Supports `Depth: 0`, `1`, `infinity`, `<D:allprop/>`, `<D:propname/>`, and `<D:prop>` (returning `200 OK` and `404 Not Found` propstats). Includes live properties (`displayname`, `resourcetype`, `getcontentlength`, `getcontenttype`, `getetag`, `getlastmodified`, `creationdate`, `supportedlock`, `lockdiscovery`) and dead properties backed by VFS xattrs |
| `PROPPATCH` | `/dav/{path}` | Applies `<D:set>` and `<D:remove>` dead properties to VFS xattrs; rejects protected live properties with `403 Forbidden` propstat; returns `207 Multi-Status` |
| `MKCOL` | `/dav/{path}` | Creates directory (`201 Created`, `405` if exists, `409` if parent missing, `415` if non-empty body) |
| `GET`, `HEAD` | `/dav`, `/dav/{path}` | Serves file bytes with `ETag`, `Range` (`206`/`416`), `If-None-Match` (`304`), `If-Match` (`412`); HTML index for collections |
| `PUT` | `/dav/{path}` | Creates (`201`) or updates (`204`) file; `409` if parent missing; enforces active locks (`423 Locked`) |
| `DELETE` | `/dav/{path}` | Recursively deletes resource or collection (`204`); enforces locks (`423`) and read-only mounts (`403`) |
| `COPY`, `MOVE` | `/dav/{path}` | Parses `Destination` (absolute URL or `/dav/...` path), `Overwrite` (`T` default, `F` -> `412`), and `Depth` (`0`/`infinity`). Returns `201` or `204`; enforces locks (`423`) |
| `LOCK`, `UNLOCK` | `/dav/{path}` | Exclusive and shared write locks stored in `dav_locks` with `opaquelocktoken:<uuid>`, `Lock-Token` header, `Timeout` (`Second-N` / `Infinite` synced to `ctx.clock`), empty-body lock refresh, and `If: (<opaquelocktoken:...>)` enforcement |

## Webhooks

Manage subscriptions via `GET /v1/webhooks`, `POST /v1/webhooks`, and `DELETE /v1/webhooks/{id}`.

* Supported events: `fs.created`, `fs.modified`, `fs.deleted`, `fs.renamed`, `fs.mounted`, `fs.unmounted`, `fs.quota_exceeded` (or `"*"` for all). Optional `path_prefix` filters deliveries to a subtree.
* Deliveries are JSON payloads (`{"id", "type", "timestamp", "actor", "data"}`) dispatched via `ctx.webhooks.deliver`.
* Signature header: `X-FS-Signature: sha256=<hmac_sha256_hex(secret, raw_body)>` along with `X-FS-Event`, `X-FS-Event-Id`, and `X-FS-Webhook-Id`.

## Actions (`POST /_emulator/actions/<name>`)

| Action | Payload | Effect |
| --- | --- | --- |
| `mount` | `{target, source, fstype, readonly, noexec, nosuid, quota_bytes, quota_inodes, upper_volume, lower_volumes, subroot, create_target}` | Mount a filesystem as root and emit `fs.mounted` |
| `unmount` | `{mount_id \| target, force}` | Unmount an active mount as root and emit `fs.unmounted` |
| `remount` | `{mount_id \| target, readonly, noexec, nosuid, quota_bytes, quota_inodes}` | Update mount flags or volume quotas as root |
| `drop_file` | `{path, content \| content_base64, user, mode, mkdir_parents}` | Write a file directly into the VFS (creating parents by default) and emit `fs.created`/`fs.modified` |
| `fill_quota` | `{mount \| path, leave_free_bytes, filename}` | Fill a quota-limited mount (default `/tmp`) with a `.quota_filler` file so subsequent writes trigger `507 ENOSPC` |

## Known gaps

* **Multi-range HTTP requests**: `Range` parses the first byte range in a header rather than emitting `multipart/byteranges`.
* **WebDAV `If` header grammar**: Lock token extraction matches `opaquelocktoken:...` tokens anywhere in `If` / `Lock-Token`, rather than evaluating full RFC 4918 tagged-list boolean expressions with ETag predicates.
* **WebDAV `PROPFIND` `Depth: infinity`**: Capped at 20 directory levels to prevent excessive traversal.
* **POSIX special files & execution**: FIFOs, device nodes, and `execve` enforcement for `noexec`/`nosuid` are represented in mount flags/metadata only.
* **Event ring buffer**: `GET /v1/events` retains the most recent 500 runtime mutations (seeded setup events are cleared at the end of `seed()`).
