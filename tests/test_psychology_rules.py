"""Tests for behavioral psychology rules: profit lock, consecutive losses, anti-martingale, journal."""

from datetime import datetime, timedelta

from trade_mind.brokers.base import DryRunBrokerWrapper, MockBroker
from trade_mind.config import TradeMindConfig
from trade_mind.coordinator import DisciplineCoordinator
from trade_mind.models import NormalizedPosition


def _psych_coord(tmp_path, broker, now: datetime) -> DisciplineCoordinator:
    cfg = TradeMindConfig()
    cfg.broker.dry_run = False
    cfg.storage.state_dir = str(tmp_path / "state")
    cfg.storage.logs_dir = str(tmp_path / "logs")
    cfg.psychology.cool_off_minutes = 5
    cfg.psychology.max_consecutive_losses = 2
    cfg.psychology.extended_cool_off_minutes = 30
    cfg.psychology.lock_day_after_consecutive_losses = 3
    cfg.psychology.max_trades_per_day = 5
    cfg.psychology.max_trades_per_hour = 3
    cfg.psychology.block_martingale_after_loss = True
    cfg.psychology.max_size_multiplier_after_loss = 1.25
    cfg.psychology.profit_lock.enabled = True
    cfg.psychology.profit_lock.trigger_rs = 6000.0
    cfg.psychology.profit_lock.retain_pct = 60.0
    return DisciplineCoordinator(cfg, broker=broker, now=now)


def test_trailing_profit_lock_protects_green_day(tmp_path):
    t0 = datetime(2026, 12, 5, 10, 0, 0)
    broker = MockBroker()
    broker.positions = [
        NormalizedPosition("NIFTY26D0525900CE", "NFO", "NRML", 65, 8000.0, 0.0, 8000.0, last_price=240.0)
    ]
    dc = _psych_coord(tmp_path, broker, t0)
    dc.reconcile_broker(now=t0)
    assert dc.state.peak_day_pnl == 8000.0
    assert dc.state.profit_lock_floor == 4800.0
    assert not dc.state.kill_switch_triggered

    # Drawback from ₹8,000 to ₹4,700 breaches 60% floor (₹4,800) -> force-closes & locks day
    broker.positions[0].pnl = 4700.0
    broker.positions[0].unrealized = 4700.0
    broker.positions[0].last_price = 189.0
    dc.reconcile_broker(now=t0 + timedelta(minutes=10))
    assert dc.state.kill_switch_triggered
    assert "PROFIT_LOCK_FLOOR" in dc.state.kill_switch_reason
    assert any("NIFTY26D0525900CE:SELL:65" in c for c in broker.closed_calls)


def test_consecutive_losses_extended_cooloff_and_anti_martingale(tmp_path):
    t0 = datetime(2026, 12, 5, 10, 0, 0)
    broker = MockBroker(available_cash=100000.0)
    dc = _psych_coord(tmp_path, broker, t0)

    # Loss 1 with ₹10,000 capital
    ok, _, _ = dc.try_acquire_algo_entry("S1", "SYM1", 50, 200.0, now=t0)
    assert ok
    dc.record_algo_exit("S1", "SYM1", "SL", -1000.0, now=t0 + timedelta(minutes=5))
    assert dc.state.consecutive_losses == 1

    # Immediate upsize to ₹15,000 (> 1.25x ₹10,000) after a loss is blocked by Anti-Martingale
    ok_mart, _, reason_mart = dc.try_acquire_algo_entry("S1", "SYM1", 75, 200.0, now=t0 + timedelta(minutes=15))
    assert not ok_mart and "ANTI_MARTINGALE_BLOCK" in reason_mart

    # Loss 2 with ₹10,000 triggers 30m extended cool-off
    ok2, _, _ = dc.try_acquire_algo_entry("S1", "SYM2", 50, 200.0, now=t0 + timedelta(minutes=16))
    assert ok2
    exit2 = t0 + timedelta(minutes=20)
    dc.record_algo_exit("S1", "SYM2", "SL", -1000.0, now=exit2)
    assert dc.state.consecutive_losses == 2

    ok_ext, _, reason_ext = dc.try_acquire_algo_entry("S1", "SYM3", 50, 180.0, now=exit2 + timedelta(minutes=15))
    assert not ok_ext and "COOL_OFF_ACTIVE" in reason_ext

    # Loss 3 triggers full day lock even though Day PnL (-3000) > -5000 limit
    entry3 = exit2 + timedelta(minutes=31)
    ok3, _, _ = dc.try_acquire_algo_entry("S1", "SYM3", 50, 180.0, now=entry3)
    assert ok3
    dc.record_algo_exit("S1", "SYM3", "SL", -1000.0, now=entry3 + timedelta(minutes=5))
    assert dc.state.kill_switch_triggered
    assert "CONSECUTIVE_LOSS_LOCK" in dc.state.kill_switch_reason


def test_schedule_manual_unlock_and_dry_run_wrapper(tmp_path):
    t_early = datetime(2026, 12, 5, 9, 16, 0)
    inner = MockBroker()
    logs = []
    dry = DryRunBrokerWrapper(inner, on_action=logs.append)
    cfg = TradeMindConfig()
    cfg.broker.dry_run = True
    cfg.storage.state_dir = str(tmp_path / "state")
    cfg.storage.logs_dir = str(tmp_path / "logs")
    cfg.schedule.enforce_schedule = True
    cfg.schedule.allow_new_entries_start = "09:20"
    cfg.psychology.require_manual_unlock = True

    dc = DisciplineCoordinator(cfg, broker=dry, now=t_early)
    ok_early, _, r_early = dc.try_acquire_algo_entry("S1", "SYM", 10, 100.0, now=t_early)
    assert not ok_early and "BEFORE_MARKET_WINDOW" in r_early

    # Manual trade during schedule without unlock gets dry-run bounced without mutating inner broker
    t_live = datetime(2026, 12, 5, 10, 0, 0)
    inner.positions.append(NormalizedPosition("NIFTYCE", "NFO", "NRML", 65, -100.0, 0.0, -100.0, last_price=120.0))
    dc.reconcile_broker(now=t_live)
    assert len(inner.closed_calls) == 0
    assert any("Would close NIFTYCE" in m for m in logs)

    # After unlocking and summarizing journal
    dc.unlock_manual_window(minutes=5, note="ORB setup", now=t_live)
    summary = dc.journal.summarize(days=1, ref_date=t_live.date())
    assert summary["blocked_entries"] >= 1
    assert summary["discipline_score_pct"] < 100.0
