"""SFTP VFS layer: seeding, chroot jails, virtual folders, permissions, quotas, events, and cross-hub bridge."""

from __future__ import annotations

import json
import posixpath
from typing import TYPE_CHECKING, Any

from emulators.core.clock import isoformat_z
from emulators.core.store import Record
from emulators.core.webhooks import hmac_sha256_hex
from emulators.providers._vfs import (
    ROOT_IDENTITY,
    PosixIdentity,
    VfsEngine,
    VfsError,
    normpath,
    world_directory,
)

from .keys import (
    host_ed25519_key,
    maya_test_ed25519_key,
    parse_openssh_public_key,
    public_key_to_openssh,
)

if TYPE_CHECKING:
    from emulators.core.provider import ProviderContext

USERS_COLL = "sftp_users"
FOLDERS_COLL = "sftp_folders"
EVENTS_COLL = "sftp_events"
WEBHOOKS_COLL = "sftp_webhooks"

DEFAULT_EMPLOYEE_PASSWORD = "halcyon"
DEFAULT_PARTNER_USERNAME = "partner-ro"
DEFAULT_PARTNER_PASSWORD = "partner-ro"

# Permission aliases matching SFTPGo's permission vocabulary.
_PERM_IMPLICATIONS: dict[str, set[str]] = {
    "delete_files": {"delete", "delete_files"},
    "delete_dirs": {"delete", "delete_dirs"},
    "delete": {"delete", "delete_files", "delete_dirs"},
    "rename_files": {"rename", "rename_files"},
    "rename_dirs": {"rename", "rename_dirs"},
    "rename": {"rename", "rename_files", "rename_dirs"},
    "overwrite": {"overwrite", "upload"},
}


def now_ms(ctx: ProviderContext) -> int:
    return int(ctx.clock.now().timestamp() * 1000)


def engine_for_provider(ctx: ProviderContext, source_provider: str | None = None) -> VfsEngine:
    """Return a :class:`VfsEngine` backed by either ``sftp`` or another hub provider's store."""
    if not source_provider or source_provider == ctx.name:
        return VfsEngine(ctx)
    other = ctx.hub.contexts.get(source_provider)
    if other is None:
        raise VfsError(
            "ENOENT",
            f"Shared VFS source provider '{source_provider}' is not loaded on this hub.",
        )
    return VfsEngine(ctx, store=other.store)


