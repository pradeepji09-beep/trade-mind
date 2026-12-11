"""Alpaca Trading API adapter (US Equities & Options) using official alpaca-py SDK."""

from __future__ import annotations

from datetime import datetime
import logging
from typing import Any

from trade_mind.brokers.base import BrokerAdapter
from trade_mind.models import NormalizedOrder, NormalizedPosition, _num_qty

logger = logging.getLogger("trade_mind.brokers.alpaca")

_ALPACA_STATUS_MAP = {
    "NEW": "OPEN",
    "ACCEPTED": "OPEN",
    "PENDING_NEW": "OPEN",
    "ACCEPTED_FOR_BIDDING": "OPEN",
    "PARTIALLY_FILLED": "OPEN",
    "HELD": "OPEN",
    "FILLED": "COMPLETE",
    "CANCELED": "CANCELLED",
    "CANCELLED": "CANCELLED",
    "EXPIRED": "CANCELLED",
    "REPLACED": "CANCELLED",
    "REJECTED": "REJECTED",
}


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _enum_str(val: Any) -> str:
    if val is None:
        return ""
    if hasattr(val, "value"):
        return str(val.value)
    return str(val).split(".")[-1]


def _parse_ts(val: Any) -> datetime | None:
    if isinstance(val, datetime):
        return val.replace(tzinfo=None) if val.tzinfo else val
    if isinstance(val, str) and val:
        try:
            dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
            return dt.replace(tzinfo=None) if dt.tzinfo else dt
        except ValueError:
            return None
    return None


class AlpacaBrokerAdapter(BrokerAdapter):
    """BrokerAdapter backed by the official alpaca-py TradingClient."""

    def __init__(
        self,
        api_key: str,
        secret_key: str,
        paper: bool = True,
        client: Any = None,
    ) -> None:
        self.api_key = api_key
        self.secret_key = secret_key
        self.paper = bool(paper)
        if client is not None:
            self.client = client
        else:
            try:
                from alpaca.trading.client import TradingClient
            except ImportError as exc:
                raise ImportError("Install alpaca-py (`pip install alpaca-py`) to use AlpacaBrokerAdapter") from exc
            self.client = TradingClient(api_key=api_key, secret_key=secret_key, paper=self.paper)

    def get_positions(self) -> list[NormalizedPosition]:
        rows = self.client.get_all_positions() or []
        out: list[NormalizedPosition] = []
        for p in rows:
            qty = _num_qty(_get(p, "qty", 0))
            side = _enum_str(_get(p, "side", "long")).lower()
            if side == "short" and qty > 0:
                qty = -qty
            asset_cls = _enum_str(_get(p, "asset_class", "us_equity")).lower()
            seg = "US_OPTION" if "option" in asset_cls else "US_EQUITY"
            intra_pl = _get(p, "unrealized_intraday_pl")
            total_pl = _get(p, "unrealized_pl", 0.0)
            pnl = float(intra_pl if intra_pl is not None else (total_pl or 0.0))
            out.append(
                NormalizedPosition(
                    symbol=str(_get(p, "symbol", "")),
                    exchange=str(_enum_str(_get(p, "exchange", "US")) or "US"),
                    product="MARGIN",
                    quantity=qty,
                    pnl=pnl,
                    realized=0.0,
                    unrealized=float(total_pl or 0.0),
                    last_price=float(_get(p, "current_price", 0.0) or 0.0),
                    overnight_quantity=0,
                    day_buy_quantity=abs(qty) if qty > 0 else 0,
                    day_sell_quantity=abs(qty) if qty < 0 else 0,
                    segment=seg,
                    broker_position_id=str(_get(p, "asset_id", "")),
                )
            )
        return out

    def get_orders(self) -> list[NormalizedOrder]:
        try:
            from alpaca.trading.enums import QueryOrderStatus
            from alpaca.trading.requests import GetOrdersRequest

            rows = self.client.get_orders(filter=GetOrdersRequest(status=QueryOrderStatus.ALL)) or []
        except ImportError:
            rows = self.client.get_orders() or []
        out: list[NormalizedOrder] = []
        for o in rows:
            raw_status = _enum_str(_get(o, "status", "")).upper()
            mapped_status = _ALPACA_STATUS_MAP.get(raw_status, raw_status)
            side = _enum_str(_get(o, "side", "")).upper()
            asset_cls = _enum_str(_get(o, "asset_class", "us_equity")).lower()
            seg = "US_OPTION" if "option" in asset_cls else "US_EQUITY"
            ts = _parse_ts(_get(o, "filled_at")) or _parse_ts(_get(o, "submitted_at"))
            out.append(
                NormalizedOrder(
                    order_id=str(_get(o, "id", "")),
                    symbol=str(_get(o, "symbol", "")),
                    exchange="US",
                    status=mapped_status,
                    transaction_type=side,
                    quantity=_num_qty(_get(o, "qty", 0)),
                    filled_quantity=_num_qty(_get(o, "filled_qty", 0)),
                    average_price=float(_get(o, "filled_avg_price", 0.0) or 0.0),
                    variety=str(_enum_str(_get(o, "order_class", "simple")) or "simple"),
                    tag=str(_get(o, "client_order_id", "") or ""),
                    segment=seg,
                    timestamp=ts,
                )
            )
        return out

    def cancel_order(self, order: NormalizedOrder) -> None:
        self.client.cancel_order_by_id(order.order_id)

    def close_position(
        self,
        pos: NormalizedPosition,
        qty: int | float,
        side: str,
        price: float,
    ) -> str:
        try:
            from alpaca.trading.enums import OrderSide, TimeInForce
            from alpaca.trading.requests import MarketOrderRequest

            req = MarketOrderRequest(
                symbol=pos.symbol,
                qty=float(qty),
                side=OrderSide.BUY if side.upper() == "BUY" else OrderSide.SELL,
                time_in_force=TimeInForce.DAY,
            )
            resp = self.client.submit_order(order_data=req)
        except ImportError:
            resp = self.client.submit_order(
                {
                    "symbol": pos.symbol,
                    "qty": float(qty),
                    "side": side.lower(),
                    "type": "market",
                    "time_in_force": "day",
                }
            )
        return str(_get(resp, "id", ""))

    def get_available_cash(self) -> float:
        acct = self.client.get_account()
        bp = _get(acct, "buying_power")
        cash = _get(acct, "cash", 0.0)
        return float(bp if bp is not None else (cash or 0.0))
