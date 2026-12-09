"""Structured daily JSONL behavior audit log and weekly Discipline Score analytics."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import json
import os
from typing import Any


class BehaviorJournal:
    """Appends immutable discipline events and calculates adherence metrics."""

    def __init__(self, logs_dir: str) -> None:
        self.logs_dir = logs_dir or "./logs"
        os.makedirs(self.logs_dir, exist_ok=True)

    def _log_path(self, date_str: str) -> str:
        return os.path.join(self.logs_dir, f"discipline_events_{date_str}.jsonl")

    def log_event(
        self,
        event_type: str,
        now: datetime,
        symbol: str = "",
        reason: str = "",
        pnl: float | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        """Writes one JSON line event for auditing and discipline scoring."""
        date_str = now.strftime("%Y-%m-%d")
        record: dict[str, Any] = {
            "ts": now.isoformat(),
            "date": date_str,
            "event": event_type,
            "symbol": symbol,
            "reason": reason,
        }
        if pnl is not None:
            record["pnl"] = round(float(pnl), 2)
        if extra:
            record.update(extra)

        with open(self._log_path(date_str), "a", encoding="utf-8") as f:
            f.write(json.dumps(record) + "\n")

    def summarize(self, days: int = 7, ref_date: date | None = None) -> dict[str, Any]:
        """Aggregates closed trades, blocks, kill switches, and Discipline Score across recent days."""
        end_d = ref_date or datetime.now().date()
        start_d = end_d - timedelta(days=max(1, days) - 1)

        totals: dict[str, Any] = {
            "days": days,
            "start_date": start_d.isoformat(),
            "end_date": end_d.isoformat(),
            "closed_trades": 0,
            "approved_entries": 0,
            "blocked_entries": 0,
            "manual_sl_exits": 0,
            "bounced_violations": 0,
            "kill_switches": 0,
            "profit_locks": 0,
            "journal_tags": {},
            "realized_pnl_logged": 0.0,
            "discipline_score_pct": 100.0,
        }

        cur = start_d
        while cur <= end_d:
            fpath = self._log_path(cur.strftime("%Y-%m-%d"))
            cur += timedelta(days=1)
            if not os.path.isfile(fpath):
                continue
            with open(fpath, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        ev = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    etype = ev.get("event", "")
                    if etype == "ENTRY_APPROVED":
                        totals["approved_entries"] += 1
                    elif etype == "ENTRY_BLOCKED":
                        totals["blocked_entries"] += 1
                    elif etype == "TRADE_CLOSED":
                        totals["closed_trades"] += 1
                        if ev.get("pnl") is not None:
                            totals["realized_pnl_logged"] += float(ev["pnl"])
                    elif etype == "MANUAL_SL_EXIT":
                        totals["manual_sl_exits"] += 1
                        totals["closed_trades"] += 1
                        if ev.get("pnl") is not None:
                            totals["realized_pnl_logged"] += float(ev["pnl"])
                    elif etype == "VIOLATION_BOUNCED":
                        totals["bounced_violations"] += 1
                    elif etype == "KILL_SWITCH":
                        totals["kill_switches"] += 1
                    elif etype == "PROFIT_LOCK_EXIT":
                        totals["profit_locks"] += 1
                    elif etype == "JOURNAL_TAG":
                        tag = str(ev.get("reason", "UNKNOWN"))
                        totals["journal_tags"][tag] = totals["journal_tags"].get(tag, 0) + 1

        # Discipline Score rewards zero unprompted violations per trade/attempt
        total_decisions = max(
            1,
            totals["closed_trades"] + totals["approved_entries"] + totals["bounced_violations"],
        )
        penalties = totals["bounced_violations"] + (2 * totals["kill_switches"])
        score = max(0.0, min(100.0, 100.0 * (1.0 - (penalties / float(total_decisions)))))
        totals["discipline_score_pct"] = round(score, 1)
        totals["realized_pnl_logged"] = round(totals["realized_pnl_logged"], 2)
        return totals
