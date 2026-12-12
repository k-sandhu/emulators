from __future__ import annotations

from typing import Any

import pytest


@pytest.mark.sdk
def test_external_credit(emulator_intercept: Any) -> None:
    mt = pytest.importorskip("modern_treasury")
    with mt.ModernTreasury(organization_id="org-local", api_key="mt_test_local") as api:
        accounts = list(api.internal_accounts.list())
        parties = list(api.counterparties.list(per_page=7))
        assert len(parties) == 24
        order = api.payment_orders.create(
            type="ach",
            direction="credit",
            amount=1250,
            originating_account_id=accounts[0].id,
            receiving_account_id=parties[0].accounts[0].id,
        )
        assert api.payment_orders.retrieve(order.id).counterparty_id == parties[0].id
        assert api.payment_orders.update(order.id, status="cancelled").status == "cancelled"
