# BBbot — BeyondBytes Bot

BBbot is a Telegram bot for a single supergroup with forum topics. It provides configurable, auditable giveaways, per-topic RSS delivery with instant alerts and AI digests, media libraries and ratings, community games, coding tools, personal collections, and automated weekly community recaps.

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

### Media libraries and community activity

- Action buttons on anime, manga/manhwa/manhua, movie/TV, comic, and book cards save planned, in-progress, and completed items or ratings.
- Per-member progress, 1–10 ratings, community favorites, recommendations, and backlog roulette persist in SQLite.
- Native anonymous polls, categorized trivia quizzes, duplicate-answer protection, cumulative scores, and streak leaderboards.
- Admin-created 2/4/8/16-entry bracket tournaments with one changeable vote per member per match and admin-controlled advancement.

### Coding tools and personal collections

- Reply-to-code Gemini commands for explanations, reviews, and debugging, plus technology comparisons.
- GitHub repository cards and recent-release changelogs, with an optional token for higher API limits.
- Per-topic shared code snippets with owner/admin replacement and deletion permissions.
- Per-member software, app, repository, tool, website, and recommendation collections. Items enter community recaps only after explicit sharing.

### Weekly community recap

- Configurable weekly UTC schedule; Sunday at 18:00 UTC by default.
- Includes library activity, newly rated favorites, weekly trivia leaders, new shared snippets, bracket champions, and explicitly shared collection items.
- Posts to the General topic only when there is activity, supports an admin preview in any topic, restores its schedule after restarts, and retries failed delivery.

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

All management and configuration commands are admin-only. Ordinary members can use media lookups, their own libraries and collections, trivia and bracket voting, GitHub lookups, and shared snippets. AI assistant commands, custom polls, bracket creation/advancement, and recap controls require an admin.

Use `/help` to receive the complete categorized command guide, including every command's description, usage, and admin requirements. Use `/help <category>` for one section or `/help <command>` for a single command. Categories are `basics`, `media`, `community`, `coding`, `rss`, `giveaways`, and `recap`.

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

## Community and coding guide

### Libraries, ratings, and games

Media detail cards include **Plan**, **Start**, **Done**, and **Rate** buttons. These in-memory card buttons expire after 24 hours or a restart; run the search again if Telegram reports an expired card.

| Command | Purpose |
|---|---|
| `/mylist` or `/library` | Show your saved titles, status, progress, and ratings |
| `/rate <title> <1–10>` | Rate a title manually |
| `/progress <title> <number>` | Set episode/chapter progress and mark it in progress |
| `/groupfavorites [type]` | Show aggregated community ratings |
| `/recommend [type]` | Show community-rated titles not already in your library |
| `/roulette [type]` | Pick a random title from your planned list |
| `/trivia [category]` | Start a non-anonymous scored Telegram quiz |
| `/quizleaderboard` | Show cumulative correct answers and best streaks |
| `/bracket status` | Show the current tournament match and voting buttons |

Media types are `anime`, `eac`, `comic`, `book`, `tmdb`, and `other`. Trivia categories are `anime`, `movies`, `tv`, `coding`, `comics`, `manga`, `tech`, `windows`, `mac`, `linux`, `android`, `ios`, and `music`.

Admins can create polls and brackets:

```text
/poll Best movie this year? | Movie A | Movie B | Movie C
/bracket create Best anime | A | B | C | D
/bracket close
/bracket close a
/bracket cancel
```

Brackets require 2, 4, 8, or 16 unique entries. Members can change their vote while a match is open. `/bracket close a` or `b` resolves a tie; without a tie-break, the higher-vote entry advances.

### Coding and collections

| Command | Purpose |
|---|---|
| `/explain [code/concept]` | **Admin:** explain typed content or a replied-to message |
| `/review [code]` | **Admin:** review typed or replied-to code |
| `/debug [error/code]` | **Admin:** get structured debugging help |
| `/compare <A> vs <B>` | **Admin:** compare technologies, devices, apps, or platforms |
| `/repo <owner/repository>` | Show a GitHub repository summary |
| `/changelog <owner/repository>` | Show up to five recent GitHub releases |
| `/snippet <name>` | Retrieve a shared snippet |
| `/snippets` | List snippets in the current topic |
| `/snippet save <name> <code>` | Save inline code |
| `/snippet save <name> [language]` | Save replied-to code with an optional language |
| `/snippet delete <name>` | Delete your snippet; admins can delete any snippet |
| `/stash` | List your personal collection |
| `/stash <category>` | Filter your collection by category |
| `/stash search <text>` | Search your own names and notes |
| `/stash remove <id>` | Remove your own collection item |
| `/stash share <id>` | Post and include an item in shared recap recommendations |
| `/stash unshare <id>` | Keep an item personal and exclude it from future recaps |

Collection example:

```text
/stash add app Signal | https://signal.org | Private messaging
/stash add repo python/cpython | https://github.com/python/cpython | Python source
```

Categories are `software`, `app`, `repo`, `recommendation`, `tool`, `website`, and `other`. Collection commands show only the calling member's records. Group messages themselves remain visible to the group; sharing controls recap inclusion, not Telegram message visibility.

The AI commands `/explain`, `/review`, `/debug`, and `/compare` are admin-only and use the existing `GEMINI_API_KEY`. GitHub lookups work without authentication within public rate limits; `GITHUB_TOKEN` is optional.

### Weekly recap

`/recapnow` posts the last seven days of activity in the current topic. `/recaptime` displays the schedule; `/recaptime friday 20:30` changes it to Friday at 20:30 UTC. Both commands are admin-only.

The scheduled recap posts in General and skips completely quiet weeks. Personal collection entries are excluded unless their owner used `/stash share`.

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
| `GITHUB_TOKEN` | optional | Higher public GitHub API rate limits |
| `RECAP_DAY` | `sunday` | Initial weekly recap weekday |
| `RECAP_TIME` | `18:00` | Initial weekly recap UTC time |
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

Tests use isolated in-memory SQLite databases. They cover legacy migrations, atomic multi-winner draws, deadlines and rerolls, job-name isolation, URL normalization and SSRF blocking, feed filters and cross-feed deduplication, quiet hours, source diversity, partial digest retries, media libraries and ratings, trivia scoring, bracket votes, snippet permissions, personal collections, and weekly recap generation/scheduling. No live Telegram token or external network is required.
