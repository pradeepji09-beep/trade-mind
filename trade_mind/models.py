"""Canonical domain models and state persistence structures for trade-mind."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any


def _num_qty(val: Any) -> int | float:
    """Preserves integers for contracts/shares while supporting fractional crypto/stocks."""
    f = float(val or 0)
    return int(f) if f.is_integer() else f


@dataclass
class NormalizedPosition:
    """Broker-agnostic net intraday/carryover position."""

    symbol: str
    exchange: str
    product: str
    quantity: int | float  # signed: >0 long, <0 short, 0 flat
    pnl: float
    realized: float
    unrealized: float
    last_price: float = 0.0
    overnight_quantity: int | float = 0
    day_buy_quantity: int | float = 0
    day_sell_quantity: int | float = 0
    instrument_token: int | str = 0
    segment: str = "FNO"
    broker_position_id: str = ""


@dataclass
class NormalizedOrder:
    """Broker-agnostic order record."""

    order_id: str
    symbol: str
    exchange: str
    status: str  # OPEN, TRIGGER PENDING, COMPLETE, CANCELLED, REJECTED, etc.
    transaction_type: str  # BUY / SELL
    quantity: int | float
    filled_quantity: int | float
    average_price: float
    variety: str = "regular"
    parent_order_id: str | None = None
    tag: str = ""
    segment: str = "FNO"
    timestamp: datetime | None = None


@dataclass
class SupervisedManualTrade:
    """Tracks an open manual trade so its loss stays capped at effective_max_loss_rs."""

    symbol: str
    exchange: str
    product: str
    quantity: int | float  # signed: >0 long, <0 short
    baseline_realized: float
    snapshot_pnl: float
    snapshot_ltp: float
    effective_max_loss_rs: float
    detected_at: str  # ISO 8601
    instrument_token: int | str = 0
    segment: str = "FNO"
    broker_position_id: str = ""

    def current_pnl(self, live_ltp: float | None = None) -> float:
        """Estimates mark-to-market open trade PnL using live_ltp when available."""
        if live_ltp is not None and live_ltp > 0 and self.snapshot_ltp > 0:
            return self.snapshot_pnl + (live_ltp - self.snapshot_ltp) * float(self.quantity)
        return self.snapshot_pnl

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> SupervisedManualTrade:
        """Hydrates a SupervisedManualTrade instance from JSON state."""
        return cls(
            symbol=str(raw.get("symbol", "")),
            exchange=str(raw.get("exchange", "NFO")),
            product=str(raw.get("product", "NRML")),
            quantity=_num_qty(raw.get("quantity", 0)),
            baseline_realized=float(raw.get("baseline_realized", 0.0)),
            snapshot_pnl=float(raw.get("snapshot_pnl", 0.0)),
            snapshot_ltp=float(raw.get("snapshot_ltp", 0.0)),
            effective_max_loss_rs=float(raw.get("effective_max_loss_rs", 0.0)),
            detected_at=str(raw.get("detected_at", "")),
            instrument_token=raw.get("instrument_token", 0),
            segment=str(raw.get("segment", "FNO")),
            broker_position_id=str(raw.get("broker_position_id", "")),
        )


@dataclass
class DisciplineState:
    """Persisted intraday discipline, risk, and behavioral psychology state."""

    date: str
    kill_switch_triggered: bool = False
    kill_switch_reason: str = ""
    kill_switch_time: str = ""
    last_exit_time: str = ""
    cool_off_until: str = ""
    cool_off_reason: str = ""
    last_known_day_pnl: float = 0.0
    peak_day_pnl: float = 0.0
    profit_lock_floor: float | None = None
    active_algo_slot: str = ""
    active_algo_symbol: str = ""
    active_algo_entered_at: str = ""
    consecutive_losses: int = 0
    last_trade_pnl: float = 0.0
    last_trade_capital_rs: float = 0.0
    total_closed_trades: int = 0
    recent_exit_times: list[str] = field(default_factory=list)
    blocked_attempts_count: int = 0
    manual_unlock_until: str = ""
    manual_unlock_note: str = ""
    supervised_manual: dict[str, SupervisedManualTrade] = field(default_factory=dict)
    last_flat_symbol_pnl: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serializes state cleanly to a JSON-safe dictionary."""
        raw = asdict(self)
        raw["supervised_manual"] = {
            sym: asdict(trade) for sym, trade in self.supervised_manual.items()
        }
        return raw

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> DisciplineState:
        """Restores DisciplineState safely from persisted JSON."""
        sup_raw = raw.get("supervised_manual") or {}
        supervised = {
            sym: SupervisedManualTrade.from_dict(val)
            for sym, val in sup_raw.items()
            if isinstance(val, dict)
        }
        flat_raw = raw.get("last_flat_symbol_pnl") or {}
        flat_map = {str(k): float(v) for k, v in flat_raw.items()}
        return cls(
            date=str(raw.get("date", "")),
            kill_switch_triggered=bool(raw.get("kill_switch_triggered", False)),
            kill_switch_reason=str(raw.get("kill_switch_reason", "")),
            kill_switch_time=str(raw.get("kill_switch_time", "")),
            last_exit_time=str(raw.get("last_exit_time", "")),
            cool_off_until=str(raw.get("cool_off_until", "")),
            cool_off_reason=str(raw.get("cool_off_reason", "")),
            last_known_day_pnl=float(raw.get("last_known_day_pnl", 0.0)),
            peak_day_pnl=float(raw.get("peak_day_pnl", 0.0)),
            profit_lock_floor=(
                float(raw["profit_lock_floor"])
                if raw.get("profit_lock_floor") is not None
                else None
            ),
            active_algo_slot=str(raw.get("active_algo_slot", "")),
            active_algo_symbol=str(raw.get("active_algo_symbol", "")),
            active_algo_entered_at=str(raw.get("active_algo_entered_at", "")),
            consecutive_losses=int(raw.get("consecutive_losses", 0)),
            last_trade_pnl=float(raw.get("last_trade_pnl", 0.0)),
            last_trade_capital_rs=float(raw.get("last_trade_capital_rs", 0.0)),
            total_closed_trades=int(raw.get("total_closed_trades", 0)),
            recent_exit_times=[str(x) for x in (raw.get("recent_exit_times") or [])],
            blocked_attempts_count=int(raw.get("blocked_attempts_count", 0)),
            manual_unlock_until=str(raw.get("manual_unlock_until", "")),
            manual_unlock_note=str(raw.get("manual_unlock_note", "")),
            supervised_manual=supervised,
            last_flat_symbol_pnl=flat_map,
        )
