"""Command-line interface for running, inspecting, unlocking, and auditing trade-mind."""

from __future__ import annotations

import argparse
from datetime import datetime
import logging
import os
import shutil
import sys
import time

from trade_mind.alerts import AlertDispatcher
from trade_mind.brokers import create_broker
from trade_mind.config import TradeMindConfig, load_config
from trade_mind.coordinator import DisciplineCoordinator
from trade_mind.journal import BehaviorJournal

DEFAULT_CONFIG_TEMPLATE = """# trade-mind configuration (save as config.yaml; keep secrets in .env or gitignored config.yaml)
broker:
  provider: kite          # kite | groww | fyers | dhan | alpaca | ccxt | mock
  dry_run: true           # SAFE DEFAULT: logs cancel/close actions without placing live orders
  poll_interval_sec: 2.0
  enable_tick_sl: true
  algo_order_tag: TM_ALGO
  kite:
    api_key: ${KITE_API_KEY}
    access_token: ${KITE_ACCESS_TOKEN}
  groww:
    auth_token: ${GROWW_AUTH_TOKEN}
    segments: ["FNO", "CASH"]
  fyers:
    client_id: ${FYERS_CLIENT_ID}
    access_token: ${FYERS_ACCESS_TOKEN}
  dhan:
    client_id: ${DHAN_CLIENT_ID}
    access_token: ${DHAN_ACCESS_TOKEN}
  alpaca:
    api_key: ${ALPACA_API_KEY}
    secret_key: ${ALPACA_SECRET_KEY}
    paper: true
  ccxt:
    exchange_id: bybit    # binance | bybit | okx | coinbase | ...
    api_key: ${CCXT_API_KEY}
    secret: ${CCXT_SECRET}
    sandbox: true
    default_type: swap    # swap | future | spot
    quote_currency: USDT

risk:
  currency_symbol: "₹"    # Set "$" for USD/USDT or "₹" for INR
  max_capital_per_trade_rs: 20000
  max_loss_per_trade_rs: 2000
  max_loss_per_day_rs: 5000
  min_remaining_budget_rs: 500
  enforce_bouncer: true
  ignore_untouched_overnight: true

psychology:
  cool_off_minutes: 10
  max_trades_per_day: 6
  max_trades_per_hour: 2
  max_consecutive_losses: 2
  extended_cool_off_minutes: 30
  lock_day_after_consecutive_losses: 3
  block_martingale_after_loss: true
  max_size_multiplier_after_loss: 1.25
  require_manual_unlock: false
  profit_lock:
    enabled: true
    trigger_rs: 6000
    retain_pct: 60

schedule:
  timezone: Asia/Kolkata
  allow_new_entries_start: "09:20"
  allow_new_entries_end: "15:05"
  auto_flatten_intraday_at: "15:20"
  enforce_schedule: false

telegram:
  enabled: false
  bot_token: ${TELEGRAM_BOT_TOKEN}
  chat_id: ${TELEGRAM_CHAT_ID}
  ask_post_trade_journal_tag: true
  allow_bot_commands: false

storage:
  state_dir: ./state
  logs_dir: ./logs
"""

DEFAULT_ENV_TEMPLATE = """# Copy to .env and fill credentials for your chosen broker
KITE_API_KEY=your_kite_api_key
KITE_ACCESS_TOKEN=your_kite_access_token

GROWW_AUTH_TOKEN=your_groww_auth_token

FYERS_CLIENT_ID=your_fyers_client_id
FYERS_ACCESS_TOKEN=your_fyers_access_token

DHAN_CLIENT_ID=your_dhan_client_id
DHAN_ACCESS_TOKEN=your_dhan_access_token

ALPACA_API_KEY=your_alpaca_api_key
ALPACA_SECRET_KEY=your_alpaca_secret_key

CCXT_API_KEY=your_ccxt_api_key
CCXT_SECRET=your_ccxt_secret

TELEGRAM_BOT_TOKEN=your_telegram_bot_token
TELEGRAM_CHAT_ID=your_telegram_chat_id
"""


