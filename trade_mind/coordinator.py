"""Core DisciplineCoordinator implementing risk limits, cool-off, profit-lock, and psychology guards."""

from __future__ import annotations

from datetime import datetime, time as dtime, timedelta
import json
import logging
import os
import threading
from typing import Callable

from trade_mind.alerts import AlertDispatcher
from trade_mind.brokers.base import BrokerAdapter
from trade_mind.config import TradeMindConfig
from trade_mind.journal import BehaviorJournal
from trade_mind.models import (
    DisciplineState,
    NormalizedOrder,
    NormalizedPosition,
    SupervisedManualTrade,
)
from trade_mind.pnl import (
    close_side_and_qty,
    compute_intraday_pnl,
    compute_open_leg_entry,
    is_untouched_overnight,
)

logger = logging.getLogger("trade_mind.coordinator")


def _parse_iso(ts_str: str) -> datetime | None:
    if not ts_str:
        return None
    try:
        return datetime.fromisoformat(ts_str)
    except ValueError:
        return None


def _parse_hhmm(hhmm: str) -> dtime | None:
    if not hhmm:
        return None
    try:
        parts = hhmm.strip().split(":")
        return dtime(int(parts[0]), int(parts[1]))
    except (ValueError, IndexError):
        return None


class DisciplineCoordinator:
    """
    Coordinates portfolio risk limits, behavioral psychology guardrails, and manual
    trade supervision uniformly across Algo strategies and manual broker trades.
    """

    def __init__(
        self,
        cfg: TradeMindConfig,
        broker: BrokerAdapter | None = None,
        now: datetime | None = None,
        alerts: AlertDispatcher | None = None,
        journal: BehaviorJournal | None = None,
    ) -> None:
        self.cfg = cfg
        self.broker = broker
        self.alerts = alerts or AlertDispatcher(
            cfg.telegram,
            dry_run=cfg.broker.dry_run,
            currency_symbol=cfg.risk.currency_symbol,
        )
        self.journal = journal or BehaviorJournal(cfg.storage.logs_dir)
        self._lock = threading.Lock()
        self._closing_until: dict[str, datetime] = {}
        self._cancelled_orders: dict[str, datetime] = {}
        self._kill_alert_sent = False

        os.makedirs(cfg.storage.state_dir or "./state", exist_ok=True)
        cur_now = now or datetime.now()
        self.state = DisciplineState(date=cur_now.strftime("%Y-%m-%d"))
        self._load_state_locked(self.state.date)

    @property
    def _cur(self) -> str:
        return self.cfg.risk.currency_symbol or "₹"

    def _state_file_path(self, date_str: str) -> str:
        return os.path.join(self.cfg.storage.state_dir or ".", f"discipline_state_{date_str}.json")

    def _reset_if_new_day_locked(self, date_str: str) -> None:
        if self.state.date == date_str:
            return
        self.state = DisciplineState(date=date_str)
        self._closing_until.clear()
        self._cancelled_orders.clear()
        self._kill_alert_sent = False
        self._load_state_locked(date_str)

    def _load_state_locked(self, date_str: str) -> None:
        path = self._state_file_path(date_str)
        if not os.path.isfile(path):
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                loaded = DisciplineState.from_dict(json.load(f))
            if loaded.date == date_str:
                self.state = loaded
                self._kill_alert_sent = loaded.kill_switch_triggered
        except Exception as exc:
            logger.warning("Failed parsing state %s: %s", path, exc)

    def _save_state_locked(self) -> None:
        if not self.state.date:
            return
        path = self._state_file_path(self.state.date)
        tmp_path = f"{path}.tmp"
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(self.state.to_dict(), f, indent=2)
            os.replace(tmp_path, path)
        except OSError as exc:
            logger.warning("Failed writing state %s: %s", path, exc)

    def _is_closing_locked(self, symbol: str, now: datetime) -> bool:
        until = self._closing_until.get(symbol)
        return until is not None and now < until

    def _apply_trade_exit_psychology_locked(
        self,
        realized_pnl: float,
        now: datetime,
    ) -> timedelta:
        """Updates consecutive losses, hourly timestamps, and returns applicable cool-off."""
        psych = self.cfg.psychology
        self.state.total_closed_trades += 1
        self.state.last_exit_time = now.isoformat()
        self.state.last_trade_pnl = realized_pnl
        self.state.recent_exit_times.append(now.isoformat())
        cutoff = now - timedelta(hours=1)
        self.state.recent_exit_times = [
            ts for ts in self.state.recent_exit_times
            if (_parse_iso(ts) or datetime.min) >= cutoff
        ]

        if realized_pnl < 0:
            self.state.consecutive_losses += 1
        elif realized_pnl > 0:
            self.state.consecutive_losses = 0

        cool_mins = max(0, psych.cool_off_minutes)
        cool_reason = "POST_TRADE_COOL_OFF"
        if psych.max_consecutive_losses > 0 and self.state.consecutive_losses >= psych.max_consecutive_losses:
            cool_mins = max(cool_mins, psych.extended_cool_off_minutes)
            cool_reason = f"EXTENDED_COOL_OFF ({self.state.consecutive_losses} losses in row)"

        cool_delta = timedelta(minutes=cool_mins)
        self.state.cool_off_until = (now + cool_delta).isoformat()
        self.state.cool_off_reason = cool_reason

        if (
            psych.lock_day_after_consecutive_losses > 0
            and self.state.consecutive_losses >= psych.lock_day_after_consecutive_losses
        ):
            self.state.kill_switch_triggered = True
            self.state.kill_switch_reason = f"CONSECUTIVE_LOSS_LOCK ({self.state.consecutive_losses} losses)"
            if not self.state.kill_switch_time:
                self.state.kill_switch_time = now.isoformat()
        return cool_delta

    def _update_profit_lock_locked(self, day_pnl: float) -> bool:
        """Updates high-water mark & trailing profit-lock floor. Returns True if triggered."""
        pl = self.cfg.psychology.profit_lock
        if not pl.enabled:
            return False
        if day_pnl > self.state.peak_day_pnl:
            self.state.peak_day_pnl = day_pnl
        if self.state.peak_day_pnl >= pl.trigger_rs:
            floor = self.state.peak_day_pnl * (float(pl.retain_pct) / 100.0)
            self.state.profit_lock_floor = round(floor, 2)
            if day_pnl <= floor:
                return True
        return False

    def _in_allowed_schedule(self, now: datetime) -> tuple[bool, str]:
        sched = self.cfg.schedule
        if not sched.enforce_schedule:
            return True, ""
        cur_t = now.time()
        start_t = _parse_hhmm(sched.allow_new_entries_start)
        end_t = _parse_hhmm(sched.allow_new_entries_end)
        if start_t and cur_t < start_t:
            return False, f"BEFORE_MARKET_WINDOW (Allowed from {sched.allow_new_entries_start})"
        if end_t and cur_t > end_t:
            return False, f"AFTER_CUTOFF_WINDOW (Closed at {sched.allow_new_entries_end})"
        return True, ""

    def warmup_from_broker(self, now: datetime | None = None) -> None:
        """Restores daily PnL, latest fill cool-off, and flat-symbol baselines from broker."""
        if self.broker is None:
            return
        cur_now = now or datetime.now()
        try:
            positions = self.broker.get_positions()
        except Exception as exc:
            logger.warning("Warmup get_positions failed: %s", exc)
            positions = []
        try:
            orders = self.broker.get_orders()
        except Exception as exc:
            logger.warning("Warmup get_orders failed: %s", exc)
            orders = []

        with self._lock:
            self._reset_if_new_day_locked(cur_now.strftime("%Y-%m-%d"))
            if positions:
                for p in positions:
                    if not (self.cfg.risk.ignore_untouched_overnight and is_untouched_overnight(p)) and p.quantity == 0:
                        self.state.last_flat_symbol_pnl[p.symbol] = p.pnl
                day_pnl = compute_intraday_pnl(
                    positions, ignore_untouched_overnight=self.cfg.risk.ignore_untouched_overnight
                )
                self.state.last_known_day_pnl = day_pnl
                self._update_profit_lock_locked(day_pnl)
                if day_pnl <= -self.cfg.risk.max_loss_per_day_rs:
                    self.state.kill_switch_triggered = True
                    self.state.kill_switch_reason = "DAILY_LOSS_LIMIT"
                    if not self.state.kill_switch_time:
                        self.state.kill_switch_time = cur_now.isoformat()

            today_str = cur_now.strftime("%Y-%m-%d")
            latest_fill: datetime | None = None
            for o in orders:
                if o.status != "COMPLETE" or not o.timestamp:
                    continue
                if o.timestamp.strftime("%Y-%m-%d") != today_str:
                    continue
                if latest_fill is None or o.timestamp > latest_fill:
                    latest_fill = o.timestamp

            has_open_intraday = any(
                p.quantity != 0
                and not (self.cfg.risk.ignore_untouched_overnight and is_untouched_overnight(p))
                for p in positions
            )
            last_exit = _parse_iso(self.state.last_exit_time)
            if not has_open_intraday and latest_fill and (last_exit is None or latest_fill > last_exit):
                self.state.last_exit_time = latest_fill.isoformat()
                cand_cool = latest_fill + timedelta(minutes=self.cfg.psychology.cool_off_minutes)
                cur_cool = _parse_iso(self.state.cool_off_until)
                if cur_cool is None or cand_cool > cur_cool:
                    self.state.cool_off_until = cand_cool.isoformat()

            self._save_state_locked()

    def unlock_manual_window(self, minutes: int = 5, note: str = "Checklist confirmed", now: datetime | None = None) -> datetime:
        """Grants a temporary manual entry window when require_manual_unlock=True."""
        cur_now = now or datetime.now()
        until = cur_now + timedelta(minutes=max(1, minutes))
        with self._lock:
            self._reset_if_new_day_locked(cur_now.strftime("%Y-%m-%d"))
            self.state.manual_unlock_until = until.isoformat()
            self.state.manual_unlock_note = note
            self._save_state_locked()
        self.journal.log_event("MANUAL_UNLOCK", cur_now, reason=note, extra={"minutes": minutes})
        return until

    def trigger_emergency_kill(self, reason: str = "MANUAL_KILL_COMMAND", now: datetime | None = None) -> None:
        """Manually activates daily kill switch and triggers immediate reconcile flatten."""
        cur_now = now or datetime.now()
        with self._lock:
            self._reset_if_new_day_locked(cur_now.strftime("%Y-%m-%d"))
            self.state.kill_switch_triggered = True
            self.state.kill_switch_reason = reason
            if not self.state.kill_switch_time:
                self.state.kill_switch_time = cur_now.isoformat()
            self._save_state_locked()
        self.reconcile_broker(now=cur_now)

    def try_acquire_algo_entry(
        self,
        strategy: str,
        symbol: str,
        qty: int | float,
        price: float,
        now: datetime | None = None,
    ) -> tuple[bool, float, str]:
        """Atomically checks risk, schedule, and psychology rules before allowing an algo order."""
        cur_now = now or datetime.now()
        cost = float(price) * float(qty)

        available_cash = -1.0
        if self.broker is not None:
            try:
                available_cash = self.broker.get_available_cash()
            except Exception:
                pass

        with self._lock:
            self._reset_if_new_day_locked(cur_now.strftime("%Y-%m-%d"))
            risk = self.cfg.risk
            psych = self.cfg.psychology

            def _reject(code: str) -> tuple[bool, float, str]:
                self.state.blocked_attempts_count += 1
                self._save_state_locked()
                self.journal.log_event("ENTRY_BLOCKED", cur_now, symbol=symbol, reason=code, extra={"strategy": strategy, "cost": round(cost, 2)})
                return False, 0.0, code

            sched_ok, sched_msg = self._in_allowed_schedule(cur_now)
            if not sched_ok:
                return _reject(sched_msg)

            if self.state.kill_switch_triggered or self.state.last_known_day_pnl <= -risk.max_loss_per_day_rs:
                self.state.kill_switch_triggered = True
                return _reject(f"DAILY_KILL_SWITCH_ACTIVE (Day PnL {self._cur}{self.state.last_known_day_pnl:,.2f})")

            cool_until = _parse_iso(self.state.cool_off_until)
            if cool_until and cur_now < cool_until:
                rem = int((cool_until - cur_now).total_seconds())
                return _reject(f"COOL_OFF_ACTIVE ({rem}s remaining until {cool_until.strftime('%H:%M:%S')})")

            if psych.max_trades_per_day > 0 and self.state.total_closed_trades >= psych.max_trades_per_day:
                return _reject(f"MAX_DAILY_TRADES_REACHED ({self.state.total_closed_trades}/{psych.max_trades_per_day})")

            if psych.max_trades_per_hour > 0:
                one_hr_ago = cur_now - timedelta(hours=1)
                hourly_cnt = sum(
                    1 for ts in self.state.recent_exit_times
                    if (_parse_iso(ts) or datetime.min) >= one_hr_ago
                )
                if hourly_cnt >= psych.max_trades_per_hour:
                    return _reject(f"MAX_HOURLY_TRADES_REACHED ({hourly_cnt}/{psych.max_trades_per_hour})")

            if (
                psych.block_martingale_after_loss
                and self.state.last_trade_pnl < 0
                and self.state.last_trade_capital_rs > 0
                and cost > (self.state.last_trade_capital_rs * psych.max_size_multiplier_after_loss)
            ):
                return _reject(
                    f"ANTI_MARTINGALE_BLOCK (Post-loss size {self._cur}{cost:,.0f} > {psych.max_size_multiplier_after_loss:.2f}x prior {self._cur}{self.state.last_trade_capital_rs:,.0f})"
                )

            if self.state.active_algo_slot:
                return _reject(f"ALGO_SLOT_OCCUPIED ({self.state.active_algo_slot} on {self.state.active_algo_symbol})")

            if self.state.supervised_manual:
                return _reject(f"MANUAL_POSITION_OPEN ({len(self.state.supervised_manual)} open)")

            if risk.max_capital_per_trade_rs > 0 and cost > risk.max_capital_per_trade_rs:
                return _reject(f"EXCEEDS_MAX_CAPITAL (Cost {self._cur}{cost:,.2f} > {self._cur}{risk.max_capital_per_trade_rs:,.0f})")

            if available_cash >= 0 and cost > available_cash:
                return _reject(f"INSUFFICIENT_BROKER_CASH (Need {self._cur}{cost:,.2f}, Avail {self._cur}{available_cash:,.2f})")

            rem_budget = risk.max_loss_per_day_rs + self.state.last_known_day_pnl
            if rem_budget < risk.min_remaining_budget_rs:
                return _reject(f"DAILY_LOSS_BUDGET_EXHAUSTED (Remaining {self._cur}{rem_budget:,.2f} < {self._cur}{risk.min_remaining_budget_rs:,.0f})")

            eff_sl = min(risk.max_loss_per_trade_rs, rem_budget)
            self.state.active_algo_slot = strategy
            self.state.active_algo_symbol = symbol
            self.state.active_algo_entered_at = cur_now.isoformat()
            self.state.last_trade_capital_rs = cost
            self._save_state_locked()
            self.journal.log_event("ENTRY_APPROVED", cur_now, symbol=symbol, reason="APPROVED", extra={"strategy": strategy, "eff_sl": eff_sl, "cost": round(cost, 2)})
            return True, eff_sl, "APPROVED"

    def release_algo_entry_failure(self, strategy: str) -> None:
        """Releases algo slot without triggering cool-off when broker rejects an order."""
        with self._lock:
            if self.state.active_algo_slot == strategy:
                self.state.active_algo_slot = ""
                self.state.active_algo_symbol = ""
                self.state.active_algo_entered_at = ""
                self._save_state_locked()

    def record_algo_exit(
        self,
        strategy: str,
        symbol: str,
        reason: str,
        realized_pnl: float,
        apply_pnl: bool = True,
        now: datetime | None = None,
    ) -> None:
        """Frees algo slot, applies behavioral cool-off & consecutive-loss counters, and updates PnL."""
        cur_now = now or datetime.now()
        with self._lock:
            self._reset_if_new_day_locked(cur_now.strftime("%Y-%m-%d"))
            if self.state.active_algo_slot in (strategy, ""):
                self.state.active_algo_slot = ""
                self.state.active_algo_symbol = ""
                self.state.active_algo_entered_at = ""
            if apply_pnl:
                self.state.last_known_day_pnl += float(realized_pnl)
                self._update_profit_lock_locked(self.state.last_known_day_pnl)
            self._apply_trade_exit_psychology_locked(float(realized_pnl), cur_now)
            if self.state.last_known_day_pnl <= -self.cfg.risk.max_loss_per_day_rs:
                self.state.kill_switch_triggered = True
                self.state.kill_switch_reason = "DAILY_LOSS_LIMIT"
                if not self.state.kill_switch_time:
                    self.state.kill_switch_time = cur_now.isoformat()
            self._save_state_locked()

        self.journal.log_event("TRADE_CLOSED", cur_now, symbol=symbol, reason=reason, pnl=realized_pnl, extra={"strategy": strategy})
        self.alerts.prompt_journal_tag(symbol, realized_pnl)

    def on_tick(self, symbol: str, ltp: float, now: datetime | None = None) -> None:
        """Evaluates sub-second per-trade stop-loss for any supervised manual position."""
        if self.broker is None or ltp <= 0:
            return
        cur_now = now or datetime.now()

        close_req: SupervisedManualTrade | None = None
        est_pnl = 0.0
        with self._lock:
            manual = self.state.supervised_manual.get(symbol)
            if manual and manual.quantity != 0 and not self._is_closing_locked(symbol, cur_now):
                est_pnl = manual.current_pnl(ltp)
                if est_pnl <= -manual.effective_max_loss_rs:
                    close_req = SupervisedManualTrade(**vars(manual))
                    self._closing_until[symbol] = cur_now + timedelta(seconds=8)

        if close_req is None:
            return

        side, qty = close_side_and_qty(close_req.quantity)
        pos = NormalizedPosition(
            symbol=close_req.symbol,
            exchange=close_req.exchange,
            product=close_req.product,
            quantity=close_req.quantity,
            pnl=est_pnl,
            realized=0.0,
            unrealized=est_pnl,
            last_price=ltp,
            instrument_token=close_req.instrument_token,
            segment=close_req.segment,
            broker_position_id=close_req.broker_position_id,
        )
        try:
            ord_id = self.broker.close_position(pos, qty, side, ltp)
        except Exception as exc:
            self.alerts.send(f"MANUAL SL EXIT FAILED ({close_req.symbol}): {exc} — CHECK BROKER NOW!")
            return

        with self._lock:
            self.state.supervised_manual.pop(close_req.symbol, None)
            self._apply_trade_exit_psychology_locked(est_pnl, cur_now)
            self._save_state_locked()
            cool_until = self.state.cool_off_until

        self.journal.log_event("MANUAL_SL_EXIT", cur_now, symbol=close_req.symbol, reason="MANUAL_TICK_SL", pnl=est_pnl, extra={"order_id": ord_id})
        self.alerts.send(
            f"MANUAL MAX LOSS HIT (-{self._cur}{close_req.effective_max_loss_rs:,.0f})\n"
            f"Symbol: {close_req.symbol} | {side} {qty} @ ~{ltp:.2f}\n"
            f"Est PnL: {self._cur}{est_pnl:,.2f} | Order: {ord_id}\nCool-off until {cool_until[11:19]}"
        )
        self.alerts.prompt_journal_tag(close_req.symbol, est_pnl)

    def reconcile_broker(
        self,
        algo_quantities: dict[str, int] | None = None,
        ltp_map: dict[str, float] | None = None,
        on_force_algo_exit: Callable[[str], None] | None = None,
        now: datetime | None = None,
    ) -> None:
        """Polls broker positions & orders and enforces kill switch, profit-lock, cool-off, and manual SL."""
        if self.broker is None:
            return
        cur_now = now or datetime.now()
        algo_qty_by_sym = algo_quantities or {}
        prices = ltp_map or {}

        try:
            positions = self.broker.get_positions()
        except Exception as exc:
            logger.warning("Reconcile get_positions failed: %s", exc)
            return

        try:
            orders = self.broker.get_orders()
        except Exception as exc:
            logger.warning("Reconcile get_orders failed (continuing): %s", exc)
            orders = []

        day_pnl = compute_intraday_pnl(
            positions, ignore_untouched_overnight=self.cfg.risk.ignore_untouched_overnight
        )

        close_actions: list[tuple[NormalizedPosition, int | float, str, str, float]] = []
        cancel_actions: list[tuple[NormalizedOrder, str]] = []
        alerts_to_send: list[str] = []
        journal_events: list[tuple[str, str, str, float | None]] = []
        sub_symbols: list[str] = []
        tag_prompts: list[tuple[str, float]] = []
        should_force_algo_exit = False

        with self._lock:
            self._reset_if_new_day_locked(cur_now.strftime("%Y-%m-%d"))
            self.state.last_known_day_pnl = day_pnl
            risk = self.cfg.risk
            psych = self.cfg.psychology

            # Check Daily Loss Kill Switch, Profit-Lock Floor, and Auto-Flatten Schedule
            if day_pnl <= -risk.max_loss_per_day_rs:
                if not self.state.kill_switch_triggered:
                    self.state.kill_switch_triggered = True
                    self.state.kill_switch_reason = f"DAILY_KILL_SWITCH (-{self._cur}{risk.max_loss_per_day_rs:,.0f})"
                    self.state.kill_switch_time = cur_now.isoformat()
            elif self._update_profit_lock_locked(day_pnl):
                if not self.state.kill_switch_triggered:
                    self.state.kill_switch_triggered = True
                    self.state.kill_switch_reason = f"PROFIT_LOCK_FLOOR ({self._cur}{self.state.profit_lock_floor:,.0f})"
                    self.state.kill_switch_time = cur_now.isoformat()
                    journal_events.append(("PROFIT_LOCK_EXIT", "", self.state.kill_switch_reason, day_pnl))

            flatten_t = _parse_hhmm(self.cfg.schedule.auto_flatten_intraday_at)
            eod_flatten_active = bool(self.cfg.schedule.enforce_schedule and flatten_t and cur_now.time() >= flatten_t)
            if eod_flatten_active and not self.state.kill_switch_triggered:
                self.state.kill_switch_triggered = True
                self.state.kill_switch_reason = f"EOD_FLATTEN_{self.cfg.schedule.auto_flatten_intraday_at}"
                self.state.kill_switch_time = cur_now.isoformat()

            if self.state.kill_switch_triggered and not self._kill_alert_sent:
                self._kill_alert_sent = True
                should_force_algo_exit = True
                journal_events.append(("KILL_SWITCH", "", self.state.kill_switch_reason, day_pnl))
                alerts_to_send.append(
                    f"KILL SWITCH ACTIVATED [{self.state.kill_switch_reason}]\n"
                    f"Day PnL: {self._cur}{day_pnl:,.2f} (Peak: {self._cur}{self.state.peak_day_pnl:,.2f}). Flattening & locking {self.state.date}."
                )

            cool_until = _parse_iso(self.state.cool_off_until)
            in_cool_off = bool(cool_until and cur_now < cool_until)
            algo_running = bool(self.state.active_algo_slot)
            max_trades_hit = bool(psych.max_trades_per_day > 0 and self.state.total_closed_trades >= psych.max_trades_per_day)
            unlock_until = _parse_iso(self.state.manual_unlock_until)
            manual_locked = bool(psych.require_manual_unlock and (unlock_until is None or cur_now > unlock_until))
            sched_ok, sched_reason = self._in_allowed_schedule(cur_now)

            # Cancel unauthorized open/pending manual orders
            if risk.enforce_bouncer and (self.state.kill_switch_triggered or in_cool_off or algo_running or max_trades_hit or manual_locked or not sched_ok):
                for o in orders:
                    if o.status not in ("OPEN", "TRIGGER PENDING", "OPEN PENDING", "AMO REQ RECEIVED"):
                        continue
                    if not self.state.kill_switch_triggered and o.tag and o.tag.startswith(self.cfg.broker.algo_order_tag):
                        continue
                    prev_cancel = self._cancelled_orders.get(o.order_id)
                    if prev_cancel and (cur_now - prev_cancel).total_seconds() < 10:
                        continue
                    self._cancelled_orders[o.order_id] = cur_now
                    reason = self.state.kill_switch_reason or (
                        "COOL_OFF_ACTIVE" if in_cool_off else
                        "ALGO_SLOT_ACTIVE" if algo_running else
                        "MAX_TRADES_REACHED" if max_trades_hit else
                        "MANUAL_LOCKED_NEEDS_UNLOCK" if manual_locked else sched_reason
                    )
                    cancel_actions.append((o, reason))

            seen_manual_symbols: set[str] = set()
            for p in positions:
                if risk.ignore_untouched_overnight and is_untouched_overnight(p):
                    continue
                if abs(float(p.quantity)) <= 1e-9:
                    self.state.last_flat_symbol_pnl[p.symbol] = p.pnl
                    continue

                sym = p.symbol
                if self.state.kill_switch_triggered:
                    if sym in algo_qty_by_sym and algo_qty_by_sym[sym] != 0:
                        continue
                    if not self._is_closing_locked(sym, cur_now):
                        self._closing_until[sym] = cur_now + timedelta(seconds=8)
                        side, qty = close_side_and_qty(p.quantity)
                        close_actions.append((p, qty, side, self.state.kill_switch_reason or "KILL_SWITCH", p.pnl))
                        self.state.supervised_manual.pop(sym, None)
                    continue

                # Trim excess manual quantity layered on top of an active algo position
                if sym in algo_qty_by_sym and algo_qty_by_sym[sym] != 0:
                    algo_q = algo_qty_by_sym[sym]
                    if risk.enforce_bouncer and ((algo_q > 0 and p.quantity > algo_q) or (algo_q < 0 and p.quantity < algo_q)):
                        excess = abs(p.quantity - algo_q)
                        if excess > 0 and not self._is_closing_locked(sym, cur_now):
                            self._closing_until[sym] = cur_now + timedelta(seconds=8)
                            side = "SELL" if p.quantity > 0 else "BUY"
                            close_actions.append((p, excess, side, "EXCESS_MANUAL_QTY_LOCK", p.unrealized))
                            journal_events.append(("VIOLATION_BOUNCED", sym, "EXCESS_MANUAL_QTY_LOCK", p.unrealized))
                            alerts_to_send.append(f"EXCESS MANUAL QTY BLOCKED: Trimming {excess} on {sym}")
                    continue

                seen_manual_symbols.add(sym)
                if self._is_closing_locked(sym, cur_now):
                    continue

                # Bounce unauthorized manual trades
                violation_reason = ""
                if in_cool_off:
                    violation_reason = "COOL_OFF_VIOLATION"
                elif algo_running:
                    violation_reason = "CONCURRENT_ALGO_LOCK"
                elif max_trades_hit:
                    violation_reason = "MAX_DAILY_TRADES_LOCK"
                elif manual_locked:
                    violation_reason = "MANUAL_CHECKLIST_LOCK"
                elif not sched_ok:
                    violation_reason = sched_reason

                if risk.enforce_bouncer and violation_reason and sym not in self.state.supervised_manual:
                    self._closing_until[sym] = cur_now + timedelta(seconds=8)
                    side, qty = close_side_and_qty(p.quantity)
                    self.state.blocked_attempts_count += 1
                    close_actions.append((p, qty, side, violation_reason, p.unrealized))
                    journal_events.append(("VIOLATION_BOUNCED", sym, violation_reason, p.unrealized))
                    alerts_to_send.append(f"BOUNCER CLOSED {sym} (Qty {p.quantity}): {violation_reason}")
                    continue

                # Supervise newly detected manual position
                manual = self.state.supervised_manual.get(sym)
                if manual is None:
                    baseline_realized = p.realized
                    open_pnl = p.pnl - baseline_realized
                    if orders and p.last_price > 0:
                        entry_avg, ok = compute_open_leg_entry(orders, sym, p.quantity)
                        if ok:
                            open_pnl = (p.last_price - entry_avg) * float(p.quantity)
                            baseline_realized = p.pnl - open_pnl
                        elif sym in self.state.last_flat_symbol_pnl:
                            baseline_realized = self.state.last_flat_symbol_pnl[sym]
                            open_pnl = p.pnl - baseline_realized
                    elif sym in self.state.last_flat_symbol_pnl:
                        baseline_realized = self.state.last_flat_symbol_pnl[sym]
                        open_pnl = p.pnl - baseline_realized

                    entry_cost = abs(p.quantity) * max(p.last_price, 0.0)
                    if (
                        risk.enforce_bouncer
                        and psych.block_martingale_after_loss
                        and self.state.last_trade_pnl < 0
                        and self.state.last_trade_capital_rs > 0
                        and entry_cost > (self.state.last_trade_capital_rs * psych.max_size_multiplier_after_loss)
                    ):
                        self._closing_until[sym] = cur_now + timedelta(seconds=8)
                        side, qty = close_side_and_qty(p.quantity)
                        self.state.blocked_attempts_count += 1
                        close_actions.append((p, qty, side, "ANTI_MARTINGALE_BOUNCE", open_pnl))
                        journal_events.append(("VIOLATION_BOUNCED", sym, "ANTI_MARTINGALE_BOUNCE", open_pnl))
                        alerts_to_send.append(
                            f"ANTI-MARTINGALE BLOCKED {sym}: Post-loss notional {self._cur}{entry_cost:,.0f} > {psych.max_size_multiplier_after_loss:.2f}x prior {self._cur}{self.state.last_trade_capital_rs:,.0f}"
                        )
                        continue

                    other_day_pnl = day_pnl - open_pnl
                    rem_budget = risk.max_loss_per_day_rs + other_day_pnl
                    if risk.enforce_bouncer and rem_budget < risk.min_remaining_budget_rs:
                        self._closing_until[sym] = cur_now + timedelta(seconds=8)
                        side, qty = close_side_and_qty(p.quantity)
                        self.state.blocked_attempts_count += 1
                        close_actions.append((p, qty, side, "DAILY_BUDGET_LOW_BOUNCE", open_pnl))
                        journal_events.append(("VIOLATION_BOUNCED", sym, "DAILY_BUDGET_LOW_BOUNCE", open_pnl))
                        alerts_to_send.append(f"BLOCKED {sym}: Remaining budget {self._cur}{rem_budget:,.0f} < {self._cur}{risk.min_remaining_budget_rs:,.0f}")
                        continue

                    eff_sl = min(risk.max_loss_per_trade_rs, max(rem_budget, 0.0))
                    manual = SupervisedManualTrade(
                        symbol=sym,
                        exchange=p.exchange,
                        product=p.product,
                        quantity=p.quantity,
                        baseline_realized=baseline_realized,
                        snapshot_pnl=open_pnl,
                        snapshot_ltp=p.last_price,
                        effective_max_loss_rs=eff_sl,
                        detected_at=cur_now.isoformat(),
                        instrument_token=p.instrument_token,
                        segment=p.segment,
                        broker_position_id=p.broker_position_id,
                    )
                    self.state.supervised_manual[sym] = manual
                    self.state.last_trade_capital_rs = entry_cost
                    sub_symbols.append(sym)
                    alerts_to_send.append(
                        f"MANUAL TRADE SUPERVISED: {sym} (Qty {p.quantity}) | SL Cap: -{self._cur}{eff_sl:,.0f}"
                    )
                else:
                    manual.quantity = p.quantity
                    manual.snapshot_pnl = p.pnl - manual.baseline_realized
                    if p.last_price > 0:
                        manual.snapshot_ltp = p.last_price

                live_pnl = manual.current_pnl(prices.get(sym))
                if risk.enforce_bouncer and live_pnl <= -manual.effective_max_loss_rs:
                    self._closing_until[sym] = cur_now + timedelta(seconds=8)
                    side, qty = close_side_and_qty(p.quantity)
                    close_actions.append((p, qty, side, "MANUAL_MAX_LOSS", live_pnl))
                    self.state.supervised_manual.pop(sym, None)
                    cool_d = self._apply_trade_exit_psychology_locked(live_pnl, cur_now)
                    journal_events.append(("MANUAL_SL_EXIT", sym, "MANUAL_MAX_LOSS", live_pnl))
                    tag_prompts.append((sym, live_pnl))
                    alerts_to_send.append(
                        f"MANUAL MAX LOSS HIT (-{self._cur}{manual.effective_max_loss_rs:,.0f}) on {sym} | "
                        f"PnL: {self._cur}{live_pnl:,.2f} | Cool-off {int(cool_d.total_seconds() // 60)}m"
                    )

            # Detect clean manual exits -> start cool-off
            for sym in list(self.state.supervised_manual.keys()):
                if sym not in seen_manual_symbols and not self._is_closing_locked(sym, cur_now):
                    closed_trade = self.state.supervised_manual.pop(sym)
                    final_pnl = self.state.last_flat_symbol_pnl.get(sym, closed_trade.snapshot_pnl) - closed_trade.baseline_realized
                    cool_d = self._apply_trade_exit_psychology_locked(final_pnl, cur_now)
                    journal_events.append(("TRADE_CLOSED", sym, "MANUAL_EXIT", final_pnl))
                    tag_prompts.append((sym, final_pnl))
                    alerts_to_send.append(
                        f"MANUAL TRADE CLOSED: {sym} (Est PnL: {self._cur}{final_pnl:,.2f}) | "
                        f"Cool-off {int(cool_d.total_seconds() // 60)}m | Day PnL: {self._cur}{self.state.last_known_day_pnl:,.2f}"
                    )

            self._save_state_locked()

        # Execute external side-effects OUTSIDE mutex
        if sub_symbols:
            try:
                self.broker.subscribe_ticks(sub_symbols, lambda s, px: self.on_tick(s, px))
            except Exception as exc:
                logger.debug("subscribe_ticks warning: %s", exc)

        if should_force_algo_exit and on_force_algo_exit:
            on_force_algo_exit(self.state.kill_switch_reason or "KILL_SWITCH")

        for order, reason in cancel_actions:
            try:
                self.broker.cancel_order(order)
                self.alerts.send(f"ORDER CANCELLED: {order.symbol} ({order.order_id}) [{reason}]")
            except Exception as exc:
                logger.warning("Cancel failed for %s: %s", order.order_id, exc)

        for pos, qty, side, reason, _pnl in close_actions:
            try:
                ord_id = self.broker.close_position(pos, qty, side, pos.last_price)
                logger.info("Auto-closed %s %s %g [%s] -> %s", pos.symbol, side, qty, reason, ord_id)
            except Exception as exc:
                self.alerts.send(f"URGENT: Failed closing {pos.symbol} ({reason}): {exc} — CHECK BROKER NOW!")

        for ev_type, sym, reason, pnl_val in journal_events:
            self.journal.log_event(ev_type, cur_now, symbol=sym, reason=reason, pnl=pnl_val)

        for msg in alerts_to_send:
            self.alerts.send(msg)

        for sym, pnl_val in tag_prompts:
            self.alerts.prompt_journal_tag(sym, pnl_val)
