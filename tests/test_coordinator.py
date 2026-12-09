"""Core coordinator tests ported from discipline_test.go + edge cases."""

from datetime import datetime, timedelta

from trade_mind.brokers.base import MockBroker
from trade_mind.config import TradeMindConfig
from trade_mind.coordinator import DisciplineCoordinator
from trade_mind.models import NormalizedOrder, NormalizedPosition


def _make_coord(tmp_path, broker: MockBroker, now: datetime) -> DisciplineCoordinator:
    cfg = TradeMindConfig()
    cfg.broker.dry_run = False
    cfg.storage.state_dir = str(tmp_path / "state")
    cfg.storage.logs_dir = str(tmp_path / "logs")
    # Isolate core discipline.go rules in test_coordinator; psychology additions are tested in test_psychology_rules
    cfg.psychology.max_consecutive_losses = 0
    cfg.psychology.lock_day_after_consecutive_losses = 0
    cfg.psychology.max_trades_per_hour = 0
    cfg.psychology.max_trades_per_day = 0
    cfg.psychology.block_martingale_after_loss = False
    return DisciplineCoordinator(cfg, broker=broker, now=now)


def test_algo_capital_cooloff_and_daily_kill_switch(tmp_path):
    day = datetime(2026, 12, 1, 11, 15, 0)
    broker = MockBroker(available_cash=20000.0)
    dc = _make_coord(tmp_path, broker, day)

    # 1. Reject cost > ₹20,000
    ok, _, reason = dc.try_acquire_algo_entry("ADX_MOM", "NIFTY26D0124000CE", 65, 350.0, now=day)
    assert not ok
    assert "EXCEEDS_MAX_CAPITAL" in reason

    # 2. Approve Trade 1 (cost ₹13,000 <= ₹20,000), check single-slot concurrency lock
    ok, eff_sl, _ = dc.try_acquire_algo_entry("ADX_MOM", "NIFTY26D0124000CE", 65, 200.0, now=day)
    assert ok and eff_sl == 2000.0

    ok2, _, reason2 = dc.try_acquire_algo_entry("OTHER", "SENSEX_CE", 20, 300.0, now=day + timedelta(minutes=1))
    assert not ok2 and "ALGO_SLOT_OCCUPIED" in reason2

    # 3. Entry failure releases slot cleanly without triggering cool-off
    dc.release_algo_entry_failure("ADX_MOM")
    ok_retry, _, _ = dc.try_acquire_algo_entry("ADX_MOM", "NIFTY26D0124000CE", 65, 200.0, now=day + timedelta(minutes=2))
    assert ok_retry

    # 4. Close Trade 1 with -₹2,000 loss -> 10m cool-off blocks T+9m, allows T+10m
    exit1 = day + timedelta(minutes=5)
    dc.record_algo_exit("ADX_MOM", "NIFTY26D0124000CE", "SL_2K", -2000.0, apply_pnl=True, now=exit1)

    ok_cool, _, reason_cool = dc.try_acquire_algo_entry("ADX_MOM", "NIFTY26D0124000CE", 65, 180.0, now=exit1 + timedelta(minutes=9))
    assert not ok_cool and "COOL_OFF_ACTIVE" in reason_cool

    entry2 = exit1 + timedelta(minutes=10)
    ok_t2, eff_sl2, _ = dc.try_acquire_algo_entry("ADX_MOM", "NIFTY26D0124100PE", 65, 180.0, now=entry2)
    assert ok_t2 and eff_sl2 == 2000.0

    # Loss 2 (-₹2,000 => cumulative -₹4,000), remaining daily budget = ₹1,000
    exit2 = entry2 + timedelta(minutes=4)
    dc.record_algo_exit("ADX_MOM", "NIFTY26D0124100PE", "SL_2K", -2000.0, apply_pnl=True, now=exit2)

    entry3 = exit2 + timedelta(minutes=10)
    ok_t3, eff_sl3, _ = dc.try_acquire_algo_entry("ADX_MOM", "NIFTY26D0124200CE", 65, 180.0, now=entry3)
    assert ok_t3 and eff_sl3 == 1000.0  # tightly capped at remaining budget

    # Loss 3 (-₹1,000 => Day PnL -₹5,000) triggers Kill Switch
    exit3 = entry3 + timedelta(minutes=3)
    dc.record_algo_exit("ADX_MOM", "NIFTY26D0124200CE", "DAILY_KILL", -1000.0, apply_pnl=True, now=exit3)
    assert dc.state.kill_switch_triggered

    ok_kill, _, reason_kill = dc.try_acquire_algo_entry("ADX_MOM", "NIFTY26D0124200CE", 65, 180.0, now=exit3 + timedelta(minutes=20))
    assert not ok_kill and "KILL_SWITCH" in reason_kill