def seed_sftp_state(ctx: ProviderContext) -> None:
    """Seed deterministic SFTP VFS layout, virtual folders, and users from ``ctx.world``."""
    world = ctx.world
    anchor = world.anchor
    anchor_ts = int(anchor.timestamp())
    anchor_ms = anchor_ts * 1000
    by_key, _, _ = world_directory(world)

    # Reset host key generation counter so hub.reset() restores initial host keys.
    ctx.store.meta["sftp_host_key_gen"] = 0
    ctx.store.meta["sftp_next_user_id"] = 1
    ctx.store.meta["sftp_next_folder_id"] = 1
    ctx.store.meta["sftp_next_event_seq"] = 1
    ctx.store.meta["sftp_next_webhook_id"] = 1
    # Warm deterministic Ed25519 host key (<1ms).
    host_ed25519_key(ctx.hub.seed, 0)

    vfs = VfsEngine(ctx)
    with ctx.store.lock:
        vfs.create_volume("root", fstype="memfs", timestamp=anchor)
        vfs.mount("/", source="root", fstype="memfs", mount_id="mnt-root")

        for directory, mode in (
            ("/home", 0o755),
            ("/sftp", 0o755),
            ("/sftp/shared", 0o775),
            ("/sftp/dropzone", 0o775),
            ("/sftp/partners", 0o755),
            ("/sftp/partners/c001", 0o755),
        ):
            vfs.mkdir(directory, ROOT_IDENTITY, mode=mode, parents=True)

        # /sftp/world backed by worldfs populated lazily from ctx.world.spaces & documents.
        vfs.create_volume("world", fstype="worldfs", timestamp=anchor)
        vfs.mount("/sftp/world", source="world", fstype="worldfs", create_target=True, mount_id="mnt-world")

        world_vol = vfs._vol("world")
        spaces_by_id = {sp.id: sp for sp in world.spaces}
        for sp in world.spaces:
            if sp.kind == "team":
                vfs._seed_dir_in_volume("world", f"/{sp.slug}", 0o755, 0, 100, anchor_ts)

        for doc in world.documents:
            sp = spaces_by_id.get(doc.space_id)
            if sp is None or sp.kind != "team" or doc.trashed:
                continue
            owner_ident = by_key.get(doc.owner_id, ROOT_IDENTITY)
            rel_folder = f"/{sp.slug}/{doc.folder}" if doc.folder else f"/{sp.slug}"
            parent = vfs._seed_dir_in_volume(
                "world", rel_folder, 0o755, owner_ident.uid, owner_ident.gid, int(doc.created.timestamp())
            )
            if doc.name in parent["entries"]:
                continue
            ino = vfs._next_ino()
            mode = 0o600 if doc.restricted else 0o644
            node = vfs._make_inode_record(
                volume="world",
                ino=ino,
                kind="file",
                mode=mode,
                uid=owner_ident.uid,
                gid=owner_ident.gid,
                ts=int(doc.modified.timestamp()),
                size=0,
                lazy_doc_id=doc.id,
            )
            node["xattrs"]["user.world.doc_id"] = doc.id
            node["xattrs"]["user.world.space"] = sp.slug
            ctx.store["vfs_inodes"].put(node)
            parent["entries"][doc.name] = ino
            world_vol["used_inodes"] = int(world_vol["used_inodes"]) + 1

        # /sftp/archive: read-only bind mount of /sftp/world.
        vfs.mount(
            "/sftp/archive",
            source="/sftp/world",
            fstype="bind",
            readonly=True,
            create_target=True,
            mount_id="mnt-archive",
        )

        # Seed shared, dropzone, and partner files.
        vfs.write_bytes(
            "/sftp/shared/welcome.txt",
            f"Welcome to {world.org.name} shared SFTP folder.\n".encode(),
            ROOT_IDENTITY,
            mode=0o664,
        )
        vfs.write_bytes(
            "/sftp/dropzone/inbound-sample.csv",
            b"batch_id,client_id,amount,currency\nBATCH-001,c001,12500.00,USD\n",
            ROOT_IDENTITY,
            mode=0o664,
        )
        partner_client = next((c for c in world.clients if c.id == "c001"), None)
        partner_name = partner_client.name if partner_client else "Northwind Logistics"
        vfs.write_bytes(
            "/sftp/partners/c001/Q3-Logistics-Summary.txt",
            f"Prepared for {partner_name} ({world.org.name}).\nStatus: Approved\n".encode(),
            ROOT_IDENTITY,
            mode=0o644,
        )
        vfs.write_bytes(
            "/sftp/partners/c001/onboarding-checklist.txt",
            b"1. Verify SFTP host fingerprint\n2. Download monthly statements\n",
            ROOT_IDENTITY,
            mode=0o644,
        )

        # Seed default virtual folders.
        default_folders: list[dict[str, Any]] = [
            {
                "name": "shared",
                "mapped_path": "/sftp/shared",
                "description": "Shared read-write folder for Halcyon staff",
                "readonly": False,
                "source_provider": None,
            },
            {
                "name": "archive",
                "mapped_path": "/sftp/archive",
                "description": "Read-only archive of Halcyon world documents",
                "readonly": True,
                "source_provider": None,
            },
            {
                "name": "dropzone",
                "mapped_path": "/sftp/dropzone",
                "description": "Inbound batch file dropzone",
                "readonly": False,
                "source_provider": None,
            },
            {
                "name": "world",
                "mapped_path": "/sftp/world",
                "description": "World documents library",
                "readonly": False,
                "source_provider": None,
            },
        ]
        share_fs = (ctx.setting("SHARE_FILESYSTEM") or "").lower() in ("1", "true", "yes")
        if share_fs:
            default_folders.append(
                {
                    "name": "filesystem",
                    "mapped_path": "/mnt/world",
                    "description": "Cross-hub bridge to filesystem provider /mnt/world",
                    "readonly": False,
                    "source_provider": "filesystem",
                }
            )

        for folder_spec in default_folders:
            fid = int(ctx.store.meta["sftp_next_folder_id"])
            ctx.store.meta["sftp_next_folder_id"] = fid + 1
            ctx.store[FOLDERS_COLL].put(
                {
                    "id": fid,
                    "name": folder_spec["name"],
                    "mapped_path": folder_spec["mapped_path"],
                    "description": folder_spec["description"],
                    "readonly": folder_spec["readonly"],
                    "source_provider": folder_spec["source_provider"],
                    "used_quota_size": 0,
                    "used_quota_files": 0,
                },
                key="name",
            )

        # Deterministic Ed25519 test keypair for maya.chen.
        maya_pub_line = public_key_to_openssh(
            maya_test_ed25519_key(ctx.hub.seed).public_key(),
            comment="maya.chen@halcyonadvisory.example",
        )

        # Seed active employees from ctx.world.
        for person in world.active_employees:
            ident = by_key[person.id]
            home = f"/home/{person.username}"
            vfs.mkdir(home, ROOT_IDENTITY, mode=0o750)
            vfs.chown(home, ident.uid, ident.gid, ROOT_IDENTITY)
            readme = (
                f"SFTP home directory for {person.display_name} ({person.job_title})\nEmail: {person.email}\n"
            ).encode()
            vfs.write_bytes(f"{home}/README.txt", readme, ident, mode=0o640)

            uid_seq = int(ctx.store.meta["sftp_next_user_id"])
            ctx.store.meta["sftp_next_user_id"] = uid_seq + 1
            vfolders: list[dict[str, Any]] = [
                {"name": "shared", "virtual_path": "/shared", "quota_size": -1, "quota_files": -1},
                {"name": "archive", "virtual_path": "/archive", "quota_size": -1, "quota_files": -1},
            ]
            if share_fs:
                vfolders.append(
                    {"name": "filesystem", "virtual_path": "/filesystem", "quota_size": -1, "quota_files": -1}
                )
            pub_keys = [maya_pub_line] if person.username == "maya.chen" else []
            ctx.store[USERS_COLL].put(
                {
                    "id": uid_seq,
                    "username": person.username,
                    "_password": DEFAULT_EMPLOYEE_PASSWORD,
                    "status": 1,
                    "expiration_date": 0,
                    "home_dir": home,
                    "uid": ident.uid,
                    "gid": ident.gid,
                    "person_id": person.id,
                    "email": person.email,
                    "description": f"{person.display_name} — {person.job_title}",
                    "public_keys": pub_keys,
                    "permissions": {"/": ["*"], "/archive": ["list", "download"]},
                    "virtual_folders": vfolders,
                    "quota_size": 0,
                    "quota_files": 0,
                    "used_quota_size": len(readme),
                    "used_quota_files": 1,
                    "filters": {
                        "allowed_ip": [],
                        "denied_ip": [],
                        "denied_login_methods": [],
                    },
                    "created_at": anchor_ms,
                    "updated_at": anchor_ms,
                },
                key="username",
            )

        # Seed read-only partner account mapped to c001 Northwind Logistics.
        partner_uid = int(ctx.store.meta["sftp_next_user_id"])
        ctx.store.meta["sftp_next_user_id"] = partner_uid + 1
        ctx.store[USERS_COLL].put(
            {
                "id": partner_uid,
                "username": DEFAULT_PARTNER_USERNAME,
                "_password": DEFAULT_PARTNER_PASSWORD,
                "status": 1,
                "expiration_date": 0,
                "home_dir": "/sftp/partners/c001",
                "uid": 5001,
                "gid": 5001,
                "person_id": None,
                "client_id": "c001",
                "email": "sftp@northwindlogistics.example",
                "description": f"Read-only partner account for {partner_name} (c001)",
                "public_keys": [],
                "permissions": {"/": ["list", "download"]},
                "virtual_folders": [
                    {"name": "archive", "virtual_path": "/archive", "quota_size": -1, "quota_files": -1}
                ],
                "quota_size": 0,
                "quota_files": 0,
                "used_quota_size": 0,
                "used_quota_files": 0,
                "filters": {
                    "allowed_ip": [],
                    "denied_ip": [],
                    "denied_login_methods": [],
                },
                "created_at": anchor_ms,
                "updated_at": anchor_ms,
            },
            key="username",
        )

        # Seed any additional partner exchange accounts declared in world.sftp_partners.
        for p_idx, partner in enumerate(getattr(world, "sftp_partners", []), start=2):
            if ctx.store[USERS_COLL].get(partner.username) is not None:
                continue
            vfs.mkdir(partner.home_dir, ROOT_IDENTITY, mode=0o755, parents=True)
            p_uid = int(ctx.store.meta["sftp_next_user_id"])
            ctx.store.meta["sftp_next_user_id"] = p_uid + 1
            vfolders = [
                {"name": vf.lstrip("/"), "virtual_path": vf, "quota_size": -1, "quota_files": -1}
                for vf in partner.virtual_folders
                if ctx.store[FOLDERS_COLL].get(vf.lstrip("/")) is not None
            ]
            ctx.store[USERS_COLL].put(
                {
                    "id": p_uid,
                    "username": partner.username,
                    "_password": partner.username,
                    "status": 1,
                    "expiration_date": 0,
                    "home_dir": partner.home_dir,
                    "uid": 5000 + p_idx,
                    "gid": 5000 + p_idx,
                    "person_id": partner.person_id,
                    "client_id": partner.client_id,
                    "email": f"{partner.username}@{world.org.domain}",
                    "description": partner.display_name,
                    "public_keys": [],
                    "permissions": {"/": list(partner.permissions)},
                    "virtual_folders": vfolders,
                    "quota_size": 0,
                    "quota_files": 0,
                    "used_quota_size": 0,
                    "used_quota_files": 0,
                    "filters": {"allowed_ip": [], "denied_ip": [], "denied_login_methods": []},
                    "created_at": anchor_ms,
                    "updated_at": anchor_ms,
                },
                key="username",
            )

        # Clear seed-time VFS events so runtime streams start clean.
        ctx.store["vfs_events"].clear()
        ctx.store.meta["vfs_next_event"] = 1


