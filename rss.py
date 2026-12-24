"""RSS subscriptions, secure polling, delivery rules, and health controls."""

import asyncio
import calendar
import html
import logging
import os
import re
import secrets
import time
from datetime import datetime, time as dt_time, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import aiohttp
import feedparser
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions, Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

import db
from digest import get_digest_time
from guard import admin_command, allowed_chat_id, check_admin, is_meant_for
from net_utils import (
    canonicalize_url, fetch_bytes, html_to_text, keywords_match, parse_keywords,
    validate_remote_url,
)
from utils import get_thread_id, humanize_duration

log = logging.getLogger("bbbot.rss")

POLL_JOB_NAME = "rss_poller"
POLL_MIN = 30
POLL_MAX = 24 * 3600
DELIVERY_MODES = ("digest", "instant", "breaking", "paused")
_UA = "BBbot/2.0 (RSS reader bot for a Telegram group)"
_TIMEOUT = aiohttp.ClientTimeout(total=35, connect=10)
_MAX_LINKS_PER_POLL = 5
_MAX_NEW_SCAN = 50
_MAX_FEED_BYTES = 3_000_000
_URL_RE = re.compile(r"^https?://", re.I)
_IMG_SRC_RE = re.compile(r"<img[^>]+src=[\"']([^\"']+)[\"']", re.I)
_INTERVAL_PART = re.compile(r"\s*(\d+)\s*([smh]?)\s*", re.I)
_CLOCK_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_SESSION = None
_SESSION_LOCK = asyncio.Lock()
_HOST_SEMAPHORES = {}
_SUBSCRIBE_CACHE = {}


def _env_int(name, default, low, high):
    try:
        return max(low, min(int(os.getenv(name) or default), high))
    except (TypeError, ValueError):
        return default


POLL_CONCURRENCY = _env_int("RSS_POLL_CONCURRENCY", 5, 1, 20)


async def get_session():
    global _SESSION
    if _SESSION is None or _SESSION.closed:
        async with _SESSION_LOCK:
            if _SESSION is None or _SESSION.closed:
                _SESSION = aiohttp.ClientSession(
                    timeout=_TIMEOUT, headers={"User-Agent": _UA}, trust_env=False,
                )
    return _SESSION


async def close_session():
    global _SESSION
    if _SESSION is not None and not _SESSION.closed:
        await _SESSION.close()
    _SESSION = None


def _entry_image(entry):
    for key in ("media_thumbnail", "media_content"):
        for media in entry.get(key) or []:
            url = str(media.get("url") or "").strip()
            if url.startswith(("http://", "https://")):
                return url
    for enclosure in entry.get("enclosures") or []:
        url = str(enclosure.get("href") or enclosure.get("url") or "").strip()
        kind = str(enclosure.get("type") or "")
        if url.startswith(("http://", "https://")) and (
            "image" in kind or url.lower().split("?")[0].endswith((".jpg", ".jpeg", ".png", ".webp", ".gif"))
        ):
            return url
    blobs = [entry.get("summary") or ""]
    blobs.extend(
        content.get("value") or "" for content in (entry.get("content") or [])
        if isinstance(content, dict)
    )
    for blob in blobs:
        match = _IMG_SRC_RE.search(blob)
        if match and match.group(1).startswith(("http://", "https://")):
            return html.unescape(match.group(1).strip())
    return None


def _entry_datetime(entry):
    for key in ("published_parsed", "updated_parsed", "created_parsed"):
        value = entry.get(key)
        if value:
            try:
                return datetime.fromtimestamp(calendar.timegm(value), timezone.utc).isoformat()
            except (TypeError, ValueError, OverflowError):
                pass
    return None


def _normalize_entry(entry):
    link = str(entry.get("link") or entry.get("id") or "").strip()
    if not link.startswith(("http://", "https://")):
        return None
    canonical = canonicalize_url(link)
    guid = str(entry.get("id") or entry.get("guid") or "").strip()
    title = " ".join(str(entry.get("title") or "Untitled").split()) or "Untitled"
    content_blobs = [entry.get("summary") or ""]
    content_blobs.extend(
        content.get("value") or "" for content in (entry.get("content") or [])
        if isinstance(content, dict)
    )
    excerpt = html_to_text("\n".join(content_blobs), limit=2500)
    categories = ",".join(
        str(tag.get("term") or "").strip() for tag in (entry.get("tags") or [])
        if isinstance(tag, dict) and tag.get("term")
    )
    return {
        "link": link, "canonical_link": canonical, "title": title,
        "image": _entry_image(entry), "guid": guid,
        "entry_key": ("guid:" + guid) if guid else ("url:" + canonical),
        "excerpt": excerpt, "published_at": _entry_datetime(entry),
        "categories": categories,
    }


