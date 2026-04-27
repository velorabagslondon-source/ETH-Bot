"""
app/deribit/endpoints.py

Deribit REST API endpoint URL builders and constants.
All paths use the public/private prefix convention.
"""
from __future__ import annotations

from typing import Optional


class DeribitEndpoints:
    """
    Namespace class for Deribit REST API endpoint paths.
    Base URL is injected by the client.
    """

    # ── Authentication ─────────────────────────────────────────────────────
    AUTH = "/public/auth"
    LOGOUT = "/private/logout"

    # ── Market data (public) ───────────────────────────────────────────────
    GET_INSTRUMENTS = "/public/get_instruments"
    GET_TICKER = "/public/ticker"
    GET_ORDER_BOOK = "/public/get_order_book"
    GET_INDEX_PRICE = "/public/get_index_price"
    GET_BOOK_SUMMARY_BY_CURRENCY = "/public/get_book_summary_by_currency"
    GET_BOOK_SUMMARY_BY_INSTRUMENT = "/public/get_book_summary_by_instrument"
    GET_HISTORICAL_VOLATILITY = "/public/get_historical_volatility"
    GET_VOLATILITY_INDEX_DATA = "/public/get_volatility_index_data"
    GET_LAST_TRADES_BY_CURRENCY = "/public/get_last_trades_by_currency"
    GET_LAST_TRADES_BY_INSTRUMENT = "/public/get_last_trades_by_instrument"
    GET_TRADINGVIEW_CHART_DATA = "/public/get_tradingview_chart_data"

    # ── Account (private) ─────────────────────────────────────────────────
    GET_ACCOUNT_SUMMARY = "/private/get_account_summary"
    GET_POSITIONS = "/private/get_positions"
    GET_OPEN_ORDERS = "/private/get_open_orders_by_currency"

    @staticmethod
    def get_instruments_params(
        currency: str = "ETH",
        kind: str = "option",
        expired: bool = False,
    ) -> dict:
        return {"currency": currency, "kind": kind, "expired": str(expired).lower()}

    @staticmethod
    def get_ticker_params(instrument_name: str) -> dict:
        return {"instrument_name": instrument_name}

    @staticmethod
    def get_order_book_params(instrument_name: str, depth: int = 5) -> dict:
        return {"instrument_name": instrument_name, "depth": depth}

    @staticmethod
    def get_index_price_params(index_name: str = "eth_usd") -> dict:
        return {"index_name": index_name}

    @staticmethod
    def get_book_summary_by_currency_params(
        currency: str = "ETH",
        kind: str = "option",
    ) -> dict:
        return {"currency": currency, "kind": kind}

    @staticmethod
    def get_historical_volatility_params(currency: str = "ETH") -> dict:
        return {"currency": currency}

    @staticmethod
    def get_volatility_index_data_params(
        currency: str = "ETH",
        start_timestamp: Optional[int] = None,
        end_timestamp: Optional[int] = None,
        resolution: int = 3600,  # 1 hour in seconds
    ) -> dict:
        params: dict = {"currency": currency, "resolution": resolution}
        if start_timestamp:
            params["start_timestamp"] = start_timestamp
        if end_timestamp:
            params["end_timestamp"] = end_timestamp
        return params

    @staticmethod
    def get_tradingview_chart_data_params(
        instrument_name: str,
        resolution: str,
        start_timestamp: int,
        end_timestamp: int,
    ) -> dict:
        return {
            "instrument_name": instrument_name,
            "resolution": resolution,
            "start_timestamp": start_timestamp,
            "end_timestamp": end_timestamp,
        }

    @staticmethod
    def auth_params(client_id: str, client_secret: str) -> dict:
        return {
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": client_secret,
        }