# -- User & Folder helpers -----------------------------------------------------


def get_sftp_user(ctx: ProviderContext, username: str) -> Record | None:
    return ctx.store[USERS_COLL].get(username)


def serialize_user(user: Record) -> dict[str, Any]:
    """Return SFTPGo-shaped user dict without exposing the plaintext password."""
    out = {k: v for k, v in user.items() if not k.startswith("_")}
    out["has_password"] = bool(user.get("_password"))
    return out


def serialize_folder(ctx: ProviderContext, folder: Record) -> dict[str, Any]:
    out = dict(folder)
    users = [
        u["username"]
        for u in ctx.store[USERS_COLL]
        if any(vf.get("name") == folder["name"] for vf in u.get("virtual_folders", []))
    ]
    out["users"] = users
    return out


def verify_user_login_eligible(ctx: ProviderContext, user: Record | None) -> tuple[bool, str]:
    """Check that ``user`` exists, is enabled (status==1), and has not expired."""
    if user is None:
        return False, "Unknown user"
    if int(user.get("status", 0)) != 1:
        return False, "User account is disabled"
    exp = int(user.get("expiration_date") or 0)
    if exp > 0 and exp <= now_ms(ctx):
        return False, "User account has expired"
    return True, ""


def verify_user_password(ctx: ProviderContext, username: str, password: str) -> tuple[Record | None, str]:
    user = get_sftp_user(ctx, username)
    ok, reason = verify_user_login_eligible(ctx, user)
    if not ok or user is None:
        return None, reason
    denied = (user.get("filters") or {}).get("denied_login_methods") or []
    if "password" in denied:
        return None, "Password authentication disabled for user"
    expected = user.get("_password")
    if not expected or password != expected:
        return None, "Invalid credentials"
    return user, ""