async def fetch_feed_document(url, subscription=None):
    session = await get_session()
    headers = {}
    if subscription:
        if subscription.get("etag"):
            headers["If-None-Match"] = subscription["etag"]
        if subscription.get("last_modified"):
            headers["If-Modified-Since"] = subscription["last_modified"]
    result = await fetch_bytes(
        session, url, headers=headers, max_bytes=_MAX_FEED_BYTES,
    )
    if result.status == 304:
        return {
            "title": subscription.get("title") if subscription else url,
            "entries": [], "not_modified": True,
            "etag": result.headers.get("ETag"),
            "last_modified": result.headers.get("Last-Modified"),
            "final_url": result.url,
        }
    parsed = await asyncio.to_thread(feedparser.parse, result.body)
    if getattr(parsed, "bozo", False) and not parsed.entries:
        raise ValueError(f"invalid feed: {str(parsed.bozo_exception)[:200]}")
    entries = []
    for raw_entry in (parsed.entries or [])[:_MAX_NEW_SCAN]:
        try:
            normalized = _normalize_entry(raw_entry)
        except Exception as exc:
            log.debug("skipping malformed feed entry: %s", exc)
            continue
        if normalized:
            entries.append(normalized)
    if not entries:
        raise ValueError("feed has no entries with usable HTTP(S) links")
    try:
        title = (parsed.feed.get("title") or "").strip()
    except Exception:
        title = ""
    return {
        "title": title or url, "entries": entries, "not_modified": False,
        "etag": result.headers.get("ETag"),
        "last_modified": result.headers.get("Last-Modified"),
        "final_url": result.url,
    }


async def fetch_feed_entries(url):
    document = await fetch_feed_document(url)
    return document["title"], document["entries"]


async def fetch_feed(url):
    """Backward-compatible (title, [(link, title, image), ...]) API."""
    title, entries = await fetch_feed_entries(url)
    return title, [(e["link"], e["title"], e["image"]) for e in entries]


# --------------------------------------------------------------- scheduling --

def get_poll_interval(default=300):
    try:
        interval = int(db.get_setting("rss_poll_seconds", str(default)))
    except (TypeError, ValueError):
        interval = int(default)
    return max(min(interval, POLL_MAX), POLL_MIN)


def _subscription_interval(subscription):
    return max(POLL_MIN, min(subscription.get("poll_seconds") or get_poll_interval(), POLL_MAX))


def _next_poll(subscription, *, failed=False):
    interval = _subscription_interval(subscription)
    if failed:
        failures = int(subscription.get("failure_count") or 0) + 1
        interval = min(6 * 3600, interval * (2 ** min(failures, 5)))
        interval += subscription["id"] % 30  # deterministic retry jitter
    return (datetime.now(timezone.utc) + timedelta(seconds=interval)).isoformat()


def _next_poll_after_failure(subscription, error=None):
    candidate = _next_poll(subscription, failed=True)
    headers = getattr(error, "headers", None) or {}
    retry_after = headers.get("Retry-After")
    if retry_after:
        retry_at = None
        try:
            retry_at = datetime.now(timezone.utc) + timedelta(seconds=max(0, int(retry_after)))
        except (TypeError, ValueError):
            try:
                retry_at = parsedate_to_datetime(retry_after)
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=timezone.utc)
            except (TypeError, ValueError):
                pass
        if retry_at and retry_at.isoformat() > candidate:
            return retry_at.isoformat()
    return candidate


def _host_semaphore(url):
    host = (urlsplit(url).hostname or "unknown").lower()
    return _HOST_SEMAPHORES.setdefault(host, asyncio.Semaphore(2))


def reschedule_poll(job_queue, seconds):
    for job in job_queue.jobs():
        if job.name == POLL_JOB_NAME:
            job.schedule_removal()
    job_queue.run_repeating(poll_all, interval=seconds, first=5, name=POLL_JOB_NAME)


def _effective_mode(subscription):
    if subscription.get("delivery_mode"):
        return subscription["delivery_mode"]
    return db.get_topic_settings(
        subscription["chat_id"], subscription["thread_id"]
    )["delivery_mode"]


def _filter_text(entry):
    return "\n".join([
        entry.get("title") or "", entry.get("excerpt") or "",
        entry.get("categories") or "",
    ])


