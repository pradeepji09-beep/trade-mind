# trade-mind

**Multi-Broker Trading Discipline, Risk Management & Psychology Guard for Global & Indian Markets (`Alpaca`, `CCXT Crypto`, `Zerodha Kite`, `Groww`, `Fyers`, and `Dhan`).**

![Python](https://img.shields.io/badge/Python-3.10%2B-blue?logo=python)
![Brokers](https://img.shields.io/badge/Brokers-Alpaca%20%7C%20CCXT%20%7C%20Kite%20%7C%20Groww%20%7C%20Fyers%20%7C%20Dhan-brightgreen)
![Mode](https://img.shields.io/badge/Default-Dry--Run%20Safe-yellow)
![License](https://img.shields.io/badge/License-MIT-purple)

---

## Why `trade-mind`?

Most traders lose money not because they lack a strategy, but because of **behavioral breakdowns**: widening stop-losses on losing positions, doubling lot size after a red trade, revenge-trading immediately after getting stopped out, or giving back morning profits during afternoon chop.

`trade-mind` acts as an automated, broker-agnostic **Risk & Psychology Bouncer**. It monitors your broker account (and optionally wraps your Python algos), enforcing the exact same discipline whether a trade comes from an automated strategy or an impulse click on your phone/web terminal.

---

## Core Safeguards

### 1. Hard Capital & Loss Enforcement
- **Daily Loss Kill Switch (`max_loss_per_day` / `max_loss_per_day_rs`)**: Automatically cancels pending orders, flattens open intraday positions, and locks trading for the rest of the day when Day PnL hits your limit (e.g. `-$500` or `-₹5,000`).
- **Per-Trade Loss Cap (`max_loss_per_trade` / `max_loss_per_trade_rs`)**: Tracks every manual position (with **sub-second tick SL** on WebSocket-enabled brokers + 2s broker reconciliation) and caps loss at e.g. `-$200` / `-₹2,000`, dynamically tightened if remaining daily budget is smaller. Configurable `currency_symbol: "$"` or `"₹"`.
- **Chronological Open-Leg Reconstruction**: Reconstructs weighted average entry price of your *current* open leg from today's completed fills so prior flat trades on the same symbol never distort your active trade's SL.
- **Excess Averaging Trimmer**: If you manually add lots on top of an active algo trade, excess quantity is trimmed immediately.
- **Untouched Overnight Isolation**: Positional `CNC` / `NRML` carryover holdings with zero intraday buy/sell activity are excluded from intraday PnL and never squared off by the kill switch.

### 2. Behavioral Psychology Guardrails
- **Post-Exit Cool-Off (`cool_off_minutes`)**: Mandatory cooldown (e.g. 10 minutes) after any trade exit. Any impulse order placed during cooldown is cancelled or squared off automatically.
- **Trailing Intraday Profit-Lock (`profit_lock`)**: Once intraday PnL hits your target trigger (e.g. `+₹6,000`), arms a high-water-mark floor (e.g. retain `60%` of peak) to stop green days from turning red.
- **Consecutive-Loss Circuit Breaker**: Extends cool-off (e.g. `30m` after 2 losses in a row) and can lock the day cleanly after 3 straight losses.
- **Anti-Martingale Escalation Block**: Rejects or bounces trades whose capital exceeds `1.25×` your previous trade size immediately following a losing exit.
- **Trade Frequency & Session Schedule Caps**: Hard limits on `max_trades_per_day`, `max_trades_per_hour`, opening-bell noise filters (`09:20`), late-entry cutoffs (`15:05`), and mandatory EOD intraday flatten (`15:20`).
- **Telegram Alerts & Post-Exit Journal Prompts**: Real-time alerts plus optional `/status`, `/unlock`, `/kill`, `/report` commands and `[Followed Plan / FOMO / Revenge / Early Exit]` inline tags feeding a **Discipline Score (%)**.

---

## Architecture

```text
                    ┌─────────────────────────┐
                    │   config.yaml + .env    │
                    └────────────┬────────────┘
                                 ▼
                    ┌─────────────────────────┐
                    │  DisciplineCoordinator  │
                    │  • Kill Switch / SL Cap │
                    │  • Cool-Off & Consec    │
                    │  • Trailing Profit-Lock │
                    │  • Anti-Martingale Gate │
                    └──────┬───────────┬──────┘
                           │           │
         ┌─────────────────┘           └─────────────────┐
         ▼                                               ▼
┌──────────────────────────┐                   ┌──────────────────────┐
│      BrokerAdapter       │                   │ Telegram & JSONL Log │
│ • AlpacaBrokerAdapter    │                   │ • /status /kill      │
│ • CcxtBrokerAdapter      │                   │ • Journal Score      │
│ • KiteBrokerAdapter      │                   └──────────────────────┘
│ • GrowwBrokerAdapter     │
│ • FyersBrokerAdapter     │
│ • DhanBrokerAdapter      │
│ • DryRunWrapper / Mock   │
└──────────────────────────┘
```

---

## Quick Start

### 1. Installation
```bash
git clone https://github.com/pradeepji09-beep/trade-mind.git
cd trade-mind
pip install -e .

# Install the official SDK(s) for your broker / exchange:
pip install alpaca-py          # US Equities & Options (Alpaca Paper / Live)
pip install ccxt               # Global Crypto (Binance, Bybit, OKX, Coinbase, etc.)
pip install kiteconnect        # Zerodha Kite (India)
pip install growwapi           # Groww (India)
pip install fyers-apiv3        # Fyers (India — official SDK primary; direct REST fallback)
pip install dhanhq             # DhanHQ v2 (India)
```

### 2. Initialize Configuration
```bash
trade-mind init
```
This creates `config.yaml` and `.env` (both gitignored). For US equities or crypto, start from [`config.us.yaml.example`](config.us.yaml.example) (`currency_symbol: "$"`) or [`config.yaml.example`](config.yaml.example) (`currency_symbol: "₹"`).

### 3. Run Safely in Dry-Run Mode First
By default, `broker.dry_run: true` logs exact cancel/exit actions without touching live orders:
```bash
trade-mind run --config config.yaml --broker alpaca
```
Switch to live enforcement only after verifying logs and rules in your own environment:
```bash
trade-mind run --config config.yaml --broker alpaca --live
```

### Self-Hosted Docker Setup
```bash
cp config.us.yaml.example config.yaml   # or config.yaml.example
cp .env.example .env                    # fill API keys & optional Telegram token
docker compose up -d --build
```

---

## CLI Commands

| Command | Purpose |
| :--- | :--- |
| `trade-mind init` | Generate `config.yaml` and `.env` templates |
| `trade-mind run --config config.yaml` | Start the live discipline guardian daemon (`--dry-run` or `--live`) |
| `trade-mind status` | Show current Day PnL, Peak PnL, cool-off timer, and remaining daily loss budget |
| `trade-mind unlock --minutes 5 --note "..."` | Grant temporary manual entry window when `require_manual_unlock: true` |
| `trade-mind kill --config config.yaml --live` | Trigger immediate emergency kill switch & flatten intraday positions |
| `trade-mind report --days 7` | Display multi-day Discipline Score (%) and audit metrics |

---

## Strategy Middleware Usage (Python)

```python
from trade_mind import DisciplineCoordinator, load_config
from trade_mind.brokers import create_broker

cfg = load_config("config.yaml")
broker = create_broker(cfg.broker)
mind = DisciplineCoordinator(cfg, broker=broker)
mind.warmup_from_broker()

ok, effective_sl, reason = mind.try_acquire_algo_entry(
    strategy="MOMENTUM_NIFTY",
    symbol="NIFTY26DEC25800CE",
    qty=65,
    price=185.0,
)
if ok:
    # Submit order tagged with cfg.broker.algo_order_tag; if rejected:
    # mind.release_algo_entry_failure("MOMENTUM_NIFTY")
    pass
```

---

## Running Tests

```bash
pytest -v
```

---

## Disclaimer & Safety Notice

This open-source software is strictly a **self-hosted personal risk-management and trade-journaling tool** running on your own machine/server with your own broker API credentials. It is **not** SEBI-registered investment advice, research analysis, or a hosted execution service. Live API square-offs depend on network reliability, broker API availability, and market liquidity. **Always start with `dry_run: true`**, maintain prudent capital controls, and verify broker-side native kill switches directly with your broker.
