"""The publisher (no sending, a slot is published once) and the web page."""
import json
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from tests.conftest import SGT
from x100bot import db, scheduler, site

CARD = ("🎞 <b>RECIPE</b> · a rainy day\n\n🎞 <b>Kodachrome 64</b> · by Someone, Made for X-Trans V\n"
        "🎬 Film Simulation <code>CLASSIC CHROME</code>\n━━━━━━━━━━━━━━━━\n✨ Best for: wet streets &amp; neon\n"
        '<a href="https://example.com/r">Full recipe and sample photos</a>  ·  #recipe\n'
        "<blockquote expandable>Save it: IMAGE QUALITY SETTING.</blockquote>")
SETTINGS = {"film_simulation": "CLASSIC CHROME", "grain_roughness": "WEAK", "grain_size": "SMALL", "white_balance": "AUTO",
            "wb_red": 2, "wb_blue": -4, "dynamic_range": "200%", "highlight": -1, "shadow": 1.5, "color": 4,
            "sharpness": 0, "high_iso_nr": -4, "clarity": 0, "iso": "Auto"}


def queue_row(conn, slot_at, type_="recipe", text="<b>hi</b>", ref_id=None, fields=None, status="pending"):
    conn.execute("INSERT INTO queue(slot_at, type, ref_type, ref_id, facts_json, fields_json, text_html, notify, status) "
                 "VALUES(?,?,?,?,?,?,?,0,?)", (slot_at, type_, "recipe" if ref_id else None, ref_id, "{}",
                                               json.dumps(fields or {}), text, status))


@pytest.fixture
def ctx(settings, conn, make_limiter, monkeypatch):
    import x100bot.cli
    x = SimpleNamespace(s=settings, conn=conn, lim=make_limiter(), alert=lambda k, t: None)
    monkeypatch.setattr(x100bot.cli, "Ctx", lambda s, job, **kw: x)
    return x


# publisher --------------------------------------------------------------------------------------------------------

def test_a_slot_older_than_the_grace_is_skipped(ctx):
    old = datetime.now(SGT).replace(minute=0, second=0, microsecond=0) - timedelta(hours=2)
    queue_row(ctx.conn, old.strftime("%Y-%m-%d %H:00"))
    assert "skipped" in scheduler.post_slot(ctx.s, old.strftime("%H"), old.strftime("%Y-%m-%d"))
    assert ctx.conn.execute("SELECT status FROM queue").fetchone()[0] == "skipped"


