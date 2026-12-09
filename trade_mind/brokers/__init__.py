"""Broker factory supporting Zerodha Kite, Groww, Fyers, and Mock adapters."""

from __future__ import annotations

from typing import Any

from trade_mind.brokers.base import BrokerAdapter, DryRunBrokerWrapper, MockBroker
from trade_mind.config import BrokerConfig


def create_broker(
    cfg: BrokerConfig,
    dry_run_logger: Any = None,
) -> BrokerAdapter:
    """Instantiates the requested broker adapter, wrapping with DryRun when cfg.dry_run=True."""
    provider = str(cfg.provider or "mock").strip().lower()
    if provider == "mock":
        adapter: BrokerAdapter = MockBroker()
    elif provider == "kite":
        from trade_mind.brokers.kite_adapter import KiteBrokerAdapter

        adapter = KiteBrokerAdapter(
            api_key=str(cfg.kite.get("api_key", "")),
            access_token=str(cfg.kite.get("access_token", "")),
        )
    elif provider == "groww":
        from trade_mind.brokers.groww_adapter import GrowwBrokerAdapter

        adapter = GrowwBrokerAdapter(
            auth_token=str(cfg.groww.get("auth_token", "")),
            segments=list(cfg.groww.get("segments") or ["FNO", "CASH"]),
        )
    elif provider == "fyers":
        from trade_mind.brokers.fyers_adapter import FyersBrokerAdapter

        adapter = FyersBrokerAdapter(
            client_id=str(cfg.fyers.get("client_id", "")),
            access_token=str(cfg.fyers.get("access_token", "")),
        )
    else:
        raise ValueError(f"Unsupported broker provider: {cfg.provider!r}")

    if cfg.dry_run:
        return DryRunBrokerWrapper(adapter, on_action=dry_run_logger)
    return adapter