def find_matching_user_pubkey(
    ctx: ProviderContext,
    username: str,
    key_blob: bytes,
) -> tuple[Record | None, Any | None, str]:
    """Find a matching registered public key for ``username`` by raw SSH wire key blob."""
    user = get_sftp_user(ctx, username)
    ok, reason = verify_user_login_eligible(ctx, user)
    if not ok or user is None:
        return None, None, reason
    denied = (user.get("filters") or {}).get("denied_login_methods") or []
    if "publickey" in denied:
        return None, None, "Public key authentication disabled for user"
    for line in user.get("public_keys", []):
        try:
            _, reg_blob, pub_obj = parse_openssh_public_key(line)
        except ValueError:
            continue
        if reg_blob == key_blob:
            return user, pub_obj, ""
    return None, None, "Public key not authorized"


# -- Audit events & webhooks ---------------------------------------------------


def record_sftp_event(
    ctx: ProviderContext,
    action: str,
    username: str,
    *,
    path: str = "",
    target_path: str = "",
    protocol: str = "SFTP",
    ip: str = "127.0.0.1",
    status: int = 1,
    size: int = 0,
    error: str = "",
) -> Record:
    with ctx.store.lock:
        seq = int(ctx.store.meta.get("sftp_next_event_seq", 1))
        ctx.store.meta["sftp_next_event_seq"] = seq + 1
        event: Record = {
            "id": f"evt-{seq}",
            "seq": seq,
            "timestamp": now_ms(ctx),
            "iso_timestamp": isoformat_z(ctx.clock.now()),
            "action": action,
            "username": username,
            "path": path,
            "target_path": target_path,
            "protocol": protocol,
            "ip": ip,
            "status": status,
            "size": size,
            "error": error,
        }
        coll = ctx.store[EVENTS_COLL]
        coll.put(event)
        if len(coll) > 1000:
            for oid in coll.ids()[: len(coll) - 1000]:
                coll.delete(oid)
        return dict(event)


async def emit_sftp_event(
    ctx: ProviderContext,
    action: str,
    username: str,
    *,
    path: str = "",
    target_path: str = "",
    protocol: str = "SFTP",
    ip: str = "127.0.0.1",
    status: int = 1,
    size: int = 0,
    error: str = "",
) -> Record:
    """Record an SFTP audit event and deliver matching webhook subscriptions."""
    event = record_sftp_event(
        ctx,
        action,
        username,
        path=path,
        target_path=target_path,
        protocol=protocol,
        ip=ip,
        status=status,
        size=size,
        error=error,
    )
    subs = [
        dict(sub)
        for sub in ctx.store[WEBHOOKS_COLL]
        if sub.get("active", True) and ("*" in sub.get("events", ["*"]) or action in sub.get("events", []))
    ]
    if subs:
        body = json.dumps(event, separators=(",", ":"), sort_keys=True).encode("utf-8")
        for sub in subs:
            secret = str(sub.get("secret") or "")
            headers = {"X-SFTPGo-Event": action}
            if secret:
                headers["X-SFTPGo-Signature"] = hmac_sha256_hex(secret, body)
            await ctx.webhooks.deliver(
                sub["url"],
                body,
                headers=headers,
                event_type=action,
                metadata={"webhook_id": sub["id"], "username": username, "path": path},
            )
    return event


