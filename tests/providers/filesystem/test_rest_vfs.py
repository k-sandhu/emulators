"""Comprehensive tests for the filesystem provider's REST API, mounts, permissions, and VFS engine."""

from __future__ import annotations

import base64
import io
import zipfile

import httpx
import pytest
from pypdf import PdfReader

from emulators.core.hub import EmulatorHub
from emulators.testing.helpers import bearer, mint

FS_BASE = "https://fs.halcyonadvisory.example"


def basic(user: str, password: str) -> dict[str, str]:
    raw = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"Authorization": f"Basic {raw}"}


# ---------------------------------------------------------------------------
# Auth & Identity
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_auth_bearer_basic_and_401(make_client) -> None:
    async with make_client("filesystem") as client:
        # Missing auth -> 401 with WWW-Authenticate
        r = await client.get(f"{FS_BASE}/v1/mounts")
        assert r.status_code == 401
        assert "Basic" in r.headers["www-authenticate"]
        assert "Bearer" in r.headers["www-authenticate"]
        assert r.json()["error"]["code"] == "Unauthorized"

        # Invalid bearer -> 401
        r = await client.get(f"{FS_BASE}/v1/mounts", headers=bearer("bogus-token"))
        assert r.status_code == 401

        # Invalid basic -> 401
        r = await client.get(f"{FS_BASE}/v1/mounts", headers=basic("admin", "wrong"))
        assert r.status_code == 401
        r = await client.get(f"{FS_BASE}/v1/mounts", headers=basic("maya.chen", "wrong"))
        assert r.status_code == 401

        # Valid Basic admin:admin
        r = await client.get(f"{FS_BASE}/v1/mounts", headers=basic("admin", "admin"))
        assert r.status_code == 200
        assert len(r.json()["mounts"]) >= 5

        # Valid Basic employee (<username>:halcyon)
        r = await client.get(
            f"{FS_BASE}/v1/stat",
            params={"path": "/home/maya.chen/README.txt"},
            headers=basic("maya.chen", "halcyon"),
        )
        assert r.status_code == 200
        assert r.json()["owner"] == "maya.chen"

        # Departed employee rejected for Basic auth
        departed = [p for p in client.hub.world.employees if not p.active]
        assert departed
        r = await client.get(f"{FS_BASE}/v1/mounts", headers=basic(departed[0].username, "halcyon"))
        assert r.status_code == 401

        # Valid Bearer user="p018" and app_only=True
        maya_tok = await mint(client, FS_BASE, user="p018")
        r = await client.get(
            f"{FS_BASE}/v1/stat",
            params={"path": "/home/maya.chen"},
            headers=bearer(maya_tok),
        )
        assert r.status_code == 200

        app_tok = await mint(client, FS_BASE, app_only=True)
        r = await client.get(
            f"{FS_BASE}/v1/stat",
            params={"path": "/home/maya.chen"},
            headers=bearer(app_tok),
        )
        assert r.status_code == 200


@pytest.mark.asyncio
async def test_custom_admin_password_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EMULATORS_FILESYSTEM_ADMIN_PASSWORD", "supersecret99")
    hub = EmulatorHub(providers=["filesystem"], anchor="2026-10-16", webhook_mode="sync")
    async with httpx.AsyncClient(transport=hub.async_transport()) as client:
        r_old = await client.get(f"{FS_BASE}/v1/mounts", headers=basic("admin", "admin"))
        assert r_old.status_code == 401
        r_new = await client.get(f"{FS_BASE}/v1/mounts", headers=basic("admin", "supersecret99"))
        assert r_new.status_code == 200