def _format_status(coord: DisciplineCoordinator) -> str:
    st = coord.state
    now = datetime.now()
    cool_rem = "None"
    if st.cool_off_until:
        try:
            rem_s = int((datetime.fromisoformat(st.cool_off_until) - now).total_seconds())
            if rem_s > 0:
                cool_rem = f"{rem_s // 60}m {rem_s % 60}s (until {st.cool_off_until[11:19]})"
        except ValueError:
            pass
    cur = coord.cfg.risk.currency_symbol or "₹"
    rem_budget = coord.cfg.risk.max_loss_per_day_rs + st.last_known_day_pnl
    lines = [
        f"trade-mind Status [{st.date}] ({coord.cfg.broker.provider.upper()} | dry_run={coord.cfg.broker.dry_run})",
        f"  Day PnL       : {cur}{st.last_known_day_pnl:,.2f} (Peak: {cur}{st.peak_day_pnl:,.2f})",
        f"  Risk Budget   : {cur}{rem_budget:,.2f} / {cur}{coord.cfg.risk.max_loss_per_day_rs:,.0f}",
        f"  Kill Switch   : {st.kill_switch_triggered} ({st.kill_switch_reason or 'armed'})",
        f"  Cool-Off      : {cool_rem}",
        f"  Closed Trades : {st.total_closed_trades}/{coord.cfg.psychology.max_trades_per_day} (Consec losses: {st.consecutive_losses})",
        f"  Open Manual   : {list(st.supervised_manual.keys()) or 'None'}",
        f"  Blocked Count : {st.blocked_attempts_count}",
    ]
    if st.profit_lock_floor is not None:
        lines.append(f"  Profit Floor  : {cur}{st.profit_lock_floor:,.2f}")
    return "\n".join(lines)


