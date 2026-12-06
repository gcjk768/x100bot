# x100bot

A small scheduled app that teaches one photographer in Singapore to use a Fujifilm X100VI well. Each day it plans a set of cards (film simulation recipes, composition lessons, X100VI handling tips, practice drills, and a daily plan built around Singapore's light and weather) and serves them on its own web page, together with the whole recipe library. It runs in Docker on a UGREEN NAS.

It used to post to a Telegram topic and critique photos in a private chat. Both were removed on 2026-12-06: the app now makes no Telegram call at all, and the page is the only way to read it.

Everything it shows is verified: recipe settings are copied from the source page and printed by the app, camera facts and menu names come only from the official manual, photographers are described only from pages the bot opened, every link is checked, and nothing is ever downloaded or re uploaded (each card links to the original page for the photos). Claude writes only the short teaching text, in two or three batched calls a day, and deterministic guardrails check every word of it.

## Setup

1. **Claude.** On your PC run `claude setup-token` and put the token in `.env` as `CLAUDE_CODE_OAUTH_TOKEN`. (Or set `ANTHROPIC_API_KEY` and `claude.auth: apikey` in config.yaml.)
2. **Build and check.**
   ```
   docker compose build
   docker compose run --rm x100bot x100bot seed            # builds the starting library, once, within its page budget
   docker compose run --rm x100bot x100bot status
   docker compose up -d
   ```
3. **Open the page** at `http://<nas>:8799/`.

### Adding it to an existing compose file

If you already run pddbot (or any other bot) from one compose file, copy the `x100bot` service block from `docker-compose.yml` into it, keep `./data`, `./config.yaml` and `./data/claude_home` pointing at this folder, and give it its own `env_file`. Both share no state, so they can live in one stack.

## Reading `x100bot status`

```
Budgets today (2026-10-02):
  web        150/150        every website together, link checks included
  openmeteo  2/6
  claude     3/3            scheduled calls: research, compose, one retry
Cooldowns: web:www.fujifilm-x.com until 2026-10-02 23:44 (HTTP 403 ...)
Library stock (min_stock):
  recipe         57 (40)
  photographer   11 (10)
  camera_tip     57 (20)
  video          20 (10)
Queue for 2026-10-02: 07:00 brief posted, 08:00 recipe pending ...
Next sources: 2026-10-03 05:00 ...
```

A cooldown means a site answered 429 or 403, or failed three times in a row; the bot leaves it alone for 24 hours and notes it once (log, vault, and the foot of that day's page). `LOW` next to a stock line means the next plan run may call research, and slots of that type are filled with a learning tip until stock returns.

## Changing the day

* **Hours and types**: `schedule.slots` in `config.yaml` maps `"HH": type`. `sunday_overrides` replaces types on Sundays (default: the 21:00 learning tip becomes the weekly recap). Types: brief, recipe, camera_tip, composition, photographer, video_lesson, drill, golden_hour, learning_tip, review, weekly_recap.
* **Places**: `library/spots.yaml`. The bot never suggests a place that is not in this file. Themes use the keys from the curriculum.
* **Curriculum**: `library/curriculum.yaml`, 12 weekly themes starting on `learning.start_date` (a Monday); after week 12 it repeats one level deeper.
* **Fallback copy**: `library/fallbacks.yaml` is what gets shown when Claude is unavailable, so the day is never empty.
* **Channels**: `sources.youtube_channels` with each channel's id. Videos are kept only when YouTube's oEmbed confirms the channel.

## The page

`x100bot/site.py` serves three views on port 8799 (`SITE_PORT` in `.env` changes it), read only, from the same container as the scheduler, with nothing but the standard library:

* `/` is today: every card of the day in time order. `/?d=2026-11-21` or the date picker opens any earlier day.
* `/recipes` is the library: every stored recipe, with a search box and one filter per film simulation.
* `/recipe/<id>` is one recipe as a data sheet in the order of the camera's IMAGE QUALITY SETTING menu, with a link to the source page and the days it was featured.

There is no login: keep the port on the LAN or a tailnet. The publish job still runs at each slot time; it sends nothing, it marks the slot posted, which moves the repeat windows and writes the vault note.

## Why the limits exist

Every request to a website, Open-Meteo and Claude goes through `x100bot/ratelimit.py`, with state in SQLite so a restart never resets a budget. Websites get one request at a time, 6 to 12 seconds apart per domain, robots.txt is obeyed, feeds and index pages are fetched at most once a day with conditional GET, recipe and manual pages are cached forever, link checks for 14 days, and the whole app makes at most 150 web requests a day. Claude is called at most three times a day. `x100bot/config.py` refuses to start if any limit is set looser than its floor. A slow day is fine. Hammering a small blog is not.

## Where the live pages differ from the brief

Noted during the build, 1 and 2 October 2026:

* **fujifilm-x.com answers HTTP 403** to the bot's user agent (the specifications page and the firmware page both live there). The bot put the host in a 24 hour cooldown and never retried through a proxy. The facts the brief quotes from the specifications page are kept with that URL; every fact the manual at fujifilm-dsc.com also states is cross cited to the manual, which the bot can read. The Monday firmware job therefore usually ends in a log line; the manual's Firmware Updates page is the fallback source of truth.
* **WHITE BALANCE shift and MONOCHROMATIC COLOR ranges** appear in the manual only as screenshots. The grids count 19 positions per axis for WB SHIFT (so -9 to +9) and 37 for MONOCHROMATIC COLOR (so -18 to +18). Both are stored with a note saying so.
* **The manual's menu headings use an icon font** (`<span class="fficn..">`), which `tools/build_menus.py` strips. `camera/menus.yaml` holds 230 menu items with page and anchor, plus every capitalised option word from those pages (GRID 9, AUTO1, MECHANICAL SHUTTER) for the compose guardrail.
* **Fuji X Weekly recipe pages**: the `<h1>` is the site name, so the recipe name comes from `og:title`. Some posts hold several recipes (for example Vibrant Arizona and Indoor Angouleme, each in an X-Trans V and an X-Trans IV version); each block is named by its caption line, the X-Trans V version is kept, and each gets a `#name` link on the same page. Older posts put the film simulation alone on the first line and title the post "...Recipe: Name". Some settings list a value per sensor ("Strong (X-Trans IV), Weak (X-Trans V)"); the X-Trans V value is used. All of this lives in one function, `extract()` in `x100bot/library/parsers/fujixweekly.py`.
* **Credit**: some recipes were created by readers and published by Ritchie Roesch (Easy Reala Ace thanks "Nathalie" in its text). The bot credits the page's byline author, the only author the page states in a machine readable way; the link carries the full credit.
* **The recipe indexes are sorted by film simulation**, so the sources job takes new links in a date seeded shuffle for variety.
* **The Fuji X Weekly feed carries full post bodies**, so a recipe published in the feed is parsed from the feed itself.
* **astral** computes golden and blue hour on the UTC date, which puts the Singapore morning golden hour on the wrong day; `light.py` picks the event on the local date.
* **Claude Code CLI**: `--json-schema` takes the schema text, not a file path. On Windows the npm shim is a `.cmd`; the wrapper runs `bin/claude.exe` directly. In the container the native installer is used.
* **Photographer sites**: several official homepages are JavaScript rendered and give almost no text (Meyerowitz, Moriyama, Webb); their about pages are needed for notes. equinoxgallery.com blocks robots.txt with 403; valeriejardinphotography.com disallows crawling in robots.txt, so both are left out.

## Test fixtures

Fixture pages in `tests/fixtures/fujixweekly/` are trimmed by `tools/trim_fixture.py` to the parts the parser reads: the title, the byline, the settings paragraphs and their caption lines, and index links. No article text or photos are kept in this repository.

## Development

```
pip install -e ".[dev]"
python -m pytest -q
x100bot plan --date 2026-10-05 --dry-run --offline     # a full day from the library and fallbacks, no network
x100bot plan --date 2026-10-05 --dry-run               # same with weather and one Claude compose call
x100bot eval                                           # the compose guardrails on the golden fixtures
```

If `VAULT_DIR` is set (an Obsidian vault mounted into the container, NAS: `/volume1/<USER>/Obsidian/x100bot`), the bot keeps its movement log and memory there: one line per event in `Activity/YYYY/MM/YYYY-MM-DD.md` (published slots, plans, sources runs, alerts), one note per posted item in `Recipes/` and `Lessons/` with an append-only History, and `Home.md`. The daily compose call gets the newest Activity lines (capped at 4,000 characters) as memory so recipes and lessons are not repeated. Best effort only; the vault never breaks a run.