async def check_feed(context, subscription):
    if not is_meant_for(subscription["chat_id"]):
        return
    if _effective_mode(subscription) == "paused":
        db.update_subscription(subscription["id"], next_poll_at=_next_poll(subscription))
        return
    document = await fetch_feed_document(subscription["url"], subscription)
    next_poll = _next_poll(subscription)
    if document["not_modified"]:
        db.record_feed_success(
            subscription["id"], document.get("etag"), document.get("last_modified"), next_poll,
        )
        return
    if document.get("title") and document["title"] != subscription.get("title"):
        db.update_subscription_title(subscription["id"], document["title"])
        subscription["title"] = document["title"]

    unseen = [
        entry for entry in document["entries"]
        if not db.entry_seen(subscription["id"], entry["entry_key"], entry["canonical_link"])
    ]
    # Prefer the newest five, but queue those five oldest-first for readable instant alerts.
    for entry in reversed(unseen[:_MAX_LINKS_PER_POLL]):
        text = _filter_text(entry)
        excluded = keywords_match(text, subscription.get("exclude_keywords"))
        includes = parse_keywords(subscription.get("include_keywords"))
        if excluded or (includes and not keywords_match(text, includes)):
            db.add_seen_entry(subscription["id"], entry)
            continue
        if db.story_duplicate(
            subscription["chat_id"], subscription["thread_id"],
            entry["canonical_link"], entry["title"],
        ):
            db.add_seen_entry(subscription["id"], entry)
            continue
        mode = _effective_mode(subscription)
        kind = "digest"
        if mode == "instant":
            kind = "instant"
        elif mode == "breaking" and keywords_match(text, subscription.get("breaking_keywords")):
            kind = "breaking"
        db.queue_article(
            subscription["chat_id"], subscription["thread_id"], entry["link"], entry["title"],
            entry.get("image"), sub_id=subscription["id"], entry_key=entry["entry_key"],
            canonical_link=entry["canonical_link"], source_title=subscription.get("title"),
            excerpt=entry.get("excerpt"), published_at=entry.get("published_at"),
            delivery_kind=kind,
        )
        db.register_story(
            subscription["chat_id"], subscription["thread_id"],
            entry["canonical_link"], entry["title"],
        )
        db.add_seen_entry(subscription["id"], entry)
    db.record_feed_success(
        subscription["id"], document.get("etag"), document.get("last_modified"), next_poll,
    )


async def _check_one(context, subscription, semaphore):
    async with semaphore:
        async with _host_semaphore(subscription["url"]):
            try:
                await check_feed(context, subscription)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning(
                    "feed check failed for %s (sub %s, topic %s): %s",
                    subscription["url"], subscription["id"], subscription["thread_id"], exc,
                )
                db.record_feed_failure(subscription["id"], exc, _next_poll_after_failure(subscription, exc))


async def poll_all(context):
    subscriptions = [s for s in db.due_subscriptions() if is_meant_for(s["chat_id"])]
    if subscriptions:
        semaphore = asyncio.Semaphore(POLL_CONCURRENCY)
        await asyncio.gather(*(_check_one(context, sub, semaphore) for sub in subscriptions))
    await deliver_due_instant(context)


# ---------------------------------------------------------- instant delivery --

def _in_quiet_hours(settings):
    start, end = settings.get("quiet_start"), settings.get("quiet_end")
    if not start or not end:
        return False
    try:
        now = datetime.now(ZoneInfo(settings.get("timezone") or "UTC")).time()
        start_time = datetime.strptime(start, "%H:%M").time()
        end_time = datetime.strptime(end, "%H:%M").time()
    except (ValueError, ZoneInfoNotFoundError):
        return False
    if start_time == end_time:
        return True
    if start_time < end_time:
        return start_time <= now < end_time
    return now >= start_time or now < end_time


def _instant_html(article):
    label = "🚨 Breaking" if article["delivery_kind"] == "breaking" else "📡 New article"
    source = article.get("source_title") or article.get("feed_url") or "RSS"
    title = html.escape(article.get("title") or "Untitled")
    url = html.escape(article["link"], quote=True)
    lines = [
        f"{label} · <b>{html.escape(source)}</b>",
        f'<b><a href="{url}">{title}</a></b>',
    ]
    excerpt = " ".join((article.get("excerpt") or "").split())[:500]
    if excerpt:
        lines.extend(["", html.escape(excerpt)])
    return "\n".join(lines)


async def _safe_image(url):
    if not url:
        return None
    try:
        await validate_remote_url(url)
        return url
    except Exception:
        return None


