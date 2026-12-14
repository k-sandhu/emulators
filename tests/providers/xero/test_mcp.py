"""All 51 official tools, with independent API reads proving persisted changes."""

from __future__ import annotations

import re
from typing import Any

import pytest

from tests.mcp_tools import MCP
from tests.mcp_tools import official_mcp as official_mcp


def identifier(text: str | dict[str, Any]) -> str:
    if isinstance(text, dict):
        for resource, key in {
            "Contacts": "ContactID",
            "Invoices": "InvoiceID",
            "CreditNotes": "CreditNoteID",
            "Quotes": "QuoteID",
            "BankTransactions": "BankTransactionID",
            "Items": "ItemID",
            "ManualJournals": "ManualJournalID",
            "TrackingCategories": "TrackingCategoryID",
        }.items():
            if resource in text:
                return text[resource][0][key]
        return text["timesheet"]["timesheetID"]
    match = re.search(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", text)
    assert match, text
    return match[0]


@pytest.mark.sdk
@pytest.mark.parametrize("official_mcp", ["xero"], indirect=True)
def test_all_xero_tools(official_mcp: MCP) -> None:
    m = official_mcp
    token = m.api("/_emulator/tokens", method="POST", data={})["access_token"]
    headers = {"Authorization": "Bearer " + token}

    def api(path: str, **kwargs: Any) -> Any:
        return m.api(path, headers=headers, **kwargs)

    def rows(resource: str) -> list[dict[str, Any]]:
        return api("/api.xro/2.0/" + resource)[resource]

    for name, tool in m.tools.items():
        if name.startswith("list-") and not tool["inputSchema"].get("required"):
            assert m.call(name)
    for name in ("list-bank-transactions", "list-credit-notes", "list-invoices", "list-items", "list-quotes"):
        # Upstream 0.0.17 maps page to the SDK's unitdp for items; retain that contract.
        assert m.call(name, page=2 if name == "list-items" else 1)
    contacts = rows("Contacts")
    contact = contacts[0]["ContactID"]
    for name in ("list-aged-receivables-by-contact", "list-aged-payables-by-contact"):
        assert m.call(name, contactId=contact, reportDate="2026-10-16")
    created_contact = identifier(
        m.call("create-contact", name="Halcyon MCP contact", email="mcp@halcyonadvisory.example")
    )
    m.call("update-contact", contactId=created_contact, name="Halcyon MCP revised")
    assert api("/api.xro/2.0/Contacts/" + created_contact)["Contacts"][0]["Name"] == "Halcyon MCP revised"
    bank = next(a for a in rows("Accounts") if a["Type"] == "BANK")
    line = {
        "description": "Advisory services",
        "quantity": 1,
        "unitAmount": 25,
        "accountCode": "4200",
        "taxType": "NONE",
    }
    resources = {
        "invoice": ("Invoices", "InvoiceID", "invoiceId"),
        "credit-note": ("CreditNotes", "CreditNoteID", "creditNoteId"),
        "quote": ("Quotes", "QuoteID", "quoteId"),
        "bank-transaction": ("BankTransactions", "BankTransactionID", "bankTransactionId"),
    }
    for kind, (resource, field, argument) in resources.items():
        extra = (
            {"bankAccountId": bank["AccountID"], "type": "RECEIVE"}
            if kind == "bank-transaction"
            else {"type": "ACCREC"}
            if kind == "invoice"
            else {}
        )
        text = m.call(
            "create-" + kind, contactId=created_contact, lineItems=[line], reference="MCP create", **extra
        )
        resource_id = identifier(text)
        m.call("update-" + kind, **{argument: resource_id}, reference="MCP updated")
        record = api(f"/api.xro/2.0/{resource}/{resource_id}")[resource][0]
        assert record[field] == resource_id and record["Reference"] == "MCP updated"
    payable = next(i for i in rows("Invoices") if i["Status"] == "AUTHORISED" and i["AmountDue"] > 1)
    m.call(
        "create-payment",
        invoiceId=payable["InvoiceID"],
        accountId=bank["AccountID"],
        amount=1,
        date="2026-10-16",
        reference="MCP payment",
    )
    assert any(p.get("Reference") == "MCP payment" for p in rows("Payments"))
    item = identifier(
        m.call(
            "create-item",
            code="MCP-ADVISORY",
            name="Advisory",
            description="MCP item",
            salesDetails={"unitPrice": 25, "accountCode": "4200", "taxType": "NONE"},
        )
    )
    m.call("update-item", itemId=item, code="MCP-ADVISORY", name="Advisory", description="MCP item updated")
    assert api("/api.xro/2.0/Items/" + item)["Items"][0]["Description"] == "MCP item updated"
    journal_lines = [
        {"lineAmount": 10, "accountCode": "4200"},
        {
            "lineAmount": -10,
            "accountCode": next(a["Code"] for a in rows("Accounts") if a["Type"] == "EXPENSE"),
        },
    ]
    journal = identifier(
        m.call("create-manual-journal", narration="MCP journal", manualJournalLines=journal_lines)
    )
    m.call(
        "update-manual-journal",
        manualJournalID=journal,
        narration="MCP journal updated",
        manualJournalLines=journal_lines,
    )
    assert (
        api("/api.xro/2.0/ManualJournals/" + journal)["ManualJournals"][0]["Narration"]
        == "MCP journal updated"
    )
    # Xero permits only two active categories; archive one through the public tool first.
    category = rows("TrackingCategories")[0]
    m.call("update-tracking-category", trackingCategoryId=category["TrackingCategoryID"], status="ARCHIVED")
    category_id = identifier(m.call("create-tracking-category", name="MCP category"))
    m.call("create-tracking-options", trackingCategoryId=category_id, optionNames=["MCP option"])
    option = api("/api.xro/2.0/TrackingCategories/" + category_id)["TrackingCategories"][0]["Options"][0]
    m.call(
        "update-tracking-options",
        trackingCategoryId=category_id,
        options=[{"trackingOptionId": option["TrackingOptionID"], "name": "MCP option updated"}],
    )
    assert (
        api("/api.xro/2.0/TrackingCategories/" + category_id)["TrackingCategories"][0]["Options"][0]["Name"]
        == "MCP option updated"
    )
    employee = api("/payroll.xro/2.0/Employees")["employees"][0]
    for name in (
        "list-payroll-employee-leave",
        "list-payroll-leave-periods",
        "list-payroll-employee-leave-types",
        "list-payroll-employee-leave-balances",
    ):
        result = m.call(name, employeeId=employee["employeeID"])
        if isinstance(result, dict):
            assert any(len(v) == 1 for v in result.values() if isinstance(v, list)), result
        else:
            assert "Found 1" in result, result
    rate = api("/payroll.xro/2.0/EarningsRates")["earningsRates"][0]["earningsRateID"]
    timesheet_id = identifier(
        m.call(
            "create-timesheet",
            employeeID=employee["employeeID"],
            payrollCalendarID=employee["payrollCalendarID"],
            startDate="2026-10-19",
            endDate="2026-10-25",
            timesheetLines=[{"earningsRateID": rate, "date": "2026-10-19", "numberOfUnits": 8}],
        )
    )
    m.call("get-timesheet", timesheetID=timesheet_id)
    m.call(
        "add-timesheet-line",
        timesheetID=timesheet_id,
        timesheetLine={"earningsRateID": rate, "date": "2026-10-20", "numberOfUnits": 7},
    )
    new_line = api("/payroll.xro/2.0/Timesheets/" + timesheet_id)["timesheet"]["timesheetLines"][-1][
        "timesheetLineID"
    ]
    m.call(
        "update-timesheet-line",
        timesheetID=timesheet_id,
        timesheetLineID=new_line,
        timesheetLine={"earningsRateID": rate, "date": "2026-10-20", "numberOfUnits": 6},
    )
    sheet = api("/payroll.xro/2.0/Timesheets/" + timesheet_id)["timesheet"]
    assert sheet["totalHours"] == 14
    m.call("approve-timesheet", timesheetID=timesheet_id)
    assert api("/payroll.xro/2.0/Timesheets/" + timesheet_id)["timesheet"]["status"] == "Approved"
    m.call("revert-timesheet", timesheetID=timesheet_id)
    assert api("/payroll.xro/2.0/Timesheets/" + timesheet_id)["timesheet"]["status"] == "Draft"
    m.call("delete-timesheet", timesheetID=timesheet_id)
    assert all(t["timesheetID"] != timesheet_id for t in api("/payroll.xro/2.0/Timesheets")["timesheets"])
    m.complete()
