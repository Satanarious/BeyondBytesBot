# BBbot — BeyondBytes Bot

BBbot is a Telegram bot for a single supergroup with forum topics. It provides configurable, auditable giveaways and per-topic RSS delivery with instant alerts, breaking-news triggers, and article-aware daily AI digests.

All state is stored in SQLite at `data/bbbot.db`. Existing databases are migrated automatically and existing commands remain available.

## Features

### Giveaways

- Guided creation with preview and editing before publication.
- One prize or up to 10 prizes with quantities; as many as 100 total winners.
- Immediate or scheduled start, configurable duration, and optional admin exclusion.
- Join and Leave buttons, debounced participant counts, and automatic reminders 24 hours and 1 hour before closing.
- Atomic draw transitions prevent duplicate draws from repeated jobs.
- Public fair-draw commitment: `SHA256(seed)` is committed before the draw; the seed is revealed in the result.
- Deterministic HMAC-SHA256 participant ranking supports multiple winners without replacement.
- Optional winner-claim windows, claim buttons, and automatic rerolls for expired claims.
- Manual end, extend, cancel, single-position reroll, or full reroll.
- Restart recovery for scheduled starts, draws, result announcements, and claim deadlines.
- Winner-history CSV export, audit trail, and independent initial-draw verification.

### RSS and digests

- Per-topic defaults with optional per-feed overrides: `digest`, `instant`, `breaking`, or `paused`.
- Include and exclude filters; separate keywords trigger breaking alerts in `breaking` mode.
- Quiet hours with IANA timezones and per-feed immediate-post hourly limits.
- Conditional `ETag` / `Last-Modified` requests, bounded concurrent polling, exponential failure backoff, and per-feed intervals.
- Canonical URL and GUID deduplication, plus conservative cross-feed headline matching.
- Feed previews before subscribing, inline management, health status, and manual tests.
- Digest candidate ranking uses recency, include-keyword relevance, source weights, and source diversity.
- Gemini summarizes extracted article text where available; extracted/feed text is treated as untrusted input. Extractive summaries are used when Gemini is unavailable.
- Rich-message delivery when supported, with per-item photo/text fallback. Successful items are acknowledged individually and only unsuccessful items are retried.
- Public-network-only URL validation, redirect validation, response-size limits, and private/loopback address blocking.

## Quick start