def test_a_slot_is_published_once_when_two_jobs_race(ctx):
    now = datetime.now(SGT)
    queue_row(ctx.conn, now.strftime("%Y-%m-%d %H:00"))
    results = []

    def run():
        try:
            results.append(scheduler.post_slot(ctx.s, now.strftime("%H"), force=True))
        except Exception as ex:   # the loser may find the job lock held
            results.append(f"busy: {ex}")

    threads = [threading.Thread(target=run) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(": published" in r for r in results) == 1
    assert ctx.conn.execute("SELECT status, message_id FROM queue").fetchone()[:] == ("posted", None)


def test_publishing_moves_the_repeat_window(ctx):
    ctx.conn.execute("INSERT INTO recipes(id, name, source_url, settings_hash, times_posted) VALUES(7,'K','u','h',0)")
    now = datetime.now(SGT)
    queue_row(ctx.conn, now.strftime("%Y-%m-%d %H:00"), ref_id=7)
    scheduler.post_slot(ctx.s, now.strftime("%H"), force=True)
    r = ctx.conn.execute("SELECT last_posted_at, times_posted FROM recipes WHERE id=7").fetchone()
    assert r["last_posted_at"] and r["times_posted"] == 1


def test_nothing_in_the_app_talks_to_telegram():
    import pathlib
    src = pathlib.Path(scheduler.__file__).parent
    assert not [p.name for p in src.rglob("*.py") if "api.telegram.org" in p.read_text(encoding="utf-8")]


# page -------------------------------------------------------------------------------------------------------------

def test_card_body_drops_emoji_and_hashtags_and_keeps_labels():
    subtitle, title, body = site.card_body(CARD)
    assert (subtitle, title) == ("a rainy day", "Kodachrome 64")
    assert '<div class="row"><dt>Best for</dt><dd>wet streets &amp; neon</dd></div>' in body
    assert "#recipe" not in body and "🎞" not in body and "━" not in body
    assert '<a href="https://example.com/r">Full recipe and sample photos</a>' in body
    assert '<p class="aside">Save it: IMAGE QUALITY SETTING.</p>' in body


def test_card_body_turns_numbered_and_keycap_lines_into_a_list():
    _, title, body = site.card_body("⏱ <b>DRILL</b> · ten minutes\n\n⏱ <b>Five tones</b>\n1. Find a scene.\n2. Shoot it.\n"
                                    "1️⃣ Which frame?\n<i>Reply /done to log today's assignment.</i>\n#drill #week9")
    assert title == "Five tones"
    assert body == "<ol><li>Find a scene.</li><li>Shoot it.</li><li>Which frame?</li></ol>"


def test_sheet_prints_the_stored_settings_with_meters():
    html = site.sheet(SETTINGS)
    assert "<dt>White balance</dt><dd><code>AUTO, R +2, B -4</code></dd>" in html
    assert '<code>+1.5</code><i class="meter" style="--p:58%;--z:33%"' in html     # shadow, on its -2 to +4 scale
    assert "D range priority" not in html                                             # a missing value prints no row


@pytest.fixture
def served(settings, tmp_path):
    c = db.connect(settings.data_dir / "x100bot.db")
    c.execute("INSERT INTO recipes(id, name, author, source_url, compat_label, film_simulation, settings_json, settings_hash) "
              "VALUES(7, 'Koda <chrome>', 'Someone', 'https://example.com/r', 'Made for X-Trans V', 'CLASSIC CHROME', ?, 'h')",
              (json.dumps(SETTINGS),))
    queue_row(c, "2026-10-06 08:30", text=CARD, ref_id=7, fields={"best_for": "wet streets & neon"}, status="posted")
    queue_row(c, "2026-10-06 09:00", "learning_tip", "📚 <b>LEARN</b> · light\n\n📚 <b>Read the light</b>\nLook first.\n#learn")
    c.execute("INSERT INTO kv(key, value) VALUES('alert:stock_low:2026-10-06', 'recipe stock is low')")
    server = site.make_server(settings, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()
    c.close()


def get(url):
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return r.status, r.read().decode("utf-8")
    except urllib.error.HTTPError as ex:
        return ex.code, ex.read().decode("utf-8")


def test_day_page_shows_every_card_of_that_day(served):
    status, html = get(served + "/?d=2026-10-06")
    assert status == 200
    assert '<a href="/recipe/7">Koda &lt;chrome&gt;</a>' in html and "Read the light" in html
    assert "<dt>Best for</dt><dd>wet streets &amp; neon</dd>" in html
    assert "recipe stock is low" in html                       # the day's alerts, now that no chat receives them
    assert html.index("08:30") < html.index("09:00")


def test_a_day_with_no_plan_and_a_bad_date_still_answer(served):
    assert "Nothing is planned" in get(served + "/?d=2026-10-07")[1]
    assert get(served + "/?d=not-a-date")[0] == 200


def test_library_and_recipe_pages(served):
    status, html = get(served + "/recipes")
    assert status == 200 and 'data-sim="CLASSIC CHROME"' in html and "Koda &lt;chrome&gt;" in html
    status, html = get(served + "/recipe/7")
    assert status == 200 and "<code>CLASSIC CHROME</code>" in html and 'href="https://example.com/r"' in html
    assert '<a href="/?d=2026-10-06">2026-10-06</a>' in html


def test_unknown_paths_are_404_and_the_page_never_writes(served, settings):
    for path in ("/nope", "/recipe/999", "/recipe/7/../../etc", "/recipe/abc"):
        assert get(served + path)[0] == 404
    assert get(served + "/healthz") == (200, "ok")
    assert get(served + "/site.css")[0] == 200
    assert get(served + "/motion.css")[0] == 200
    with pytest.raises(Exception):
        site.Site(settings).conn().execute("DELETE FROM recipes")