# ---------------------------------------------------------------------------
# Seeded World & Lazy Document Rendering (PDF + DOCX)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_seeded_world_and_lazy_document_rendering(make_client) -> None:
    async with make_client("filesystem") as client:
        adm = basic("admin", "admin")

        # /etc files exist and are populated
        passwd = await client.get(f"{FS_BASE}/v1/files/etc/passwd", headers=adm)
        assert passwd.status_code == 200
        assert "maya.chen:" in passwd.text

        fstab = await client.get(f"{FS_BASE}/v1/files/etc/fstab", headers=adm)
        assert fstab.status_code == 200
        assert "/mnt/world" in fstab.text

        # Symlink /srv/shared/docs -> /mnt/world
        rl = await client.get(f"{FS_BASE}/v1/readlink", params={"path": "/srv/shared/docs"}, headers=adm)
        assert rl.status_code == 200
        assert rl.json()["target"] == "/mnt/world"

        rp = await client.get(f"{FS_BASE}/v1/realpath", params={"path": "/srv/shared/docs"}, headers=adm)
        assert rp.status_code == 200
        assert rp.json()["realpath"] == "/mnt/world"

        # Search for real PDF and DOCX documents in /mnt/world and verify rendered bytes!
        pdfs = await client.get(
            f"{FS_BASE}/v1/search",
            params={"path": "/mnt/world", "pattern": "*.pdf", "kind": "file", "limit": 5},
            headers=adm,
        )
        assert pdfs.status_code == 200
        assert pdfs.json()["count"] >= 1
        pdf_path = pdfs.json()["results"][0]["path"]
        pdf_resp = await client.get(f"{FS_BASE}/v1/files{pdf_path}", headers=adm)
        assert pdf_resp.status_code == 200
        assert pdf_resp.headers["content-type"].startswith("application/pdf")
        reader = PdfReader(io.BytesIO(pdf_resp.content))
        assert len(reader.pages) >= 1
        assert reader.pages[0].extract_text().strip()

        docx_search = await client.get(
            f"{FS_BASE}/v1/search",
            params={"path": "/mnt/world", "pattern": "*.docx", "kind": "file", "limit": 5},
            headers=adm,
        )
        assert docx_search.status_code == 200
        assert docx_search.json()["count"] >= 1
        docx_path = docx_search.json()["results"][0]["path"]
        docx_resp = await client.get(f"{FS_BASE}/v1/files{docx_path}", headers=adm)
        assert docx_resp.status_code == 200
        with zipfile.ZipFile(io.BytesIO(docx_resp.content)) as zf:
            assert "word/document.xml" in zf.namelist()