Requirements: Python 3.10+ and a Telegram supergroup with Topics enabled.

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
# A missing .env is created automatically from .env.example on startup.
# You can also copy it manually if you prefer to edit it before the first run.
python bot.py
```

Create the bot through `@BotFather`, add it to the group, and promote it with permission to post in every topic. Set `BB_GROUP_ID` to the supergroup ID; otherwise the bot can auto-lock when its stored data belongs to one group.

All management commands are admin-only. Ordinary members can use Join, Leave, winner-claim buttons, and the media lookup commands.

## Giveaway guide

Run `/createnewgiveaway` in the desired topic. The wizard asks for:

1. **Prizes:** one per line. Use `Prize name | 3` for three winners of that prize.
2. **Description:** optional.
3. **Image:** optional.
4. **Start:** `now` or UTC `YYYY-MM-DD HH:MM`.
5. **Duration:** examples `45m`, `2h`, `1d 12h`.
6. **Claim window:** examples `24h`, `2d`, or `0` to disable expiry.

The preview allows every field to be edited and administrators to be included or excluded before publishing. Scheduled giveaways publish their public Join announcement when they start.

### Giveaway commands

| Command | Purpose |
|---|---|
| `/listgiveaways` | List scheduled, running, and drawing giveaways |
| `/cancelgiveaway <id>` | Cancel a scheduled or running giveaway |
| `/endgiveaway <id>` | Close entries and draw immediately |
| `/extendgiveaway <id> <duration>` | Extend a running giveaway |
| `/rerollgiveaway <id> <position>` | Replace one winner with an eligible participant |
| `/rerollgiveaway <id> all` | Reroll all current positions |
| `/giveawayhistory` | Show recent completed/cancelled giveaways |
| `/exportgiveaway <id>` | Download complete winner history as CSV |
| `/giveawayaudit <id>` | Show commitments, hashes, and lifecycle events |
| `/verifygiveaway <id>` | Verify the seed commitment, participant snapshot, and initial ranking |

Rerolls exclude every previous winner of that giveaway. Claimed winners can be replaced manually by an admin; expired pending winners are rerolled automatically. A result announces the revealed seed and participant-set SHA256 hash. The verification command recomputes the initial ranking from the stored participant snapshot.

## RSS guide

### Subscribe and manage

`/subscribe <url> [digest|instant|breaking]` fetches a preview and asks for confirmation. Existing entries are marked as seen, so only future articles are delivered.

The `/list` and `/feeds` commands provide inline mode, test, and removal controls.

| Command | Purpose |
|---|---|
| `/unsubscribe <id\|url>` | Remove a feed and its pending articles |
| `/list` or `/feeds` | List/manage feeds in the current topic |
| `/listall` | List feeds in every topic |
| `/feedhealth` | Show errors, last success, and next polling time |
| `/feedtest <id>` | Fetch a feed now and show a small preview |
| `/updatetime <duration>` | Set the default polling interval, 30 seconds–24 hours |
| `/feedinterval <id> <duration\|default>` | Override polling for one feed |
| `/feedrate <id> <0–100>` | Set immediate-post hourly limit; 0 holds immediate posts |
| `/feedweight <id> <0.1–10>` | Change the source's digest ranking weight |
| `/feedquiet` | Show quiet-hours configuration |
| `/feedquiet <HH:MM-HH:MM> [timezone]` | Set quiet hours for immediate posts |
| `/feedquiet off` | Disable quiet hours |
| `/timetopost <HH:MM>` | Set the global daily digest time in UTC |
| `/digestnow` | Process this topic's current digest queue immediately |

Example: `/feedquiet 22:00-08:00 Asia/Kolkata`. Quiet hours apply to instant and breaking posts, not the daily digest.

### Delivery modes

Set the topic default:

```text
/feedmode topic digest
/feedmode topic instant
/feedmode topic breaking
/feedmode topic paused
```

Override one feed, or return it to the topic default:

```text
/feedmode 3 instant
/feedmode 3 default
```

- `digest`: collect stories for the daily digest.
- `instant`: post each accepted story immediately, subject to quiet hours and rate limits.
- `breaking`: immediately post stories matching breaking keywords; collect other accepted stories for the digest.
- `paused`: retain the subscription without collecting or posting.

### Filters

```text
/feedfilter 3 include ai, robotics, open source
/feedfilter 3 exclude podcast, sponsored
/feedfilter 3 breaking urgent, outage, critical
/feedfilter 3 clear include
/feedfilter 3 clear all
```

Include filters restrict all collected stories. Exclude filters are applied next. Breaking keywords only control immediate delivery when the effective mode is `breaking`.

## Configuration

`.env.example` documents all options. The important settings are:

| Variable | Default | Purpose |
|---|---|---|
| `BOT_TOKEN` | required | BotFather token |
| `BB_GROUP_ID` | auto | Lock the bot to one supergroup |
| `RSS_POLL_SECONDS` | `300` | Initial default feed interval |
| `RSS_POLL_CONCURRENCY` | `5` | Maximum concurrent feed checks, 1–20 |
| `ARTICLE_FETCH_CONCURRENCY` | `4` | Concurrent article-text downloads, 1–10 |
| `RSS_ALLOW_PRIVATE_NETWORKS` | `0` | Allow private URLs only for a deliberately isolated test setup |
| `GIVEAWAY_PIN_RESULTS` | `0` | Pin the final result message when the bot has pin permission |
| `GEMINI_API_KEY` | optional | Enables AI summaries; fallback works without it |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | Primary Gemini model |
| `DIGEST_GAP_SECONDS` | `90` | Delay between topics during scheduled digests |

Do not enable private-network fetching on a bot exposed to untrusted administrators. Redirect destinations and DNS results are checked on every request; feed, article, and error responses are size-bounded.

## Data, upgrades, and backups

On startup, BBbot creates `data/` if necessary and copies `.env.example` to `.env` only when `.env` is missing. Existing configuration is never overwritten. After a valid bot token is configured, `db.init_db()` creates `data/bbbot.db` and all required tables automatically, or migrates the existing database in place.

Only `data/.gitkeep` is tracked in the open-source repository. The real `.env`, database, SQLite sidecar files, and other runtime data remain ignored, so normal `git pull` operations preserve them. Do not force-add the live database or `.env` to Git.

Back up before deploying a major upgrade:

```bash
# Linux
sqlite3 /opt/bbbot/data/bbbot.db ".backup '/opt/bbbot/data/bbbot-backup.db'"

# Or stop the bot and copy data/bbbot.db normally.
```

The code adds `net_utils.py` and a `tests/` directory to the original layout. No data files, `.env`, virtual environments, or bytecode caches belong in Git.

## Deployment with systemd

A template is included as `bbbot.service` and assumes `/opt/bbbot`:

```bash
sudo cp /opt/bbbot/bbbot.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now bbbot
sudo systemctl status bbbot
journalctl -u bbbot -f
```

After updates:

```bash
cd /opt/bbbot
git pull
. .venv/bin/activate
pip install -r requirements.txt
python -m unittest discover -s tests -v
sudo systemctl restart bbbot
```

## Tests

```bash
python -m unittest discover -s tests -v
python -m compileall -q .
```

Tests use isolated in-memory SQLite databases. They cover legacy migrations, atomic multi-winner draws, deadlines and rerolls, job-name isolation, URL normalization and SSRF blocking, feed filters and cross-feed deduplication, quiet hours, source diversity, and partial digest retries. No live Telegram token or external network is required.