async def deliver_due_instant(context):
    for article in db.due_instant_articles():
        if not is_meant_for(article["chat_id"]):
            continue
        subscription = db.get_subscription(article["sub_id"])
        if not subscription or _effective_mode(subscription) == "paused":
            continue
        settings = db.get_topic_settings(article["chat_id"], article["thread_id"])
        if _in_quiet_hours(settings):
            continue
        if db.instant_sent_last_hour(article["sub_id"]) >= max(
            article.get("max_instant_per_hour") or 0, 0
        ):
            continue
        claimed = db.claim_pending(article["id"])
        if not claimed:
            continue
        thread = claimed["thread_id"] if claimed["thread_id"] != 1 else None
        try:
            image = await _safe_image(claimed.get("image_url"))
            text = _instant_html(claimed)
            if image:
                try:
                    await context.bot.send_photo(
                        chat_id=claimed["chat_id"], message_thread_id=thread,
                        photo=image, caption=text[:1024], parse_mode=ParseMode.HTML,
                    )
                except Exception:
                    # A bad remote image must not prevent delivery of the article itself.
                    await context.bot.send_message(
                        chat_id=claimed["chat_id"], message_thread_id=thread,
                        text=text[:4000], parse_mode=ParseMode.HTML,
                        link_preview_options=LinkPreviewOptions(is_disabled=True),
                    )
            else:
                await context.bot.send_message(
                    chat_id=claimed["chat_id"], message_thread_id=thread,
                    text=text[:4000], parse_mode=ParseMode.HTML,
                    link_preview_options=LinkPreviewOptions(is_disabled=True),
                )
            db.mark_pending_sent(claimed["id"])
        except Exception as exc:
            db.mark_pending_failed(claimed["id"], exc, retry=claimed["attempts"] < 5)
            log.warning("instant delivery failed for pending %s: %s", claimed["id"], exc)


# --------------------------------------------------------------- rendering --

def _topic_label(titles, thread_id):
    return (titles.get(thread_id) or "General") if thread_id == 1 else (
        titles.get(thread_id) or f"Topic #{thread_id}"
    )


def _mode_text(subscription):
    mode = _effective_mode(subscription)
    inherited = " (topic default)" if not subscription.get("delivery_mode") else ""
    return mode + inherited


def _health_text(subscription):
    if subscription.get("last_error"):
        return f"⚠️ {subscription['failure_count']} failure(s): {html.escape(subscription['last_error'][:160])}"
    if subscription.get("last_success_at"):
        return f"✅ Last success {subscription['last_success_at'][:16]} UTC"
    return "⏳ Not checked yet"


def _management_keyboard(subscriptions):
    rows = []
    for sub in subscriptions[:20]:
        rows.append([
            InlineKeyboardButton(f"#{sub['id']} mode", callback_data=f"rss:mode:{sub['id']}"),
            InlineKeyboardButton("Test", callback_data=f"rss:test:{sub['id']}"),
            InlineKeyboardButton("Remove", callback_data=f"rss:remove:{sub['id']}"),
        ])
    return InlineKeyboardMarkup(rows) if rows else None


# ---------------------------------------------------------------- commands --

def _parse_interval(text, *, minimum=POLL_MIN, maximum=POLL_MAX):
    value = str(text or "").strip().lower()
    tokens = _INTERVAL_PART.findall(value)
    compact = re.sub(r"\s+", "", value)
    rebuilt = "".join(f"{number}{unit}" for number, unit in tokens)
    if not tokens or rebuilt != compact:
        return None
    seconds = sum(int(n) * {"": 1, "s": 1, "m": 60, "h": 3600}[u.lower()] for n, u in tokens)
    return seconds if minimum <= seconds <= maximum else None


async def cmd_updatetime(update, ctx):
    msg = update.effective_message
    current = get_poll_interval()
    if not ctx.args:
        await msg.reply_text(
            f"⏱ Feeds are checked every <b>{humanize_duration(current)}</b> by default. "
            "Use /updatetime 5m, or /feedinterval for one feed. Allowed: 30s–24h.",
            parse_mode=ParseMode.HTML,
        )
        return
    seconds = _parse_interval(" ".join(ctx.args))
    if seconds is None:
        await msg.reply_text("❌ Use a duration from 30 seconds to 24 hours, e.g. /updatetime 5m.")
        return
    db.set_setting("rss_poll_seconds", seconds)
    for subscription in db.all_subscriptions():
        db.update_subscription(subscription["id"], next_poll_at=datetime.now(timezone.utc).isoformat())
    reschedule_poll(ctx.job_queue, seconds)
    await msg.reply_text(f"✅ Default feed interval changed from {current}s to {seconds}s; saved and applied immediately.")


