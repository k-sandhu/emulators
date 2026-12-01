from __future__ import annotations

from tests.providers.quickbooks.conftest import API
from tests.providers.quickbooks.test_reports_webhooks import section, summary_value


async def test_zero_cash_credit_allocation_reconciles(qb) -> None:
    client, headers = qb

    async def query(sql):
        result = await client.get(API + "/query", params={"query": sql}, headers=headers)
        assert result.status_code == 200, result.text
        return result.json()["QueryResponse"]

    customer = (await query("SELECT * FROM Customer MAXRESULTS 1"))["Customer"][0]
    item = (await query("SELECT * FROM Item MAXRESULTS 1"))["Item"][0]

    def sale(amount):
        return {
            "CustomerRef": {"value": customer["Id"]},
            "TxnDate": "2026-10-16",
            "Line": [
                {
                    "DetailType": "SalesItemLineDetail",
                    "Amount": amount,
                    "SalesItemLineDetail": {"ItemRef": {"value": item["Id"]}, "TaxCodeRef": {"value": "NON"}},
                }
            ],
            "TxnTaxDetail": {"TotalTax": 0},
        }

    async def post(kind, data):
        result = await client.post(API + "/" + kind, headers=headers, json=data)
        assert result.status_code == 200, result.text
        return result.json()[{"invoice": "Invoice", "creditmemo": "CreditMemo", "payment": "Payment"}[kind]]

    async def income():
        report = await client.get(
            API + "/reports/ProfitAndLoss",
            headers=headers,
            params={"date_macro": "All dates", "accounting_method": "Cash"},
        )
        return summary_value(section(report.json(), "Income"))

    invoice = await post("invoice", sale(100))
    credit = await post("creditmemo", sale(30))
    before = await income()
    customer_before = (await client.get(API + "/customer/" + customer["Id"], headers=headers)).json()[
        "Customer"
    ]["Balance"]
    allocation = {
        "CustomerRef": {"value": customer["Id"]},
        "TotalAmt": 0,
        "TxnDate": "2026-10-16",
        "Line": [
            {
                "Amount": 30,
                "LinkedTxn": [
                    {"TxnId": invoice["Id"], "TxnType": "Invoice"},
                    {"TxnId": credit["Id"], "TxnType": "CreditMemo"},
                ],
            }
        ],
    }
    payment = await post("payment", allocation)
    assert await income() == before
    assert (await client.get(API + "/customer/" + customer["Id"], headers=headers)).json()["Customer"][
        "Balance"
    ] == customer_before
    cash_balance = await client.get(
        API + "/reports/BalanceSheet", headers=headers, params={"accounting_method": "Cash"}
    )
    assert cash_balance.status_code == 400
    assert (await client.get(API + "/invoice/" + invoice["Id"], headers=headers)).json()["Invoice"][
        "Balance"
    ] == 70
    assert (await client.get(API + "/creditmemo/" + credit["Id"], headers=headers)).json()["CreditMemo"][
        "Balance"
    ] == 0
    rejected = await client.post(API + "/payment", headers=headers, json=allocation)
    assert rejected.status_code == 400
    cash = await post(
        "payment",
        {
            "CustomerRef": {"value": customer["Id"]},
            "TotalAmt": 70,
            "TxnDate": "2026-10-16",
            "Line": [{"Amount": 70, "LinkedTxn": [{"TxnId": invoice["Id"], "TxnType": "Invoice"}]}],
        },
    )
    assert round(await income() - before, 2) == 70
    removed_cash = await client.post(
        API + "/payment",
        headers=headers,
        params={"operation": "delete"},
        json={"Id": cash["Id"], "SyncToken": cash["SyncToken"]},
    )
    assert removed_cash.status_code == 200
    deleted = await client.post(
        API + "/payment",
        headers=headers,
        params={"operation": "delete"},
        json={"Id": payment["Id"], "SyncToken": payment["SyncToken"]},
    )
    assert deleted.status_code == 200, deleted.text
    assert (await client.get(API + "/invoice/" + invoice["Id"], headers=headers)).json()["Invoice"][
        "Balance"
    ] == 100
    assert (await client.get(API + "/creditmemo/" + credit["Id"], headers=headers)).json()["CreditMemo"][
        "Balance"
    ] == 30
    assert await income() == before
