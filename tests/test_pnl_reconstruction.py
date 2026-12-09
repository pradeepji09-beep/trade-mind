"""Tests for chronological open-leg entry reconstruction across partial/flip fills."""

from datetime import datetime, timedelta

from trade_mind.models import NormalizedOrder
from trade_mind.pnl import compute_open_leg_entry


def test_open_leg_entry_resets_across_flat_and_flips():
    t0 = datetime(2026, 12, 5, 9, 30, 0)
    sym = "NIFTY26D0525800CE"
    orders = [
        # Closed Round-Trip 1 (+₹3,250 realized profit; must NOT dilute trade 2 SL)
        NormalizedOrder("1", sym, "NFO", "COMPLETE", "BUY", 65, 65, 100.0, timestamp=t0),
        NormalizedOrder("2", sym, "NFO", "COMPLETE", "SELL", 65, 65, 150.0, timestamp=t0 + timedelta(minutes=10)),
        # Open Leg 2: BUY 65 @ 200, then BUY 65 @ 220 -> average 210
        NormalizedOrder("3", sym, "NFO", "COMPLETE", "BUY", 65, 65, 200.0, timestamp=t0 + timedelta(minutes=25)),
        NormalizedOrder("4", sym, "NFO", "COMPLETE", "BUY", 65, 65, 220.0, timestamp=t0 + timedelta(minutes=28)),
    ]
    avg, ok = compute_open_leg_entry(orders, sym, net_qty=130)
    assert ok and avg == 210.0

    # Partial exit keeps same weighted average entry 210
    orders.append(NormalizedOrder("5", sym, "NFO", "COMPLETE", "SELL", 65, 65, 240.0, timestamp=t0 + timedelta(minutes=30)))
    avg_part, ok_part = compute_open_leg_entry(orders, sym, net_qty=65)
    assert ok_part and avg_part == 210.0

    # Flip across zero (-130 => net -65 short opened at latest fill 250)
    orders.append(NormalizedOrder("6", sym, "NFO", "COMPLETE", "SELL", 130, 130, 250.0, timestamp=t0 + timedelta(minutes=32)))
    avg_flip, ok_flip = compute_open_leg_entry(orders, sym, net_qty=-65)
    assert ok_flip and avg_flip == 250.0
