"""Tests for international currency formatting, fractional qty guards, and global config aliases."""

from datetime import datetime
import sys
import types

from trade_mind.brokers import create_broker
from trade_mind.brokers.base import MockBroker
from trade_mind.cli import _format_status, build_parser
from trade_mind.config import BrokerConfig, TradeMindConfig, load_config
from trade_mind.coordinator import DisciplineCoordinator
from trade_mind.models import NormalizedPosition


def test_load_us_config_aliases_and_currency():
    cfg = load_config("config.us.yaml.example")
    assert cfg.broker.provider == "alpaca"
    assert cfg.risk.currency_symbol == "$"
    assert cfg.risk.max_capital_per_trade_rs == 2000.0
    assert cfg.risk.max_loss_per_trade_rs == 200.0
    assert cfg.risk.max_loss_per_day_rs == 500.0
    assert cfg.psychology.profit_lock.trigger_rs == 600.0


def test_usd_formatting_and_fractional_crypto_sl_exit(tmp_path):
    sent_alerts: list[str] = []
    cfg = TradeMindConfig()
    cfg.broker.provider = "ccxt"
    cfg.broker.dry_run = False
    cfg.risk.currency_symbol = "$"
    cfg.risk.max_capital_per_trade_rs = 25000.0
    cfg.risk.max_loss_per_trade_rs = 200.0
    cfg.risk.max_loss_per_day_rs = 500.0
    cfg.storage.state_dir = str(tmp_path / "state")
    cfg.storage.logs_dir = str(tmp_path / "logs")

    broker = MockBroker(available_cash=5000.0)
    broker.positions.append(
        NormalizedPosition(
            symbol="BTC/USDT:USDT",
            exchange="BYBIT",
            product="SWAP",
            quantity=0.25,
            pnl=-250.0,
            realized=0.0,
            unrealized=-250.0,
            last_price=95000.0,
            segment="CRYPTO",
        )
    )

    coord = DisciplineCoordinator(cfg, broker=broker, now=datetime(2026, 12, 11, 10, 0))
    coord.alerts.send = lambda msg: sent_alerts.append(msg)  # type: ignore[method-assign]
    coord.reconcile_broker(now=datetime(2026, 12, 11, 10, 0, 5))

    assert len(broker.closed_calls) == 1
    assert broker.closed_calls[0] == "BYBIT:SWAP:BTC/USDT:USDT:SELL:0.25"
    assert any("$" in msg and "₹" not in msg for msg in sent_alerts)

    status_txt = _format_status(coord)
    assert "$" in status_txt and "₹" not in status_txt


def test_create_broker_routes_alpaca_and_ccxt(monkeypatch):
    class _FakeAlpacaSDK:
        def __init__(self, api_key, secret_key, paper=True):
            self.args = (api_key, secret_key, paper)

    mod_alpaca = types.ModuleType("alpaca")
    mod_tr = types.ModuleType("alpaca.trading")
    mod_tc = types.ModuleType("alpaca.trading.client")
    mod_tc.TradingClient = _FakeAlpacaSDK
    monkeypatch.setitem(sys.modules, "alpaca", mod_alpaca)
    monkeypatch.setitem(sys.modules, "alpaca.trading", mod_tr)
    monkeypatch.setitem(sys.modules, "alpaca.trading.client", mod_tc)

    class _FakeExchange:
        def __init__(self, params):
            self.params = params
            self.sandbox = False

        def set_sandbox_mode(self, enabled):
            self.sandbox = enabled

    mod_ccxt = types.ModuleType("ccxt")
    mod_ccxt.bybit = _FakeExchange
    monkeypatch.setitem(sys.modules, "ccxt", mod_ccxt)

    b_alp = create_broker(BrokerConfig(provider="alpaca", dry_run=False, alpaca={"api_key": "k", "secret_key": "s", "paper": True}))
    assert b_alp.client.args == ("k", "s", True)

    b_ccxt = create_broker(BrokerConfig(provider="ccxt", dry_run=False, ccxt={"exchange_id": "bybit", "api_key": "k", "secret": "s", "sandbox": True}))
    assert b_ccxt.exchange.sandbox is True

    parser = build_parser()
    ns = parser.parse_args(["run", "--broker", "alpaca", "--once"])
    assert ns.broker == "alpaca" and ns.once is True