# ---------------------------------------------------------------------------
# Mounts, Volumes, Remount, Unmount, Overlay (Copy-Up, Whiteout, Opaque Dir)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mounts_volumes_remount_unmount_and_mtab(make_client) -> None:
    async with make_client("filesystem") as client:
        adm = basic("admin", "admin")

        # mtab format
        mtab = await client.get(f"{FS_BASE}/v1/mounts", params={"format": "mtab"}, headers=adm)
        assert mtab.status_code == 200
        assert mtab.headers["content-type"].startswith("text/plain")
        assert "/tmp tmpfs" in mtab.text
        assert "/mnt/workspace overlay" in mtab.text

        # df all and specific path
        df_all = await client.get(f"{FS_BASE}/v1/df", headers=adm)
        assert df_all.status_code == 200
        assert any(fs["target"] == "/tmp" for fs in df_all.json()["filesystems"])

        df_tmp = await client.get(f"{FS_BASE}/v1/df", params={"path": "/tmp"}, headers=adm)
        assert df_tmp.status_code == 200
        assert df_tmp.json()["target"] == "/tmp"
        assert df_tmp.json()["quota_bytes"] == 10 * 1024 * 1024

        # Create volume & mount memfs + child tmpfs mount
        vol = await client.post(
            f"{FS_BASE}/v1/volumes",
            json={"name": "scratch-vol", "fstype": "memfs", "quota_bytes": 4096},
            headers=adm,
        )
        assert vol.status_code == 201
        assert vol.json()["id"] == "scratch-vol"

        m1 = await client.post(
            f"{FS_BASE}/v1/mounts",
            json={
                "target": "/mnt/scratch",
                "source": "scratch-vol",
                "fstype": "memfs",
                "create_target": True,
            },
            headers=adm,
        )
        assert m1.status_code == 201
        m1_id = m1.json()["id"]

        # Cannot delete mounted volume (EBUSY 409)
        del_busy = await client.delete(f"{FS_BASE}/v1/volumes/scratch-vol", headers=adm)
        assert del_busy.status_code == 409
        assert del_busy.json()["error"]["code"] == "EBUSY"

        # Mount child under /mnt/scratch/sub
        m2 = await client.post(
            f"{FS_BASE}/v1/mounts",
            json={"target": "/mnt/scratch/sub", "fstype": "tmpfs", "create_target": True},
            headers=adm,
        )
        assert m2.status_code == 201

        # Remount /mnt/scratch readonly -> writes fail with EROFS 403
        rem = await client.patch(f"{FS_BASE}/v1/mounts/{m1_id}", json={"readonly": True}, headers=adm)
        assert rem.status_code == 200
        assert rem.json()["readonly"] is True

        ro_put = await client.put(f"{FS_BASE}/v1/files/mnt/scratch/a.txt", content=b"nope", headers=adm)
        assert ro_put.status_code == 403
        assert ro_put.json()["error"]["code"] == "EROFS"

        # Remount rw -> write succeeds
        await client.patch(f"{FS_BASE}/v1/mounts/{m1_id}", json={"readonly": False}, headers=adm)
        rw_put = await client.put(f"{FS_BASE}/v1/files/mnt/scratch/a.txt", content=b"ok", headers=adm)
        assert rw_put.status_code == 201

        # Unmounting root fails with EBUSY 409
        um_root = await client.delete(f"{FS_BASE}/v1/mounts/mnt-root", headers=adm)
        assert um_root.status_code == 409
        assert um_root.json()["error"]["code"] == "EBUSY"

        # Unmounting parent with child fails with EBUSY unless force=true
        um_parent = await client.delete(f"{FS_BASE}/v1/mounts/{m1_id}", headers=adm)
        assert um_parent.status_code == 409
        assert um_parent.json()["error"]["code"] == "EBUSY"

        um_force = await client.delete(f"{FS_BASE}/v1/mounts/{m1_id}", params={"force": True}, headers=adm)
        assert um_force.status_code == 200

        # Now volume can be deleted
        del_vol = await client.delete(f"{FS_BASE}/v1/volumes/scratch-vol", headers=adm)
        assert del_vol.status_code == 200


