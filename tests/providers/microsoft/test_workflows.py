from __future__ import annotations

import io
import zipfile
from datetime import timedelta
from typing import Any
from urllib.parse import urlparse
from xml.etree import ElementTree as ET

from emulators.testing.helpers import bearer, mint

BASE = "https://graph.microsoft.com"


def workbook_bytes() -> bytes:
    workbook = b"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>"""
    rels = b"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>"""
    sheet = b"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" s="1"/></row><row r="2"/></sheetData></worksheet>"""
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("xl/workbook.xml", workbook)
        archive.writestr("xl/_rels/workbook.xml.rels", rels)
        archive.writestr("xl/worksheets/sheet1.xml", sheet)
    return output.getvalue()


async def test_excel_worksheet_range_roundtrip_and_permissions(make_client: Any) -> None:
    async with make_client("microsoft") as client:
        token = await mint(client, BASE, user="p018", scopes=["Files.ReadWrite"])
        auth = bearer(token)
        root = BASE + "/v1.0/me/drive"
        uploaded = await client.put(
            root + "/root:/contract.xlsx:/content", headers=auth, content=workbook_bytes()
        )
        assert uploaded.status_code == 201, uploaded.text
        item_id = uploaded.json()["id"]
        original_meta = await client.get(root + f"/items/{item_id}", headers=auth)
        assert original_meta.status_code == 200
        original_hash = original_meta.json()["file"]["hashes"]["sha256Hash"]
        original_redirect = await client.get(root + f"/items/{item_id}/content", headers=auth)
        original_content = await client.get(original_redirect.headers["location"], headers=auth)
        assert original_content.status_code == 200
        worksheets = await client.get(f"{root}/items/{item_id}/workbook/worksheets", headers=auth)
        assert worksheets.status_code == 200
        assert worksheets.json()["value"][0]["name"] == "Sheet1"
        address = f"{root}/items/{item_id}/workbook/worksheets/Sheet1/range(address='A1:B2')"
        initial = await client.get(address, headers=auth)
        assert initial.status_code == 200
        assert initial.json()["values"] == [[None, None], [None, None]]
        changed = await client.patch(address, headers=auth, json={"values": [["alpha", 2], [True, None]]})
        assert changed.status_code == 200
        assert changed.json()["values"] == [["alpha", 2], [True, None]]
        first_row = f"{root}/items/{item_id}/workbook/worksheets/Sheet1/range(address='A1:B1')"
        preserved = await client.patch(first_row, headers=auth, json={"values": [[None, 2]]})
        assert preserved.status_code == 200
        assert preserved.json()["values"] == [["alpha", 2]]
        downloaded_redirect = await client.get(root + f"/items/{item_id}/content", headers=auth)
        assert downloaded_redirect.status_code == 302
        downloaded = await client.get(downloaded_redirect.headers["location"], headers=auth)
        assert downloaded.status_code == 200
        with zipfile.ZipFile(io.BytesIO(downloaded.content)) as archive:
            sheet = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
        ns = {"main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        assert sheet.find(".//main:c[@r='A1']/main:is/main:t", ns).text == "alpha"
        assert sheet.find(".//main:c[@r='B1']/main:v", ns).text == "2"
        assert len(sheet.findall(".//main:c[@r='A1']", ns)) == 1
        current_meta = (await client.get(root + f"/items/{item_id}", headers=auth)).json()
        assert current_meta["size"] == len(downloaded.content)
        assert current_meta["file"]["hashes"]["sha256Hash"] != original_hash
        versions = (await client.get(root + f"/items/{item_id}/versions", headers=auth)).json()["value"]
        original_version = next(
            version for version in versions if version["size"] == len(original_content.content)
        )
        historic = await client.get(
            root + f"/items/{item_id}/versions/{original_version['id']}/content", headers=auth
        )
        assert historic.status_code == 200
        assert historic.content == original_content.content
        bad = await client.patch(
            address, headers=auth, json={"values": [[{"unsupported": True}, 2], [False, None]]}
        )
        assert bad.status_code == 400
        assert (await client.get(address, headers=auth)).json()["values"] == [["alpha", 2], [True, None]]
        read_only = bearer(await mint(client, BASE, user="p018", scopes=["Files.Read"]))
        assert (
            await client.patch(address, headers=read_only, json={"values": [["no", 1], [False, None]]})
        ).status_code == 403
        app = bearer(await mint(client, BASE, app_only=True))
        app_address = (
            f"{BASE}/v1.0/users/p018/drive/items/{item_id}/workbook/worksheets/Sheet1/range(address='A1:B2')"
        )
        assert (await client.get(app_address, headers=app)).status_code == 403


async def test_outlook_large_attachment_upload_and_shared_mailbox(make_client: Any) -> None:
    async with make_client("microsoft") as client:
        token = await mint(client, BASE, user="p018", scopes=["Mail.ReadWrite"])
        auth = bearer(token)
        draft = await client.post(
            BASE + "/v1.0/me/messages",
            headers=auth,
            json={"subject": "Upload", "body": {"contentType": "text", "content": "draft"}},
        )
        assert draft.status_code == 201
        mid = draft.json()["id"]
        session = await client.post(
            BASE + f"/v1.0/me/messages/{mid}/attachments/createUploadSession",
            headers=auth,
            json={"AttachmentItem": {"attachmentType": "file", "name": "large.bin", "size": 6}},
        )
        assert session.status_code == 201
        upload_url = session.json()["uploadUrl"]
        assert urlparse(upload_url).hostname == "outlook.office.com"
        assert "/api/v2.0/Users('" in urlparse(upload_url).path
        assert session.json()["nextExpectedRanges"] == ["0-"]
        first = await client.put(upload_url, headers={"Content-Range": "bytes 0-2/6"}, content=b"abc")
        assert first.status_code == 200
        assert first.json()["ExpirationDateTime"] == session.json()["expirationDateTime"]
        assert first.json()["nextExpectedRanges"] == ["3"]
        retry = await client.put(upload_url, headers={"Content-Range": "bytes 0-2/6"}, content=b"abc")
        assert retry.status_code == 416
        final = await client.put(upload_url, headers={"Content-Range": "bytes 3-5/6"}, content=b"def")
        assert final.status_code == 201
        assert final.content == b""
        location = final.headers["location"]
        assert urlparse(location).hostname == "outlook.office.com"
        attachment_id = location.split("Attachments('", 1)[1].split("')", 1)[0]
        content = await client.get(
            BASE + f"/v1.0/me/messages/{mid}/attachments/{attachment_id}/$value", headers=auth
        )
        assert content.status_code == 200
        assert content.content == b"abcdef"
        listed = await client.get(BASE + f"/v1.0/me/messages/{mid}/attachments", headers=auth)
        assert listed.status_code == 200
        assert listed.json()["value"][0]["size"] == 6
        bad = await client.post(
            BASE + f"/v1.0/me/messages/{mid}/attachments/createUploadSession",
            headers=auth,
            json={"AttachmentItem": {"attachmentType": "item", "name": "bad", "size": 4}},
        )
        assert bad.status_code == 400
        expired = (
            await client.post(
                BASE + f"/v1.0/me/messages/{mid}/attachments/createUploadSession",
                headers=auth,
                json={"AttachmentItem": {"attachmentType": "file", "name": "expired", "size": 1}},
            )
        ).json()["uploadUrl"]
        client.hub.clock.advance(timedelta(hours=2))
        assert (
            await client.put(expired, headers={"Content-Range": "bytes 0-0/1"}, content=b"x")
        ).status_code == 404
        grant = await client.post(
            BASE + "/_emulator/actions/grant_shared_mailbox", json={"mailbox": "p018", "delegates": ["p001"]}
        )
        assert grant.status_code == 200
        shared = bearer(await mint(client, BASE, user="p001", scopes=["Mail.Read.Shared"]))
        shared_messages = await client.get(
            BASE + "/v1.0/users/maya.chen@halcyonadvisory.example/messages", headers=shared
        )
        assert shared_messages.status_code == 200
        shared_settings = await client.get(
            BASE + "/v1.0/users/maya.chen@halcyonadvisory.example/mailboxSettings", headers=shared
        )
        assert shared_settings.status_code == 403
        denied = await client.get(
            BASE + "/v1.0/users/maya.chen@halcyonadvisory.example/messages",
            headers=bearer(await mint(client, BASE, user="p001", scopes=["Mail.Read"])),
        )
        assert denied.status_code == 403
        assert (
            await client.post(
                BASE + "/v1.0/users/maya.chen@halcyonadvisory.example/messages",
                headers=shared,
                json={"subject": "no"},
            )
        ).status_code == 403


async def test_sharepoint_lists_columns_and_permissions(make_client: Any) -> None:
    async with make_client("microsoft") as client:
        admin = bearer(await mint(client, BASE, user="p035", scopes=["Sites.Manage.All"]))
        sites = await client.get(BASE + "/v1.0/sites", headers=admin)
        assert sites.status_code == 200
        root = next(site for site in sites.json()["value"] if site["name"] == "halcyonadvisory")
        path = BASE + f"/v1.0/sites/{root['id']}/lists"
        created = await client.post(
            path,
            headers=admin,
            json={
                "displayName": "QA Intake",
                "columns": [{"name": "Author", "text": {}}, {"name": "PageCount", "number": {}}],
                "list": {"template": "genericList"},
            },
        )
        assert created.status_code == 201
        listing = created.json()
        fetched = await client.get(path + f"/{listing['id']}?%24expand=columns", headers=admin)
        assert fetched.status_code == 200
        fetched_columns = {column["name"]: column for column in fetched.json()["columns"]}
        assert {"Title", "Author", "PageCount"} <= fetched_columns.keys()
        assert fetched_columns["Author"]["text"]["maxLength"] == 255
        assert "number" in fetched_columns["PageCount"]
        item = await client.post(
            path + f"/{listing['id']}/items",
            headers=admin,
            json={"fields": {"Title": "Book", "Author": "Ada", "PageCount": 42}},
        )
        assert item.status_code == 201
        assert item.json()["fields"]["Title"] == "Book"
        column = await client.post(
            path + f"/{listing['id']}/columns",
            headers=admin,
            json={"name": "Severity", "text": {"maxLength": 20}},
        )
        assert column.status_code == 201
        assert (await client.get(path + f"/{listing['id']}/columns", headers=admin)).json()["value"][-1][
            "name"
        ] == "Severity"
        duplicate = await client.post(
            path, headers=admin, json={"displayName": "QA Intake", "list": {"template": "genericList"}}
        )
        assert duplicate.status_code == 409
        unsupported = await client.post(
            path, headers=admin, json={"displayName": "Bad", "list": {"template": "calendar"}}
        )
        assert unsupported.status_code == 400
        malformed = await client.post(
            path,
            headers=admin,
            json={
                "displayName": "Malformed columns",
                "columns": [{"name": "Broken", "text": {"maxLength": "255"}}],
                "list": {"template": "genericList"},
            },
        )
        assert malformed.status_code == 400
        duplicate_columns = await client.post(
            path,
            headers=admin,
            json={
                "displayName": "Duplicate columns",
                "columns": [{"name": "Same", "text": {}}, {"name": "Same", "number": {}}],
                "list": {"template": "genericList"},
            },
        )
        assert duplicate_columns.status_code == 409
        names = {record["displayName"] for record in (await client.get(path, headers=admin)).json()["value"]}
        assert {"Malformed columns", "Duplicate columns"}.isdisjoint(names)
        for scopes in (["User.Read"], ["Sites.ReadWrite.All"]):
            insufficient = bearer(await mint(client, BASE, user="p035", scopes=scopes))
            denied_name = "Denied " + scopes[0]
            denied = await client.post(
                path,
                headers=insufficient,
                json={"displayName": denied_name, "list": {"template": "genericList"}},
            )
            assert denied.status_code == 403
            names = {
                record["displayName"] for record in (await client.get(path, headers=admin)).json()["value"]
            }
            assert denied_name not in names
        nonadmin = bearer(await mint(client, BASE, user="p018", scopes=["Sites.Manage.All"]))
        assert (
            await client.post(
                path, headers=nonadmin, json={"displayName": "Denied", "list": {"template": "genericList"}}
            )
        ).status_code == 403
        state = await client.get(BASE + "/_emulator/state/ms_sites")
        restricted_site = next(site for site in state.json()["records"] if site.get("_space") == "finance")
        assert (
            await client.post(
                BASE + f"/v1.0/sites/{restricted_site['id']}/lists",
                headers=nonadmin,
                json={"displayName": "Cross-site denied", "list": {"template": "genericList"}},
            )
        ).status_code == 403
