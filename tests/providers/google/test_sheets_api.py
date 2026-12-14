"""Sheets edits use the same native file and export as Drive."""

from __future__ import annotations

from io import BytesIO
from typing import Any

from openpyxl import load_workbook

from emulators.testing.helpers import bearer, mint


async def test_values_batch_atomicity_and_drive_export(make_client: Any) -> None:
    async with make_client("google") as client:
        auth = bearer(await mint(client, "https://www.googleapis.com", user="p018"))
        created = await client.post(
            "https://www.googleapis.com/drive/v3/files",
            headers=auth,
            json={"name": "Plan", "mimeType": "application/vnd.google-apps.spreadsheet"},
        )
        assert created.status_code == 200, created.text
        fid = created.json()["id"]
        base = f"https://sheets.googleapis.com/v4/spreadsheets/{fid}"
        response = await client.put(
            base + "/values/Sheet1!A1:B2?valueInputOption=USER_ENTERED",
            headers=auth,
            json={"values": [["Name", "Count"], ["Alpha", "42"]]},
        )
        assert response.status_code == 200, response.text
        result = await client.get(
            base + "/values/Sheet1!A1:B2?valueRenderOption=UNFORMATTED_VALUE", headers=auth
        )
        assert result.json()["values"] == [["Name", "Count"], ["Alpha", 42]]
        invalid = await client.post(
            base + "/values:batchUpdate",
            headers=auth,
            json={
                "valueInputOption": "RAW",
                "data": [
                    {"range": "A1", "values": [["changed"]]},
                    {"range": "Missing!A1", "values": [["bad"]]},
                ],
            },
        )
        assert invalid.status_code == 400
        assert (await client.get(base + "/values/A1", headers=auth)).json()["values"] == [["Name"]]
        exported = await client.get(
            f"https://www.googleapis.com/drive/v3/files/{fid}/export",
            headers=auth,
            params={"mimeType": "text/csv"},
        )
        assert exported.status_code == 200, exported.text
        assert b"Alpha" in exported.content and b"42" in exported.content
        xlsx = await client.get(
            f"https://www.googleapis.com/drive/v3/files/{fid}/export",
            headers=auth,
            params={"mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"},
        )
        assert xlsx.status_code == 200, xlsx.text
        workbook = load_workbook(BytesIO(xlsx.content))
        assert workbook.active["A2"].value == "Alpha"
        assert workbook.active["B2"].value == 42


async def test_append_and_scope_enforcement(make_client: Any) -> None:
    async with make_client("google") as client:
        auth = bearer(await mint(client, "https://www.googleapis.com", user="p018"))
        created = await client.post(
            "https://www.googleapis.com/drive/v3/files",
            headers=auth,
            json={"name": "Plan", "mimeType": "application/vnd.google-apps.spreadsheet"},
        )
        fid = created.json()["id"]
        base = f"https://sheets.googleapis.com/v4/spreadsheets/{fid}"
        appended = await client.post(
            base + "/values/A1:B1:append?valueInputOption=RAW", headers=auth, json={"values": [["first", 1]]}
        )
        assert appended.status_code == 200, appended.text
        appended = await client.post(
            base + "/values/A1:B1:append?valueInputOption=RAW", headers=auth, json={"values": [["second", 2]]}
        )
        assert appended.json()["updates"]["updatedRange"] == "Sheet1!A2:B2"
        readonly = bearer(
            await mint(
                client,
                "https://www.googleapis.com",
                user="p018",
                scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"],
            )
        )
        assert (await client.get(base + "/values/A1", headers=readonly)).status_code == 200
        assert (
            await client.put(
                base + "/values/A1?valueInputOption=RAW", headers=readonly, json={"values": [["no"]]}
            )
        ).status_code == 403
        other = bearer(await mint(client, "https://www.googleapis.com", user="p019"))
        assert (await client.get(base, headers=other)).status_code == 404


async def test_user_entered_formulas_recalculate_and_raw_is_literal(make_client: Any) -> None:
    async with make_client("google") as client:
        auth = bearer(await mint(client, "https://www.googleapis.com", user="p018"))
        created = await client.post(
            "https://www.googleapis.com/drive/v3/files",
            headers=auth,
            json={"name": "Totals", "mimeType": "application/vnd.google-apps.spreadsheet"},
        )
        base = f"https://sheets.googleapis.com/v4/spreadsheets/{created.json()['id']}/values/"
        inputs = [[2, "=1+2", "=SUM(A1:B1)*2", "=D1", "=1/0"]]
        put = await client.put(
            base + "A1:E1?valueInputOption=USER_ENTERED", headers=auth, json={"values": inputs}
        )
        assert put.status_code == 200

        async def read(mode: str) -> list[Any]:
            reply = await client.get(base + "A1:F1", params={"valueRenderOption": mode}, headers=auth)
            return reply.json()["values"][0]

        assert await read("FORMULA") == inputs[0]
        assert await read("UNFORMATTED_VALUE") == [2, 3, 10, "#REF!", "#DIV/0!"]
        for address, value in [("A1", 5), ("F1", "=1+2")]:
            await client.put(
                base + address + "?valueInputOption=RAW", headers=auth, json={"values": [[value]]}
            )
        assert await read("FORMATTED_VALUE") == ["5", "3", "16", "#REF!", "#DIV/0!", "=1+2"]
