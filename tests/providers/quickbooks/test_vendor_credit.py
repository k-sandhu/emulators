"""Supplier credits, their postings and their application through BillPayment."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from typing import Any
from xml.etree import ElementTree

import httpx
import pytest

from tests.providers.quickbooks.conftest import API, HOST, REALM, mint_user
from tests.providers.quickbooks.test_adversarial import fault
from tests.providers.quickbooks.test_auth import AUDITOR
from tests.providers.quickbooks.test_reports_webhooks import query, section, summary_value

type Client = tuple[httpx.AsyncClient, dict[str, str]]
type Record = dict[str, Any]


def expense(amount: float, account: str = "30", **details: Any) -> Record:
    return {
        "DetailType": "AccountBasedExpenseLineDetail",
        "Amount": amount,
        "AccountBasedExpenseLineDetail": {"AccountRef": {"value": account}, **details},
    }


def purchase(amount: float, vendor: str = "1", **fields: Any) -> Record:
    return {"VendorRef": {"value": vendor}, "Line": [expense(amount)], **fields}


def version(record: Record) -> Record:
    return {"Id": record["Id"], "SyncToken": record["SyncToken"]}


async def post(qb: Client, kind: str, payload: Record, **params: str) -> Record:
    client, headers = qb
    result = await client.post(f"{API}/{kind.lower()}", json=payload, params=params, headers=headers)
    assert result.status_code == 200, result.text
    assert result.headers["intuit_tid"] and result.json()["time"]
    return result.json()[kind]


async def read(qb: Client, kind: str, record_id: str) -> Record:
    client, headers = qb
    result = await client.get(f"{API}/{kind.lower()}/{record_id}", headers=headers)
    assert result.status_code == 200, result.text
    return result.json()[kind]


async def report(qb: Client, name: str, **params: str) -> Record:
    client, headers = qb
    result = await client.get(f"{API}/reports/{name}", headers=headers, params=params)
    assert result.status_code == 200, result.text
    return result.json()


async def test_vendor_credit_lifecycle_and_xml(qb: Client) -> None:
    client, headers = qb
    detail = {
        "ClassRef": {"value": "1"},
        "CustomerRef": {"value": "2"},
        "BillableStatus": "Billable",
        "TaxCodeRef": {"value": "NON"},
    }
    payload = purchase(
        10,
        DocNumber="VC-51",
        PrivateNote="Credit & return",
        DepartmentRef={"value": "2"},
        TotalAmt=999,
        Balance=888,
        Line=[expense(10.25, **detail), expense(20, "27")],
    )
    credit = await post(qb, "VendorCredit", payload)
    assert credit["Id"].isdigit() and credit["SyncToken"] == "0"
    assert credit["domain"] == "QBO" and credit["sparse"] is False
    assert credit["MetaData"]["CreateTime"] == credit["MetaData"]["LastUpdatedTime"]
    assert credit["TxnDate"] == "2026-10-16" and credit["DocNumber"] == "VC-51"
    assert credit["VendorRef"]["name"] == "Brightline Office Supply"
    assert credit["APAccountRef"] == {"value": "11", "name": "Accounts Payable (A/P)"}
    assert credit["CurrencyRef"]["value"] == "USD"
    assert credit["DepartmentRef"]["name"]
    assert credit["TotalAmt"] == credit["Balance"] == 30.25
    assert [line["Id"] for line in credit["Line"]] == ["1", "2"]
    saved = credit["Line"][0]["AccountBasedExpenseLineDetail"]
    assert saved["AccountRef"]["name"] and saved["ClassRef"]["name"] and saved["CustomerRef"]["name"]
    assert saved["TaxCodeRef"] == {"value": "NON"} and saved["BillableStatus"] == "Billable"
    assert await read(qb, "VendorCredit", credit["Id"]) == credit
    url = f"{API}/vendorcredit/{credit['Id']}"
    xml = await client.get(url, headers={**headers, "Accept": "*/*"})
    assert xml.headers["content-type"].startswith("application/xml")
    root = ElementTree.fromstring(xml.content)
    ns = "{http://schema.intuit.com/finance/v3}"
    node = root.find(ns + "VendorCredit")
    assert node is not None and node.attrib == {"domain": "QBO", "sparse": "false"}
    assert node.findtext(ns + "PrivateNote") == "Credit & return"
    assert node.findtext(ns + "VendorRef") == "1" and len(node.findall(ns + "Line")) == 2

    patch = {**version(credit), "sparse": True, "Line": [expense(40)]}
    revised = await post(qb, "VendorCredit", patch)
    assert revised["SyncToken"] == "1" and revised["sparse"] is False
    assert revised["PrivateNote"] == credit["PrivateNote"]
    assert revised["TotalAmt"] == revised["Balance"] == 40
    for params in ({}, {"operation": "delete"}):
        fault(await client.post(f"{API}/vendorcredit", headers=headers, params=params, json=patch), "5010")
    assert await read(qb, "VendorCredit", credit["Id"]) == revised
    full = await post(
        qb, "VendorCredit", {**version(revised), **purchase(25, "2", TxnDate="2026-10-15", DocNumber="VC-52")}
    )
    assert full["SyncToken"] == "2" and full["Balance"] == 25
    assert full["VendorRef"]["value"] == "2" and full["TxnDate"] == "2026-10-15"
    assert "PrivateNote" not in full and "DepartmentRef" not in full
    deleted = await post(qb, "VendorCredit", version(full), operation="delete")
    assert deleted == {"Id": credit["Id"], "domain": "QBO", "status": "Deleted"}
    fault(await client.get(url, headers=headers), "610")


async def test_vendor_credit_validation_and_access(qb: Client) -> None:
    client, headers = qb
    url = f"{API}/vendorcredit"
    auditor = await mint_user(client, AUDITOR)
    assert (await client.post(url, json=purchase(12))).status_code == 401
    credit = await post(qb, "VendorCredit", purchase(12))
    assert await read((client, auditor), "VendorCredit", credit["Id"]) == credit
    for data, params in [(purchase(12), {}), (credit, {}), (version(credit), {"operation": "delete"})]:
        denied = await client.post(url, headers=auditor, json=data, params=params)
        assert denied.status_code == 403 and denied.json()["Fault"]["Error"][0]["code"] == "110"
    fault(await client.post(url, headers=headers, json={"Line": [expense(5)]}), "2020")
    fault(await client.post(url, headers=headers, json={"VendorRef": {"value": "1"}}), "2020")
    fault(await client.post(url, headers=headers, json={"Id": credit["Id"]}), "5010")
    for patch, code in [
        ({"VendorRef": {"value": "99999"}}, "610"),
        ({"APAccountRef": {"value": "1"}}, "6000"),
        ({"Line": []}, "2020"),
        ({"Line": [expense(1, "99999")]}, "610"),
        ({"Line": [expense(1, ClassRef={"value": "99999"})]}, "610"),
        ({"Line": [expense(1, BillableStatus="Unknown")]}, "2010"),
        ({"Line": [{"DetailType": "ItemBasedExpenseLineDetail", "Amount": 1}]}, "2010"),
        ({"Line": [{"DetailType": "AccountBasedExpenseLineDetail", "Amount": 1}]}, "2020"),
        ({"Line": [{**expense(1), "Amount": None}]}, "2020"),
        ({"Line": [expense(-1)]}, "6000"),
    ]:
        data = {**version(credit), "sparse": True, **patch}
        fault(await client.post(url, headers=headers, json=data), code)
    assert await read(qb, "VendorCredit", credit["Id"]) == credit


async def test_vendor_credit_document_number_conflicts(qb: Client) -> None:
    client, headers = qb
    url = f"{API}/vendorcredit"
    payload = purchase(4.5, DocNumber="VC-RETURN")
    one = await post(qb, "VendorCredit", payload)
    fault(await client.post(url, headers=headers, json=payload), "6140")
    partial = {"include": "disallowduplicatedocnum,invoiceLink"}
    fault(await client.post(url, headers=headers, json=payload, params=partial), "6140")
    two = await post(qb, "VendorCredit", purchase(5))
    conflict = {**version(two), "sparse": True, "DocNumber": one["DocNumber"]}
    fault(await client.post(url, headers=headers, json=conflict), "6140")
    assert await read(qb, "VendorCredit", two["Id"]) == two
    duplicate = await post(qb, "VendorCredit", conflict, include="allowduplicatedocnum")
    assert duplicate["DocNumber"] == one["DocNumber"]
    allowed = await post(qb, "VendorCredit", payload, include="allowduplicatedocnum,invoiceLink")
    assert allowed["DocNumber"] == one["DocNumber"] and allowed["Id"] != one["Id"]
    batch = await client.post(
        f"{API}/batch",
        headers=headers,
        params={"include": "invoiceLink, AllowDuplicateDocNum "},
        json={"BatchItemRequest": [{"bId": "1", "operation": "create", "VendorCredit": payload}]},
    )
    assert batch.json()["BatchItemResponse"][0]["VendorCredit"]["DocNumber"] == one["DocNumber"]


async def test_vendor_credit_query_batch_cdc_and_reset(qb: Client) -> None:
    client, headers = qb
    sql = "SELECT COUNT(*) FROM VendorCredit WHERE VendorRef = '1' AND Balance > 0"
    assert (await query(client, headers, sql))["totalCount"] == 0

    async def batch(*items: Record) -> list[Record]:
        response = await client.post(f"{API}/batch", json={"BatchItemRequest": items}, headers=headers)
        assert response.status_code == 200, response.text
        return response.json()["BatchItemResponse"]

    created = await batch(
        {"bId": "a", "operation": "create", "VendorCredit": purchase(8)},
        {"bId": "b", "operation": "create", "VendorCredit": purchase(25)},
        {"bId": "c", "Query": sql},
    )
    a, b = created[0]["VendorCredit"], created[1]["VendorCredit"]
    assert created[2]["QueryResponse"] == {"totalCount": 2}
    page = await query(
        client,
        headers,
        "SELECT * FROM VendorCredit WHERE VendorRef = '1' ORDERBY TotalAmt DESC STARTPOSITION 2 MAXRESULTS 1",
    )
    assert page == {"VendorCredit": [a], "startPosition": 2, "maxResults": 1}
    updated, deleted = await batch(
        {
            "bId": "u",
            "operation": "update",
            "VendorCredit": {**version(a), "sparse": True, "PrivateNote": "OK"},
        },
        {"bId": "d", "operation": "delete", "VendorCredit": version(b)},
    )
    assert updated["VendorCredit"]["PrivateNote"] == "OK" and deleted["VendorCredit"]["status"] == "Deleted"
    cdc = await client.get(
        f"{API}/cdc",
        params={"entities": "VendorCredit,Bill", "changedSince": a["MetaData"]["CreateTime"]},
        headers=headers,
    )
    changes = cdc.json()["CDCResponse"][0]["QueryResponse"][0]["VendorCredit"]
    assert changes[0] == updated["VendorCredit"]
    assert changes[1] == {"Id": b["Id"], "status": "Deleted", "MetaData": b["MetaData"]}
    assert (await query(client, headers, sql))["totalCount"] == 1
    assert (await client.post(f"{HOST}/_emulator/reset")).status_code == 200
    assert (await query(client, await mint_user(client, AUDITOR), sql))["totalCount"] == 0


async def test_vendor_credit_signed_webhooks(qb: Any) -> None:
    client, _ = qb
    events: list[Record] = []

    def receive(request: httpx.Request) -> httpx.Response:
        digest = hmac.new(b"test-vc", request.content, hashlib.sha256).digest()
        assert request.headers["intuit-signature"] == base64.b64encode(digest).decode()
        notification = json.loads(request.content)["eventNotifications"][0]
        assert notification["realmId"] == REALM
        events.extend(notification["dataChangeEvent"]["entities"])
        return httpx.Response(200)

    client.hub.webhook_transport = httpx.MockTransport(receive)
    configured = await client.post(
        f"{HOST}/_emulator/actions/configure_webhook",
        json={
            "url": "https://receiver.example/events",
            "entities": ["VendorCredit"],
            "verifier_token": "test-vc",
        },
    )
    assert configured.status_code == 200
    credit = await post(qb, "VendorCredit", purchase(30))
    edited = await post(qb, "VendorCredit", {**version(credit), "sparse": True, "PrivateNote": "checked"})
    await post(qb, "VendorCredit", version(edited), operation="delete")
    assert [(e["name"], e["id"], e["operation"]) for e in events] == [
        ("VendorCredit", credit["Id"], operation) for operation in ("Create", "Update", "Delete")
    ]


def account_value(rows: list[Record], account: str) -> float:
    for row in rows:
        name, *amounts = row["ColData"]
        if name.get("id") == account:
            # TrialBalance separates debits and credits. Other reports have one signed amount.
            return float(amounts[0]["value"]) - (float(amounts[1]["value"]) if len(amounts) > 1 else 0)
    return 0.0


async def test_credit_moves_and_reverses_both_sides_of_the_books(qb: Client) -> None:
    async def balances() -> dict[str, float]:
        sheet = await report(qb, "BalanceSheet")
        assert summary_value(section(sheet, "Asset")) == float(
            section(sheet, "LiabilityAndEquity")["ColData"][1]["value"]
        )
        trial = (await report(qb, "TrialBalance"))["Rows"]["Row"]
        assert trial[-1]["ColData"][1]["value"] == trial[-1]["ColData"][2]["value"]
        aged = await report(qb, "AgedPayables", vendor="1")
        vendor = (await read(qb, "Vendor", "1"))["Balance"]
        assert float(section(aged, "Total")["ColData"][-1]["value"]) == vendor
        ap = (await read(qb, "Account", "11"))["CurrentBalance"]
        assert account_value(section(sheet, "Liability")["Rows"]["Row"], "11") == ap
        assert account_value(trial, "11") == -ap
        return {
            "vendor": vendor,
            "ap": ap,
            "expenses": summary_value(section(await report(qb, "ProfitAndLoss"), "Expense")),
            "labor": account_value(trial, "30"),
            "supplies": account_value(trial, "27"),
        }

    before = await balances()
    credit = await post(
        qb,
        "VendorCredit",
        purchase(
            25, Line=[expense(10.25), expense(14.75, "27")], DocNumber="VC-GL", APAccountRef={"value": "11"}
        ),
    )
    after = await balances()
    assert {k: round(before[k] - after[k], 2) for k in before} == {
        "vendor": 25,
        "ap": 25,
        "expenses": 25,
        "labor": 10.25,
        "supplies": 14.75,
    }
    for account, amount in [("11", 25), ("30", -10.25), ("27", -14.75)]:
        ledger = await report(qb, "GeneralLedger", account=account, vendor="1", date_macro="Today")
        rows = ledger["Rows"]["Row"][0]["Rows"]["Row"]
        entries = [r["ColData"] for r in rows if r["ColData"][1]["value"] == "VendorCredit"]
        assert len(entries) == 1 and entries[0][0]["id"] == credit["Id"]
        assert entries[0][2]["value"] == "VC-GL" and float(entries[0][3]["value"]) == amount
    edited = await post(qb, "VendorCredit", {**version(credit), "sparse": True, "Line": [expense(8)]})
    current = await balances()
    assert {k: round(before[k] - current[k], 2) for k in before} == {
        "vendor": 8,
        "ap": 8,
        "expenses": 8,
        "labor": 8,
        "supplies": 0,
    }
    await post(qb, "VendorCredit", version(edited), operation="delete")
    assert await balances() == before


def allocation(bill: Record, credit: Record, amount: float, *, split: bool = False) -> Record:
    links = [{"TxnType": "Bill", "TxnId": bill["Id"]}, {"TxnType": "VendorCredit", "TxnId": credit["Id"]}]
    return {
        "VendorRef": bill["VendorRef"],
        "TotalAmt": 0,
        "PayType": "Check",
        "CheckPayment": {"BankAccountRef": {"value": "1"}},
        "Line": [
            {"Amount": amount, "LinkedTxn": group}
            for group in ([[link] for link in links] if split else [links])
        ],
    }


def cash_payment(bill: Record, amount: float) -> Record:
    return {
        "VendorRef": bill["VendorRef"],
        "TotalAmt": amount,
        "PayType": "Check",
        "CheckPayment": {"BankAccountRef": {"value": "1"}},
        "Line": [{"Amount": amount, "LinkedTxn": [{"TxnType": "Bill", "TxnId": bill["Id"]}]}],
    }


@pytest.mark.parametrize("account", ["1", "30"], ids=["bank", "expense"])
async def test_cash_payment_rejects_non_payable_account_atomically(qb: Client, account: str) -> None:
    client, headers = qb
    bill = await post(qb, "Bill", purchase(100))

    async def balances() -> dict[str, float]:
        ledger = await report(qb, "GeneralLedger", account="11", date_macro="Today")
        ap = -float(section(ledger, "Account")["Rows"]["Row"][-1]["ColData"][-1]["value"])
        assert (await read(qb, "Account", "11"))["CurrentBalance"] == ap
        assert float(section(await report(qb, "AgedPayables"), "Total")["ColData"][-1]["value"]) == ap
        vendor = (await read(qb, "Vendor", "1"))["Balance"]
        aged = await report(qb, "AgedPayables", vendor="1")
        assert float(section(aged, "Total")["ColData"][-1]["value"]) == vendor
        return {
            "ap": ap,
            "bank": (await read(qb, "Account", "1"))["CurrentBalance"],
            "vendor": vendor,
            "bill": (await read(qb, "Bill", bill["Id"]))["Balance"],
        }

    before = await balances()
    cash = cash_payment(bill, 100)
    invalid = {**cash, "APAccountRef": {"value": account}}
    fault(await client.post(f"{API}/billpayment", headers=headers, json=invalid), "6000")
    assert await balances() == before
    assert await read(qb, "Bill", bill["Id"]) == bill
    paid = await post(qb, "BillPayment", {**cash, "APAccountRef": {"value": "11"}})
    edit = {**version(paid), "sparse": True, "APAccountRef": {"value": account}}
    fault(await client.post(f"{API}/billpayment", headers=headers, json=edit), "6000")
    assert await read(qb, "BillPayment", paid["Id"]) == paid
    assert await balances() == {key: round(value - 100, 2) for key, value in before.items()}


async def test_bill_payments_use_the_linked_payables_account(qb: Client) -> None:
    client, headers = qb
    account = await post(qb, "Account", {"Name": "Trade Payables 2", "AccountType": "Accounts Payable"})
    ap = {"value": account["Id"]}
    bill = await post(qb, "Bill", purchase(100, APAccountRef=ap))
    credit = await post(qb, "VendorCredit", purchase(30, APAccountRef=ap))
    other = await post(qb, "Bill", purchase(50))
    cash = cash_payment(bill, 70)
    mixed = cash_payment(other, 10)
    mixed["Line"].extend(cash["Line"])
    mixed["TotalAmt"] += cash["TotalAmt"]
    for invalid in (
        allocation(other, credit, 30),
        {**allocation(bill, credit, 30), "APAccountRef": {"value": "11"}},
        {**cash, "APAccountRef": {"value": "11"}},
        mixed,
    ):
        fault(await client.post(f"{API}/billpayment", headers=headers, json=invalid), "6000")
    assert await read(qb, "Bill", other["Id"]) == other
    default_ap = (await read(qb, "Account", "11"))["CurrentBalance"]
    payment = await post(qb, "BillPayment", allocation(bill, credit, 30, split=True))
    assert payment["APAccountRef"]["value"] == account["Id"]
    assert (await read(qb, "VendorCredit", credit["Id"]))["Balance"] == 0
    assert (await read(qb, "Bill", bill["Id"]))["Balance"] == 70
    assert (await read(qb, "Account", account["Id"]))["CurrentBalance"] == 70
    paid = await post(qb, "BillPayment", cash)
    assert paid["APAccountRef"]["value"] == account["Id"]
    assert (await read(qb, "Bill", bill["Id"]))["Balance"] == 0
    assert (await read(qb, "Account", account["Id"]))["CurrentBalance"] == 0
    assert (await read(qb, "Account", "11"))["CurrentBalance"] == default_ap


@pytest.mark.parametrize("later", ["Bill", "VendorCredit"])
async def test_credit_allocation_cannot_predate_either_document(qb: Client, later: str) -> None:
    client, headers = qb
    early, late = "2026-10-10", "2026-10-15"
    bill = await post(qb, "Bill", purchase(100, TxnDate=late if later == "Bill" else early))
    credit = await post(qb, "VendorCredit", purchase(30, TxnDate=late if later == "VendorCredit" else early))
    payment = allocation(bill, credit, 30)
    backdated = {**payment, "TxnDate": "2026-10-12"}
    fault(await client.post(f"{API}/billpayment", headers=headers, json=backdated), "6000")
    assert await read(qb, "Bill", bill["Id"]) == bill
    assert await read(qb, "VendorCredit", credit["Id"]) == credit
    applied = await post(qb, "BillPayment", {**payment, "TxnDate": late})
    patch = {**version(applied), "sparse": True, "TxnDate": early}
    fault(await client.post(f"{API}/billpayment", headers=headers, json=patch), "6000")
    assert await read(qb, "BillPayment", applied["Id"]) == applied


async def test_applied_credit_guards_financial_changes_even_when_totals_match(qb: Client) -> None:
    client, headers = qb
    bill = await post(qb, "Bill", purchase(50))
    credit = await post(qb, "VendorCredit", purchase(50))
    await post(qb, "BillPayment", allocation(bill, credit, 20))
    for kind, document in (("Bill", bill), ("VendorCredit", credit)):
        linked = await read(qb, kind, document["Id"])
        for patch in (
            {"VendorRef": {"value": "2"}},
            {"DepartmentRef": {"value": "1"}},
            {"CurrencyRef": {"value": "CAD"}},
            {"ExchangeRate": 1.01},
            {"TxnTaxDetail": {"TotalTax": 1}},
            {"Line": [expense(50, "27")]},
            {"Line": [expense(50, ClassRef={"value": "1"})]},
            {"Line": [expense(50, CustomerRef={"value": "2"})]},
            {"Line": [expense(50, TaxCodeRef={"value": "TAX"})]},
        ):
            data = {**version(linked), "sparse": True, **patch}
            fault(await client.post(f"{API}/{kind.lower()}", headers=headers, json=data), "6000")
        assert await read(qb, kind, document["Id"]) == linked


@pytest.mark.parametrize(("split", "reversal"), [(True, "delete"), (False, "void")])
async def test_apply_edit_and_reverse_vendor_credit(qb: Client, split: bool, reversal: str) -> None:
    client, headers = qb

    async def cash_expenses() -> float:
        return summary_value(section(await report(qb, "ProfitAndLoss", accounting_method="Cash"), "Expense"))

    async def details(day: str) -> dict[str, float]:
        aged = await report(qb, "AgedPayableDetail", vendor="1", report_date=day)
        return {
            row["ColData"][1]["value"]: float(row["ColData"][-1]["value"])
            for row in aged["Rows"]["Row"]
            if row["ColData"][2]["value"] in ("VC-1", "B-1")
        }

    initial_cash = await cash_expenses()
    bill = await post(qb, "Bill", purchase(100, DocNumber="B-1", TxnDate="2026-10-12"))
    credit = await post(qb, "VendorCredit", purchase(30, DocNumber="VC-1", TxnDate="2026-10-13"))
    vendor = (await read(qb, "Vendor", "1"))["Balance"]
    bank = (await read(qb, "Account", "1"))["CurrentBalance"]
    payment = await post(qb, "BillPayment", allocation(bill, credit, 20, split=split))
    assert await details("2026-10-12") == {"Bill": 100}
    assert await details("2026-10-15") == {"Bill": 100, "VendorCredit": -30}
    assert await details("2026-10-16") == {"Bill": 80, "VendorCredit": -10}
    assert (await read(qb, "Vendor", "1"))["Balance"] == vendor
    assert (await read(qb, "Account", "1"))["CurrentBalance"] == bank
    assert await cash_expenses() == initial_cash
    for kind, original, balance in [("Bill", bill, 80), ("VendorCredit", credit, 10)]:
        linked = await read(qb, kind, original["Id"])
        assert linked["Balance"] == balance and linked["SyncToken"] != original["SyncToken"]
        assert linked["LinkedTxn"] == [{"TxnId": payment["Id"], "TxnType": "BillPayment"}]
        for op, patch in [("delete", {}), ("update", {"sparse": True, "Line": [expense(50)]})]:
            response = await client.post(
                f"{API}/{kind.lower()}",
                headers=headers,
                params={"operation": op},
                json={**version(linked), **patch},
            )
            fault(response, "6000")
        assert await read(qb, kind, original["Id"]) == linked
    updated = await post(qb, "BillPayment", {**version(payment), **allocation(bill, credit, 30, split=split)})
    assert await details("2026-10-16") == {"Bill": 70}
    assert (await read(qb, "VendorCredit", credit["Id"]))["Balance"] == 0
    fault(await client.post(f"{API}/billpayment", headers=headers, json=allocation(bill, credit, 1)), "6000")
    fault(await client.post(f"{API}/billpayment", headers=headers, json=cash_payment(bill, 71)), "6000")
    await post(qb, "BillPayment", cash_payment(bill, 70))
    assert await details("2026-10-16") == {}
    assert round(await cash_expenses() - initial_cash, 2) == 70
    await post(qb, "BillPayment", version(updated), operation=reversal)
    assert await details("2026-10-16") == {"Bill": 30, "VendorCredit": -30}
    reopened = await read(qb, "VendorCredit", credit["Id"])
    assert reopened["Balance"] == 30 and not reopened["LinkedTxn"]
    assert (await read(qb, "Bill", bill["Id"]))["Balance"] == 30
    assert (await read(qb, "Vendor", "1"))["Balance"] == round(vendor - 70, 2)
    assert round(await cash_expenses() - initial_cash, 2) == 70


async def test_invalid_credit_allocations_are_atomic(qb: Client) -> None:
    client, headers = qb
    bill = await post(qb, "Bill", purchase(50))
    credit = await post(qb, "VendorCredit", purchase(60))
    other = await post(qb, "VendorCredit", purchase(60, "2"))
    unequal = allocation(bill, credit, 10, split=True)
    unequal["Line"][1]["Amount"] = 5
    for payload, code in [
        (allocation(bill, other, 1), "6000"),
        (allocation(bill, credit, 51), "6000"),
        (allocation(bill, credit, 0), "6000"),
        (allocation(bill, {"Id": "99999"}, 5), "610"),
        ({**allocation(bill, credit, 10), "TotalAmt": 10}, "6000"),
        ({**allocation(bill, credit, 10), "CurrencyRef": {"value": "CAD"}}, "6000"),
        ({**allocation(bill, credit, 10), "APAccountRef": {"value": "1"}}, "6000"),
        (unequal, "6000"),
    ]:
        fault(await client.post(f"{API}/billpayment", headers=headers, json=payload), code)
    assert await read(qb, "Bill", bill["Id"]) == bill
    assert await read(qb, "VendorCredit", credit["Id"]) == credit
    payment = await post(qb, "BillPayment", allocation(bill, credit, 10))
    bad_edit = {**version(payment), **allocation(bill, credit, 51)}
    fault(await client.post(f"{API}/billpayment", headers=headers, json=bad_edit), "6000")
    assert await read(qb, "BillPayment", payment["Id"]) == payment
    assert (await read(qb, "Bill", bill["Id"]))["Balance"] == 40
    assert (await read(qb, "VendorCredit", credit["Id"]))["Balance"] == 50


async def test_shared_credit_edits_only_release_their_own_amount(qb: Client) -> None:
    client, headers = qb
    bill = await post(qb, "Bill", purchase(100))
    other = await post(qb, "Bill", purchase(100))
    credit = await post(qb, "VendorCredit", purchase(50))
    first = await post(qb, "BillPayment", allocation(bill, credit, 20))
    second = await post(qb, "BillPayment", allocation(other, credit, 30, split=True))
    linked = await read(qb, "VendorCredit", credit["Id"])
    assert linked["Balance"] == 0 and len(linked["LinkedTxn"]) == 2
    edited = await post(qb, "VendorCredit", {**version(linked), "sparse": True, "PrivateNote": "Matched"})
    assert edited["PrivateNote"] == "Matched" and edited["Balance"] == 0
    over = {**version(first), "sparse": True, "Line": allocation(bill, credit, 21)["Line"]}
    fault(await client.post(f"{API}/billpayment", headers=headers, json=over), "6000")
    await post(qb, "BillPayment", version(first), operation="delete")
    remaining = await read(qb, "VendorCredit", credit["Id"])
    assert remaining["Balance"] == 20
    assert remaining["LinkedTxn"] == [{"TxnId": second["Id"], "TxnType": "BillPayment"}]
    assert (await read(qb, "Bill", bill["Id"]))["Balance"] == 100
    assert (await read(qb, "Bill", other["Id"]))["Balance"] == 70
    await post(qb, "BillPayment", version(second), operation="delete")
    reopened = await read(qb, "VendorCredit", credit["Id"])
    assert reopened["Balance"] == 50 and not reopened["LinkedTxn"]
    await post(qb, "VendorCredit", version(reopened), operation="delete")