@pytest.mark.asyncio
async def test_overlay_copy_up_whiteout_and_opaque_dir(make_client) -> None:
    async with make_client("filesystem") as client:
        adm = basic("admin", "admin")

        # Find a real file in /mnt/world
        found = await client.get(
            f"{FS_BASE}/v1/search",
            params={"path": "/mnt/world", "pattern": "*", "kind": "file", "limit": 5},
            headers=adm,
        )
        assert found.json()["count"] >= 2
        world_file = found.json()["results"][0]["path"]
        rel = world_file.removeprefix("/mnt/world")
        workspace_file = f"/mnt/workspace{rel}"

        orig_world_bytes = (await client.get(f"{FS_BASE}/v1/files{world_file}", headers=adm)).content
        orig_ws_bytes = (await client.get(f"{FS_BASE}/v1/files{workspace_file}", headers=adm)).content
        assert orig_ws_bytes == orig_world_bytes

        # 1. Copy-up: overwrite file in /mnt/workspace -> /mnt/world remains untouched
        mod = await client.put(f"{FS_BASE}/v1/files{workspace_file}", content=b"overlay-edited", headers=adm)
        assert mod.status_code == 200
        assert mod.json()["volume"] == "workspace-upper"

        after_ws = (await client.get(f"{FS_BASE}/v1/files{workspace_file}", headers=adm)).content
        after_world = (await client.get(f"{FS_BASE}/v1/files{world_file}", headers=adm)).content
        assert after_ws == b"overlay-edited"
        assert after_world == orig_world_bytes

        # 2. Whiteout: delete file in /mnt/workspace -> disappears there, stays in /mnt/world
        rm = await client.delete(f"{FS_BASE}/v1/rm", params={"path": workspace_file}, headers=adm)
        assert rm.status_code == 200
        gone = await client.get(f"{FS_BASE}/v1/stat", params={"path": workspace_file}, headers=adm)
        assert gone.status_code == 404
        still_there = await client.get(f"{FS_BASE}/v1/stat", params={"path": world_file}, headers=adm)
        assert still_there.status_code == 200

        # 3. Opaque dir: recursively delete a lower directory in /mnt/workspace and recreate it;
        # lower children must NOT reappear!
        ws_dirs = await client.get(f"{FS_BASE}/v1/ls", params={"path": "/mnt/workspace"}, headers=adm)
        target_dir_entry = next(e for e in ws_dirs.json()["entries"] if e["kind"] == "dir")
        ws_dir = target_dir_entry["path"]
        world_dir = "/mnt/world" + ws_dir.removeprefix("/mnt/workspace")

        world_children_before = (
            await client.get(f"{FS_BASE}/v1/ls", params={"path": world_dir}, headers=adm)
        ).json()["total"]
        assert world_children_before > 0

        rm_dir = await client.delete(
            f"{FS_BASE}/v1/rm", params={"path": ws_dir, "recursive": True}, headers=adm
        )
        assert rm_dir.status_code == 200

        mk_dir = await client.post(f"{FS_BASE}/v1/mkdir", json={"path": ws_dir}, headers=adm)
        assert mk_dir.status_code == 201

        ws_children_after = (
            await client.get(f"{FS_BASE}/v1/ls", params={"path": ws_dir}, headers=adm)
        ).json()["entries"]
        assert ws_children_after == []

        # Lower layer directory still intact
        world_children_after = (
            await client.get(f"{FS_BASE}/v1/ls", params={"path": world_dir}, headers=adm)
        ).json()["total"]
        assert world_children_after == world_children_before


@pytest.mark.asyncio
async def test_quotas_enospc_bytes_and_inodes(make_client) -> None:
    async with make_client("filesystem") as client:
        adm = basic("admin", "admin")

        # Mount tiny tmpfs with 100-byte and 3-inode quota (root dir uses 1 inode)
        m = await client.post(
            f"{FS_BASE}/v1/mounts",
            json={
                "target": "/mnt/tiny",
                "fstype": "tmpfs",
                "quota_bytes": 100,
                "quota_inodes": 3,
                "create_target": True,
            },
            headers=adm,
        )
        assert m.status_code == 201

        # Byte quota exceeded -> 507 ENOSPC
        big = await client.put(f"{FS_BASE}/v1/files/mnt/tiny/big.bin", content=b"x" * 101, headers=adm)
        assert big.status_code == 507
        assert big.json()["error"]["code"] == "ENOSPC"
        assert "errno" in big.json()["error"]

        # Two small files consume inodes 2 and 3; third fails with ENOSPC
        assert (
            await client.put(f"{FS_BASE}/v1/files/mnt/tiny/f1", content=b"a", headers=adm)
        ).status_code == 201
        assert (
            await client.put(f"{FS_BASE}/v1/files/mnt/tiny/f2", content=b"b", headers=adm)
        ).status_code == 201
        f3 = await client.put(f"{FS_BASE}/v1/files/mnt/tiny/f3", content=b"c", headers=adm)
        assert f3.status_code == 507
        assert f3.json()["error"]["code"] == "ENOSPC"