def cmd_init(args: argparse.Namespace) -> int:
    """Scaffolds config.yaml and .env in target directory."""
    target_dir = os.path.abspath(args.dir or ".")
    os.makedirs(target_dir, exist_ok=True)
    cfg_out = os.path.join(target_dir, "config.yaml")
    env_out = os.path.join(target_dir, ".env")

    pkg_example = os.path.join(os.path.dirname(os.path.dirname(__file__)), "config.yaml.example")
    if not os.path.exists(cfg_out) or args.force:
        if os.path.isfile(pkg_example):
            shutil.copyfile(pkg_example, cfg_out)
        else:
            with open(cfg_out, "w", encoding="utf-8") as f:
                f.write(DEFAULT_CONFIG_TEMPLATE)
        print(f"Created {cfg_out}")
    else:
        print(f"Skipped existing {cfg_out} (pass --force to overwrite)")

    if not os.path.exists(env_out) or args.force:
        with open(env_out, "w", encoding="utf-8") as f:
            f.write(DEFAULT_ENV_TEMPLATE)
        print(f"Created {env_out}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    """Runs live broker guardian daemon with optional Telegram commands."""
    cfg = load_config(args.config)
    if args.broker:
        cfg.broker.provider = args.broker
    if args.live:
        cfg.broker.dry_run = False
    elif args.dry_run:
        cfg.broker.dry_run = True

    alerts = AlertDispatcher(
        cfg.telegram,
        dry_run=cfg.broker.dry_run,
        currency_symbol=cfg.risk.currency_symbol,
    )
    broker = create_broker(cfg.broker, dry_run_logger=alerts.send)
    coord = DisciplineCoordinator(cfg, broker=broker, alerts=alerts)
    coord.warmup_from_broker()

    def _on_tg_cmd(cmd_text: str) -> str:
        cmd = cmd_text.strip().split()[0].lower()
        if cmd == "/status":
            return _format_status(coord)
        if cmd == "/unlock":
            until = coord.unlock_manual_window(minutes=5, note="Telegram /unlock")
            return f"Manual window unlocked for 5m (until {until.strftime('%H:%M:%S')})"
        if cmd == "/kill":
            coord.trigger_emergency_kill("TELEGRAM_MANUAL_KILL")
            return "Emergency kill switch executed."
        if cmd == "/report":
            s = coord.journal.summarize(days=7)
            return (
                f"7D Discipline Score: {s['discipline_score_pct']}%\n"
                f"Closed: {s['closed_trades']} | Blocked: {s['blocked_entries']} | Bounced: {s['bounced_violations']}"
            )
        return "Commands: /status, /unlock, /kill, /report"

    def _on_journal_tag(symbol: str, tag_name: str) -> None:
        coord.journal.log_event("JOURNAL_TAG", datetime.now(), symbol=symbol, reason=tag_name)

    alerts.start_command_listener(_on_tg_cmd, on_journal_tag=_on_journal_tag)
    alerts.send(
        f"trade-mind guardian started ({cfg.broker.provider.upper()} | "
        f"{'DRY-RUN' if cfg.broker.dry_run else 'LIVE ENFORCEMENT'})"
    )
    print(_format_status(coord))

    try:
        while True:
            coord.reconcile_broker()
            if args.once:
                break
            time.sleep(max(0.5, cfg.broker.poll_interval_sec))
    except KeyboardInterrupt:
        alerts.stop()
        print("\ntrade-mind stopped cleanly.")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    """Prints persisted intraday risk and cool-off status."""
    cfg = load_config(args.config)
    coord = DisciplineCoordinator(cfg, broker=None)
    print(_format_status(coord))
    return 0


def cmd_unlock(args: argparse.Namespace) -> int:
    """Grants temporary manual trade window after confirmation checklist."""
    cfg = load_config(args.config)
    coord = DisciplineCoordinator(cfg, broker=None)
    until = coord.unlock_manual_window(minutes=args.minutes, note=args.note)
    print(f"Manual entry window unlocked until {until.strftime('%H:%M:%S')} ({args.note})")
    return 0


def cmd_kill(args: argparse.Namespace) -> int:
    """Triggers immediate emergency kill switch against active broker."""
    cfg = load_config(args.config)
    if args.live:
        cfg.broker.dry_run = False
    alerts = AlertDispatcher(
        cfg.telegram,
        dry_run=cfg.broker.dry_run,
        currency_symbol=cfg.risk.currency_symbol,
    )
    broker = create_broker(cfg.broker, dry_run_logger=alerts.send)
    coord = DisciplineCoordinator(cfg, broker=broker, alerts=alerts)
    coord.trigger_emergency_kill("CLI_EMERGENCY_KILL")
    print("Kill switch executed.")
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    """Prints Discipline Score & psychology adherence summary."""
    cfg = load_config(args.config)
    cur = cfg.risk.currency_symbol or "₹"
    summary = BehaviorJournal(cfg.storage.logs_dir).summarize(days=args.days)
    print(f"trade-mind {summary['days']}D Behavior Report ({summary['start_date']} .. {summary['end_date']})")
    print(f"  Discipline Score  : {summary['discipline_score_pct']}%")
    print(f"  Closed Trades     : {summary['closed_trades']} (Manual SL Exits: {summary['manual_sl_exits']})")
    print(f"  Blocked Entries   : {summary['blocked_entries']}")
    print(f"  Bounced Violations: {summary['bounced_violations']}")
    print(f"  Kill Switches     : {summary['kill_switches']} (Profit Locks: {summary['profit_locks']})")
    print(f"  Logged PnL Sum    : {cur}{summary['realized_pnl_logged']:,.2f}")
    if summary["journal_tags"]:
        print(f"  Journal Tags      : {summary['journal_tags']}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="trade-mind", description="Multi-broker trading discipline & risk guardian")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Create config.yaml and .env templates")
    p_init.add_argument("--dir", default=".", help="Target directory")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing files")

    p_run = sub.add_parser("run", help="Run the live discipline guardian daemon")
    p_run.add_argument("--config", default="config.yaml", help="Path to YAML config file")
    p_run.add_argument("--broker", choices=["kite", "groww", "fyers", "dhan", "alpaca", "ccxt", "mock"], help="Override broker provider")
    p_run.add_argument("--dry-run", action="store_true", help="Force dry-run logging mode")
    p_run.add_argument("--live", action="store_true", help="Enable live order cancellation/square-off")
    p_run.add_argument("--once", action="store_true", help="Run a single reconcile pass and exit")

    p_status = sub.add_parser("status", help="Inspect current persisted risk state")
    p_status.add_argument("--config", default=None, help="Path to YAML config file")

    p_unlock = sub.add_parser("unlock", help="Unlock temporary manual trading window after checklist")
    p_unlock.add_argument("--config", default=None, help="Path to YAML config file")
    p_unlock.add_argument("--minutes", type=int, default=5, help="Unlock duration in minutes")
    p_unlock.add_argument("--note", default="Pre-trade checklist confirmed", help="Journal setup note")

    p_kill = sub.add_parser("kill", help="Immediately activate kill switch & flatten intraday positions")
    p_kill.add_argument("--config", default="config.yaml", help="Path to YAML config file")
    p_kill.add_argument("--live", action="store_true", help="Execute live flatten orders")

    p_report = sub.add_parser("report", help="Show multi-day Discipline Score & audit report")
    p_report.add_argument("--config", default=None, help="Path to YAML config file")
    p_report.add_argument("--days", type=int, default=7, help="Lookback window in days")
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")
    args = build_parser().parse_args(argv)
    handlers = {
        "init": cmd_init,
        "run": cmd_run,
        "status": cmd_status,
        "unlock": cmd_unlock,
        "kill": cmd_kill,
        "report": cmd_report,
    }
    return handlers[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