async def cmd_subscribe(update, ctx):
    for token, cached in list(_SUBSCRIBE_CACHE.items()):
        if cached["expires"] < time.monotonic():
            _SUBSCRIBE_CACHE.pop(token, None)
    msg, chat = update.effective_message, update.effective_chat
    if chat.type not in ("group", "supergroup"):
        await msg.reply_text("Use /subscribe inside a group topic.")
        return
    if not ctx.args:
        await msg.reply_text("Usage: /subscribe <rss_url> [digest|instant|breaking]")
        return
    url = ctx.args[0].strip().strip("<>")
    mode = ctx.args[1].lower() if len(ctx.args) > 1 else ""
    if not _URL_RE.match(url) or (mode and mode not in DELIVERY_MODES[:-1]):
        await msg.reply_text("Usage: /subscribe <http(s)_url> [digest|instant|breaking]")
        return
    thread_id = get_thread_id(msg)
    canonical = canonicalize_url(url)
    if any(canonicalize_url(s["url"]) == canonical for s in db.subscriptions_for_topic(chat.id, thread_id)):
        await msg.reply_text("⚠️ This topic is already subscribed to that feed. See /list")
        return
    status = await msg.reply_text("🔎 Validating the feed and preparing a preview…")
    try:
        document = await fetch_feed_document(url)
    except Exception as exc:
        await status.edit_text(f"❌ Could not read that feed: <code>{html.escape(str(exc)[:300])}</code>", parse_mode=ParseMode.HTML)
        return
    token = secrets.token_urlsafe(9)
    _SUBSCRIBE_CACHE[token] = {
        "chat_id": chat.id, "thread_id": thread_id, "url": url,
        "title": document["title"], "entries": document["entries"], "mode": mode,
        "creator": update.effective_user.id, "expires": time.monotonic() + 600,
        "etag": document.get("etag"), "last_modified": document.get("last_modified"),
    }
    preview = "\n".join(f"• {html.escape(e['title'])}" for e in document["entries"][:3])
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Subscribe", callback_data=f"rssub:confirm:{token}"),
        InlineKeyboardButton("❌ Cancel", callback_data=f"rssub:cancel:{token}"),
    ]])
    await status.edit_text(
        f"📡 <b>{html.escape(document['title'])}</b>\n\nLatest articles:\n{preview}\n\n"
        "The current backlog will be marked as seen; only future articles are delivered. "
        f"Mode: <b>{mode or 'topic default'}</b>. Confirm?",
        parse_mode=ParseMode.HTML, reply_markup=keyboard,
    )


async def _finish_subscription(query, draft):
    sub_id = db.add_subscription(
        draft["chat_id"], draft["thread_id"], draft["url"], draft["title"], draft["mode"],
    )
    subscription = db.get_subscription(sub_id)
    for entry in draft["entries"]:
        db.add_seen_entry(sub_id, entry)
    db.record_feed_success(
        sub_id, draft.get("etag"), draft.get("last_modified"),
        (datetime.now(timezone.utc) + timedelta(seconds=_subscription_interval(subscription))).isoformat(),
    )
    await query.edit_message_text(
        f"✅ Subscribed to <b>{html.escape(draft['title'])}</b> (ID <code>{sub_id}</code>).\n"
        f"Mode: <b>{_mode_text(subscription)}</b>.\n"
        f"Digest time: <b>{get_digest_time()}</b> UTC. Existing backlog was skipped.",
        parse_mode=ParseMode.HTML,
    )


async def cmd_unsubscribe(update, ctx):
    msg, chat = update.effective_message, update.effective_chat
    arg = ctx.args[0].strip().strip("<>") if ctx.args else ""
    target = None
    if arg.isdigit():
        target = db.get_subscription(int(arg), chat.id)
    elif arg:
        target = next((s for s in db.subscriptions_for_chat(chat.id) if s["url"] == arg), None)
    if not target:
        await msg.reply_text("Not found. Pass an ID or URL from /list, e.g. /unsubscribe 3")
        return
    db.delete_subscription(chat.id, target["id"])
    await msg.reply_text(f"✅ Unsubscribed <b>{html.escape(target['title'] or target['url'])}</b>. Pending items from this feed were removed.", parse_mode=ParseMode.HTML)


async def cmd_list(update, ctx):
    msg, chat = update.effective_message, update.effective_chat
    subs = db.subscriptions_for_topic(chat.id, get_thread_id(msg))
    if not subs:
        await msg.reply_text("📭 No RSS sources in this topic. Use /subscribe <rss_url>.")
        return
    lines = [f"📡 <b>RSS sources in this topic ({len(subs)})</b>", ""]
    for sub in subs:
        lines.append(f"<code>{sub['id']}</code> · <b>{html.escape(sub['title'] or sub['url'])}</b>\n  {_mode_text(sub)} · {_health_text(sub)}")
    settings = db.get_topic_settings(chat.id, get_thread_id(msg))
    lines.append(f"\nTopic default: <b>{settings['delivery_mode']}</b>. Use the buttons or /feedmode, /feedfilter, /feedhealth.")
    if allowed_chat_id() == 0:
        lines.append(f"Set <code>BB_GROUP_ID={chat.id}</code> to lock the bot to this group.")
    await msg.reply_text("\n".join(lines)[:4000], parse_mode=ParseMode.HTML, reply_markup=_management_keyboard(subs))