# ---------------------------------------------------------------------------
# POSIX Permissions & Sticky Bit
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_posix_permissions_and_sticky_bit(make_client) -> None:
    async with make_client("filesystem") as client:
        maya = bearer(await mint(client, FS_BASE, user="p018"))
        # Pick another non-admin employee in a different department
        other_person = next(
            p
            for p in client.hub.world.active_employees
            if p.id != "p018" and not p.is_admin and p.department_id != "leadership"
        )
        other = basic(other_person.username, "halcyon")

        # Maya can write to her own home directory
        r = await client.put(
            f"{FS_BASE}/v1/files/home/maya.chen/notes.txt", content=b"my notes", headers=maya
        )
        assert r.status_code == 201

        # Maya cannot read another employee's 0750 home directory (different primary group)
        other_home = f"/home/{other_person.username}"
        if (
            other_person.department_id
            != next(p for p in client.hub.world.employees if p.id == "p018").department_id
        ):
            r_eacces = await client.get(f"{FS_BASE}/v1/ls", params={"path": other_home}, headers=maya)
            assert r_eacces.status_code == 403
            assert r_eacces.json()["error"]["code"] == "EACCES"
            assert r_eacces.json()["error"]["errno"] > 0

        # Maya cannot write to read-only /mnt/archive -> 403 EROFS
        r_ro = await client.put(f"{FS_BASE}/v1/files/mnt/archive/illegal.txt", content=b"x", headers=maya)
        assert r_ro.status_code == 403
        assert r_ro.json()["error"]["code"] == "EROFS"

        # Maya cannot mount/unmount or chown to another user -> 403 EPERM
        r_mnt = await client.post(
            f"{FS_BASE}/v1/mounts",
            json={"target": "/mnt/nope", "fstype": "memfs", "create_target": True},
            headers=maya,
        )
        assert r_mnt.status_code == 403
        assert r_mnt.json()["error"]["code"] == "EPERM"

        r_chown = await client.post(
            f"{FS_BASE}/v1/chown",
            json={"path": "/home/maya.chen/notes.txt", "uid": 0},
            headers=maya,
        )
        assert r_chown.status_code == 403
        assert r_chown.json()["error"]["code"] == "EPERM"

        # Sticky bit on /tmp: Maya writes /tmp/maya.tmp, other employee cannot delete it (403 EPERM)
        r_tmp = await client.put(f"{FS_BASE}/v1/files/tmp/maya.tmp", content=b"secret", headers=maya)
        assert r_tmp.status_code == 201

        r_sticky = await client.delete(f"{FS_BASE}/v1/rm", params={"path": "/tmp/maya.tmp"}, headers=other)
        assert r_sticky.status_code == 403
        assert r_sticky.json()["error"]["code"] == "EPERM"

        # Maya can delete her own file in /tmp
        r_own_del = await client.delete(f"{FS_BASE}/v1/rm", params={"path": "/tmp/maya.tmp"}, headers=maya)
        assert r_own_del.status_code == 200


