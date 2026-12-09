"""Zerodha Kite Connect adapter normalizing positions, orders, margins, and WebSocket ticks."""

from __future__ import annotations

from datetime import datetime
import logging
import threading
from typing import Any, Callable

from trade_mind.brokers.base import BrokerAdapter
from trade_mind.models import NormalizedOrder, NormalizedPosition

logger = logging.getLogger("trade_mind.brokers.kite")


def _parse_ts(val: Any) -> datetime | None:
    if isinstance(val, datetime):
        return val
    if isinstance(val, str) and val:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
            try:
                return datetime.strptime(val[:19], fmt)
            except ValueError:
                pass
    return None


class KiteBrokerAdapter(BrokerAdapter):
    """BrokerAdapter implementation backed by kiteconnect.KiteConnect."""

    def __init__(
        self,
        api_key: str,
        access_token: str,
        client: Any = None,
    ) -> None:
        self.api_key = api_key
        self.access_token = access_token
        if client is not None:
            self.kite = client
        else:
            try:
                from kiteconnect import KiteConnect
            except ImportError as exc:
                raise ImportError("Install kiteconnect (`pip install kiteconnect`) to use KiteBrokerAdapter") from exc
            self.kite = KiteConnect(api_key=api_key)
            if access_token:
                self.kite.set_access_token(access_token)
        self._ticker: Any = None
        self._symbol_by_token: dict[int, str] = {}

    def get_positions(self) -> list[NormalizedPosition]:
        resp = self.kite.positions() or {}
        net_rows = resp.get("net", []) if isinstance(resp, dict) else []
        out: list[NormalizedPosition] = []
        for p in net_rows:
            ex = str(p.get("exchange", "NFO"))
            seg = "FNO" if ex in ("NFO", "BFO", "MCX", "CDS") else "CASH"
            out.append(
                NormalizedPosition(
                    symbol=str(p.get("tradingsymbol", "")),
                    exchange=ex,
                    product=str(p.get("product", "NRML")),
                    quantity=int(p.get("quantity", 0) or 0),
                    pnl=float(p.get("pnl", 0.0) or 0.0),
                    realized=float(p.get("realised", 0.0) or 0.0),
                    unrealized=float(p.get("unrealised", 0.0) or 0.0),
                    last_price=float(p.get("last_price", 0.0) or 0.0),
                    overnight_quantity=int(p.get("overnight_quantity", 0) or 0),
                    day_buy_quantity=int(p.get("day_buy_quantity", 0) or 0),
                    day_sell_quantity=int(p.get("day_sell_quantity", 0) or 0),
                    instrument_token=int(p.get("instrument_token", 0) or 0),
                    segment=seg,
                )
            )
            if p.get("instrument_token"):
                self._symbol_by_token[int(p["instrument_token"])] = str(p.get("tradingsymbol", ""))
        return out

    def get_orders(self) -> list[NormalizedOrder]:
        rows = self.kite.orders() or []
        out: list[NormalizedOrder] = []
        for o in rows:
            ex = str(o.get("exchange", "NFO"))
            seg = "FNO" if ex in ("NFO", "BFO", "MCX", "CDS") else "CASH"
            ts = _parse_ts(o.get("exchange_update_timestamp")) or _parse_ts(o.get("exchange_timestamp")) or _parse_ts(o.get("order_timestamp"))
            out.append(
                NormalizedOrder(
                    order_id=str(o.get("order_id", "")),
                    symbol=str(o.get("tradingsymbol", "")),
                    exchange=ex,
                    status=str(o.get("status", "")).upper(),
                    transaction_type=str(o.get("transaction_type", "")).upper(),
                    quantity=int(o.get("quantity", 0) or 0),
                    filled_quantity=int(o.get("filled_quantity", 0) or 0),
                    average_price=float(o.get("average_price", 0.0) or 0.0),
                    variety=str(o.get("variety", "regular") or "regular"),
                    parent_order_id=(str(o["parent_order_id"]) if o.get("parent_order_id") else None),
                    tag=str(o.get("tag", "") or ""),
                    segment=seg,
                    timestamp=ts,
                )
            )
        return out

    def cancel_order(self, order: NormalizedOrder) -> None:
        self.kite.cancel_order(
            variety=order.variety or "regular",
            order_id=order.order_id,
            parent_order_id=order.parent_order_id,
        )

    def close_position(
        self,
        pos: NormalizedPosition,
        qty: int,
        side: str,
        price: float,
    ) -> str:
        order_id = self.kite.place_order(
            variety="regular",
            exchange=pos.exchange,
            tradingsymbol=pos.symbol,
            transaction_type=side.upper(),
            quantity=int(qty),
            product=pos.product or "NRML",
            order_type="MARKET",
        )
        return str(order_id)

    def get_available_cash(self) -> float:
        margins = self.kite.margins(segment="equity") or {}
        avail = margins.get("available", {}) if isinstance(margins, dict) else {}
        live = avail.get("live_balance")
        if live is not None:
            return float(live)
        return float(avail.get("cash", margins.get("net", 0.0)) or 0.0)

    def subscribe_ticks(
        self,
        symbols: list[str],
        on_tick: Callable[[str, float], None],
    ) -> None:
        """Starts KiteTicker WebSocket in a background thread for known instrument tokens."""
        tokens = [tok for tok, sym in self._symbol_by_token.items() if sym in symbols]
        if not tokens:
            return
        try:
            from kiteconnect import KiteTicker
        except ImportError:
            return

        if self._ticker is None:
            self._ticker = KiteTicker(self.api_key, self.access_token)

            def _on_ticks(_ws: Any, ticks: list[dict[str, Any]]) -> None:
                for t in ticks:
                    sym = self._symbol_by_token.get(int(t.get("instrument_token", 0)))
                    ltp = float(t.get("last_price", 0.0) or 0.0)
                    if sym and ltp > 0:
                        on_tick(sym, ltp)

            def _on_connect(ws: Any, _resp: Any) -> None:
                cur_tokens = list(self._symbol_by_token.keys())
                if cur_tokens:
                    ws.subscribe(cur_tokens)
                    ws.set_mode(ws.MODE_LTP, cur_tokens)

            self._ticker.on_ticks = _on_ticks
            self._ticker.on_connect = _on_connect
            threading.Thread(target=lambda: self._ticker.connect(threaded=False), daemon=True).start()
        else:
            try:
                self._ticker.subscribe(tokens)
                self._ticker.set_mode(self._ticker.MODE_LTP, tokens)
            except Exception as exc:
                logger.debug("KiteTicker subscribe warning: %s", exc)
