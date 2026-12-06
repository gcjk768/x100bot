"""The web page: today's cards, any earlier day, and the whole recipe library. Read only, standard library only.
It replaces the Telegram channel: nothing is pushed, the page reads the queue and the recipes table on every request.
Every value from a source or from Claude was escaped when its card was rendered (render.esc); values read straight
from the tables are escaped here."""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from .render import DIVIDER, esc, esc_attr, recipe_values

log = logging.getLogger(__name__)
CSS = Path(__file__).with_name("site.css")
MOTION = Path(__file__).with_name("motion.css")   # the shared motion kit, copied in unchanged
FONTS = ("https://fonts.googleapis.com/css2?family=Barlow+Condensed:wght@500;700&family=DM+Mono:wght@400;500"
         "&family=Newsreader:ital,opsz,wght@0,6..72,400;0,6..72,600;1,6..72,400&display=swap")

TYPE_LABELS = {"recipe": "Recipe", "brief": "Today", "composition": "Composition", "photographer": "Photographer",
               "camera_tip": "X100VI tip", "video_lesson": "Video lesson", "drill": "Drill",
               "golden_hour": "Golden hour", "learning_tip": "Learn", "review": "Review", "weekly_recap": "Weekly recap"}

# one colour per film simulation family: the strip on every recipe card. First match wins.
SIM_COLOURS = [("CLASSIC NEG", "#c4502f"), ("CLASSIC CHROME", "#4f7672"), ("NOSTALGIC", "#d2932f"),
               ("BLEACH", "#8b8f76"), ("ETERNA", "#2f6657"), ("REALA", "#2c6aa8"), ("VELVIA", "#c9245a"),
               ("ACROS", "#26241f"), ("MONOCHROME", "#6f6c66"), ("SEPIA", "#8a6a45"), ("PROVIA", "#1f8a4c"),
               ("ASTIA", "#d98aa2"), ("PRO NEG", "#a8825e")]

# the data sheet, in the order of the camera's IMAGE QUALITY SETTING menu: label, recipe_values key, meter range
SHEET = [("Film simulation", "film_simulation", None), ("Monochromatic color", "mono_color", None),
         ("Grain effect", "grain", None), ("Color chrome effect", "cce", None), ("Color chrome FX blue", "ccfxb", None),
         ("White balance", "white_balance", None), ("Dynamic range", "dynamic_range", None),
         ("D range priority", "d_range_priority", None), ("Highlight", "highlight", (-2, 4)),
         ("Shadow", "shadow", (-2, 4)), ("Color", "color", (-4, 4)), ("Sharpness", "sharpness", (-4, 4)),
         ("Sharpness", "sharpness_only", (-4, 4)), ("High ISO NR", "nr", (-4, 4)), ("Clarity", "clarity", (-5, 5)),
         ("ISO", "iso", None), ("Exposure comp.", "exposure", None)]

_TAGS = re.compile(r"<[^>]+>")
_LEAD = re.compile(r"^[^\w<&#]+")                       # the emoji that led each Telegram line
_KEYCAP = re.compile(r"^(\d)️?⃣\s*")              # a keycap digit (1 plus U+20E3) becomes "1. "
_HASHTAGS = re.compile(r"(\s*·\s*)?(#\w+\s*)+$")
_TITLE = re.compile(r"^<b>(.+?)</b>(?:\s*·\s*(.*))?$")
_LABEL = re.compile(r"^([A-Z][\w' ]{1,28}): (.+)$")
_STEP = re.compile(r"^\d+\. ")


def sim_colour(sim: str | None) -> str:
    s = (sim or "").upper().replace(".", "")
    return next((c for key, c in SIM_COLOURS if key in s), "#77736a")


def card_body(text_html: str) -> tuple[str, str, str]:
    """A stored card (written as Telegram HTML) as (subtitle, title, body html): the emoji leads and hashtags go,
    'Label: text' lines become label and value rows, numbered lines a list, the quoted aside a note."""
    lines = [ln.strip() for ln in (text_html or "").split("\n")]
    subtitle = lines[0].split(" · ", 1)[1] if lines and " · " in lines[0] else ""
    title, out, steps = "", [], []

    def flush():
        if steps:
            out.append("<ol>" + "".join(f"<li>{s}</li>" for s in steps) + "</ol>")
            steps.clear()

    for ln in lines[1:]:
        ln = _HASHTAGS.sub("", _KEYCAP.sub(r"\1. ", _LEAD.sub("", ln))).strip()
        if not ln or ln == DIVIDER or "/done" in ln:
            continue
        m = _TITLE.match(ln)
        if m and not title:
            title = m.group(1)
            if m.group(2):
                out.append(f'<p class="lede">{m.group(2)}</p>')
            continue
        if _STEP.match(ln):
            steps.append(_STEP.sub("", ln))
            continue
        flush()
        m = _LABEL.match(ln)
        if ln.startswith("<blockquote"):
            out.append(f'<p class="aside">{_TAGS.sub("", ln)}</p>')
        elif m:
            out.append(f'<div class="row"><dt>{m.group(1)}</dt><dd>{m.group(2)}</dd></div>')
        else:
            out.append(f"<p>{ln}</p>")
    flush()
    return subtitle, title, "\n".join(out)


