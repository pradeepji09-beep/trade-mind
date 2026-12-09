"""Example: Wrap an automated Python strategy with trade-mind gates."""

from datetime import datetime

from trade_mind import DisciplineCoordinator, TradeMindConfig
from trade_mind.brokers.base import MockBroker


def main() -> None:
    cfg = TradeMindConfig()
    cfg.risk.max_capital_per_trade_rs = 20000
    cfg.risk.max_loss_per_trade_rs = 2000
    cfg.risk.max_loss_per_day_rs = 5000

    broker = MockBroker(available_cash=50000.0)
    mind = DisciplineCoordinator(cfg, broker=broker, now=datetime(2026, 12, 9, 10, 15))

    ok, eff_sl, reason = mind.try_acquire_algo_entry(
        strategy="VWAP_RECLAIM",
        symbol="NIFTY26D1525800CE",
        qty=65,
        price=210.0,
        now=datetime(2026, 12, 9, 10, 15),
    )
    print(f"Entry decision: ok={ok}, eff_sl=₹{eff_sl:.0f}, reason={reason}")
    if ok:
        mind.record_algo_exit(
            strategy="VWAP_RECLAIM",
            symbol="NIFTY26D1525800CE",
            reason="TARGET_HIT",
            realized_pnl=3250.0,
            now=datetime(2026, 12, 9, 10, 35),
        )


if __name__ == "__main__":
    main()
