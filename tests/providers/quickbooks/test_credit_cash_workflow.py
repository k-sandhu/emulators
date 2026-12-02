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
    credit = await post("creditmemo", {**sale(20), "TxnTaxDetail": {"TotalTax": 10}})
    assert credit["TotalAmt"] == 30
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
    current_invoice = (await client.get(API + "/invoice/" + invoice["Id"], headers=headers)).json()["Invoice"]
    assert current_invoice["Balance"] == 70
    assert (await client.get(API + "/creditmemo/" + credit["Id"], headers=headers)).json()["CreditMemo"][
        "Balance"
    ] == 0
    current = (await client.get(API + "/creditmemo/" + credit["Id"], headers=headers)).json()["CreditMemo"]
    for params, patch in [
        ({"operation": "delete"}, {}),
        ({}, {"sparse": True, "Line": sale(10)["Line"]}),
        ({}, {"sparse": True, "Line": current["Line"]}),
        ({}, {"sparse": True, "TxnDate": "2026-10-17"}),
    ]:
        result = await client.post(
            API + "/creditmemo",
            headers=headers,
            params=params,
            json={"Id": credit["Id"], "SyncToken": current["SyncToken"], **patch},
        )
        assert result.status_code == 400
        assert result.json()["Fault"]["Error"][0]["code"] == "6000"
    invoice_update = await client.post(
        API + "/invoice",
        headers=headers,
        json={
            "Id": invoice["Id"],
            "SyncToken": current_invoice["SyncToken"],
            "sparse": True,
            "Line": sale(10)["Line"],
        },
    )
    assert invoice_update.status_code == 400
    assert invoice_update.json()["Fault"]["Error"][0]["code"] == "6000"
    unchanged = (await client.get(API + "/creditmemo/" + credit["Id"], headers=headers)).json()["CreditMemo"]
    assert unchanged["Balance"] == 0 and unchanged["TotalAmt"] == 30
    assert (await client.get(API + "/customer/" + customer["Id"], headers=headers)).json()["Customer"][
        "Balance"
    ] == customer_before
    assert await income() == before
    harmless = await client.post(
        API + "/creditmemo",
        headers=headers,
        json={
            "Id": credit["Id"],
            "SyncToken": current["SyncToken"],
            "sparse": True,
            "PrivateNote": "Reviewed",
        },
    )
    assert harmless.status_code == 200, harmless.text
    assert harmless.json()["CreditMemo"]["PrivateNote"] == "Reviewed"
    rejected = await client.post(API + "/payment", headers=headers, json=allocation)
    assert rejected.status_code == 400
    for lines, total_amt in [
        ([{"Amount": 71, "LinkedTxn": [{"TxnId": invoice["Id"], "TxnType": "Invoice"}]}], 71),
        (
            [
                {"Amount": 40, "LinkedTxn": [{"TxnId": invoice["Id"], "TxnType": "Invoice"}]},
                {"Amount": 40, "LinkedTxn": [{"TxnId": invoice["Id"], "TxnType": "Invoice"}]},
            ],
            80,
        ),
        (
            [
                {
                    "Amount": 30,
                    "LinkedTxn": [
                        {"TxnId": invoice["Id"], "TxnType": "Invoice"},
                        {"TxnId": invoice["Id"], "TxnType": "Invoice"},
                    ],
                }
            ],
            30,
        ),
    ]:
        over = await client.post(
            API + "/payment",
            headers=headers,
            json={"CustomerRef": {"value": customer["Id"]}, "TotalAmt": total_amt, "Line": lines},
        )
        assert over.status_code == 400
        assert over.json()["Fault"]["Error"][0]["code"] == "6000"
    assert (await client.get(API + "/invoice/" + invoice["Id"], headers=headers)).json()["Invoice"][
        "Balance"
    ] == 70
    cash = await post(
        "payment",
        {
            "CustomerRef": {"value": customer["Id"]},
            "TotalAmt": 60,
            "TxnDate": "2026-10-16",
            "Line": [{"Amount": 60, "LinkedTxn": [{"TxnId": invoice["Id"], "TxnType": "Invoice"}]}],
        },
    )
    rejected_edit = await client.post(
        API + "/payment",
        headers=headers,
        json={
            "Id": cash["Id"],
            "SyncToken": cash["SyncToken"],
            "sparse": True,
            "TotalAmt": 71,
            "Line": [{"Amount": 71, "LinkedTxn": [{"TxnId": invoice["Id"], "TxnType": "Invoice"}]}],
        },
    )
    assert rejected_edit.status_code == 400
    assert (await client.get(API + "/invoice/" + invoice["Id"], headers=headers)).json()["Invoice"][
        "Balance"
    ] == 10
    edited = await client.post(
        API + "/payment",
        headers=headers,
        json={
            "Id": cash["Id"],
            "SyncToken": cash["SyncToken"],
            "sparse": True,
            "TotalAmt": 70,
            "Line": [{"Amount": 70, "LinkedTxn": [{"TxnId": invoice["Id"], "TxnType": "Invoice"}]}],
        },
    )
    assert edited.status_code == 200, edited.text
    cash = edited.json()["Payment"]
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
    unapplied = await post("payment", {"CustomerRef": {"value": customer["Id"]}, "TotalAmt": 5})
    assert unapplied["UnappliedAmt"] == 5