# ---------------------------------------------------------------------------
# POSIX File Operations: Ranges, Preconditions, Offsets, Links, Rename, Xattrs, Events
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ranges_preconditions_offsets_and_truncate(make_client) -> None:
    async with make_client("filesystem") as client:
        adm = basic("admin", "admin")

        # Create file with exclusive=true and mode=0600
        r = await client.put(
            f"{FS_BASE}/v1/files/tmp/data.bin",
            params={"exclusive": True, "mode": "0600"},
            content=b"0123456789abcdef",
            headers=adm,
        )
        assert r.status_code == 201
        etag = r.headers["etag"]
        assert r.json()["mode"] == 0o600

        # exclusive=true fails with 409 EEXIST when already present
        r_dup = await client.put(
            f"{FS_BASE}/v1/files/tmp/data.bin",
            params={"exclusive": True},
            content=b"again",
            headers=adm,
        )
        assert r_dup.status_code == 409
        assert r_dup.json()["error"]["code"] == "EEXIST"

        # If-None-Match: * fails with 412 when file exists
        r_inm = await client.put(
            f"{FS_BASE}/v1/files/tmp/data.bin",
            content=b"x",
            headers={**adm, "If-None-Match": "*"},
        )
        assert r_inm.status_code == 412

        # If-Match with wrong ETag fails with 412
        r_im_bad = await client.put(
            f"{FS_BASE}/v1/files/tmp/data.bin",
            content=b"x",
            headers={**adm, "If-Match": '"wrong-etag"'},
        )
        assert r_im_bad.status_code == 412

        # GET with If-None-Match matching -> 304 Not Modified
        r_304 = await client.get(f"{FS_BASE}/v1/files/tmp/data.bin", headers={**adm, "If-None-Match": etag})
        assert r_304.status_code == 304
        assert r_304.content == b""

        # GET with If-Match mismatch -> 412
        r_412 = await client.get(f"{FS_BASE}/v1/files/tmp/data.bin", headers={**adm, "If-Match": '"nope"'})
        assert r_412.status_code == 412

        # HEAD returns headers and empty body
        r_head = await client.head(f"{FS_BASE}/v1/files/tmp/data.bin", headers=adm)
        assert r_head.status_code == 200
        assert r_head.headers["accept-ranges"] == "bytes"
        assert r_head.headers["content-length"] == "16"
        assert r_head.content == b""

        # Range requests: slice, open-ended, suffix, and 416 out-of-bounds
        r_slice = await client.get(f"{FS_BASE}/v1/files/tmp/data.bin", headers={**adm, "Range": "bytes=2-5"})
        assert r_slice.status_code == 206
        assert r_slice.headers["content-range"] == "bytes 2-5/16"
        assert r_slice.content == b"2345"

        r_suffix = await client.get(f"{FS_BASE}/v1/files/tmp/data.bin", headers={**adm, "Range": "bytes=-4"})
        assert r_suffix.status_code == 206
        assert r_suffix.content == b"cdef"

        r_oob = await client.get(f"{FS_BASE}/v1/files/tmp/data.bin", headers={**adm, "Range": "bytes=99-120"})
        assert r_oob.status_code == 416
        assert r_oob.headers["content-range"] == "bytes */16"

        # Offset write patches in place without truncating
        r_patch = await client.put(
            f"{FS_BASE}/v1/files/tmp/data.bin",
            params={"offset": 4},
            content=b"ZZZZ",
            headers={**adm, "If-Match": etag},
        )
        assert r_patch.status_code == 200
        patched = (await client.get(f"{FS_BASE}/v1/files/tmp/data.bin", headers=adm)).content
        assert patched == b"0123ZZZZ89abcdef"

        # Truncate shrink and zero-extend
        r_tr = await client.post(
            f"{FS_BASE}/v1/truncate", json={"path": "/tmp/data.bin", "size": 6}, headers=adm
        )
        assert r_tr.status_code == 200
        assert (await client.get(f"{FS_BASE}/v1/files/tmp/data.bin", headers=adm)).content == b"0123ZZ"

        await client.post(f"{FS_BASE}/v1/truncate", json={"path": "/tmp/data.bin", "size": 8}, headers=adm)
        assert (
            await client.get(f"{FS_BASE}/v1/files/tmp/data.bin", headers=adm)
        ).content == b"0123ZZ\x00\x00"


