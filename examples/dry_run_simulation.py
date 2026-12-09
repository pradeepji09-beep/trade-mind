"""Offline dry-run demo showing manual SL supervision, cool-off bounce, and report."""

from datetime import datetime, timedelta
import tempfile

from trade_mind import DisciplineCoordinator, NormalizedPosition, TradeMindConfig
from trade_mind.brokers.base import MockBroker


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cfg = TradeMindConfig()
        cfg.storage.state_dir = tmp
        cfg.storage.logs_dir = tmp
        broker = MockBroker()
        t0 = datetime(2026, 12, 9, 10, 0, 0)
        mind = DisciplineCoordinator(cfg, broker=broker, now=t0)

        # User opens manual trade -> supervised, then breaches -₹2,000 SL on tick
        broker.positions.append(
            NormalizedPosition(
                symbol="NIFTY26D1525800CE",
                exchange="NFO",
                product="NRML",
                quantity=65,
                pnl=-500.0,
                realized=0.0,
                unrealized=-500.0,
                last_price=190.0,
            )
        )
        mind.reconcile_broker(now=t0)
        mind.on_tick("NIFTY26D1525800CE", ltp=155.0, now=t0 + timedelta(seconds=10))
        print("Closed actions after SL breach:", broker.closed_calls)

        # Impulse revenge trade 2 minutes later during 10m cool-off -> bounced immediately
        broker.positions[0].quantity = 65
        broker.positions[0].pnl = -200.0
        mind.reconcile_broker(now=t0 + timedelta(minutes=2))
        print("Closed actions after cool-off violation:", broker.closed_calls)
        print("Weekly summary:", mind.journal.summarize(days=1, ref_date=t0.date()))


if __name__ == "__main__":
    main()
