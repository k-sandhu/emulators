"""RFC 4918 WebDAV protocol tests for the filesystem provider."""

from __future__ import annotations

import base64
import xml.etree.ElementTree as ET
from datetime import timedelta

import pytest

from emulators.testing.helpers import bearer, mint

DAV_BASE = "https://webdav.halcyonadvisory.example"
DAV_NS = {"D": "DAV:"}


def basic(user: str, password: str) -> dict[str, str]:
    raw = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"Authorization": f"Basic {raw}"}


@pytest.mark.asyncio
async def test_webdav_options_mkcol_put_get_delete_and_ranges(make_client) -> None:
    async with make_client("filesystem") as client:
        adm = basic("admin", "admin")

        # OPTIONS
        opt = await client.request("OPTIONS", f"{DAV_BASE}/dav", headers=adm)
        assert opt.status_code == 200
        assert "1" in opt.headers["dav"] and "2" in opt.headers["dav"]
        assert opt.headers["ms-author-via"] == "DAV"
        for m in ("PROPFIND", "PROPPATCH", "MKCOL", "COPY", "MOVE", "LOCK", "UNLOCK"):
            assert m in opt.headers["allow"]

        # MKCOL on missing parent -> 409 Conflict
        mk_409 = await client.request("MKCOL", f"{DAV_BASE}/dav/tmp/no-such-parent/sub", headers=adm)
        assert mk_409.status_code == 409

        # MKCOL with body -> 415 Unsupported Media Type
        mk_415 = await client.request("MKCOL", f"{DAV_BASE}/dav/tmp/badbody", content=b"junk", headers=adm)
        assert mk_415.status_code == 415

        # MKCOL succeeds -> 201, duplicate -> 405 Method Not Allowed
        mk = await client.request("MKCOL", f"{DAV_BASE}/dav/tmp/davcol", headers=adm)
        assert mk.status_code == 201
        mk_dup = await client.request("MKCOL", f"{DAV_BASE}/dav/tmp/davcol", headers=adm)
        assert mk_dup.status_code == 405

        # PUT create -> 201, PUT overwrite -> 204
        put1 = await client.put(
            f"{DAV_BASE}/dav/tmp/davcol/hello.txt", content=b"Hello WebDAV World!", headers=adm
        )
        assert put1.status_code == 201
        etag1 = put1.headers["etag"]

        put2 = await client.put(f"{DAV_BASE}/dav/tmp/davcol/hello.txt", content=b"0123456789", headers=adm)
        assert put2.status_code == 204
        etag2 = put2.headers["etag"]
        assert etag2 != etag1

        # GET, Range (206), If-None-Match (304), HEAD
        g = await client.get(f"{DAV_BASE}/dav/tmp/davcol/hello.txt", headers=adm)
        assert g.status_code == 200
        assert g.content == b"0123456789"

        g_range = await client.get(
            f"{DAV_BASE}/dav/tmp/davcol/hello.txt", headers={**adm, "Range": "bytes=2-6"}
        )
        assert g_range.status_code == 206
        assert g_range.content == b"23456"

        g_304 = await client.get(
            f"{DAV_BASE}/dav/tmp/davcol/hello.txt", headers={**adm, "If-None-Match": etag2}
        )
        assert g_304.status_code == 304

        # Read-only mount rejects PUT/DELETE with 403
        ro_put = await client.put(f"{DAV_BASE}/dav/mnt/archive/blocked.txt", content=b"nope", headers=adm)
        assert ro_put.status_code == 403

        # DELETE recursively removes collection -> 204
        d = await client.delete(f"{DAV_BASE}/dav/tmp/davcol", headers=adm)
        assert d.status_code == 204
        assert (await client.get(f"{DAV_BASE}/dav/tmp/davcol/hello.txt", headers=adm)).status_code == 404


