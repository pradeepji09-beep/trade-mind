"""Configuration dataclasses and YAML + environment loader for trade-mind."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
import re
from typing import Any

import yaml

_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _expand_env_vars(value: Any) -> Any:
    """Recursively expands ${VAR} placeholders from OS environment variables."""
    if isinstance(value, str):
        return _ENV_PATTERN.sub(lambda m: os.getenv(m.group(1), ""), value)
    if isinstance(value, list):
        return [_expand_env_vars(item) for item in value]
    if isinstance(value, dict):
        return {k: _expand_env_vars(v) for k, v in value.items()}
    return value


def _load_dotenv_if_present(config_path: str | None = None) -> None:
    """Loads adjacent or CWD .env key=value pairs without requiring python-dotenv."""
    candidates = [".env"]
    if config_path:
        candidates.insert(0, os.path.join(os.path.dirname(os.path.abspath(config_path)), ".env"))
    for path in candidates:
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, val = line.split("=", 1)
                    key = key.strip()
                    val = val.strip().strip('"').strip("'")
                    if key and key not in os.environ:
                        os.environ[key] = val
        except OSError:
            pass


@dataclass
class BrokerConfig:
    """Broker provider selection, execution safety flags, and credentials."""

    provider: str = "mock"  # kite | groww | fyers | dhan | alpaca | ccxt | mock
    dry_run: bool = True
    poll_interval_sec: float = 2.0
    enable_tick_sl: bool = True
    algo_order_tag: str = "TM_ALGO"
    kite: dict[str, Any] = field(default_factory=dict)
    groww: dict[str, Any] = field(default_factory=dict)
    fyers: dict[str, Any] = field(default_factory=dict)
    dhan: dict[str, Any] = field(default_factory=dict)
    alpaca: dict[str, Any] = field(default_factory=dict)
    ccxt: dict[str, Any] = field(default_factory=dict)


@dataclass
class RiskConfig:
    """Hard portfolio and per-trade capital/loss rules."""

    currency_symbol: str = "₹"
    max_capital_per_trade_rs: float = 20000.0
    max_loss_per_trade_rs: float = 2000.0
    max_loss_per_day_rs: float = 5000.0
    min_remaining_budget_rs: float = 500.0
    enforce_bouncer: bool = True
    ignore_untouched_overnight: bool = True


@dataclass
class ProfitLockConfig:
    """Trailing intraday high-water-mark profit protection."""

    enabled: bool = True
    trigger_rs: float = 6000.0
    retain_pct: float = 60.0


@dataclass
class PsychologyConfig:
    """Behavioral guardrails against tilt, overtrading, and revenge sizing."""

    cool_off_minutes: int = 10
    max_trades_per_day: int = 6
    max_trades_per_hour: int = 2
    max_consecutive_losses: int = 2
    extended_cool_off_minutes: int = 30
    lock_day_after_consecutive_losses: int = 3
    block_martingale_after_loss: bool = True
    max_size_multiplier_after_loss: float = 1.25
    require_manual_unlock: bool = False
    profit_lock: ProfitLockConfig = field(default_factory=ProfitLockConfig)


@dataclass
class ScheduleConfig:
    """Intraday session time boundaries."""

    timezone: str = "Asia/Kolkata"
    allow_new_entries_start: str = "09:20"
    allow_new_entries_end: str = "15:05"
    auto_flatten_intraday_at: str = "15:20"
    enforce_schedule: bool = False


@dataclass
class TelegramConfig:
    """Telegram alerts and interactive bot commands."""

    enabled: bool = False
    bot_token: str = ""
    chat_id: str = ""
    ask_post_trade_journal_tag: bool = True
    allow_bot_commands: bool = False


@dataclass
class StorageConfig:
    """Paths for persistent daily state and discipline audit logs."""

    state_dir: str = "./state"
    logs_dir: str = "./logs"


@dataclass
class TradeMindConfig:
    """Top-level configuration container for trade-mind."""

    broker: BrokerConfig = field(default_factory=BrokerConfig)
    risk: RiskConfig = field(default_factory=RiskConfig)
    psychology: PsychologyConfig = field(default_factory=PsychologyConfig)
    schedule: ScheduleConfig = field(default_factory=ScheduleConfig)
    telegram: TelegramConfig = field(default_factory=TelegramConfig)
    storage: StorageConfig = field(default_factory=StorageConfig)


def _merge_dataclass(cls: type[Any], data: dict[str, Any] | None) -> Any:
    """Constructs dataclass instance cleanly using recognized keys only."""
    if not data:
        return cls()
    valid = {f: data[f] for f in cls.__dataclass_fields__ if f in data}
    return cls(**valid)


def load_config(path: str | None = None) -> TradeMindConfig:
    """Loads TradeMindConfig from a YAML file with ${ENV} expansion."""
    _load_dotenv_if_present(path)
    if not path:
        return TradeMindConfig()

    with open(path, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}

    expanded = _expand_env_vars(raw)
    psych_raw = dict(expanded.get("psychology") or {})
    profit_lock_raw = psych_raw.pop("profit_lock", None)
    if isinstance(profit_lock_raw, dict):
        if "trigger" in profit_lock_raw and "trigger_rs" not in profit_lock_raw:
            profit_lock_raw["trigger_rs"] = profit_lock_raw["trigger"]

    risk_raw = dict(expanded.get("risk") or {})
    for alias, canon in (
        ("max_capital_per_trade", "max_capital_per_trade_rs"),
        ("max_loss_per_trade", "max_loss_per_trade_rs"),
        ("max_loss_per_day", "max_loss_per_day_rs"),
        ("min_remaining_budget", "min_remaining_budget_rs"),
    ):
        if alias in risk_raw and canon not in risk_raw:
            risk_raw[canon] = risk_raw[alias]

    psych_cfg = _merge_dataclass(PsychologyConfig, psych_raw)
    if isinstance(profit_lock_raw, dict):
        psych_cfg.profit_lock = _merge_dataclass(ProfitLockConfig, profit_lock_raw)

    cfg = TradeMindConfig(
        broker=_merge_dataclass(BrokerConfig, expanded.get("broker")),
        risk=_merge_dataclass(RiskConfig, risk_raw),
        psychology=psych_cfg,
        schedule=_merge_dataclass(ScheduleConfig, expanded.get("schedule")),
        telegram=_merge_dataclass(TelegramConfig, expanded.get("telegram")),
        storage=_merge_dataclass(StorageConfig, expanded.get("storage")),
    )
    return cfg
