"""Alerts, at most one per kind per day: a warning in the log, a line in the vault, and the status page shows them."""
from __future__ import annotations

import logging

from . import vault
from .db import kv_get, kv_set

log = logging.getLogger("x100bot.alerts")
KINDS = {"cooldown", "budget", "stock_low", "research_fallback", "compose_fallback", "firmware"}


class Alerts:
    def __init__(self, conn, today):
        self.conn, self.today = conn, today

    def __call__(self, kind: str, text: str) -> None:
        assert kind in KINDS, kind
        key = f"alert:{kind}:{self.today()}"
        if kv_get(self.conn, key):
            log.info("alert %s already sent today: %s", kind, text)
            return
        kv_set(self.conn, key, text)   # the text itself, so the status page can show today's alerts
        log.warning("ALERT %s: %s", kind, text)
        vault.log_event("⚠️", f"alert {kind}", text)
