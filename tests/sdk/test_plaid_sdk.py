"""Run with uv run --frozen --with plaid-python==48.2.0 python -m pytest tests/sdk/test_plaid_sdk.py."""

from __future__ import annotations

from datetime import timedelta

import pytest

from emulators.core.hub import EmulatorHub


@pytest.mark.sdk
def test_plaid_link_transactions_and_portfolio(emulator_intercept: object, emulators: EmulatorHub) -> None:
    plaid = pytest.importorskip("plaid", minversion="48.2.0")
    client = plaid.Plaid(
        environment=plaid.PlaidEnvironment.SANDBOX, client_id="plaid-test-client", secret="plaid-test-secret"
    )
    public = client.sandbox.create_public_token(
        institution_id="ins_109508", initial_products=["investments", "transactions"]
    )
    access = client.item.exchange_public_token(public_token=public.public_token)
    token = access.access_token
    assert client.item.get(access_token=token).item.item_id == access.item_id
    assert len(client.accounts.get(access_token=token).accounts) == 2
    changes = client.transactions.sync(access_token=token, count=2)
    assert changes.has_more and len(changes.added) == 2
    holdings = client.investments.get_holdings(access_token=token)
    assert len(holdings.holdings) == len(holdings.securities) == 3
    end = emulators.world.anchor.date()
    trades = client.investments.get_transactions(
        access_token=token, start_date=end - timedelta(days=90), end_date=end
    )
    assert len(list(trades)) == 3
    client.item.remove(access_token=token)