def meter(value: str, lo: int, hi: int) -> str:
    try:
        p = (float(value) - lo) / (hi - lo) * 100
    except ValueError:
        return ""
    zero = (0 - lo) / (hi - lo) * 100
    return f'<i class="meter" style="--p:{min(100, max(0, p)):.0f}%;--z:{zero:.0f}%" aria-hidden="true"></i>'


def sheet(settings: dict, attrs: str = "") -> str:
    """The settings as a data sheet, printed by the app from the stored recipe, never from Claude's text."""
    v = recipe_values(settings)
    rows = []
    for label, key, rng in SHEET:
        if v.get(key) in (None, ""):
            continue
        rows.append(f'<div class="row"><dt>{label}</dt><dd><code>{esc(v[key])}</code>'
                    f'{meter(str(v[key]), *rng) if rng else ""}</dd></div>')
    return f'<dl class="sheet"{attrs}>{"".join(rows)}</dl>'


def recipe_settings(r) -> dict:
    return json.loads(r["adapted_settings_json"] or r["settings_json"])


def page(title: str, body: str, nav: str = "") -> str:
    tabs = "".join(f'<a href="{href}"{" aria-current=page" if key == nav else ""}>{label}</a>'
                   for key, href, label in (("today", "/", "Today"), ("recipes", "/recipes", "Recipes")))
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)}</title>
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="{FONTS}"><link rel="stylesheet" href="/site.css"><link rel="stylesheet" href="/motion.css">
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='6' fill='%2317150f'/%3E%3Ccircle cx='16' cy='16' r='8' fill='none' stroke='%23f3efe6' stroke-width='3'/%3E%3Crect x='22' y='5' width='6' height='4' fill='%23c4502f'/%3E%3C/svg%3E">
</head><body>
<a class="skip" href="#main">Skip to content</a>
<header class="mast" data-mk-nav><a class="brand" href="/"><b>X100VI</b> <span>recipe book</span></a><nav aria-label="Sections">{tabs}</nav></header>
<main id="main">{body}</main>
<footer><p>Recipes are copied from their source pages and printed as stored. Follow each link for the author's notes and sample photos.</p></footer>
</body></html>"""


class Site:
    def __init__(self, s):
        self.s = s
        self.tz = ZoneInfo(s.schedule.timezone)
        self.db = s.data_dir / "x100bot.db"

    def conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(f"file:{self.db.as_posix()}?mode=ro", uri=True, timeout=10)
        c.row_factory = sqlite3.Row
        return c

    # pages --------------------------------------------------------------------------------------------------
    def today(self, c, day: date) -> str:
        today = datetime.now(self.tz).date()
        iso = day.isoformat()
        rows = c.execute("SELECT * FROM queue WHERE slot_at LIKE ? ORDER BY slot_at", (f"{iso}%",)).fetchall()
        first = c.execute("SELECT MIN(substr(slot_at,1,10)) FROM queue").fetchone()[0] or iso
        prev_day, next_day = (day - timedelta(days=1)).isoformat(), (day + timedelta(days=1)).isoformat()
        nav = ['<nav class="days" aria-label="Days">',
               f'<a href="/?d={prev_day}" rel="prev">&larr; {prev_day[5:]}</a>' if prev_day >= first else "<span></span>",
               f'<form method="get" action="/"><label class="vh" for="d">Go to a day</label><input id="d" type="date" '
               f'name="d" value="{iso}" min="{first}" max="{today.isoformat()}" onchange="this.form.submit()"></form>',
               f'<a href="/?d={next_day}" rel="next">{next_day[5:]} &rarr;</a>' if day < today else "<span></span>", "</nav>"]
        head = (f'<section class="dayhead"><p class="kicker">{"Today" if day == today else "Archive"}</p>'
                f'<h1>{day:%A} <span>{day.day} {day:%B %Y}</span></h1>{"".join(nav)}</section>')
        if not rows:
            return head + ('<p class="empty">Nothing is planned for this day yet. The plan runs at 05:30; '
                           'the <a href="/recipes">recipe library</a> is always here.</p>')
        recipes = {r["id"]: r for r in c.execute("SELECT * FROM recipes")}
        cards = [self.card(r, recipes, i) for i, r in enumerate(rows, 1)]
        alerts = c.execute("SELECT value FROM kv WHERE key LIKE ? AND length(value) > 1", (f"alert:%:{iso}",)).fetchall()
        notes = "".join(f"<li>{esc(a['value'])}</li>" for a in alerts)
        return head + f'<ol class="feed">{"".join(cards)}</ol>' + (
            f'<aside class="notes" data-p><h2>Notes from the bot</h2><ul>{notes}</ul></aside>' if notes else "")

    def card(self, row, recipes: dict, n: int) -> str:
        t, when = row["type"], row["slot_at"][-5:]
        subtitle, title, body = card_body(row["text_html"])
        style = ""
        r = recipes.get(row["ref_id"]) if t == "recipe" else None
        if r:
            fields = json.loads(row["fields_json"] or "{}")
            settings = recipe_settings(r)
            style = f' style="--sim:{sim_colour(settings.get("film_simulation"))}"'
            title = f'<a href="/recipe/{r["id"]}">{esc(r["name"])}</a>'
            notes = "".join(f'<div class="row"><dt>{label}</dt><dd>{esc(fields[k])}</dd></div>'
                            for label, k in (("Best for", "best_for"), ("Why it works", "why"), ("Try it today", "try_today"))
                            if fields.get(k))
            body = (f'<p class="lede">{esc(settings.get("film_simulation") or "")} · by {esc(r["author"] or "unknown")}</p>'
                    f'{notes}<details><summary>Settings</summary>{sheet(settings)}</details>')
        return (f'<li class="card {t}" data-p{style}><div class="edge"><time>{when}</time><span>{n:02d}</span></div>'
                f'<article><p class="kicker">{TYPE_LABELS.get(t, t)}{" · " + subtitle if subtitle else ""}</p>'
                f'{"<h2>" + title + "</h2>" if title else ""}{body}</article></li>')

    def recipes(self, c) -> str:
        rows = c.execute("SELECT * FROM recipes ORDER BY name COLLATE NOCASE").fetchall()
        sims: dict[str, int] = {}
        tiles = []
        for r in rows:
            sim = recipe_settings(r).get("film_simulation") or r["film_simulation"] or "Other"
            sims[sim] = sims.get(sim, 0) + 1
            tiles.append(f'<li data-p data-sim="{esc_attr(sim)}" data-q="{esc_attr((r["name"] + " " + sim).lower())}" '
                         f'style="--sim:{sim_colour(sim)}"><a href="/recipe/{r["id"]}"><b>{esc(r["name"])}</b>'
                         f'<span>{esc(sim)}</span></a></li>')
        chips = "".join(f'<button type="button" data-sim="{esc_attr(sim)}" aria-pressed="false" style="--sim:{sim_colour(sim)}">'
                        f'{esc(sim)} <small>{n}</small></button>' for sim, n in sorted(sims.items(), key=lambda kv: -kv[1]))
        return f"""<section class="dayhead"><p class="kicker">Library</p><h1>{len(rows)} recipes <span>for the X100VI</span></h1></section>