# -- User-scoped Chroot + Virtual Folder VFS Facade ----------------------------


class UserVfs:
    """Chrooted, permission-enforced VFS facade for a single SFTP user.

    Virtual folders configured on the user are overlaid onto the user's home directory
    namespace and may point to either the local ``sftp`` store or another provider's VFS
    store on the same hub (such as ``filesystem``).
    """

    def __init__(self, ctx: ProviderContext, user: Record) -> None:
        self.ctx = ctx
        self.user = user
        by_key, _, gid_info = world_directory(ctx.world)
        uid = int(user.get("uid", 1000))
        gid = int(user.get("gid", 100))
        ident = by_key.get(user["username"])
        groupname = gid_info[gid][0] if gid in gid_info else "sftp"
        groups = ident.groups if ident is not None else frozenset({gid, 100})
        # SFTPGo enforces user-level permissions, readonly mounts, and quotas at the SFTP
        # layer while stamping created files with the user's POSIX uid/gid.
        self.identity = PosixIdentity(
            uid=uid,
            gid=gid,
            username=user["username"],
            groupname=groupname,
            groups=groups,
            is_root=True,
            person_id=user.get("person_id"),
            umask=0o022,
        )

    def _fresh_user(self) -> Record:
        current = get_sftp_user(self.ctx, self.user["username"])
        if current is not None:
            self.user = current
        return self.user

    def _virtual_mounts(self) -> list[tuple[str, Record, dict[str, Any]]]:
        """Return ``(virtual_path, folder_record, vf_binding)`` sorted longest-path first."""
        user = self._fresh_user()
        out: list[tuple[str, Record, dict[str, Any]]] = []
        for binding in user.get("virtual_folders", []):
            vpath = normpath(str(binding.get("virtual_path", "")))
            fname = str(binding.get("name", ""))
            folder = self.ctx.store[FOLDERS_COLL].get(fname)
            if folder is not None and vpath != "/":
                out.append((vpath, folder, binding))
        out.sort(key=lambda item: len(item[0]), reverse=True)
        return out

    def _resolve_target(self, virtual_path: str) -> tuple[VfsEngine, str, str, bool, str]:
        """Map a user-visible path to ``(engine, chroot_root, rel_inside_chroot, readonly, vpath)``."""
        vpath = normpath(virtual_path)
        for mount_vpath, folder, _binding in self._virtual_mounts():
            if vpath == mount_vpath or vpath.startswith(mount_vpath + "/"):
                engine = engine_for_provider(self.ctx, folder.get("source_provider"))
                mapped = normpath(str(folder["mapped_path"]))
                rel = "/" if vpath == mount_vpath else vpath[len(mount_vpath) :]
                readonly = bool(folder.get("readonly", False))
                return engine, mapped, rel, readonly, vpath
        engine = engine_for_provider(self.ctx, None)
        home = normpath(str(self._fresh_user()["home_dir"]))
        return engine, home, vpath, False, vpath

    def _allowed_perms(self, virtual_path: str) -> set[str]:
        vpath = normpath(virtual_path)
        perms_map: dict[str, list[str]] = self._fresh_user().get("permissions") or {}
        best_prefix = ""
        best_perms: list[str] = []
        for raw_prefix, plist in perms_map.items():
            prefix = normpath(raw_prefix)
            matched = True if prefix == "/" else (vpath == prefix or vpath.startswith(prefix + "/"))
            if matched and len(prefix) >= len(best_prefix):
                best_prefix = prefix
                best_perms = list(plist)
        return set(best_perms)

    def check_permission(self, virtual_path: str, required: str, *, allow_readonly: bool = False) -> None:
        vpath = normpath(virtual_path)
        granted = self._allowed_perms(vpath)
        accepted = _PERM_IMPLICATIONS.get(required, {required})
        if "*" not in granted and not (granted & accepted):
            raise VfsError(
                "EACCES",
                f"Permission '{required}' denied for user '{self.user['username']}' on '{vpath}'.",
                path=vpath,
            )
        if not allow_readonly:
            _engine, _chroot, _rel, readonly, _ = self._resolve_target(vpath)
            if readonly:
                raise VfsError("EROFS", f"Virtual folder for '{vpath}' is read-only.", path=vpath)

    def _is_virtual_mountpoint(self, vpath: str) -> bool:
        return any(mp == vpath for mp, _, _ in self._virtual_mounts())

    def _compute_home_usage(self) -> tuple[int, int]:
        """Compute total bytes and file count inside the user's home directory."""
        engine = engine_for_provider(self.ctx, None)
        home = normpath(str(self._fresh_user()["home_dir"]))
        total_bytes = 0
        total_files = 0

        def walk(cur: str) -> None:
            nonlocal total_bytes, total_files
            try:
                entries = engine.readdir(cur, self.identity, chroot=home)
            except VfsError:
                return
            for entry in entries:
                if entry["kind"] == "dir":
                    walk(entry["path"])
                elif entry["kind"] == "file":
                    total_files += 1
                    total_bytes += int(entry["size"])

        walk("/")
        return total_bytes, total_files

    def _enforce_quota(self, virtual_path: str, *, delta_bytes: int, delta_files: int) -> None:
        user = self._fresh_user()
        quota_size = int(user.get("quota_size") or 0)
        quota_files = int(user.get("quota_files") or 0)
        if quota_size <= 0 and quota_files <= 0:
            return
        used_bytes, used_files = self._compute_home_usage()
        if quota_size > 0 and delta_bytes > 0 and used_bytes + delta_bytes > quota_size:
            raise VfsError("EDQUOT", "User storage quota exceeded.", path=virtual_path)
        if quota_files > 0 and delta_files > 0 and used_files + delta_files > quota_files:
            raise VfsError("EDQUOT", "User file count quota exceeded.", path=virtual_path)

    def _refresh_usage(self) -> None:
        user = self._fresh_user()
        used_bytes, used_files = self._compute_home_usage()
        user["used_quota_size"] = used_bytes
        user["used_quota_files"] = used_files

    def _retarget_stat(self, info: Record, vpath: str, *, readonly: bool = False) -> Record:
        out = dict(info)
        out["path"] = vpath
        out["name"] = "/" if vpath == "/" else posixpath.basename(vpath)
        if readonly:
            out["readonly"] = True
        return out

    # -- Public VFS operations -------------------------------------------------

    def realpath(self, path: str) -> str:
        """Canonicalize ``path`` strictly inside the user's chroot jail."""
        raw = path.strip() if path else ""
        if raw in ("", "."):
            return "/"
        vpath = normpath(raw)
        engine, chroot, rel, _ro, _ = self._resolve_target(vpath)
        try:
            resolved_rel = engine.realpath(rel, self.identity, chroot=chroot)
        except VfsError:
            # Allow canonicalizing non-existent paths (e.g. upload destination) while staying jailed.
            return vpath
        # Map resolved relative path back to user's virtual namespace.
        for mount_vpath, _folder, _ in self._virtual_mounts():
            if vpath == mount_vpath or vpath.startswith(mount_vpath + "/"):
                return mount_vpath if resolved_rel == "/" else normpath(mount_vpath + resolved_rel)
        return resolved_rel

    def stat(self, path: str, *, follow_symlinks: bool = True) -> Record:
        vpath = normpath(path)
        engine, chroot, rel, ro, _ = self._resolve_target(vpath)
        try:
            info = engine.stat(rel, self.identity, follow_symlinks=follow_symlinks, chroot=chroot)
            return self._retarget_stat(info, vpath, readonly=ro)
        except VfsError as exc:
            if exc.code == "ENOENT":
                # Check if vpath is an intermediate synthetic directory leading to a nested virtual folder.
                prefix = vpath + "/"
                if any(mp.startswith(prefix) for mp, _, _ in self._virtual_mounts()):
                    ts = int(self.ctx.clock.now().timestamp())
                    return {
                        "name": posixpath.basename(vpath),
                        "path": vpath,
                        "kind": "dir",
                        "ino": 0,
                        "mode": 0o755,
                        "st_mode": 0o040755,
                        "mode_str": "drwxr-xr-x",
                        "nlink": 2,
                        "uid": self.identity.uid,
                        "gid": self.identity.gid,
                        "owner": self.identity.username,
                        "group": self.identity.groupname,
                        "size": 0,
                        "atime": ts,
                        "mtime": ts,
                        "ctime": ts,
                        "readonly": False,
                        "mime_type": "inode/directory",
                    }
            raise

    def lstat(self, path: str) -> Record:
        return self.stat(path, follow_symlinks=False)

    def readdir(self, path: str) -> list[Record]:
        vpath = normpath(path)
        self.check_permission(vpath, "list", allow_readonly=True)
        engine, chroot, rel, ro, _ = self._resolve_target(vpath)
        entries_by_name: dict[str, Record] = {}
        dir_exists = False
        try:
            raw_entries = engine.readdir(rel, self.identity, chroot=chroot)
            dir_exists = True
            for entry in raw_entries:
                child_vpath = f"/{entry['name']}" if vpath == "/" else f"{vpath}/{entry['name']}"
                entries_by_name[entry["name"]] = self._retarget_stat(entry, child_vpath, readonly=ro)
        except VfsError as exc:
            if exc.code != "ENOENT":
                raise

        # Inject virtual folder mountpoints (or intermediate directories) directly under vpath.
        injected = False
        for mount_vpath, folder, _ in self._virtual_mounts():
            parent = posixpath.dirname(mount_vpath)
            if parent == vpath:
                child_name = posixpath.basename(mount_vpath)
                try:
                    vf_engine = engine_for_provider(self.ctx, folder.get("source_provider"))
                    vf_stat = vf_engine.stat("/", self.identity, chroot=normpath(str(folder["mapped_path"])))
                    entries_by_name[child_name] = self._retarget_stat(
                        vf_stat, mount_vpath, readonly=bool(folder.get("readonly", False))
                    )
                    injected = True
                except VfsError:
                    continue
            elif vpath == "/" or mount_vpath.startswith(vpath + "/"):
                rest = mount_vpath[1:] if vpath == "/" else mount_vpath[len(vpath) + 1 :]
                first = rest.split("/", 1)[0]
                if first and first not in entries_by_name:
                    child_vpath = f"/{first}" if vpath == "/" else f"{vpath}/{first}"
                    entries_by_name[first] = self.stat(child_vpath)
                    injected = True

        if not dir_exists and not injected:
            raise VfsError("ENOENT", f"No such directory: '{vpath}'.", path=vpath)
        return [entries_by_name[k] for k in sorted(entries_by_name)]

    def read_bytes(self, path: str, *, offset: int = 0, length: int | None = None) -> bytes:
        vpath = normpath(path)
        self.check_permission(vpath, "download", allow_readonly=True)
        engine, chroot, rel, _ro, _ = self._resolve_target(vpath)
        return engine.read_bytes(rel, self.identity, offset=offset, length=length, chroot=chroot)

    def write_bytes(
        self,
        path: str,
        data: bytes,
        *,
        offset: int | None = None,
        truncate: bool = True,
        create: bool = True,
        exclusive: bool = False,
        mode: int | None = None,
    ) -> Record:
        vpath = normpath(path)
        exists = False
        old_size = 0
        try:
            st = self.stat(vpath, follow_symlinks=True)
            exists = True
            old_size = int(st["size"])
        except VfsError as exc:
            if exc.code != "ENOENT":
                raise

        if exists:
            self.check_permission(vpath, "overwrite")
            if offset is not None:
                projected = max(0 if truncate else old_size, offset + len(data))
            elif truncate:
                projected = len(data)
            else:
                projected = old_size + len(data)
            self._enforce_quota(vpath, delta_bytes=max(0, projected - old_size), delta_files=0)
        else:
            self.check_permission(vpath, "upload")
            projected = (offset or 0) + len(data)
            self._enforce_quota(vpath, delta_bytes=projected, delta_files=1)

        engine, chroot, rel, ro, _ = self._resolve_target(vpath)
        info = engine.write_bytes(
            rel,
            data,
            self.identity,
            offset=offset,
            truncate=truncate,
            create=create,
            exclusive=exclusive,
            mode=mode,
            chroot=chroot,
        )
        self._refresh_usage()
        return self._retarget_stat(info, vpath, readonly=ro)

    def truncate(self, path: str, size: int) -> Record:
        vpath = normpath(path)
        self.check_permission(vpath, "overwrite")
        st = self.stat(vpath)
        delta = max(0, size - int(st["size"]))
        self._enforce_quota(vpath, delta_bytes=delta, delta_files=0)
        engine, chroot, rel, ro, _ = self._resolve_target(vpath)
        info = engine.truncate(rel, size, self.identity, chroot=chroot)
        self._refresh_usage()
        return self._retarget_stat(info, vpath, readonly=ro)

    def mkdir(self, path: str, *, mode: int | None = None, parents: bool = False) -> Record:
        vpath = normpath(path)
        self.check_permission(vpath, "create_dirs")
        engine, chroot, rel, ro, _ = self._resolve_target(vpath)
        info = engine.mkdir(rel, self.identity, mode=mode, parents=parents, chroot=chroot)
        return self._retarget_stat(info, vpath, readonly=ro)

    def rmdir(self, path: str) -> None:
        vpath = normpath(path)
        self.check_permission(vpath, "delete_dirs")
        if self._is_virtual_mountpoint(vpath):
            raise VfsError("EBUSY", f"Cannot remove virtual folder mountpoint '{vpath}'.", path=vpath)
        engine, chroot, rel, _ro, _ = self._resolve_target(vpath)
        engine.rmdir(rel, self.identity, chroot=chroot)

    def remove(self, path: str) -> None:
        vpath = normpath(path)
        self.check_permission(vpath, "delete_files")
        engine, chroot, rel, _ro, _ = self._resolve_target(vpath)
        engine.unlink(rel, self.identity, chroot=chroot)
        self._refresh_usage()

    def rename(self, old_path: str, new_path: str, *, replace: bool = False) -> Record:
        old_v = normpath(old_path)
        new_v = normpath(new_path)
        if self._is_virtual_mountpoint(old_v) or self._is_virtual_mountpoint(new_v):
            raise VfsError("EBUSY", "Cannot rename virtual folder mountpoint.", path=old_v)
        old_stat = self.stat(old_v, follow_symlinks=False)
        perm = "rename_dirs" if old_stat["kind"] == "dir" else "rename_files"
        self.check_permission(old_v, perm)
        self.check_permission(new_v, perm)

        old_eng, old_chroot, old_rel, _old_ro, _ = self._resolve_target(old_v)
        new_eng, new_chroot, new_rel, new_ro, _ = self._resolve_target(new_v)

        if old_eng.store is new_eng.store and old_chroot == new_chroot:
            info = old_eng.rename(
                old_rel,
                new_rel,
                self.identity,
                replace=replace,
                allow_cross_mount=True,
                chroot=old_chroot,
            )
            self._refresh_usage()
            return self._retarget_stat(info, new_v, readonly=new_ro)

        if old_eng.store is new_eng.store:
            # Same store, different virtual roots (e.g., home_dir <-> /shared): operate on real paths.
            old_real = old_chroot if old_rel == "/" else normpath(old_chroot + old_rel)
            new_real = new_chroot if new_rel == "/" else normpath(new_chroot + new_rel)
            info = old_eng.rename(
                old_real,
                new_real,
                self.identity,
                replace=replace,
                allow_cross_mount=True,
                chroot=None,
            )
            self._refresh_usage()
            return self._retarget_stat(info, new_v, readonly=new_ro)

        # Cross-provider move (e.g. local sftp <-> cross-hub filesystem): copy then delete.
        if not replace:
            try:
                self.stat(new_v, follow_symlinks=False)
                raise VfsError("EEXIST", f"Destination already exists: '{new_v}'.", path=new_v)
            except VfsError as exc:
                if exc.code != "ENOENT":
                    raise
        if old_stat["kind"] != "file":
            raise VfsError("EXDEV", "Cross-provider directory rename is not supported.", path=new_v)
        raw = old_eng.read_bytes(old_rel, self.identity, chroot=old_chroot)
        info = new_eng.write_bytes(
            new_rel,
            raw,
            self.identity,
            truncate=True,
            create=True,
            mode=int(old_stat["mode"]),
            chroot=new_chroot,
        )
        old_eng.unlink(old_rel, self.identity, chroot=old_chroot)
        self._refresh_usage()
        return self._retarget_stat(info, new_v, readonly=new_ro)

    def symlink(self, target: str, link_path: str) -> Record:
        vpath = normpath(link_path)
        self.check_permission(vpath, "create_symlinks")
        engine, chroot, rel, ro, _ = self._resolve_target(vpath)
        info = engine.symlink(target, rel, self.identity, chroot=chroot)
        return self._retarget_stat(info, vpath, readonly=ro)

    def readlink(self, path: str) -> str:
        vpath = normpath(path)
        self.check_permission(vpath, "list", allow_readonly=True)
        engine, chroot, rel, _ro, _ = self._resolve_target(vpath)
        return engine.readlink(rel, self.identity, chroot=chroot)

    def setstat(
        self,
        path: str,
        *,
        size: int | None = None,
        uid: int | None = None,
        gid: int | None = None,
        permissions: int | None = None,
        atime: int | None = None,
        mtime: int | None = None,
    ) -> Record:
        vpath = normpath(path)
        engine, chroot, rel, ro, _ = self._resolve_target(vpath)
        info: Record | None = None
        if size is not None:
            info = self.truncate(vpath, size)
        if permissions is not None:
            self.check_permission(vpath, "chmod")
            info = engine.chmod(rel, permissions & 0o7777, self.identity, chroot=chroot)
        if uid is not None or gid is not None:
            self.check_permission(vpath, "chown")
            info = engine.chown(rel, uid, gid, self.identity, chroot=chroot)
        if atime is not None or mtime is not None:
            self.check_permission(vpath, "chtimes")
            info = engine.utimes(rel, atime, mtime, self.identity, chroot=chroot)
        if info is None:
            info = self.stat(vpath)
        return self._retarget_stat(info, vpath, readonly=ro)

    def statvfs(self, path: str = "/") -> Record:
        vpath = normpath(path)
        engine, chroot, rel, ro, _ = self._resolve_target(vpath)
        real = chroot if rel == "/" else normpath(chroot + rel)
        sv = dict(engine.statvfs(real))
        if ro:
            sv["readonly"] = True
        return sv
