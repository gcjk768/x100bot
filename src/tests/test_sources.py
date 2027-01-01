from types import SimpleNamespace

from x100bot.library import sources

BLOCK = ("Film Simulation: {sim}<br>Grain Effect: Weak, Small<br>Color Chrome Effect: Strong<br>"
         "Color Chrome FX Blue: Weak<br>White Balance: Daylight, +2 Red &amp; -4 Blue<br>Dynamic Range: DR400<br>"
         "Highlight: -1<br>Shadow: +1<br>Color: +2<br>Sharpness: -2<br>High ISO NR: -4<br>{clarity}"
         "ISO: Auto, up to ISO 6400<br>Exposure Compensation: +1/3")
ITEM = ("<item><title>{title}</title><link>https://fujixweekly.com/2026/12/01/{slug}/</link>"
        "<content:encoded><![CDATA[<p><strong>" + BLOCK + "</strong></p>]]></content:encoded></item>")
FEED = ('<?xml version="1.0" encoding="UTF-8"?><rss version="2.0" '
        'xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel><title>Fuji X Weekly</title>{}</channel></rss>')


def feed(*items):
    return FEED.format("".join(ITEM.format(title=t, slug=slug, sim=sim, clarity=clarity) for t, slug, sim, clarity in items))


def test_feed_takes_only_recipes_for_a_known_camera_and_leaves_rejects_for_the_index_crawl(settings, conn):
    text = feed(("Good Look — A Fujifilm X100VI (X-Trans V) Film Simulation Recipe", "good", "Classic Chrome", "Clarity: 0<br>"),
                ("Broken Look — A Fujifilm X100VI (X-Trans V) Film Simulation Recipe", "broken", "Reala Ace", ""),
                # valid settings, but the feed cannot know the sensor of a camera this bot has never heard of
                ("Forte Look — A Fujifilm X-T6 Film Simulation Recipe", "forte", "Classic Neg.", "Clarity: 0<br>"))
    x = SimpleNamespace(s=settings, conn=conn, lim=SimpleNamespace(clock=lambda: 0.0),
                        web=SimpleNamespace(get=lambda url, refresh=None: SimpleNamespace(text=text)))
    assert sources.refresh_feeds(x) == {"feed_recipes": 1}
    assert [(r["name"], r["compat_label"]) for r in conn.execute("SELECT * FROM recipes")] == \
           [("Good Look", "Made for X-Trans V")]
    # only a page that gave valid recipes is done; a reject marked "parsed" here was never fetched by the index crawl
    assert sources.parsed_urls(conn) == {"https://fujixweekly.com/2026/12/01/good/"}