<div class="filters"><label class="vh" for="q">Search recipes</label>
<input id="q" type="search" placeholder="Search by name or film simulation" autocomplete="off">
<div class="chips" role="group" aria-label="Film simulation">{chips}</div></div>
<p class="count" id="count" aria-live="polite">{len(rows)} shown</p>
<ul class="grid" id="grid">{"".join(tiles)}</ul>
<script>
const q=document.getElementById('q'),items=[...document.querySelectorAll('#grid li')],chips=[...document.querySelectorAll('.chips button')];
let sim='';
function apply(){{const t=q.value.trim().toLowerCase();let n=0;
for(const li of items){{const ok=(!sim||li.dataset.sim===sim)&&(!t||li.dataset.q.includes(t));li.hidden=!ok;n+=ok}}
document.getElementById('count').textContent=n+' shown'}}
q.addEventListener('input',apply);
for(const b of chips)b.addEventListener('click',()=>{{sim=sim===b.dataset.sim?'':b.dataset.sim;
for(const x of chips)x.setAttribute('aria-pressed',x.dataset.sim===sim);apply()}});
</script>"""

    def recipe(self, c, rid: int) -> str | None:
        r = c.execute("SELECT * FROM recipes WHERE id=?", (rid,)).fetchone()
        if not r:
            return None
        settings = recipe_settings(r)
        seen = c.execute("SELECT slot_at, fields_json FROM queue WHERE ref_type='recipe' AND ref_id=? AND type='recipe' "
                         "ORDER BY slot_at DESC", (rid,)).fetchall()
        fields = json.loads(seen[0]["fields_json"] or "{}") if seen else {}
        notes = "".join(f'<div class="row"><dt>{label}</dt><dd>{esc(fields[k])}</dd></div>'
                        for label, k in (("Best for", "best_for"), ("Why it works", "why")) if fields.get(k))
        adapted = ('<p class="aside">Written for X-Trans IV. The values below are the stored X-Trans V adaptation, '
                   'which is what the X100VI needs.</p>' if r["adapted_settings_json"] else "")
        source = (f'<p><a class="button" href="{esc_attr(r["source_url"])}" rel="noopener">Full recipe and sample photos</a></p>'
                  if re.match(r"^https?://", r["source_url"] or "") else "")
        days = " · ".join(f'<a href="/?d={s["slot_at"][:10]}">{s["slot_at"][:10]}</a>' for s in seen[:8])
        return f"""<article class="rpage" style="--sim:{sim_colour(settings.get('film_simulation'))}">
