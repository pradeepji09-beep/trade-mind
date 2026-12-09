"""Fyers API v3 adapter: uses official fyers_apiv3 SDK first, with pure-REST fallback."""

from __future__ import annotations

from datetime import datetime
import logging
import threading
from typing import Any, Callable
import requests

from trade_mind.brokers.base import BrokerAdapter
from trade_mind.models import NormalizedOrder, NormalizedPosition

logger = logging.getLogger("trade_mind.brokers.fyers")
_FYERS_API_BASE = "https://api-t1.fyers.in/api/v3"

# Fyers numeric order statuses: 1=Cancelled, 2=Traded, 4=Transit, 5=Rejected, 6=Pending
_FYERS_STATUS_MAP = {
    1: "CANCELLED",
    2: "COMPLETE",
    4: "OPEN",
    5: "REJECTED",
    6: "OPEN",
}


class _FyersRestClient:
    """Minimal Fyers v3 REST client when fyers_apiv3 wheel is unavailable on Python 3.14+."""

    def __init__(self, client_id: str, access_token: str) -> None:
        self._session = requests.Session()
        self._session.headers.update({
            "Authorization": f"{client_id}:{access_token}",
            "Content-Type": "application/json",
        })

    def positions(self) -> dict[str, Any]:
        return self._session.get(f"{_FYERS_API_BASE}/positions", timeout=10).json()

    def orderbook(self) -> dict[str, Any]:
        return self._session.get(f"{_FYERS_API_BASE}/orders", timeout=10).json()

    def cancel_order(self, data: dict[str, Any]) -> dict[str, Any]:
        return self._session.delete(f"{_FYERS_API_BASE}/orders/sync", json=data, timeout=10).json()

    def exit_positions(self, data: dict[str, Any]) -> dict[str, Any]:
        return self._session.delete(f"{_FYERS_API_BASE}/positions", json=data, timeout=10).json()

    def place_order(self, data: dict[str, Any]) -> dict[str, Any]:
        return self._session.post(f"{_FYERS_API_BASE}/orders/sync", json=data, timeout=10).json()

    def funds(self) -> dict[str, Any]:
        return self._session.get(f"{_FYERS_API_BASE}/funds", timeout=10).json()


def _parse_fyers_ts(val: Any) -> datetime | None:
    if isinstance(val, datetime):
        return val
    if isinstance(val, str) and val:
        for fmt in ("%d-%b-%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%d-%m-%Y %H:%M:%S"):
            try:
                return datetime.strptime(val.strip()[:20], fmt)
            except ValueError:
                pass
    return None


def _split_fyers_symbol(symbol: str) -> tuple[str, str]:
    if ":" in symbol:
        ex, _ = symbol.split(":", 1)
        return ex, symbol
    return "NSE", symbol


