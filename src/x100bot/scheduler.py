"""APScheduler jobs for the container: sources, plan, firmware and the slot publisher, plus the web page.
Nothing is sent anywhere: the page (x100bot/site.py) reads the queue. The publish job marks each slot posted at
its time, which is what moves the repeat windows and writes the vault note."""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

from . import vault
from .db import kv_set, tx
from .lock import LockBusy, job_lock
from .ratelimit import LimitError
from .web import FetchError

log = logging.getLogger(__name__)
JOB = dict(max_instances=1, coalesce=True)


def triggers(s) -> dict[str, CronTrigger]:
    tz = s.schedule.timezone
    keys = sorted(set(s.schedule.slots) | set(s.schedule.sunday_overrides))
    hours = ",".join(sorted({k[:2] for k in keys}))
    minutes = ",".join(sorted({k[3:5] if ":" in k else f"{s.schedule.post_minute:02d}" for k in keys}))
    t = {"sources": CronTrigger.from_crontab(s.schedule.sources_cron, timezone=tz),
         "plan": CronTrigger.from_crontab(s.schedule.plan_cron, timezone=tz),
         "firmware": CronTrigger.from_crontab(s.schedule.firmware_cron, timezone=tz),
         "post": CronTrigger(hour=hours, minute=minutes, timezone=tz)}
    return t


# posting ------------------------------------------------------------------------------------------------------

def mark_posted_material(x, row) -> None:
    """Update repeat windows and the lessons table after a successful post."""
    now = x.lim.clock()
    table = {"recipe": "recipes", "person": "people", "tip": "tips", "video": "videos"}.get(row["ref_type"] or "")
    if table and row["ref_id"]:
        extra = ", times_posted=COALESCE(times_posted,0)+1" if table == "recipes" else ""
        x.conn.execute(f"UPDATE {table} SET last_posted_at=?{extra} WHERE id=?", (now, row["ref_id"]))
    if row["ref_type"] == "firmware":
        facts = json.loads(row["facts_json"] or "{}")
        kv_set(x.conn, f"fw_posted:{facts.get('firmware_version')}", "1")
    if row["type"] in ("composition", "drill", "learning_tip"):
        fields = json.loads(row["fields_json"] or "{}")
        facts = json.loads(row["facts_json"] or "{}")
        concept = fields.get("title") or facts.get("topic") or row["type"]
        x.conn.execute("INSERT INTO lessons(type, concept_title, theme, posted_at) VALUES(?,?,?,?)",
                       (row["type"], concept, facts.get("theme"), now))