@pytest.mark.asyncio
async def test_webdav_propfind_depths_and_proppatch_dead_properties(make_client) -> None:
    async with make_client("filesystem") as client:
        adm = basic("admin", "admin")

        await client.request("MKCOL", f"{DAV_BASE}/dav/tmp/pf", headers=adm)
        await client.request("MKCOL", f"{DAV_BASE}/dav/tmp/pf/sub", headers=adm)
        await client.put(f"{DAV_BASE}/dav/tmp/pf/top.txt", content=b"top", headers=adm)
        await client.put(f"{DAV_BASE}/dav/tmp/pf/sub/deep.txt", content=b"deep", headers=adm)

        # Depth: 0 -> only /dav/tmp/pf/
        pf0 = await client.request("PROPFIND", f"{DAV_BASE}/dav/tmp/pf", headers={**adm, "Depth": "0"})
        assert pf0.status_code == 207
        assert "application/xml" in pf0.headers["content-type"]
        root0 = ET.fromstring(pf0.content)
        hrefs0 = [el.text for el in root0.findall("D:response/D:href", DAV_NS)]
        assert hrefs0 == ["/dav/tmp/pf/"]
        assert root0.find(".//D:resourcetype/D:collection", DAV_NS) is not None

        # Depth: 1 -> pf/, pf/sub/, pf/top.txt (not deep.txt)
        pf1 = await client.request("PROPFIND", f"{DAV_BASE}/dav/tmp/pf", headers={**adm, "Depth": "1"})
        assert pf1.status_code == 207
        hrefs1 = sorted(
            el.text or "" for el in ET.fromstring(pf1.content).findall("D:response/D:href", DAV_NS)
        )
        assert hrefs1 == ["/dav/tmp/pf/", "/dav/tmp/pf/sub/", "/dav/tmp/pf/top.txt"]

        # Depth: infinity -> includes deep.txt
        pfinf = await client.request(
            "PROPFIND", f"{DAV_BASE}/dav/tmp/pf", headers={**adm, "Depth": "infinity"}
        )
        assert pfinf.status_code == 207
        hrefs_inf = [el.text for el in ET.fromstring(pfinf.content).findall("D:response/D:href", DAV_NS)]
        assert "/dav/tmp/pf/sub/deep.txt" in hrefs_inf

        # PROPPATCH set dead property & attempt protected live property
        patch_xml = b"""<?xml version="1.0" encoding="utf-8"?>
        <D:propertyupdate xmlns:D="DAV:" xmlns:Z="http://example.com/ns">
          <D:set>
            <D:prop>
              <Z:author>Maya Chen</Z:author>
              <Z:project>Apollo</Z:project>
              <D:getetag>forged</D:getetag>
            </D:prop>
          </D:set>
        </D:propertyupdate>"""
        pp = await client.request(
            "PROPPATCH", f"{DAV_BASE}/dav/tmp/pf/top.txt", content=patch_xml, headers=adm
        )
        assert pp.status_code == 207
        pp_root = ET.fromstring(pp.content)
        statuses = [el.text for el in pp_root.findall(".//D:propstat/D:status", DAV_NS)]
        assert "HTTP/1.1 200 OK" in statuses
        assert "HTTP/1.1 403 Forbidden" in statuses

        # Specific PROPFIND returns set dead property (200) and missing property (404)
        query_xml = b"""<?xml version="1.0" encoding="utf-8"?>
        <D:propfind xmlns:D="DAV:" xmlns:Z="http://example.com/ns">
          <D:prop>
            <D:displayname/>
            <D:getcontentlength/>
            <Z:author/>
            <Z:nonexistent/>
          </D:prop>
        </D:propfind>"""
        pf_spec = await client.request(
            "PROPFIND",
            f"{DAV_BASE}/dav/tmp/pf/top.txt",
            content=query_xml,
            headers={**adm, "Depth": "0"},
        )
        assert pf_spec.status_code == 207
        spec_root = ET.fromstring(pf_spec.content)
        author_el = spec_root.find(".//{http://example.com/ns}author")
        assert author_el is not None and author_el.text == "Maya Chen"
        spec_statuses = [el.text for el in spec_root.findall(".//D:propstat/D:status", DAV_NS)]
        assert "HTTP/1.1 200 OK" in spec_statuses
        assert "HTTP/1.1 404 Not Found" in spec_statuses

        # Dead property is stored in VFS xattrs
        xattrs = await client.get(
            "https://fs.halcyonadvisory.example/v1/xattrs",
            params={"path": "/tmp/pf/top.txt"},
            headers=adm,
        )
        assert xattrs.status_code == 200
        assert xattrs.json()["xattrs"]["dav:{http://example.com/ns}author"] == "Maya Chen"

        # PROPPATCH remove dead property
        rem_xml = b"""<?xml version="1.0" encoding="utf-8"?>
        <D:propertyupdate xmlns:D="DAV:" xmlns:Z="http://example.com/ns">
          <D:remove><D:prop><Z:author/></D:prop></D:remove>
        </D:propertyupdate>"""
        pp_rm = await client.request(
            "PROPPATCH", f"{DAV_BASE}/dav/tmp/pf/top.txt", content=rem_xml, headers=adm
        )
        assert pp_rm.status_code == 207
        xattrs2 = await client.get(
            "https://fs.halcyonadvisory.example/v1/xattrs",
            params={"path": "/tmp/pf/top.txt"},
            headers=adm,
        )
        assert "dav:{http://example.com/ns}author" not in xattrs2.json()["xattrs"]


