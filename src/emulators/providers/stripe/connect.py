"""A narrow platform Connect account and transfer surface."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from emulators.providers.stripe.wire import Record, fail, integer, metadata

if TYPE_CHECKING:
    from emulators.providers.stripe.api import StripeAPI


async def connect_route(
    api: StripeAPI, collection: str, rid: str | None, operation: str | None, method: str, p: Record
) -> Any:
    if collection == "accounts":
        if not rid and method == "POST":
            kind = p.get("type", "standard")
            if kind not in ("standard", "express", "custom"):
                fail("Invalid account type.", "type")
            country = p.get("country", "US")
            if (
                not isinstance(country, str)
                or len(country) != 2
                or not country.isalpha()
                or not country.isupper()
            ):
                fail("Invalid country.", "country")
            account = api.new(
                "accounts",
                type=kind,
                country=country,
                default_currency="usd",
                email=p.get("email"),
                business_profile=p.get("business_profile", {}),
                charges_enabled=False,
                payouts_enabled=False,
                details_submitted=False,
                capabilities={"transfers": "inactive"},
            )
            metadata(account, p)
            await api.emit("account.updated", account)
            return account
        if rid and not operation and method == "POST":
            account = api.get("accounts", rid)
            api.update(account, p, {"email", "business_profile"})
            await api.emit("account.updated", account)
            return account
        if rid and not operation and method == "DELETE":
            account = api.get("accounts", rid)
            account["deleted"] = True
            return {"id": rid, "object": "account", "deleted": True}
    if collection == "transfers" and method == "POST" and not rid:
        if api.connected_account:
            fail("Transfers can only be created by the platform in this emulator.", status=403)
        api.required(p, "amount", "currency", "destination")
        amount = integer(p["amount"], "amount", minimum=1)
        currency = p["currency"]
        if currency != "usd":
            fail("Only usd transfers are supported.", "currency")
        if p.get("source_transaction") or p.get("source_type", "card") != "card":
            fail("This transfer source is not supported.", "source_transaction")
        account = api.get("accounts", p["destination"], "destination")
        if account.get("capabilities", {}).get("transfers") != "active":
            fail("The destination account cannot receive transfers.", "destination")
        funds = next((b["amount"] for b in api.balance()["available"] if b["currency"] == currency), 0)
        if amount > funds:
            fail(
                "You have insufficient funds in your Stripe account for this transfer.",
                code="balance_insufficient",
            )
        transfer = api.new(
            "transfers",
            amount=amount,
            amount_reversed=0,
            balance_transaction=None,
            currency=currency,
            description=p.get("description"),
            destination=account["id"],
            destination_payment=api.ctx.ids.prefixed("py", 24),
            reversed=False,
            source_transaction=None,
            source_type="card",
            transfer_group=p.get("transfer_group"),
        )
        transfer["reversals"] = {
            "object": "list",
            "data": [],
            "has_more": False,
            "total_count": 0,
            "url": f"/v1/transfers/{transfer['id']}/reversals",
        }
        metadata(transfer, p)
        debit = api.transaction(-amount, currency, transfer["id"], "transfer")
        debit.update(available_on=api.now, status="available")
        credit = api.transaction(amount, currency, transfer["destination_payment"], "payment")
        credit.update(available_on=api.now, status="available", _account=account["id"])
        transfer["balance_transaction"] = debit["id"]
        await api.emit("transfer.created", transfer)
        return transfer
    if collection == "transfers" and method == "GET" and not rid and not operation:
        selected = api.ctx.store.collection("transfers").values()
        for name in ("destination", "transfer_group"):
            if name in p:
                selected = [record for record in selected if record.get(name) == p[name]]
        return api.listing("transfers", rows=selected)
    return None
