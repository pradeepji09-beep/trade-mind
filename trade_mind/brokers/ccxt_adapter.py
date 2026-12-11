"""CCXT global crypto adapter supporting Binance, Bybit, OKX, Coinbase, etc. via official ccxt SDK."""

from __future__ import annotations

from datetime import datetime, timezone
import logging
from typing import Any

from trade_mind.brokers.base import BrokerAdapter
from trade_mind.models import NormalizedOrder, NormalizedPosition, _num_qty

logger = logging.getLogger("trade_mind.brokers.ccxt")

_CCXT_STATUS_MAP = {
    "open": "OPEN",
    "closed": "COMPLETE",
    "canceled": "CANCELLED",
    "cancelled": "CANCELLED",
    "rejected": "REJECTED",
    "expired": "CANCELLED",
}


def _parse_ccxt_ts(order: dict[str, Any]) -> datetime | None:
    ms = order.get("timestamp")
    if isinstance(ms, (int, float)) and ms > 0:
        return datetime.fromtimestamp(float(ms) / 1000.0, tz=timezone.utc).replace(tzinfo=None)
    iso = order.get("datetime")
    if isinstance(iso, str) and iso:
        try:
            dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
            return dt.replace(tzinfo=None) if dt.tzinfo else dt
        except ValueError:
            return None
    return None


class CcxtBrokerAdapter(BrokerAdapter):
    """BrokerAdapter backed by the official ccxt unified exchange library."""

    def __init__(
        self,
        exchange_id: str = "bybit",
        api_key: str = "",
        secret: str = "",
        password: str = "",
        sandbox: bool = True,
        default_type: str = "swap",
        quote_currency: str = "USDT",
        client: Any = None,
    ) -> None:
        self.exchange_id = str(exchange_id or "bybit").strip().lower()
        self.default_type = str(default_type or "swap").strip().lower()
        self.quote_currency = str(quote_currency or "USDT").strip().upper()
        self.sandbox = bool(sandbox)

        if client is not None:
            self.exchange = client
        else:
            try:
                import ccxt
            except ImportError as exc:
                raise ImportError("Install ccxt (`pip install ccxt`) to use CcxtBrokerAdapter") from exc
            if not hasattr(ccxt, self.exchange_id):
                raise ValueError(f"Unsupported CCXT exchange_id: {self.exchange_id!r}")
            ex_cls = getattr(ccxt, self.exchange_id)
            params: dict[str, Any] = {
                "apiKey": api_key,
                "secret": secret,
                "enableRateLimit": True,
                "options": {"defaultType": self.default_type},
            }
            if password:
                params["password"] = password
            self.exchange = ex_cls(params)
            if self.sandbox and hasattr(self.exchange, "set_sandbox_mode"):
                try:
                    self.exchange.set_sandbox_mode(True)
                except Exception as exc:
                    logger.warning("CCXT sandbox mode failed for %s: %s", self.exchange_id, exc)

    def get_positions(self) -> list[NormalizedPosition]:
        if not hasattr(self.exchange, "fetch_positions"):
            return []
        try:
            rows = self.exchange.fetch_positions() or []
        except Exception as exc:
            logger.debug("fetch_positions unavailable/failed on %s: %s", self.exchange_id, exc)
            return []

        out: list[NormalizedPosition] = []
        for p in rows:
            contracts = _num_qty(p.get("contracts") if p.get("contracts") is not None else p.get("positionAmt", 0))
            if abs(float(contracts)) <= 1e-9:
                continue
            side = str(p.get("side", "")).lower()
            signed_qty = -abs(contracts) if side == "short" else contracts
            unreal = float(p.get("unrealizedPnl") or p.get("unrealisedPnl") or 0.0)
            realized = float(p.get("realizedPnl") or 0.0)
            last_px = float(p.get("markPrice") or p.get("lastPrice") or p.get("entryPrice") or 0.0)
            out.append(
                NormalizedPosition(
                    symbol=str(p.get("symbol", "")),
                    exchange=self.exchange_id.upper(),
                    product=self.default_type.upper(),
                    quantity=signed_qty,
                    pnl=unreal + realized,
                    realized=realized,
                    unrealized=unreal,
                    last_price=last_px,
                    overnight_quantity=0,
                    day_buy_quantity=abs(signed_qty) if float(signed_qty) > 0 else 0,
                    day_sell_quantity=abs(signed_qty) if float(signed_qty) < 0 else 0,
                    segment="CRYPTO",
                    broker_position_id=str(p.get("id") or p.get("symbol") or ""),
                )
            )
        return out

    def get_orders(self) -> list[NormalizedOrder]:
        raw_orders: list[dict[str, Any]] = []
        if hasattr(self.exchange, "fetch_open_orders"):
            try:
                raw_orders.extend(self.exchange.fetch_open_orders() or [])
            except Exception as exc:
                logger.debug("fetch_open_orders failed: %s", exc)
        if hasattr(self.exchange, "fetch_closed_orders"):
            try:
                raw_orders.extend(self.exchange.fetch_closed_orders(limit=50) or [])
            except Exception:
                pass

        seen_ids: set[str] = set()
        out: list[NormalizedOrder] = []
        for o in raw_orders:
            oid = str(o.get("id", ""))
            if oid and oid in seen_ids:
                continue
            if oid:
                seen_ids.add(oid)
            status_raw = str(o.get("status", "open")).lower()
            out.append(
                NormalizedOrder(
                    order_id=oid,
                    symbol=str(o.get("symbol", "")),
                    exchange=self.exchange_id.upper(),
                    status=_CCXT_STATUS_MAP.get(status_raw, status_raw.upper()),
                    transaction_type=str(o.get("side", "")).upper(),
                    quantity=_num_qty(o.get("amount", 0)),
                    filled_quantity=_num_qty(o.get("filled", 0)),
                    average_price=float(o.get("average") or o.get("price") or 0.0),
                    variety=str(o.get("type", "market") or "market"),
                    tag=str(o.get("clientOrderId", "") or ""),
                    segment="CRYPTO",
                    timestamp=_parse_ccxt_ts(o),
                )
            )
        return out

    def cancel_order(self, order: NormalizedOrder) -> None:
        self.exchange.cancel_order(order.order_id, order.symbol)

    def close_position(
        self,
        pos: NormalizedPosition,
        qty: int | float,
        side: str,
        price: float,
    ) -> str:
        params = {"reduceOnly": True} if self.default_type in ("swap", "future") else {}
        try:
            resp = self.exchange.create_market_order(pos.symbol, side.lower(), float(qty), params=params)
        except Exception:
            resp = self.exchange.create_market_order(pos.symbol, side.lower(), float(qty))
        return str((resp or {}).get("id", ""))

    def get_available_cash(self) -> float:
        bal = self.exchange.fetch_balance() or {}
        free = bal.get("free") or {}
        if self.quote_currency in free and free[self.quote_currency] is not None:
            return float(free[self.quote_currency])
        total = bal.get("total") or {}
        if self.quote_currency in total and total[self.quote_currency] is not None:
            return float(total[self.quote_currency])
        for fallback in ("USDT", "USD", "USDC"):
            if fallback in free and free[fallback] is not None:
                return float(free[fallback])
        return 0.0