@pytest.mark.asyncio
async def test_webdav_copy_and_move_with_overwrite(make_client) -> None:
    async with make_client("filesystem") as client:
        adm = basic("admin", "admin")

        await client.put(f"{DAV_BASE}/dav/tmp/src.txt", content=b"alpha", headers=adm)
        await client.put(f"{DAV_BASE}/dav/tmp/dst.txt", content=b"beta", headers=adm)

        # COPY with Overwrite: F fails with 412
        cp_no = await client.request(
            "COPY",
            f"{DAV_BASE}/dav/tmp/src.txt",
            headers={**adm, "Destination": f"{DAV_BASE}/dav/tmp/dst.txt", "Overwrite": "F"},
        )
        assert cp_no.status_code == 412

        # COPY with Overwrite: T succeeds -> 204
        cp_ok = await client.request(
            "COPY",
            f"{DAV_BASE}/dav/tmp/src.txt",
            headers={**adm, "Destination": f"{DAV_BASE}/dav/tmp/dst.txt", "Overwrite": "T"},
        )
        assert cp_ok.status_code == 204
        assert (await client.get(f"{DAV_BASE}/dav/tmp/dst.txt", headers=adm)).content == b"alpha"

        # MOVE to new destination -> 201
        mv = await client.request(
            "MOVE",
            f"{DAV_BASE}/dav/tmp/src.txt",
            headers={**adm, "Destination": "/dav/tmp/moved.txt"},
        )
        assert mv.status_code == 201
        assert (await client.get(f"{DAV_BASE}/dav/tmp/src.txt", headers=adm)).status_code == 404
        assert (await client.get(f"{DAV_BASE}/dav/tmp/moved.txt", headers=adm)).content == b"alpha"


@pytest.mark.asyncio
async def test_webdav_lock_unlock_enforcement_and_clock_expiry(make_client) -> None:
    async with make_client("filesystem") as client:
        maya = bearer(await mint(client, DAV_BASE, user="p018"))
        adm = basic("admin", "admin")

        await client.put(f"{DAV_BASE}/dav/tmp/locked.txt", content=b"v1", headers=maya)

        lock_body = b"""<?xml version="1.0" encoding="utf-8"?>
        <D:lockinfo xmlns:D="DAV:">
          <D:lockscope><D:exclusive/></D:lockscope>
          <D:locktype><D:write/></D:locktype>
          <D:owner>maya.chen</D:owner>
        </D:lockinfo>"""

        lk = await client.request(
            "LOCK",
            f"{DAV_BASE}/dav/tmp/locked.txt",
            content=lock_body,
            headers={**maya, "Timeout": "Second-60", "Depth": "0"},
        )
        assert lk.status_code == 200
        lock_token_hdr = lk.headers["lock-token"]
        assert lock_token_hdr.startswith("<opaquelocktoken:") and lock_token_hdr.endswith(">")
        lock_token = lock_token_hdr.strip("<>")

        # Second exclusive LOCK fails with 423 Locked
        lk2 = await client.request("LOCK", f"{DAV_BASE}/dav/tmp/locked.txt", content=lock_body, headers=adm)
        assert lk2.status_code == 423

        # PUT without If lock token fails with 423 Locked
        put_blocked = await client.put(f"{DAV_BASE}/dav/tmp/locked.txt", content=b"v2", headers=maya)
        assert put_blocked.status_code == 423

        # DELETE without If lock token fails with 423 Locked
        del_blocked = await client.delete(f"{DAV_BASE}/dav/tmp/locked.txt", headers=maya)
        assert del_blocked.status_code == 423

        # PUT WITH valid If header succeeds
        put_ok = await client.put(
            f"{DAV_BASE}/dav/tmp/locked.txt",
            content=b"v2",
            headers={**maya, "If": f"(<{lock_token}>)"},
        )
        assert put_ok.status_code == 204

        # UNLOCK with wrong token -> 409
        ul_bad = await client.request(
            "UNLOCK",
            f"{DAV_BASE}/dav/tmp/locked.txt",
            headers={**maya, "Lock-Token": "<opaquelocktoken:wrong>"},
        )
        assert ul_bad.status_code == 409

        # UNLOCK with right token -> 204, then PUT without token succeeds
        ul_ok = await client.request(
            "UNLOCK",
            f"{DAV_BASE}/dav/tmp/locked.txt",
            headers={**maya, "Lock-Token": f"<{lock_token}>"},
        )
        assert ul_ok.status_code == 204

        put_free = await client.put(f"{DAV_BASE}/dav/tmp/locked.txt", content=b"v3", headers=maya)
        assert put_free.status_code == 204

        # Re-lock for 30s and advance hub clock past expiry -> lock automatically expires!
        lk_exp = await client.request(
            "LOCK",
            f"{DAV_BASE}/dav/tmp/locked.txt",
            content=lock_body,
            headers={**maya, "Timeout": "Second-30"},
        )
        assert lk_exp.status_code == 200
        assert (
            await client.put(f"{DAV_BASE}/dav/tmp/locked.txt", content=b"still-locked", headers=maya)
        ).status_code == 423

        client.hub.clock.advance(timedelta(seconds=31))

        put_after_exp = await client.put(
            f"{DAV_BASE}/dav/tmp/locked.txt", content=b"expired-ok", headers=maya
        )
        assert put_after_exp.status_code == 204


