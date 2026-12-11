"""Alert dispatchers (Console & Telegram Bot with optional interactive commands)."""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable

import requests

from trade_mind.config import TelegramConfig

logger = logging.getLogger("trade_mind.alerts")


class AlertDispatcher:
    """Sends real-time risk/discipline alerts to logs and optionally Telegram."""

    def __init__(
        self,
        cfg: TelegramConfig,
        dry_run: bool = False,
        currency_symbol: str = "₹",
    ) -> None:
        self.cfg = cfg
        self.dry_run = dry_run
        self.currency_symbol = currency_symbol or "₹"
        self._last_update_id = 0
        self._stop_event = threading.Event()
        self._poll_thread: threading.Thread | None = None

    @property
    def telegram_ready(self) -> bool:
        """Returns True if Telegram credentials are configured and enabled."""
        return bool(self.cfg.enabled and self.cfg.bot_token and self.cfg.chat_id)

    def send(self, message: str) -> None:
        """Logs message locally and delivers to Telegram if enabled."""
        prefix = "[DRY-RUN] " if self.dry_run and not message.startswith("[DRY-RUN]") else ""
        text = f"{prefix}{message}"
        logger.info("[ALERT] %s", text.replace("\n", " | "))
        if not self.telegram_ready:
            return
        self._post_telegram(text)

    def _post_telegram(self, text: str, reply_markup: dict | None = None) -> None:
        url = f"https://api.telegram.org/bot{self.cfg.bot_token}/sendMessage"
        payload: dict = {"chat_id": self.cfg.chat_id, "text": text}
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        try:
            requests.post(url, json=payload, timeout=5)
        except Exception as exc:
            logger.warning("Telegram delivery failed: %s", exc)

    def prompt_journal_tag(self, symbol: str, realized_pnl: float) -> None:
        """Sends an inline keyboard prompt on Telegram to tag trade behavior after exit."""
        if not (self.telegram_ready and self.cfg.ask_post_trade_journal_tag):
            return
        markup = {
            "inline_keyboard": [
                [
                    {"text": "Followed Plan", "callback_data": f"tag:PLAN:{symbol}"},
                    {"text": "FOMO", "callback_data": f"tag:FOMO:{symbol}"},
                ],
                [
                    {"text": "Revenge", "callback_data": f"tag:REVENGE:{symbol}"},
                    {"text": "Early Exit", "callback_data": f"tag:EARLY:{symbol}"},
                ],
            ]
        }
        sign = "+" if realized_pnl >= 0 else ""
        self._post_telegram(
            f"Tag your exit on {symbol} (Est PnL: {sign}{self.currency_symbol}{realized_pnl:,.0f}):",
            reply_markup=markup,
        )

    def start_command_listener(
        self,
        on_command: Callable[[str], str],
        on_journal_tag: Callable[[str, str], None] | None = None,
    ) -> None:
        """Starts background Telegram long-polling for /status, /unlock, /kill, /report."""
        if not (self.telegram_ready and self.cfg.allow_bot_commands):
            return
        if self._poll_thread and self._poll_thread.is_alive():
            return

        def _poll() -> None:
            base = f"https://api.telegram.org/bot{self.cfg.bot_token}"
            while not self._stop_event.is_set():
                try:
                    resp = requests.get(
                        f"{base}/getUpdates",
                        params={"offset": self._last_update_id + 1, "timeout": 15},
                        timeout=20,
                    )
                    if resp.status_code != 200:
                        time.sleep(3)
                        continue
                    data = resp.json()
                    for upd in data.get("result", []):
                        self._last_update_id = max(self._last_update_id, int(upd["update_id"]))
                        cb = upd.get("callback_query")
                        if cb and str(cb.get("message", {}).get("chat", {}).get("id")) == str(self.cfg.chat_id):
                            cb_data = str(cb.get("data", ""))
                            if cb_data.startswith("tag:") and on_journal_tag:
                                _, tag_name, sym = (cb_data.split(":", 2) + ["", ""])[:3]
                                on_journal_tag(sym, tag_name)
                                requests.post(
                                    f"{base}/answerCallbackQuery",
                                    json={"callback_query_id": cb["id"], "text": f"Tagged {tag_name}"},
                                    timeout=5,
                                )
                            continue

                        msg = upd.get("message") or {}
                        if str(msg.get("chat", {}).get("id")) != str(self.cfg.chat_id):
                            continue
                        text = str(msg.get("text", "")).strip()
                        if text.startswith("/"):
                            reply = on_command(text)
                            if reply:
                                self._post_telegram(reply)
                except Exception:
                    time.sleep(3)

        self._poll_thread = threading.Thread(target=_poll, daemon=True)
        self._poll_thread.start()

    def stop(self) -> None:
        """Signals Telegram command listener to stop."""
        self._stop_event.set()