async def cmd_listall(update, ctx):
    chat = update.effective_chat
    subs = db.subscriptions_for_chat(chat.id)
    if not subs:
        await update.effective_message.reply_text("📭 No RSS sources subscribed anywhere in this group.")
        return
    titles = {t["thread_id"]: t["title"] for t in db.topics_for_chat(chat.id)}
    grouped = {}
    for sub in subs:
        grouped.setdefault(sub["thread_id"], []).append(sub)
    lines = [f"📚 <b>All RSS sources ({len(subs)})</b>", ""]
    current = get_thread_id(update.effective_message)
    for thread_id in sorted(grouped):
        marker = " ▸" if thread_id == current else ""
        lines.append(f"<b>{html.escape(_topic_label(titles, thread_id))}</b>{marker}")
        for sub in grouped[thread_id]:
            lines.append(f"  <code>{sub['id']}</code>. {html.escape(sub['title'] or sub['url'])} — {_mode_text(sub)}")
    await update.effective_message.reply_text("\n".join(lines)[:4000], parse_mode=ParseMode.HTML)


def _get_chat_subscription(update, raw_id):
    return db.get_subscription(int(raw_id), update.effective_chat.id) if raw_id.isdigit() else None


async def cmd_feedhealth(update, ctx):
    subs = db.subscriptions_for_chat(update.effective_chat.id)
    if not subs:
        await update.effective_message.reply_text("No subscriptions to report.")
        return
    lines = ["🩺 <b>Feed health</b>", ""]
    for sub in subs:
        lines.append(
            f"<code>{sub['id']}</code> · <b>{html.escape(sub['title'] or sub['url'])}</b>\n"
            f"  {_health_text(sub)}\n  Next: {html.escape((sub.get('next_poll_at') or 'due')[:16])}; "
            f"interval {humanize_duration(_subscription_interval(sub))}"
        )
    await update.effective_message.reply_text("\n".join(lines)[:4000], parse_mode=ParseMode.HTML)


async def cmd_feedtest(update, ctx):
    if not ctx.args:
        await update.effective_message.reply_text("Usage: /feedtest <id>")
        return
    sub = _get_chat_subscription(update, ctx.args[0])
    if not sub:
        await update.effective_message.reply_text("Feed not found in this group.")
        return
    status = await update.effective_message.reply_text(f"🔎 Testing feed {sub['id']}…")
    try:
        document = await fetch_feed_document(sub["url"])
        db.record_feed_success(sub["id"], document.get("etag"), document.get("last_modified"), _next_poll(sub))
        preview = "\n".join(f"• {html.escape(e['title'])}" for e in document["entries"][:3])
        await status.edit_text(f"✅ <b>{html.escape(document['title'])}</b> is readable.\n{preview}", parse_mode=ParseMode.HTML)
    except Exception as exc:
        db.record_feed_failure(sub["id"], exc, _next_poll_after_failure(sub, exc))
        await status.edit_text(f"❌ Feed test failed: <code>{html.escape(str(exc)[:300])}</code>", parse_mode=ParseMode.HTML)


async def cmd_feedmode(update, ctx):
    if len(ctx.args) != 2:
        await update.effective_message.reply_text("Usage: /feedmode <id|topic> <digest|instant|breaking|paused|default>")
        return
    target, mode = ctx.args
    mode = mode.lower()
    if target.lower() == "topic":
        if mode not in DELIVERY_MODES:
            await update.effective_message.reply_text("Topic mode must be digest, instant, breaking, or paused.")
            return
        db.update_topic_settings(update.effective_chat.id, get_thread_id(update.effective_message), delivery_mode=mode)
        await update.effective_message.reply_text(f"✅ Topic delivery mode set to <b>{mode}</b>. Feed-specific overrides remain unchanged.", parse_mode=ParseMode.HTML)
        return
    sub = _get_chat_subscription(update, target)
    if not sub or (mode not in DELIVERY_MODES and mode != "default"):
        await update.effective_message.reply_text("Feed not found or invalid mode. Use 'default' to inherit the topic mode.")
        return
    db.update_subscription(sub["id"], delivery_mode="" if mode == "default" else mode,
                           next_poll_at=datetime.now(timezone.utc).isoformat())
    await update.effective_message.reply_text(f"✅ Feed {sub['id']} mode set to <b>{mode}</b>.", parse_mode=ParseMode.HTML)