class FyersBrokerAdapter(BrokerAdapter):
    """BrokerAdapter implementation for Fyers v3 (SDK or REST)."""

    def __init__(
        self,
        client_id: str,
        access_token: str,
        client: Any = None,
    ) -> None:
        self.client_id = client_id
        self.access_token = access_token
        self.using_official_sdk = False
        self._ws: Any = None
        self._subscribed_symbols: set[str] = set()
        if client is not None:
            self.fyers = client
            self.using_official_sdk = True
        else:
            try:
                from fyers_apiv3 import fyersModel

                self.fyers = fyersModel.FyersModel(
                    client_id=client_id,
                    token=access_token,
                    is_async=False,
                    log_path="",
                )
                self.using_official_sdk = True
            except ImportError:
                logger.info("fyers_apiv3 SDK not installed; falling back to direct Fyers v3 REST client.")
                self.fyers = _FyersRestClient(client_id=client_id, access_token=access_token)

    def get_positions(self) -> list[NormalizedPosition]:
        resp = self.fyers.positions() or {}
        rows = resp.get("netPositions", []) if isinstance(resp, dict) else []
        out: list[NormalizedPosition] = []
        for p in rows:
            sym = str(p.get("symbol", ""))
            ex, _ = _split_fyers_symbol(sym)
            product = str(p.get("productType", "INTRADAY"))
            qty = int(p.get("netQty", 0) or 0)
            cf_qty = int(p.get("cfBuyQty", 0) or 0) - int(p.get("cfSellQty", 0) or 0)
            day_buy = int(p.get("dayBuyQty", p.get("buyQty", 0)) or 0)
            day_sell = int(p.get("daySellQty", p.get("sellQty", 0)) or 0)
            seg = "FNO" if any(k in sym for k in ("FUT", "CE", "PE")) else "CASH"
            out.append(
                NormalizedPosition(
                    symbol=sym,
                    exchange=ex,
                    product=product,
                    quantity=qty,
                    pnl=float(p.get("pl", 0.0) or 0.0),
                    realized=float(p.get("realized_profit", 0.0) or 0.0),
                    unrealized=float(p.get("unrealized_profit", 0.0) or 0.0),
                    last_price=float(p.get("ltp", 0.0) or 0.0),
                    overnight_quantity=cf_qty,
                    day_buy_quantity=day_buy,
                    day_sell_quantity=day_sell,
                    segment=seg,
                    broker_position_id=str(p.get("id", "")),
                )
            )
        return out

    def get_orders(self) -> list[NormalizedOrder]:
        resp = self.fyers.orderbook() or {}
        rows = resp.get("orderBook", []) if isinstance(resp, dict) else []
        out: list[NormalizedOrder] = []
        for o in rows:
            sym = str(o.get("symbol", ""))
            ex, _ = _split_fyers_symbol(sym)
            raw_status = o.get("status")
            status = (
                _FYERS_STATUS_MAP.get(int(raw_status), str(raw_status))
                if isinstance(raw_status, (int, float))
                else str(raw_status or "").upper()
            )
            side = "BUY" if int(o.get("side", 1) or 1) >= 0 else "SELL"
            seg = "FNO" if any(k in sym for k in ("FUT", "CE", "PE")) else "CASH"
            out.append(
                NormalizedOrder(
                    order_id=str(o.get("id", "")),
                    symbol=sym,
                    exchange=ex,
                    status=status,
                    transaction_type=side,
                    quantity=int(o.get("qty", 0) or 0),
                    filled_quantity=int(o.get("filledQty", 0) or 0),
                    average_price=float(o.get("tradedPrice", 0.0) or 0.0),
                    tag=str(o.get("orderTag", "") or ""),
                    segment=seg,
                    timestamp=_parse_fyers_ts(o.get("orderDateTime")),
                )
            )
        return out

    def cancel_order(self, order: NormalizedOrder) -> None:
        self.fyers.cancel_order(data={"id": order.order_id})

    def close_position(
        self,
        pos: NormalizedPosition,
        qty: int,
        side: str,
        price: float,
    ) -> str:
        # Use native Fyers exit_positions when flattening entire position ID cleanly
        if pos.broker_position_id and qty == abs(pos.quantity):
            resp = self.fyers.exit_positions(data={"id": pos.broker_position_id}) or {}
            return str(resp.get("id", f"EXIT_{pos.broker_position_id}"))

        resp = self.fyers.place_order(
            data={
                "symbol": pos.symbol,
                "qty": int(qty),
                "type": 2,  # MARKET
                "side": 1 if side.upper() == "BUY" else -1,
                "productType": pos.product or "INTRADAY",
                "limitPrice": 0,
                "stopPrice": 0,
                "validity": "DAY",
                "disclosedQty": 0,
                "offlineOrder": False,
                "stopLoss": 0,
                "takeProfit": 0,
            }
        ) or {}
        return str(resp.get("id", ""))

    def get_available_cash(self) -> float:
        resp = self.fyers.funds() or {}
        for item in resp.get("fund_limit", []) if isinstance(resp, dict) else []:
            title = str(item.get("title", "")).lower()
            if item.get("id") == 10 or "available balance" in title:
                return float(item.get("equityAmount", 0.0) or 0.0)
        return 0.0

    def subscribe_ticks(
        self,
        symbols: list[str],
        on_tick: Callable[[str, float], None],
    ) -> None:
        """Uses official fyers_apiv3 FyersDataSocket for sub-second manual SL monitoring."""
        clean_syms = [s for s in symbols if s]
        if not clean_syms:
            return
        self._subscribed_symbols.update(clean_syms)
        try:
            from fyers_apiv3.FyersWebsocket import data_ws
        except ImportError:
            logger.debug("fyers_apiv3 FyersDataSocket unavailable; relying on poll reconciliation.")
            return

        if self._ws is None:
            def _on_msg(msg: Any) -> None:
                if not isinstance(msg, dict):
                    return
                sym = str(msg.get("symbol", ""))
                ltp = float(msg.get("ltp", 0.0) or 0.0)
                if sym and ltp > 0:
                    on_tick(sym, ltp)

            def _on_open() -> None:
                syms = list(self._subscribed_symbols)
                if syms and self._ws:
                    self._ws.subscribe(symbols=syms, data_type="SymbolUpdate")
                    self._ws.keep_running()

            self._ws = data_ws.FyersDataSocket(
                access_token=f"{self.client_id}:{self.access_token}",
                log_path="",
                litemode=True,
                write_to_file=False,
                reconnect=True,
                on_connect=_on_open,
                on_message=_on_msg,
            )
            threading.Thread(target=self._ws.connect, daemon=True).start()
        else:
            try:
                self._ws.subscribe(symbols=clean_syms, data_type="SymbolUpdate")
            except Exception as exc:
                logger.debug("FyersDataSocket subscribe warning: %s", exc)