def test_manual_supervision_sl_cooloff_bouncer_and_overnight_exclusion(tmp_path):
    now = datetime(2026, 12, 2, 10, 0, 0)
    broker = MockBroker(available_cash=50000.0)
    # Untouched overnight holding with big loss must NOT trigger intraday kill switch or closeout
    broker.positions = [
        NormalizedPosition(
            symbol="RELIANCE",
            exchange="NSE",
            product="CNC",
            quantity=10,
            pnl=-12000.0,
            realized=0.0,
            unrealized=-12000.0,
            last_price=1200.0,
            overnight_quantity=10,
            day_buy_quantity=0,
            day_sell_quantity=0,
        ),
        NormalizedPosition(
            symbol="NIFTY26D0225500CE",
            exchange="NFO",
            product="NRML",
            quantity=65,
            pnl=-400.0,
            realized=0.0,
            unrealized=-400.0,
            last_price=150.0,
        ),
    ]
    dc = _make_coord(tmp_path, broker, now)
    dc.reconcile_broker(now=now)

    assert not dc.state.kill_switch_triggered
    assert "RELIANCE" not in dc.state.supervised_manual
    assert "NIFTY26D0225500CE" in dc.state.supervised_manual

    # Price drop causes -₹2,350 loss -> on_tick auto squares off manual position and starts 10m cool-off
    dc.on_tick("NIFTY26D0225500CE", ltp=120.0, now=now + timedelta(seconds=10))
    assert any("NIFTY26D0225500CE:SELL:65" in c for c in broker.closed_calls)
    assert "NIFTY26D0225500CE" not in dc.state.supervised_manual

    # During cool-off, placing a new manual position + pending limit order gets bounced immediately
    broker.positions.append(
        NormalizedPosition(
            symbol="NIFTY26D0225600PE",
            exchange="NFO",
            product="NRML",
            quantity=65,
            pnl=-100.0,
            realized=0.0,
            unrealized=-100.0,
            last_price=140.0,
        )
    )
    broker.orders.append(
        NormalizedOrder(
            order_id="ORD_999",
            symbol="NIFTY26D0225700CE",
            exchange="NFO",
            status="OPEN",
            transaction_type="BUY",
            quantity=65,
            filled_quantity=0,
            average_price=0.0,
        )
    )
    dc.reconcile_broker(now=now + timedelta(minutes=2))
    assert "ORD_999" in broker.cancelled_ids
    assert any("NIFTY26D0225600PE:SELL:65" in c for c in broker.closed_calls)
    # Untouched overnight RELIANCE remains intact
    assert not any("RELIANCE" in c for c in broker.closed_calls)


def test_excess_manual_quantity_on_algo_position_trimmed(tmp_path):
    now = datetime(2026, 12, 3, 10, 30, 0)
    broker = MockBroker()
    broker.positions = [
        NormalizedPosition(
            symbol="NIFTY26D0325800CE",
            exchange="NFO",
            product="NRML",
            quantity=195,  # Algo owns 65, user manually added 130 extra
            pnl=300.0,
            realized=0.0,
            unrealized=300.0,
            last_price=160.0,
        )
    ]
    dc = _make_coord(tmp_path, broker, now)
    dc.state.active_algo_slot = "MOM"
    dc.state.active_algo_symbol = "NIFTY26D0325800CE"

    dc.reconcile_broker(algo_quantities={"NIFTY26D0325800CE": 65}, now=now)
    assert any("NIFTY26D0325800CE:SELL:130" in c for c in broker.closed_calls)


def test_warmup_restores_pnl_cooloff_across_restart(tmp_path):
    t_exit = datetime(2026, 12, 4, 11, 20, 0)
    broker = MockBroker()
    broker.positions = [
        NormalizedPosition(
            symbol="NIFTY26D0425800PE",
            exchange="NFO",
            product="NRML",
            quantity=0,
            pnl=-5200.0,
            realized=-5200.0,
            unrealized=0.0,
            day_buy_quantity=65,
            day_sell_quantity=65,
        )
    ]
    broker.orders = [
        NormalizedOrder(
            order_id="O1",
            symbol="NIFTY26D0425800PE",
            exchange="NFO",
            status="COMPLETE",
            transaction_type="SELL",
            quantity=65,
            filled_quantity=65,
            average_price=120.0,
            timestamp=t_exit,
        )
    ]
    dc = _make_coord(tmp_path, broker, t_exit + timedelta(minutes=3))
    dc.warmup_from_broker(now=t_exit + timedelta(minutes=3))

    assert dc.state.kill_switch_triggered
    assert dc.state.last_known_day_pnl == -5200.0
    assert dc.state.cool_off_until == (t_exit + timedelta(minutes=10)).isoformat()