@pytest.mark.asyncio
async def test_webdav_shared_locks_refresh_propname_and_depth0_copy(make_client) -> None:
    async with make_client("filesystem") as client:
        adm = basic("admin", "admin")
        maya = bearer(await mint(client, DAV_BASE, user="p018"))

        await client.request("MKCOL", f"{DAV_BASE}/dav/tmp/dirsrc", headers=adm)
        await client.put(f"{DAV_BASE}/dav/tmp/dirsrc/child.txt", content=b"child", headers=adm)

        # Depth: 0 COPY copies directory without children
        cp0 = await client.request(
            "COPY",
            f"{DAV_BASE}/dav/tmp/dirsrc",
            headers={**adm, "Destination": "/dav/tmp/dirdst", "Depth": "0"},
        )
        assert cp0.status_code == 201
        assert (await client.get(f"{DAV_BASE}/dav/tmp/dirdst/child.txt", headers=adm)).status_code == 404

        # GET directory returns HTML index
        idx = await client.get(f"{DAV_BASE}/dav/tmp/dirsrc", headers=adm)
        assert idx.status_code == 200
        assert "child.txt" in idx.text

        # PROPFIND propname returns empty property tags
        propname_xml = b'<?xml version="1.0"?><D:propfind xmlns:D="DAV:"><D:propname/></D:propfind>'
        pn = await client.request(
            "PROPFIND",
            f"{DAV_BASE}/dav/tmp/dirsrc/child.txt",
            content=propname_xml,
            headers={**adm, "Depth": "0"},
        )
        assert pn.status_code == 207
        pn_root = ET.fromstring(pn.content)
        dn = pn_root.find(".//D:displayname", DAV_NS)
        assert dn is not None and not dn.text

        # Shared locks coexist and support empty-body refresh
        shared_body = b"""<?xml version="1.0" encoding="utf-8"?>
        <D:lockinfo xmlns:D="DAV:">
          <D:lockscope><D:shared/></D:lockscope>
          <D:locktype><D:write/></D:locktype>
        </D:lockinfo>"""
        await client.put(f"{DAV_BASE}/dav/tmp/shared.txt", content=b"s", headers=maya)
        s1 = await client.request(
            "LOCK",
            f"{DAV_BASE}/dav/tmp/shared.txt",
            content=shared_body,
            headers={**maya, "Timeout": "Second-60"},
        )
        assert s1.status_code == 200
        tok1 = s1.headers["lock-token"].strip("<>")

        s2 = await client.request(
            "LOCK",
            f"{DAV_BASE}/dav/tmp/shared.txt",
            content=shared_body,
            headers={**adm, "Timeout": "Second-60"},
        )
        assert s2.status_code == 200

        # Refresh lock with empty body + If header
        ref = await client.request(
            "LOCK",
            f"{DAV_BASE}/dav/tmp/shared.txt",
            headers={**maya, "If": f"(<{tok1}>)", "Timeout": "Second-120"},
        )
        assert ref.status_code == 200
        assert "Second-120" in ref.text or "Second-119" in ref.text