async def cmd_feedfilter(update, ctx):
    if len(ctx.args) < 2:
        await update.effective_message.reply_text(
            "Usage: /feedfilter <id> <include|exclude|breaking> [comma separated keywords]\n"
            "Use /feedfilter <id> clear <include|exclude|breaking|all> to clear."
        )
        return
    sub = _get_chat_subscription(update, ctx.args[0])
    if not sub:
        await update.effective_message.reply_text("Feed not found.")
        return
    action = ctx.args[1].lower()
    if action == "clear":
        target = ctx.args[2].lower() if len(ctx.args) > 2 else "all"
        fields = {"include": "include_keywords", "exclude": "exclude_keywords", "breaking": "breaking_keywords"}
        updates = {column: "" for key, column in fields.items() if target in ("all", key)}
        if not updates:
            await update.effective_message.reply_text("Clear include, exclude, breaking, or all.")
            return
    else:
        fields = {"include": "include_keywords", "exclude": "exclude_keywords", "breaking": "breaking_keywords"}
        if action not in fields:
            await update.effective_message.reply_text("Filter type must be include, exclude, breaking, or clear.")
            return
        values = parse_keywords(" ".join(ctx.args[2:]))
        if not values:
            await update.effective_message.reply_text("Provide one or more comma-separated keywords.")
            return
        updates = {fields[action]: ", ".join(values)}
    db.update_subscription(sub["id"], **updates)
    updated = db.get_subscription(sub["id"])
    await update.effective_message.reply_text(
        f"✅ Filters updated for feed {sub['id']}.\n"
        f"Include: <code>{html.escape(updated['include_keywords'] or '—')}</code>\n"
        f"Exclude: <code>{html.escape(updated['exclude_keywords'] or '—')}</code>\n"
        f"Breaking: <code>{html.escape(updated['breaking_keywords'] or '—')}</code>",
        parse_mode=ParseMode.HTML,
    )


async def cmd_feedinterval(update, ctx):
    if len(ctx.args) != 2:
        await update.effective_message.reply_text("Usage: /feedinterval <id> <30s–24h|default>")
        return
    sub = _get_chat_subscription(update, ctx.args[0])
    if not sub:
        await update.effective_message.reply_text("Feed not found.")
        return
    value = ctx.args[1].lower()
    seconds = None if value == "default" else _parse_interval(value)
    if value != "default" and seconds is None:
        await update.effective_message.reply_text("Use a duration from 30 seconds to 24 hours, or default.")
        return
    db.update_subscription(sub["id"], poll_seconds=seconds,
                           next_poll_at=datetime.now(timezone.utc).isoformat())
    await update.effective_message.reply_text(f"✅ Feed {sub['id']} polling interval: {value}.")


async def cmd_feedrate(update, ctx):
    if len(ctx.args) != 2 or not ctx.args[1].isdigit() or not 0 <= int(ctx.args[1]) <= 100:
        await update.effective_message.reply_text("Usage: /feedrate <id> <0–100 posts per hour>")
        return
    sub = _get_chat_subscription(update, ctx.args[0])
    if not sub:
        await update.effective_message.reply_text("Feed not found.")
        return
    db.update_subscription(sub["id"], max_instant_per_hour=int(ctx.args[1]))
    await update.effective_message.reply_text(f"✅ Feed {sub['id']} instant/breaking limit set to {ctx.args[1]} per hour. Use 0 to hold immediate posts.")


async def cmd_feedweight(update, ctx):
    if len(ctx.args) != 2:
        await update.effective_message.reply_text("Usage: /feedweight <id> <0.1–10>")
        return
    sub = _get_chat_subscription(update, ctx.args[0])
    try:
        weight = float(ctx.args[1])
    except ValueError:
        weight = 0
    if not sub or not 0.1 <= weight <= 10:
        await update.effective_message.reply_text("Feed not found, or weight outside 0.1–10.")
        return
    db.update_subscription(sub["id"], source_weight=weight)
    await update.effective_message.reply_text(f"✅ Feed {sub['id']} digest ranking weight set to {weight:g}.")