@pytest.mark.asyncio
async def test_symlinks_hardlinks_rename_copy_xattrs_ls_tree_events(make_client) -> None:
    async with make_client("filesystem") as client:
        adm = basic("admin", "admin")

        # Symlink loop -> ELOOP 400
        assert (
            await client.post(
                f"{FS_BASE}/v1/symlink",
                json={"target": "/tmp/loop_b", "link_path": "/tmp/loop_a"},
                headers=adm,
            )
        ).status_code == 201
        assert (
            await client.post(
                f"{FS_BASE}/v1/symlink",
                json={"target": "/tmp/loop_a", "link_path": "/tmp/loop_b"},
                headers=adm,
            )
        ).status_code == 201
        eloop = await client.get(f"{FS_BASE}/v1/stat", params={"path": "/tmp/loop_a"}, headers=adm)
        assert eloop.status_code == 400
        assert eloop.json()["error"]["code"] == "ELOOP"

        # lstat on symlink does not follow
        lst = await client.get(f"{FS_BASE}/v1/lstat", params={"path": "/tmp/loop_a"}, headers=adm)
        assert lst.status_code == 200
        assert lst.json()["kind"] == "symlink"

        # Hardlinks: nlink increments, deleting original keeps data, cross-mount -> EXDEV 409
        await client.put(f"{FS_BASE}/v1/files/tmp/orig.txt", content=b"shared-inode", headers=adm)
        hl = await client.post(
            f"{FS_BASE}/v1/link", json={"src": "/tmp/orig.txt", "dst": "/tmp/hard.txt"}, headers=adm
        )
        assert hl.status_code == 201
        assert hl.json()["nlink"] == 2

        exdev_hl = await client.post(
            f"{FS_BASE}/v1/link", json={"src": "/tmp/orig.txt", "dst": "/var/cross.txt"}, headers=adm
        )
        assert exdev_hl.status_code == 409
        assert exdev_hl.json()["error"]["code"] == "EXDEV"

        await client.delete(f"{FS_BASE}/v1/rm", params={"path": "/tmp/orig.txt"}, headers=adm)
        assert (await client.get(f"{FS_BASE}/v1/files/tmp/hard.txt", headers=adm)).content == b"shared-inode"

        # Cross-mount rename: fails with EXDEV unless allow_cross_mount=True
        exdev_mv = await client.post(
            f"{FS_BASE}/v1/rename",
            json={"src": "/tmp/hard.txt", "dst": "/var/moved.txt", "allow_cross_mount": False},
            headers=adm,
        )
        assert exdev_mv.status_code == 409
        assert exdev_mv.json()["error"]["code"] == "EXDEV"

        ok_mv = await client.post(
            f"{FS_BASE}/v1/rename",
            json={"src": "/tmp/hard.txt", "dst": "/var/moved.txt", "allow_cross_mount": True},
            headers=adm,
        )
        assert ok_mv.status_code == 200
        assert (await client.get(f"{FS_BASE}/v1/files/var/moved.txt", headers=adm)).content == b"shared-inode"

        # Copy directory recursively & chmod & xattrs
        await client.post(f"{FS_BASE}/v1/mkdir", json={"path": "/tmp/src/sub", "parents": True}, headers=adm)
        await client.put(f"{FS_BASE}/v1/files/tmp/src/sub/item.txt", content=b"nested", headers=adm)
        cp = await client.post(
            f"{FS_BASE}/v1/copy",
            json={"src": "/tmp/src", "dst": "/tmp/dst", "recursive": True},
            headers=adm,
        )
        assert cp.status_code == 201
        assert (
            await client.get(f"{FS_BASE}/v1/files/tmp/dst/sub/item.txt", headers=adm)
        ).content == b"nested"

        # chmod & xattrs
        cm = await client.post(
            f"{FS_BASE}/v1/chmod", json={"path": "/tmp/dst/sub/item.txt", "mode": "0750"}, headers=adm
        )
        assert cm.status_code == 200
        assert cm.json()["mode"] == 0o750

        px = await client.put(
            f"{FS_BASE}/v1/xattrs",
            json={"path": "/tmp/dst/sub/item.txt", "name": "user.tag", "value": "v1"},
            headers=adm,
        )
        assert px.status_code == 200
        assert px.json()["xattrs"]["user.tag"] == "v1"

        gx = await client.get(f"{FS_BASE}/v1/xattrs", params={"path": "/tmp/dst/sub/item.txt"}, headers=adm)
        assert gx.json()["xattrs"]["user.tag"] == "v1"

        dx = await client.delete(
            f"{FS_BASE}/v1/xattrs",
            params={"path": "/tmp/dst/sub/item.txt", "name": "user.tag"},
            headers=adm,
        )
        assert dx.status_code == 200

        # Non-empty dir rm without recursive -> 409 ENOTEMPTY, with recursive=True -> 200
        r_ne = await client.delete(f"{FS_BASE}/v1/rm", params={"path": "/tmp/dst"}, headers=adm)
        assert r_ne.status_code == 409
        assert r_ne.json()["error"]["code"] == "ENOTEMPTY"

        r_rec = await client.delete(
            f"{FS_BASE}/v1/rm", params={"path": "/tmp/dst", "recursive": True}, headers=adm
        )
        assert r_rec.status_code == 200

        # Paginated ls on /home
        page1 = await client.get(f"{FS_BASE}/v1/ls", params={"path": "/home", "limit": 10}, headers=adm)
        assert page1.status_code == 200
        p1 = page1.json()
        assert len(p1["entries"]) == 10
        assert p1["has_more"] is True
        assert p1["next_cursor"]

        page2 = await client.get(
            f"{FS_BASE}/v1/ls",
            params={"path": "/home", "limit": 10, "cursor": p1["next_cursor"]},
            headers=adm,
        )
        assert page2.status_code == 200
        assert page2.json()["entries"][0]["name"] != p1["entries"][0]["name"]

        # Tree endpoint
        tree = await client.get(f"{FS_BASE}/v1/tree", params={"path": "/tmp/src", "depth": 3}, headers=adm)
        assert tree.status_code == 200
        assert tree.json()["children"][0]["name"] == "sub"
        assert tree.json()["children"][0]["children"][0]["name"] == "item.txt"

        # Events feed
        ev = await client.get(f"{FS_BASE}/v1/events", params={"since": 0, "limit": 50}, headers=adm)
        assert ev.status_code == 200
        assert len(ev.json()["events"]) > 0
        assert ev.json()["next_since"] == ev.json()["events"][-1]["seq"]


