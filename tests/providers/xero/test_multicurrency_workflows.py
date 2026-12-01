from __future__ import annotations

import httpx

from emulators.providers.xero.ledger import postings

from .conftest import BASE, create_invoice
from .test_reports import fetch, total


async def test_foreign_invoice_and_same_rate_payments_reconcile(client: httpx.AsyncClient) -> None:
    hub = client.hub
    tenant = client.headers["xero-tenant-id"]
    before = postings(hub.context("xero"), tenant)
    balance_before = await fetch(client, "BalanceSheet", date="2026-10-16")
    pnl_before = await fetch(client, "ProfitAndLoss", fromDate="2026-10-01", toDate="2026-10-16")
    invoice = await create_invoice(client, CurrencyCode="CAD", CurrencyRate=1.25)
    assert invoice["CurrencyCode"] == "CAD" and invoice["CurrencyRate"] == 1.25 and invoice["Total"] == 100
    entries = postings(hub.context("xero"), tenant)
    assert sum(p.amount for p in entries) == sum(p.amount for p in before)
    assert (
        sum(p.amount for p in entries if p.code == "1100") - sum(p.amount for p in before if p.code == "1100")
        == 80
    )
    balance_after = await fetch(client, "BalanceSheet", date="2026-10-16")
    pnl_after = await fetch(client, "ProfitAndLoss", fromDate="2026-10-01", toDate="2026-10-16")
    assert total(balance_after, "Total Assets") - total(balance_before, "Total Assets") == 80
    assert total(balance_after, "Total Assets") == total(balance_after, "Total Liabilities") + total(
        balance_after, "Total Equity"
    )
    assert total(pnl_after, "Total Income") - total(pnl_before, "Total Income") == 80
    bank = next(a for a in (await client.get(BASE + "/Accounts")).json()["Accounts"] if a["Type"] == "BANK")
    for amount in (25, 75):
        body = {
            "Invoice": {"InvoiceID": invoice["InvoiceID"]},
            "Account": {"AccountID": bank["AccountID"]},
            "Date": "2026-10-16",
            "Amount": amount,
            "CurrencyRate": 1.25,
            "IsReconciled": True,
        }
        headers = {"Idempotency-Key": f"fx-{amount}"}
        result = await client.put(BASE + "/Payments", json={"Payments": [body]}, headers=headers)
        assert result.status_code == 200, result.text
        assert result.json()["Payments"][0]["CurrencyRate"] == 1.25
        replay = await client.put(BASE + "/Payments", json={"Payments": [body]}, headers=headers)
        assert replay.json()["Payments"][0]["PaymentID"] == result.json()["Payments"][0]["PaymentID"]
    assert (await client.get(BASE + "/Invoices/" + invoice["InvoiceID"])).json()["Invoices"][0][
        "AmountDue"
    ] == 0
    final = postings(hub.context("xero"), tenant)
    assert sum(p.amount for p in final) == sum(p.amount for p in before)
    assert sum(p.amount for p in final if p.code == "1100") == sum(
        p.amount for p in before if p.code == "1100"
    )
    assert (
        sum(p.amount for p in final if p.code == bank["Code"])
        - sum(p.amount for p in before if p.code == bank["Code"])
        == 80
    )


async def test_foreign_invoice_rejects_invalid_rates_and_payment_rate(client: httpx.AsyncClient) -> None:
    invoice = await create_invoice(client, CurrencyCode="GBP")
    assert invoice["CurrencyRate"] == 0.8
    bank = next(a for a in (await client.get(BASE + "/Accounts")).json()["Accounts"] if a["Type"] == "BANK")
    payment = {
        "Invoice": {"InvoiceID": invoice["InvoiceID"]},
        "Account": {"AccountID": bank["AccountID"]},
        "Date": "2026-10-16",
        "Amount": 50,
        "CurrencyRate": 0.9,
    }
    assert (await client.put(BASE + "/Payments", json={"Payments": [payment]})).status_code == 400
    contact = invoice["Contact"]["ContactID"]
    for code, rate in [("CAD", 0), ("USD", 2), ("EUR", 1)]:
        request = {
            "Invoices": [
                {
                    "Type": "ACCREC",
                    "Contact": {"ContactID": contact},
                    "CurrencyCode": code,
                    "CurrencyRate": rate,
                }
            ]
        }
        assert (await client.put(BASE + "/Invoices", json=request)).status_code == 400