def post_slot(s, hour: str, date_str: str | None = None, force: bool = False) -> str:
    """Claim and publish one queued slot. Returns a short status line."""
    from .cli import Ctx
    x = Ctx(s, "post")
    now = datetime.now(x.lim.tz)
    day = date_str or now.date().isoformat()
    slot_at = f"{day} {hour}" if ":" in hour else f"{day} {hour}:00"
    with job_lock(s.data_dir, "post"):
        with tx(x.conn):
            row = x.conn.execute("SELECT * FROM queue WHERE slot_at=? AND status='pending'", (slot_at,)).fetchone()
            if not row:
                return f"{slot_at}: nothing pending"
            slot_time = datetime.fromisoformat(slot_at).replace(tzinfo=x.lim.tz)
            if not force and now - slot_time > timedelta(minutes=s.schedule.misfire_grace_minutes):
                x.conn.execute("UPDATE queue SET status='skipped' WHERE id=?", (row["id"],))
                log.warning("%s skipped, %d minutes late", slot_at, (now - slot_time).seconds // 60)
                return f"{slot_at}: skipped, too late"
            x.conn.execute("UPDATE queue SET status='sending' WHERE id=?", (row["id"],))
        x.conn.execute("UPDATE queue SET status='posted', posted_at=? WHERE id=?", (x.lim.clock(), row["id"]))
        mark_posted_material(x, row)
        vault.posted(row)
        return f"{slot_at}: published ({row['type']})"


def post_job(s) -> None:
    try:
        from zoneinfo import ZoneInfo
        now = datetime.now(ZoneInfo(s.schedule.timezone))
        hour = now.strftime("%H:%M")
        # slots keyed by plain hour fire at post_minute; HH:MM slots fire at their own minute
        if hour not in s.schedule.slots and hour not in s.schedule.sunday_overrides:
            hour = now.strftime("%H")
        log.info(post_slot(s, hour))
    except LockBusy as ex:
        log.warning("post skipped: %s", ex)
    except Exception:
        log.exception("post job failed")


# other jobs -------------------------------------------------------------------------------------------------------

def plan_job(s) -> None:
    from .planner import run_plan
    try:
        rows = run_plan(s)
        log.info("plan finished: %d slots, %d with fallback", len(rows), sum(r["used_fallback"] for r in rows))
        vault.log_event("🗓", "day planned", f"{len(rows)} slots, {sum(r['used_fallback'] for r in rows)} fallback")
    except LockBusy as ex:
        log.warning("plan skipped: %s", ex)
    except Exception:
        log.exception("plan failed")


def sources_job(s) -> None:
    from .library.sources import run_sources
    try:
        out = run_sources(s)
        log.info("sources finished: %s", out)
        vault.log_event("📚", "sources refreshed", json.dumps(out)[:200])
    except LockBusy as ex:
        log.warning("sources skipped: %s", ex)
    except Exception:
        log.exception("sources failed")


VERSION_RE = re.compile(r"X100VI[^0-9]{0,80}?Ver\.?\s*([0-9]+\.[0-9]+)", re.I | re.S)


def firmware_job(s) -> None:
    """Mondays 05:15: read the official firmware page once. fujifilm-x.com blocks the bot's user agent, so this
    usually ends in a cooldown and a log line; the manual's own firmware page is the fallback source of truth."""
    from .cli import Ctx
    if not s.sources.firmware_page:
        return
    x = Ctx(s, "firmware")
    try:
        with job_lock(s.data_dir, "firmware"):
            page = x.web.get(s.sources.firmware_page, refresh="daily")
    except (LimitError, FetchError, LockBusy) as ex:
        log.warning("firmware check skipped: %s", ex)
        return
    m = VERSION_RE.search(page.text)
    if not m:
        log.info("firmware page gave no X100VI version")
        return
    version = m.group(1)
    if x.conn.execute("SELECT 1 FROM firmware WHERE version=?", (version,)).fetchone():
        return
    x.conn.execute("INSERT INTO firmware(version, found_at, url) VALUES(?,?,?)", (version, x.lim.clock(), s.sources.firmware_page))
    x.alert("firmware", f"Fujifilm lists X100VI firmware {version}. The 09:00 tip will cover it this week.")
    vault.log_event("🆕", "firmware found", version)


def serve(s) -> None:
    """The container command: all jobs plus the web page, blocking."""
    from . import site
    sched = BlockingScheduler(timezone=s.schedule.timezone)
    t = triggers(s)
    grace = s.schedule.misfire_grace_minutes * 60
    sched.add_job(sources_job, t["sources"], args=[s], id="sources", misfire_grace_time=3600, **JOB)
    sched.add_job(plan_job, t["plan"], args=[s], id="plan", misfire_grace_time=3600, **JOB)
    sched.add_job(firmware_job, t["firmware"], args=[s], id="firmware", misfire_grace_time=3600, **JOB)
    sched.add_job(post_job, t["post"], args=[s], id="post", misfire_grace_time=grace, **JOB)
    site.start(s)
    log.info("serving: %s", {k: str(v) for k, v in t.items()})
    vault.migrate()
    vault.log_event("🚀", "started", f"{len(s.schedule.slots)} slots a day, page on port {s.site_port}")
    sched.start()
