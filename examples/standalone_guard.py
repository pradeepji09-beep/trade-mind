"""Example: Run trade-mind purely as a standalone guardian for manual trading."""

import time

from trade_mind import DisciplineCoordinator, load_config
from trade_mind.brokers import create_broker


def main() -> None:
    cfg = load_config("config.yaml")
    broker = create_broker(cfg.broker, dry_run_logger=print)
    mind = DisciplineCoordinator(cfg, broker=broker)
    mind.warmup_from_broker()

    print(f"Monitoring {cfg.broker.provider} (dry_run={cfg.broker.dry_run})... Press Ctrl+C to stop.")
    while True:
        mind.reconcile_broker()
        time.sleep(cfg.broker.poll_interval_sec)


if __name__ == "__main__":
    main()
