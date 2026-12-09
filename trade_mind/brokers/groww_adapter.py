"""Groww Trading API (`growwapi`) adapter across FNO and CASH segments."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from trade_mind.brokers.base import BrokerAdapter
from trade_mind.models import NormalizedOrder, NormalizedPosition


def _parse_groww_ts(val: Any) -> datetime | None:
    if isinstance(val, datetime):
        return val
    if isinstance(val, (int, float)) and val > 0:
        return datetime.fromtimestamp(val / 1000.0 if val > 1e12 else val)
    if isinstance(val, str) and val:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%d-%m-%Y %H:%M:%S"):
            try:
                return datetime.strptime(val[:19], fmt)
            except ValueError:
                pass
    return None


def _map_groww_status(raw: str) -> str:
    s = str(raw or "").upper()
    if s in ("EXECUTED", "FILLED", "COMPLETE", "COMPLETED"):
        return "COMPLETE"
    if s in ("OPEN", "PENDING", "TRIGGER_PENDING", "NEW", "ACKED"):
        return "OPEN"
    if s in ("CANCELLED", "CANCELED", "REJECTED", "FAILED"):
        return s
    return s


class GrowwBrokerAdapter(BrokerAdapter):
    """BrokerAdapter implementation backed by growwapi.GrowwAPI."""

    def __init__(
        self,
        auth_token: str,
        segments: list[str] | None = None,
        client: Any = None,
    ) -> None:
        self.auth_token = auth_token
        self.segments = [s.upper() for s in (segments or ["FNO", "CASH"])]
        if client is not None:
            self.groww = client
        else:
            try:
                from growwapi import GrowwAPI
            except ImportError as exc:
                raise ImportError("Install growwapi (`pip install growwapi`) to use GrowwBrokerAdapter") from exc
            self.groww = GrowwAPI(auth_token)

    def get_positions(self) -> list[NormalizedPosition]:
        out: list[NormalizedPosition] = []
        for seg in self.segments:
            resp = self.groww.get_positions_for_user(segment=seg) or {}
            rows = resp.get("positions", resp if isinstance(resp, list) else [])
            for p in rows:
                qty = int(p.get("quantity", p.get("net_quantity", 0)) or 0)
                cf_qty = int(p.get("net_carry_forward_quantity", p.get("carry_forward_quantity", 0)) or 0)
                day_buy = int(p.get("credit_quantity", p.get("day_buy_quantity", 0)) or 0)
                day_sell = int(p.get("debit_quantity", p.get("day_sell_quantity", 0)) or 0)
                realized = float(p.get("realised_pnl", p.get("realized_pnl", 0.0)) or 0.0)
                unrealized = float(p.get("unrealised_pnl", p.get("unrealized_pnl", 0.0)) or 0.0)
                pnl = float(p.get("pnl", realized + unrealized) or 0.0)
                ex = str(p.get("exchange", "NSE" if seg == "CASH" else "NFO"))
                out.append(
                    NormalizedPosition(
                        symbol=str(p.get("trading_symbol", p.get("tradingsymbol", ""))),
                        exchange=ex,
                        product=str(p.get("product", "NRML" if seg == "FNO" else "CNC")),
                        quantity=qty,
                        pnl=pnl,
                        realized=realized,
                        unrealized=unrealized,
                        last_price=float(p.get("ltp", p.get("last_price", 0.0)) or 0.0),
                        overnight_quantity=cf_qty,
                        day_buy_quantity=day_buy,
                        day_sell_quantity=day_sell,
                        segment=seg,
                    )
                )
        return out

    def get_orders(self) -> list[NormalizedOrder]:
        out: list[NormalizedOrder] = []
        for seg in self.segments:
            page = 0
            while page < 20:
                resp = self.groww.get_order_list(page=page, page_size=25, segment=seg) or {}
                rows = resp.get("order_list", resp if isinstance(resp, list) else [])
                if not rows:
                    break
                for o in rows:
                    ref_id = str(o.get("order_reference_id", "") or "")
                    ts = _parse_groww_ts(o.get("exchange_timestamp") or o.get("created_at"))
                    out.append(
                        NormalizedOrder(
                            order_id=str(o.get("groww_order_id", o.get("order_id", ""))),
                            symbol=str(o.get("trading_symbol", o.get("tradingsymbol", ""))),
                            exchange=str(o.get("exchange", "NSE" if seg == "CASH" else "NFO")),
                            status=_map_groww_status(o.get("order_status", o.get("status", ""))),
                            transaction_type=str(o.get("transaction_type", "")).upper(),
                            quantity=int(o.get("quantity", 0) or 0),
                            filled_quantity=int(o.get("filled_quantity", 0) or 0),
                            average_price=float(o.get("average_fill_price", o.get("average_price", 0.0)) or 0.0),
                            tag=ref_id,
                            segment=str(o.get("segment", seg)).upper(),
                            timestamp=ts,
                        )
                    )
                if len(rows) < 25:
                    break
                page += 1
        return out

    def cancel_order(self, order: NormalizedOrder) -> None:
        self.groww.cancel_order(
            groww_order_id=order.order_id,
            segment=order.segment or "FNO",
        )

    def close_position(
        self,
        pos: NormalizedPosition,
        qty: int,
        side: str,
        price: float,
    ) -> str:
        resp = self.groww.place_order(
            validity="DAY",
            exchange=pos.exchange,
            order_type="MARKET",
            product=pos.product or ("NRML" if pos.segment == "FNO" else "MIS"),
            quantity=int(qty),
            segment=pos.segment or "FNO",
            trading_symbol=pos.symbol,
            transaction_type=side.upper(),
            price=0.0,
        ) or {}
        if isinstance(resp, dict):
            return str(resp.get("groww_order_id", resp.get("order_id", "")))
        return str(resp)

    def get_available_cash(self) -> float:
        resp = self.groww.get_available_margin_details() or {}
        if not isinstance(resp, dict):
            return 0.0
        for key in ("clear_cash", "available_cash", "net_cash_available"):
            if resp.get(key) is not None:
                return float(resp[key])
        fno_margin = resp.get("fno_margin_details") or {}
        if isinstance(fno_margin, dict) and fno_margin.get("option_buy_balance") is not None:
            return float(fno_margin["option_buy_balance"])
        return 0.0
