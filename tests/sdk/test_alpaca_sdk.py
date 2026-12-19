"""Validate the paper and historical-data surfaces with the official Alpaca SDK."""

from __future__ import annotations

from typing import Any

import pytest


@pytest.mark.sdk
def test_alpaca_sdk(emulator_intercept: Any) -> None:
    pytest.importorskip("alpaca")
    from alpaca.data.historical import OptionHistoricalDataClient, StockHistoricalDataClient
    from alpaca.data.requests import OptionChainRequest, StockBarsRequest, StockLatestQuoteRequest
    from alpaca.data.timeframe import TimeFrame
    from alpaca.trading.client import TradingClient
    from alpaca.trading.enums import OrderSide, OrderStatus, TimeInForce
    from alpaca.trading.requests import LimitOrderRequest, MarketOrderRequest

    for host in ("paper-api.alpaca.markets", "data.alpaca.markets"):
        assert emulator_intercept.hub.provider_for_host(host) == "alpaca"
    credentials = ("PK-TEST-p001", "paper-secret-p001")
    api = TradingClient(*credentials, paper=True)
    assert api.get_account().equity == "100000"
    assert api.get_asset("MSFT").tradable
    order = api.submit_order(
        MarketOrderRequest(symbol="MSFT", qty=2, side=OrderSide.BUY, time_in_force=TimeInForce.DAY)
    )
    assert order.status == OrderStatus.FILLED
    assert api.get_order_by_id(order.id).filled_qty == "2"
    assert api.get_order_by_client_id(order.client_order_id).id == order.id
    assert api.get_open_position("MSFT").qty == "2"
    assert api.get_portfolio_history().equity[-1] == 99999.98
    assert len(api.get_all_positions()) == 2
    resting = api.submit_order(
        LimitOrderRequest(
            symbol="MSFT", qty=1, side=OrderSide.SELL, time_in_force=TimeInForce.GTC, limit_price=500
        )
    )
    assert api.get_orders()[0].id == resting.id
    api.cancel_order_by_id(resting.id)
    assert api.get_order_by_id(resting.id).status == OrderStatus.CANCELED
    assert api.close_position("MSFT").status == OrderStatus.FILLED
    data = StockHistoricalDataClient(*credentials)
    quotes = data.get_stock_latest_quote(StockLatestQuoteRequest(symbol_or_symbols=["AAPL", "MSFT"]))
    assert quotes["AAPL"].ask_price == 200.01
    bars = data.get_stock_bars(StockBarsRequest(symbol_or_symbols="MSFT", timeframe=TimeFrame.Day))
    assert bars["MSFT"][-1].close == 400.0
    options = OptionHistoricalDataClient(*credentials)
    chain = options.get_option_chain(OptionChainRequest(underlying_symbol="HAG"))
    assert len(chain) == 20
    for symbol, snapshot in chain.items():
        assert symbol.startswith("HAG")
        assert snapshot.latest_quote.bid_price < snapshot.latest_quote.ask_price
        assert snapshot.implied_volatility > 0
        assert -1 <= snapshot.greeks.delta <= 1
