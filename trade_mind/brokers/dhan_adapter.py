"""DhanHQ v2 adapter using official `dhanhq` Python SDK (`DhanContext`, `dhanhq`, `MarketFeed`)."""

from __future__ import annotations

from datetime import datetime
import logging
import threading
import time
from typing import Any, Callable

from trade_mind.brokers.base import BrokerAdapter
from trade_mind.models import NormalizedOrder, NormalizedPosition

logger = logging.getLogger("trade_mind.brokers.dhan")

_DHAN_STATUS_MAP = {
    "TRADED": "COMPLETE",
    "COMPLETE": "COMPLETE",
    "FILLED": "COMPLETE",
    "PENDING": "OPEN",
    "TRANSIT": "OPEN",
    "PART_TRADED": "OPEN",
    "CONFIRM": "OPEN",
    "OPEN": "OPEN",
    "CANCELLED": "CANCELLED",
    "CANCELED": "CANCELLED",
    "EXPIRED": "CANCELLED",
    "REJECTED": "REJECTED",
}


def _unwrap_dhan_data(resp: Any) -> Any:
    """Validates standard DhanHQ v2 `{status, remarks, data}` envelopes and returns payload."""
    if not isinstance(resp, dict):
        return resp
    if "status" in resp:
        status = str(resp.get("status", "")).lower()
        if status == "failure":
            raise RuntimeError(f"Dhan API failure: {resp.get('remarks') or resp}")
        return resp.get("data")
    return resp


def _parse_dhan_ts(val: Any) -> datetime | None:
    if isinstance(val, datetime):
        return val
    if isinstance(val, str) and val:
        clean = val.strip()[:19]
        if clean.startswith("0001-"):
            return None
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%d-%m-%Y %H:%M:%S"):
            try:
                dt = datetime.strptime(clean, fmt)
                return None if dt.year < 1971 else dt
            except ValueError:
                pass
    return None


def _is_fno_segment(exchange_segment: str) -> bool:
    ex = exchange_segment.upper()
    return any(tok in ex for tok in ("FNO", "MCX", "CURR"))