@pytest.mark.asyncio
async def test_custom_bind_and_overlay_mounts_and_info(make_client) -> None:
    async with make_client("filesystem") as client:
        adm = basic("admin", "admin")

        # Control-plane /_emulator/info
        info = await client.get(f"{FS_BASE}/_emulator/info")
        assert info.status_code == 200
        assert info.json()["name"] == "filesystem"
        assert "fs.halcyonadvisory.example" in info.json()["hosts"]
        assert "webdav.halcyonadvisory.example" in info.json()["hosts"]
        assert set(info.json()["actions"]) >= {"mount", "unmount", "remount", "drop_file", "fill_quota"}

        # Create a custom base volume, mount it, populate it, then bind & overlay mount it
        await client.post(f"{FS_BASE}/v1/volumes", json={"name": "base-vol"}, headers=adm)
        await client.post(
            f"{FS_BASE}/v1/mounts",
            json={"target": "/mnt/base", "source": "base-vol", "fstype": "memfs", "create_target": True},
            headers=adm,
        )
        await client.put(f"{FS_BASE}/v1/files/mnt/base/hello.txt", content=b"base-data", headers=adm)

        # Read-only bind mount
        bm = await client.post(
            f"{FS_BASE}/v1/mounts",
            json={
                "target": "/mnt/base-ro",
                "source": "/mnt/base",
                "fstype": "bind",
                "readonly": True,
                "create_target": True,
            },
            headers=adm,
        )
        assert bm.status_code == 201
        assert (
            await client.get(f"{FS_BASE}/v1/files/mnt/base-ro/hello.txt", headers=adm)
        ).content == b"base-data"
        assert (
            await client.put(f"{FS_BASE}/v1/files/mnt/base-ro/hello.txt", content=b"x", headers=adm)
        ).status_code == 403

        # Custom overlay mount over base-vol
        ov = await client.post(
            f"{FS_BASE}/v1/mounts",
            json={
                "target": "/mnt/base-ov",
                "fstype": "overlay",
                "lower_volumes": ["base-vol"],
                "create_target": True,
            },
            headers=adm,
        )
        assert ov.status_code == 201
        assert (
            await client.get(f"{FS_BASE}/v1/files/mnt/base-ov/hello.txt", headers=adm)
        ).content == b"base-data"
        await client.put(f"{FS_BASE}/v1/files/mnt/base-ov/hello.txt", content=b"ov-data", headers=adm)
        assert (
            await client.get(f"{FS_BASE}/v1/files/mnt/base-ov/hello.txt", headers=adm)
        ).content == b"ov-data"
        assert (
            await client.get(f"{FS_BASE}/v1/files/mnt/base/hello.txt", headers=adm)
        ).content == b"base-data"