<p class="kicker"><a href="/recipes">&larr; All recipes</a></p>
<h1>{esc(r["name"])}</h1>
<p class="lede">{esc(settings.get("film_simulation") or "")} · by {esc(r["author"] or "unknown")} · {esc(r["compat_label"] or "")}</p>
{notes}{adapted}
<h2>Dial it in</h2>
{sheet(settings, " data-p")}
<p class="aside">Save it: IMAGE QUALITY SETTING, EDIT/SAVE CUSTOM SETTING, then choose a CUSTOM slot.</p>
{source}
{f'<p class="seen">Featured on {days}</p>' if days else ""}
</article>"""

    # routing ------------------------------------------------------------------------------------------------
    def route(self, target: str) -> tuple[int, str, str]:
        """(status, content type, body) for a GET."""
        u = urlsplit(target)
        if u.path in ("/site.css", "/motion.css"):
            return 200, "text/css; charset=utf-8", (CSS if u.path == "/site.css" else MOTION).read_text(encoding="utf-8")
        if u.path == "/healthz":
            return 200, "text/plain; charset=utf-8", "ok"
        html_type = "text/html; charset=utf-8"
        c = self.conn()
        try:
            if u.path == "/":
                try:
                    day = date.fromisoformat(parse_qs(u.query).get("d", [""])[0])
                except ValueError:
                    day = datetime.now(self.tz).date()
                return 200, html_type, page(f"{day:%a %d %b} · X100VI recipe book", self.today(c, day), "today")
            if u.path == "/recipes":
                return 200, html_type, page("Recipes · X100VI recipe book", self.recipes(c), "recipes")
            m = re.fullmatch(r"/recipe/(\d{1,9})", u.path)
            body = self.recipe(c, int(m.group(1))) if m else None
            if body:
                return 200, html_type, page("Recipe · X100VI recipe book", body, "recipes")
        finally:
            c.close()
        return 404, html_type, page("Not found", '<p class="empty">No such page. <a href="/">Back to today</a>.</p>')


def make_server(s, port: int | None = None) -> ThreadingHTTPServer:
    site = Site(s)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            try:
                status, ctype, body = site.route(self.path)
            except Exception:   # noqa: BLE001 - one bad request must not take the page down
                log.exception("page failed: %s", self.path)
                status, ctype, body = 500, "text/plain; charset=utf-8", "Something went wrong. The log has the details."
            data = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "max-age=300" if ctype.startswith("text/css") else "no-cache")
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, fmt, *args):   # the scheduler's log stays readable
            log.debug("%s %s", self.address_string(), fmt % args)

    return ThreadingHTTPServer(("0.0.0.0", s.site_port if port is None else port), Handler)


def start(s) -> ThreadingHTTPServer:
    """Serve the page from a daemon thread next to the scheduler."""
    server = make_server(s)
    threading.Thread(target=server.serve_forever, name="site", daemon=True).start()
    log.info("page on port %d", server.server_address[1])
    return server
