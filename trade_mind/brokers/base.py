"""Broker abstraction interface and deterministic MockBroker for testing & dry runs."""

from __future__ import annotations

from abc import ABC, abstractmethod
import threading
from typing import Callable

from trade_mind.models import NormalizedOrder, NormalizedPosition


class BrokerAdapter(ABC):
    """Abstract interface normalized across Kite, Groww, Fyers, Dhan, Alpaca, CCXT, and Mock brokers."""

    @abstractmethod
    def get_positions(self) -> list[NormalizedPosition]:
        """Returns all net positions across relevant segments."""

    @abstractmethod
    def get_orders(self) -> list[NormalizedOrder]:
        """Returns today's orderbook."""

    @abstractmethod
    def cancel_order(self, order: NormalizedOrder) -> None:
        """Cancels an open or pending trigger order."""

    @abstractmethod
    def close_position(
        self,
        pos: NormalizedPosition,
        qty: int | float,
        side: str,
        price: float,
    ) -> str:
        """Places an offsetting exit order for `qty` contracts/shares and returns order ID."""

    @abstractmethod
    def get_available_cash(self) -> float:
        """Returns available margin/cash in the account's quote currency."""

    def subscribe_ticks(
        self,
        symbols: list[str],
        on_tick: Callable[[str, float], None],
    ) -> None:
        """Optional WebSocket/quote hook for sub-second manual SL tracking."""
        return None


class DryRunBrokerWrapper(BrokerAdapter):
    """Wraps any read-capable BrokerAdapter to block real cancels/exits while logging actions."""

    def __init__(self, inner: BrokerAdapter, on_action: Callable[[str], None] | None = None) -> None:
        self.inner = inner
        self.on_action = on_action

    def get_positions(self) -> list[NormalizedPosition]:
        return self.inner.get_positions()

    def get_orders(self) -> list[NormalizedOrder]:
        return self.inner.get_orders()

    def cancel_order(self, order: NormalizedOrder) -> None:
        if self.on_action:
            self.on_action(f"[DRY-RUN] Would cancel order {order.order_id} ({order.symbol})")

    def close_position(
        self,
        pos: NormalizedPosition,
        qty: int | float,
        side: str,
        price: float,
    ) -> str:
        if self.on_action:
            self.on_action(f"[DRY-RUN] Would close {pos.symbol}: {side} {qty} @ ~{price:.2f}")
        return f"DRYRUN_{pos.symbol}_{qty}"

    def get_available_cash(self) -> float:
        return self.inner.get_available_cash()

    def subscribe_ticks(
        self,
        symbols: list[str],
        on_tick: Callable[[str, float], None],
    ) -> None:
        self.inner.subscribe_ticks(symbols, on_tick)


class MockBroker(BrokerAdapter):
    """Thread-safe in-memory broker mock mirroring real broker order/position mutations."""

    def __init__(self, available_cash: float = 50000.0) -> None:
        self._lock = threading.Lock()
        self.positions: list[NormalizedPosition] = []
        self.orders: list[NormalizedOrder] = []
        self.available_cash = available_cash
        self.closed_calls: list[str] = []
        self.cancelled_ids: list[str] = []
        self.subscribed_symbols: list[str] = []

    def get_positions(self) -> list[NormalizedPosition]:
        with self._lock:
            return [NormalizedPosition(**vars(p)) for p in self.positions]

    def get_orders(self) -> list[NormalizedOrder]:
        with self._lock:
            return [NormalizedOrder(**vars(o)) for o in self.orders]

    def cancel_order(self, order: NormalizedOrder) -> None:
        with self._lock:
            self.cancelled_ids.append(order.order_id)
            for o in self.orders:
                if o.order_id == order.order_id:
                    o.status = "CANCELLED"

    def close_position(
        self,
        pos: NormalizedPosition,
        qty: int | float,
        side: str,
        price: float,
    ) -> str:
        with self._lock:
            self.closed_calls.append(f"{pos.exchange}:{pos.product}:{pos.symbol}:{side}:{qty}")
            for p in self.positions:
                if p.symbol == pos.symbol:
                    if side.upper() == "SELL":
                        p.quantity -= qty
                    else:
                        p.quantity += qty
            return f"MOCK_CLOSE_{pos.symbol}_{qty}"

    def get_available_cash(self) -> float:
        with self._lock:
            return self.available_cash

    def subscribe_ticks(
        self,
        symbols: list[str],
        on_tick: Callable[[str, float], None],
    ) -> None:
        with self._lock:
            for sym in symbols:
                if sym not in self.subscribed_symbols:
                    self.subscribed_symbols.append(sym)
