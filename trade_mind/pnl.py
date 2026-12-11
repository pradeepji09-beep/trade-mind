"""Intraday PnL, untouched-overnight filtering, and open-leg fill entry reconstruction."""

from __future__ import annotations

from datetime import datetime
from typing import Iterable

from trade_mind.models import NormalizedOrder, NormalizedPosition


def is_untouched_overnight(pos: NormalizedPosition) -> bool:
    """Returns True for positional holdings untouched during the current session."""
    return (
        pos.overnight_quantity != 0
        and pos.day_buy_quantity == 0
        and pos.day_sell_quantity == 0
    )


def compute_intraday_pnl(
    positions: Iterable[NormalizedPosition],
    ignore_untouched_overnight: bool = True,
) -> float:
    """Sums realized + unrealized session PnL across active intraday positions."""
    total = 0.0
    for pos in positions:
        if ignore_untouched_overnight and is_untouched_overnight(pos):
            continue
        total += float(pos.pnl)
    return total


def close_side_and_qty(signed_qty: int | float) -> tuple[str, int | float]:
    """Returns the opposing order side and positive quantity to flatten signed_qty."""
    abs_q = abs(float(signed_qty))
    qty: int | float = int(abs_q) if abs_q.is_integer() else round(abs_q, 8)
    if signed_qty < 0:
        return "BUY", qty
    return "SELL", qty


def compute_open_leg_entry(
    orders: Iterable[NormalizedOrder],
    symbol: str,
    net_qty: int | float,
) -> tuple[float, bool]:
    """
    Reconstructs the weighted average entry price of the currently open position
    by walking today's COMPLETE fills chronologically and resetting at flat (0).
    """
    if abs(float(net_qty)) <= 1e-9:
        return 0.0, False

    fills: list[tuple[datetime, int, float, float]] = []
    for idx, order in enumerate(orders):
        if (
            order.symbol != symbol
            or str(order.status).upper() not in ("COMPLETE", "TRADED", "FILLED")
            or float(order.filled_quantity) <= 0
            or order.average_price <= 0
        ):
            continue
        signed_q = float(order.filled_quantity)
        if str(order.transaction_type).upper() in ("SELL", "-1"):
            signed_q = -signed_q
        ts = order.timestamp or datetime.min
        fills.append((ts, idx, signed_q, float(order.average_price)))

    if not fills:
        return 0.0, False

    fills.sort(key=lambda item: (item[0], item[1]))

    pos_qty = 0.0
    avg_px = 0.0
    for _, _, fill_qty, fill_px in fills:
        if abs(pos_qty) <= 1e-9:
            pos_qty = fill_qty
            avg_px = fill_px
            continue

        # Adding to existing same-direction position -> weighted average
        if (pos_qty > 0 and fill_qty > 0) or (pos_qty < 0 and fill_qty < 0):
            total_abs = abs(pos_qty + fill_qty)
            avg_px = (abs(pos_qty) * avg_px + abs(fill_qty) * fill_px) / float(total_abs)
            pos_qty += fill_qty
            continue

        new_qty = pos_qty + fill_qty
        if abs(new_qty) <= 1e-9:
            pos_qty = 0.0
            avg_px = 0.0
        elif (pos_qty > 0 and new_qty < 0) or (pos_qty < 0 and new_qty > 0):
            # Position flipped across zero -> remainder opened at latest fill price
            pos_qty = new_qty
            avg_px = fill_px
        else:
            # Partial reduction -> entry average remains unchanged
            pos_qty = new_qty

    if abs(pos_qty - float(net_qty)) > 1e-6 or avg_px <= 0:
        return 0.0, False
    return avg_px, True