async def cmd_feedquiet(update, ctx):
    chat_id, thread_id = update.effective_chat.id, get_thread_id(update.effective_message)
    settings = db.get_topic_settings(chat_id, thread_id)
    if not ctx.args:
        value = (f"{settings.get('quiet_start')}–{settings.get('quiet_end')} {settings.get('timezone')}"
                 if settings.get("quiet_start") else "off")
        await update.effective_message.reply_text(
            f"Immediate delivery quiet hours: <b>{html.escape(value)}</b>.\n"
            "Set with /feedquiet 22:00-08:00 Asia/Kolkata, or /feedquiet off. Daily digests are unaffected.",
            parse_mode=ParseMode.HTML,
        )
        return
    if ctx.args[0].lower() == "off":
        db.update_topic_settings(chat_id, thread_id, quiet_start=None, quiet_end=None)
        await update.effective_message.reply_text("✅ Quiet hours disabled.")
        return
    match = re.match(r"^(\d{2}:\d{2})-(\d{2}:\d{2})$", ctx.args[0])
    zone_name = ctx.args[1] if len(ctx.args) > 1 else settings.get("timezone") or "UTC"
    if not match or not _CLOCK_RE.match(match.group(1)) or not _CLOCK_RE.match(match.group(2)):
        await update.effective_message.reply_text("Use HH:MM-HH:MM, e.g. 22:00-08:00.")
        return
    try:
        ZoneInfo(zone_name)
    except ZoneInfoNotFoundError:
        await update.effective_message.reply_text("Unknown IANA timezone. Example: Asia/Kolkata or UTC.")
        return
    db.update_topic_settings(
        chat_id, thread_id, quiet_start=match.group(1), quiet_end=match.group(2), timezone=zone_name,
    )
    await update.effective_message.reply_text(f"🌙 Immediate posts quiet from {match.group(1)} to {match.group(2)} ({zone_name}).")


# --------------------------------------------------------------- callbacks --

async def on_feed_callback(update, ctx):
    query = update.callback_query
    if not await check_admin(update, ctx):
        await query.answer("Administrator access required.", show_alert=True)
        return
    data = query.data or ""
    if data.startswith("rssub:"):
        _, action, token = data.split(":", 2)
        draft = _SUBSCRIBE_CACHE.get(token)
        if not draft or draft["expires"] < time.monotonic():
            _SUBSCRIBE_CACHE.pop(token, None)
            await query.answer("This subscription preview expired; run /subscribe again.", show_alert=True)
            return
        if draft["chat_id"] != update.effective_chat.id:
            await query.answer("Preview belongs to another group.", show_alert=True)
            return
        _SUBSCRIBE_CACHE.pop(token, None)
        if action == "confirm":
            await query.answer("Subscribing…")
            await _finish_subscription(query, draft)
        else:
            await query.edit_message_text("Subscription cancelled.")
        return
    try:
        _, action, raw_id = data.split(":", 2)
        sub_id = int(raw_id)
    except (ValueError, AttributeError):
        await query.answer("Unknown action.")
        return
    sub = db.get_subscription(sub_id, update.effective_chat.id)
    if not sub:
        await query.answer("Feed not found.", show_alert=True)
        return
    await query.answer()
    if action == "mode":
        current = sub.get("delivery_mode") or db.get_topic_settings(sub["chat_id"], sub["thread_id"])["delivery_mode"]
        next_mode = DELIVERY_MODES[(DELIVERY_MODES.index(current) + 1) % len(DELIVERY_MODES)]
        db.update_subscription(sub_id, delivery_mode=next_mode,
                               next_poll_at=datetime.now(timezone.utc).isoformat())
        await query.message.reply_text(f"✅ Feed {sub_id} is now in <b>{next_mode}</b> mode.", parse_mode=ParseMode.HTML)
    elif action == "test":
        try:
            document = await fetch_feed_document(sub["url"])
            db.record_feed_success(sub_id, document.get("etag"), document.get("last_modified"), _next_poll(sub))
            await query.message.reply_text(f"✅ Feed {sub_id} is healthy; {len(document['entries'])} entries read.")
        except Exception as exc:
            db.record_feed_failure(sub_id, exc, _next_poll_after_failure(sub, exc))
            await query.message.reply_text(f"❌ Feed {sub_id}: {html.escape(str(exc)[:250])}", parse_mode=ParseMode.HTML)
    elif action == "remove":
        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton("Confirm removal", callback_data=f"rss:confirmremove:{sub_id}"),
            InlineKeyboardButton("Keep", callback_data=f"rss:keep:{sub_id}"),
        ]])
        await query.message.reply_text(f"Remove feed {sub_id} ({html.escape(sub['title'] or sub['url'])})?", parse_mode=ParseMode.HTML, reply_markup=keyboard)
    elif action == "confirmremove":
        db.delete_subscription(update.effective_chat.id, sub_id)
        await query.message.reply_text(f"✅ Feed {sub_id} removed.")
    elif action == "keep":
        await query.message.reply_text("Feed retained.")


# Commands retain BBbot's administrator-only access rule.
for _name in (
    "cmd_subscribe", "cmd_unsubscribe", "cmd_list", "cmd_listall", "cmd_updatetime",
    "cmd_feedhealth", "cmd_feedtest", "cmd_feedmode", "cmd_feedfilter",
    "cmd_feedinterval", "cmd_feedrate", "cmd_feedweight", "cmd_feedquiet",
):
    globals()[_name] = admin_command()(globals()[_name])