class DhanBrokerAdapter(BrokerAdapter):
    """BrokerAdapter implementation backed by official `dhanhq` (`DhanContext` + `dhanhq`)."""

    def __init__(
        self,
        client_id: str,
        access_token: str,
        client: Any = None,
        context: Any = None,
    ) -> None:
        self.client_id = client_id
        self.access_token = access_token
        self.context = context
        if client is not None:
            self.dhan = client
        else:
            try:
                from dhanhq import DhanContext, dhanhq
            except ImportError as exc:
                raise ImportError(
                    "Install dhanhq (`pip install dhanhq`) to use DhanBrokerAdapter"
                ) from exc
            self.context = context or DhanContext(client_id, access_token)
            self.dhan = dhanhq(self.context)

        self._feed: Any = None
        self._feed_thread: threading.Thread | None = None
        self._feed_lock = threading.Lock()
        self._security_by_symbol: dict[str, tuple[str, str]] = {}
        self._symbol_by_security: dict[str, str] = {}
        self._subscribed_keys: set[tuple[str, str]] = set()

    def _fetch_open_ltps(self, open_by_seg: dict[str, list[int]]) -> dict[str, float]:
        """Fetches live LTPs via `dhan.ticker_data` when `/positions` omits `ltp`."""
        if not open_by_seg or not hasattr(self.dhan, "ticker_data"):
            return {}
        try:
            resp = _unwrap_dhan_data(self.dhan.ticker_data(open_by_seg))
        except Exception as exc:
            logger.debug("Dhan ticker_data LTP lookup failed: %s", exc)
            return {}

        ltp_by_sec: dict[str, float] = {}
        if not isinstance(resp, dict):
            return ltp_by_sec
        seg_map = resp.get("data", resp) if "data" in resp and isinstance(resp.get("data"), dict) else resp
        for sec_dict in seg_map.values():
            if not isinstance(sec_dict, dict):
                continue
            for sec_id, info in sec_dict.items():
                if isinstance(info, dict):
                    val = info.get("last_price", info.get("LTP", info.get("ltp", 0.0)))
                    if val:
                        ltp_by_sec[str(sec_id)] = float(val)
        return ltp_by_sec

    def get_positions(self) -> list[NormalizedPosition]:
        rows = _unwrap_dhan_data(self.dhan.get_positions())
        if not isinstance(rows, list):
            rows = []

        open_by_seg: dict[str, list[int]] = {}
        prelim: list[tuple[dict[str, Any], str, str, str, int, float]] = []
        for p in rows:
            sym = str(p.get("tradingSymbol") or p.get("trading_symbol") or "")
            sec_id = str(p.get("securityId") or p.get("security_id") or "")
            ex = str(p.get("exchangeSegment") or p.get("exchange_segment") or "NSE_FNO").upper()
            qty = int(p.get("netQty", 0) or 0)
            ltp = float(p.get("ltp") or p.get("lastTradedPrice") or p.get("last_price") or 0.0)
            if sym and sec_id:
                self._security_by_symbol[sym] = (ex, sec_id)
                self._symbol_by_security[sec_id] = sym
            if qty != 0 and ltp <= 0 and sec_id.isdigit():
                open_by_seg.setdefault(ex, []).append(int(sec_id))
            prelim.append((p, sym, sec_id, ex, qty, ltp))

        fetched_ltps = self._fetch_open_ltps(open_by_seg) if open_by_seg else {}

        out: list[NormalizedPosition] = []
        for p, sym, sec_id, ex, qty, ltp in prelim:
            product = str(
                p.get("productType") or p.get("product_type") or ("MARGIN" if _is_fno_segment(ex) else "INTRADAY")
            ).upper()
            cf_qty = int(p.get("carryForwardBuyQty", 0) or 0) - int(p.get("carryForwardSellQty", 0) or 0)
            day_buy = int(p["dayBuyQty"] or 0) if p.get("dayBuyQty") is not None else int(p.get("buyQty", 0) or 0)
            day_sell = int(p["daySellQty"] or 0) if p.get("daySellQty") is not None else int(p.get("sellQty", 0) or 0)
            realized = float(p.get("realizedProfit", 0.0) or 0.0)
            unrealized = float(p.get("unrealizedProfit", 0.0) or 0.0)
            pnl = float(p.get("pnl", realized + unrealized) or 0.0)

            if ltp <= 0 and sec_id in fetched_ltps:
                ltp = fetched_ltps[sec_id]
            if ltp <= 0 and qty != 0:
                cost = float(p.get("costPrice") or (p.get("buyAvg") if qty > 0 else p.get("sellAvg")) or 0.0)
                if cost > 0:
                    ltp = max(0.0, round(cost + (unrealized / float(qty)), 4))

            seg = "FNO" if _is_fno_segment(ex) else "CASH"
            out.append(
                NormalizedPosition(
                    symbol=sym,
                    exchange=ex,
                    product=product,
                    quantity=qty,
                    pnl=pnl,
                    realized=realized,
                    unrealized=unrealized,
                    last_price=ltp,
                    overnight_quantity=cf_qty,
                    day_buy_quantity=day_buy,
                    day_sell_quantity=day_sell,
                    instrument_token=sec_id or 0,
                    segment=seg,
                    broker_position_id=sec_id,
                )
            )
        return out

    def get_orders(self) -> list[NormalizedOrder]:
        rows = _unwrap_dhan_data(self.dhan.get_order_list())
        if not isinstance(rows, list):
            rows = []
        out: list[NormalizedOrder] = []
        for o in rows:
            sym = str(o.get("tradingSymbol") or o.get("trading_symbol") or "")
            sec_id = str(o.get("securityId") or o.get("security_id") or "")
            ex = str(o.get("exchangeSegment") or o.get("exchange_segment") or "NSE_FNO").upper()
            if sym and sec_id:
                self._security_by_symbol.setdefault(sym, (ex, sec_id))
                self._symbol_by_security.setdefault(sec_id, sym)
            raw_status = str(o.get("orderStatus") or o.get("status") or "").upper()
            status = _DHAN_STATUS_MAP.get(raw_status, raw_status)
            qty = int(o.get("quantity", 0) or 0)
            if o.get("filledQty") is not None:
                filled_qty = int(o["filledQty"] or 0)
            elif o.get("tradedQty") is not None:
                filled_qty = int(o["tradedQty"] or 0)
            elif o.get("remainingQuantity") is not None:
                filled_qty = max(0, qty - int(o["remainingQuantity"] or 0))
            else:
                filled_qty = 0
            avg_px = float(o.get("averageTradedPrice") or o.get("avgTradedPrice") or o.get("price") or 0.0)
            ts = (
                _parse_dhan_ts(o.get("exchangeTime"))
                or _parse_dhan_ts(o.get("updateTime"))
                or _parse_dhan_ts(o.get("createTime"))
            )
            out.append(
                NormalizedOrder(
                    order_id=str(o.get("orderId", "")),
                    symbol=sym,
                    exchange=ex,
                    status=status,
                    transaction_type=str(o.get("transactionType", "")).upper(),
                    quantity=qty,
                    filled_quantity=filled_qty,
                    average_price=avg_px,
                    tag=str(o.get("correlationId") or o.get("tag") or ""),
                    segment="FNO" if _is_fno_segment(ex) else "CASH",
                    timestamp=ts,
                )
            )
        return out

    def cancel_order(self, order: NormalizedOrder) -> None:
        resp = self.dhan.cancel_order(order_id=order.order_id)
        if resp is not None:
            _unwrap_dhan_data(resp)

    def close_position(
        self,
        pos: NormalizedPosition,
        qty: int | float,
        side: str,
        price: float,
    ) -> str:
        sec_id = str(pos.instrument_token or "")
        ex = str(pos.exchange or "")
        if (not sec_id or sec_id == "0") and pos.symbol in self._security_by_symbol:
            cached_ex, cached_sec = self._security_by_symbol[pos.symbol]
            ex = ex or cached_ex
            sec_id = cached_sec
        if (not sec_id or sec_id == "0") and pos.broker_position_id:
            sec_id = str(pos.broker_position_id)
        if not ex:
            ex = "NSE_FNO" if pos.segment == "FNO" else "NSE_EQ"
        product = str(pos.product or ("MARGIN" if _is_fno_segment(ex) else "INTRADAY")).upper()

        resp = self.dhan.place_order(
            security_id=sec_id,
            exchange_segment=ex,
            transaction_type=side.upper(),
            quantity=int(qty),
            order_type="MARKET",
            product_type=product,
            price=0.0,
        )
        data = _unwrap_dhan_data(resp)
        if isinstance(data, dict):
            return str(data.get("orderId", data.get("order_id", "")))
        return str(data or "")

    def get_available_cash(self) -> float:
        data = _unwrap_dhan_data(self.dhan.get_fund_limits()) or {}
        if not isinstance(data, dict):
            return 0.0
        for key in ("availabelBalance", "availableBalance", "sodLimit", "withdrawableBalance"):
            if data.get(key) is not None:
                return float(data[key] or 0.0)
        return 0.0

    def subscribe_ticks(
        self,
        symbols: list[str],
        on_tick: Callable[[str, float], None],
    ) -> None:
        """Streams sub-second LTP updates via official `dhanhq.MarketFeed` v2."""
        targets: list[tuple[str, str]] = []
        for sym in symbols:
            pair = self._security_by_symbol.get(sym)
            if pair and pair not in self._subscribed_keys:
                targets.append(pair)
        if not targets or self.context is None:
            return

        try:
            from dhanhq import MarketFeed
        except ImportError:
            logger.debug("dhanhq MarketFeed unavailable; relying on poll reconciliation.")
            return

        seg_code_map = {
            "IDX_I": MarketFeed.IDX,
            "NSE_EQ": MarketFeed.NSE,
            "NSE": MarketFeed.NSE,
            "NSE_FNO": MarketFeed.NSE_FNO,
            "NSE_CURRENCY": MarketFeed.NSE_CURR,
            "BSE_EQ": MarketFeed.BSE,
            "BSE": MarketFeed.BSE,
            "MCX_COMM": MarketFeed.MCX,
            "MCX": MarketFeed.MCX,
            "BSE_CURRENCY": MarketFeed.BSE_CURR,
            "BSE_FNO": MarketFeed.BSE_FNO,
        }
        instruments: list[tuple[int, str, int]] = []
        for ex, sec_id in targets:
            code = seg_code_map.get(ex.upper())
            if code is not None and sec_id:
                instruments.append((code, sec_id, MarketFeed.Ticker))
                self._subscribed_keys.add((ex, sec_id))
        if not instruments:
            return

        with self._feed_lock:
            if self._feed is not None:
                try:
                    self._feed.subscribe_symbols(instruments)
                except Exception as exc:
                    logger.debug("Dhan MarketFeed subscribe_symbols warning: %s", exc)
                return

        def _dispatch_msg(msg: Any) -> None:
            if not isinstance(msg, dict):
                return
            sec_id = str(msg.get("security_id", ""))
            raw_ltp = msg.get("LTP", msg.get("ltp"))
            if not sec_id or raw_ltp is None:
                return
            sym = self._symbol_by_security.get(sec_id)
            try:
                ltp = float(raw_ltp)
            except (TypeError, ValueError):
                return
            if sym and ltp > 0:
                on_tick(sym, ltp)

        def _worker() -> None:
            try:
                feed = MarketFeed(
                    self.context,
                    instruments,
                    version="v2",
                    on_message=lambda _inst, m: _dispatch_msg(m),
                )
                with self._feed_lock:
                    self._feed = feed
                feed.run_forever()
                while True:
                    msg = feed.get_data()
                    _dispatch_msg(msg)
            except Exception as exc:
                logger.debug("Dhan MarketFeed worker stopped: %s", exc)
                time.sleep(1.0)

        self._feed_thread = threading.Thread(target=_worker, daemon=True)
        self._feed_thread.start()
