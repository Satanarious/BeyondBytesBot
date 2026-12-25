"""Persistent weekly community recap built from opt-in group activity."""

import html
import logging
import os
import re
from datetime import datetime, time, timedelta, timezone

from telegram.constants import ParseMode
from telegram.ext import CommandHandler

import db
from guard import admin_command, allowed_chat_id
from utils import get_thread_id

log = logging.getLogger("bbbot.recap")

JOB_NAME = "community_weekly_recap"
RETRY_JOB_NAME = "community_weekly_recap_retry"
_DAYS = {
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
    "friday": 4, "saturday": 5, "sunday": 6,
}
_TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def get_recap_schedule():
    day = str(db.get_setting("recap_day", os.getenv("RECAP_DAY", "sunday"))).strip().lower()
    if day not in _DAYS:
        day = "sunday"
    raw_time = str(db.get_setting("recap_time_utc", os.getenv("RECAP_TIME", "18:00"))).strip()
    match = _TIME_RE.fullmatch(raw_time)
    hhmm = f"{int(match.group(1)):02d}:{match.group(2)}" if match else "18:00"
    return day, hhmm


def reschedule_recap(job_queue, day=None, hhmm=None):
    configured_day, configured_time = get_recap_schedule()
    day, hhmm = day or configured_day, hhmm or configured_time
    hour, minute = (int(part) for part in hhmm.split(":"))
    for job in job_queue.jobs():
        if job.name in {JOB_NAME, RETRY_JOB_NAME}:
            job.schedule_removal()
    job_queue.run_daily(
        weekly_recap_job, time=time(hour, minute, tzinfo=timezone.utc),
        days=(_DAYS[day],), name=JOB_NAME,
    )
    return day, hhmm


def _linked_name(item):
    name = html.escape(item["title"] if "title" in item else item["name"])
    url = str(item.get("url") or "")
    if url.startswith(("https://", "http://")):
        return f'<a href="{html.escape(url, quote=True)}">{name}</a>'
    return name


def build_recap(chat_id, since, now=None):
    """Return safe HTML recap lines, or None when there is no activity."""
    now = now or datetime.now(timezone.utc)
    since_text = since.isoformat() if hasattr(since, "isoformat") else str(since)
    favorites = db.media_favorites(chat_id, since=since_text, limit=5)
    media_stats = db._run(
        "SELECT COUNT(DISTINCT user_id) AS members,COUNT(*) AS updates,"
        "SUM(CASE WHEN status='completed' THEN 1 ELSE 0 END) AS completed "
        "FROM media_library WHERE chat_id=? AND updated_at>=?",
        (chat_id, since_text), one=True,
    )
    quiz = db._run(
        "SELECT a.user_id,MAX(a.display_name) AS display_name,SUM(a.correct) AS correct,COUNT(*) AS total "
        "FROM trivia_answers a JOIN trivia_sessions s ON s.id=a.session_id "
        "WHERE s.chat_id=? AND a.answered_at>=? GROUP BY a.user_id "
        "ORDER BY correct DESC,total ASC LIMIT 5",
        (chat_id, since_text), all_rows=True,
    ) or []
    snippets = db._run(
        "SELECT * FROM snippets WHERE chat_id=? AND created_at>=? ORDER BY created_at DESC LIMIT 5",
        (chat_id, since_text), all_rows=True,
    ) or []
    snippet_count = db._run(
        "SELECT COUNT(*) AS n FROM snippets WHERE chat_id=? AND created_at>=?",
        (chat_id, since_text), one=True,
    )["n"]
    brackets = db._run(
        "SELECT title,winner,updated_at FROM brackets WHERE chat_id=? AND status='finished' "
        "AND winner IS NOT NULL AND updated_at>=? ORDER BY updated_at DESC LIMIT 5",
        (chat_id, since_text), all_rows=True,
    ) or []
    shared = db._run(
        "SELECT * FROM personal_items WHERE chat_id=? AND shared=1 AND shared_at>=? "
        "ORDER BY shared_at DESC LIMIT 8",
        (chat_id, since_text), all_rows=True,
    ) or []
    if not any((favorites, quiz, snippets, brackets, shared, media_stats and media_stats["updates"])):
        return None

    end_text = now.date().isoformat()
    start_text = since.date().isoformat() if hasattr(since, "date") else since_text[:10]
    lines = [f"🌐 <b>Beyond Bytes · Weekly community recap</b>", f"🗓 {start_text} → {end_text} (UTC)"]
    if media_stats and media_stats["updates"]:
        lines.extend([
            "", "📊 <b>Library activity</b>",
            f"• {media_stats['members']} member(s) made {media_stats['updates']} library update(s), including {media_stats['completed'] or 0} completion(s).",
        ])
    if favorites:
        lines.extend(["", "⭐ <b>Top-rated this week</b>"])
        for item in favorites:
            lines.append(f"• {_linked_name(item)} — <b>{item['average']:.1f}/10</b> ({item['ratings']} rating(s))")
    if quiz:
        lines.extend(["", "🧠 <b>Trivia leaders this week</b>"])
        for index, score in enumerate(quiz, 1):
            name = html.escape(score.get("display_name") or str(score["user_id"]))
            lines.append(f"{index}. {name} — <b>{score['correct']}</b>/<b>{score['total']}</b> correct")
    if snippets:
        lines.extend(["", f"💻 <b>New shared snippets · {snippet_count}</b>"])
        for item in snippets:
            author = html.escape(item.get("display_name") or "member")
            lines.append(f"• <code>{html.escape(item['name'])}</code> — {author}")
    if brackets:
        lines.extend(["", "🏆 <b>Bracket champions</b>"])
        for item in brackets:
            lines.append(f"• <b>{html.escape(item['title'])}</b>: {html.escape(item['winner'])}")
    if shared:
        lines.extend(["", "📌 <b>Shared member recommendations</b>"])
        for item in shared:
            author = html.escape(item.get("display_name") or "member")
            lines.append(f"• <b>{html.escape(item['category'].title())}</b> · {_linked_name(item)} — {author}")
            if item.get("notes"):
                lines.append(f"  {html.escape(item['notes'][:240])}")
    lines.extend(["", "Use /mylist, /trivia, /snippets, and /stash to join in next week."])
    return lines


def _chunks(lines, limit=3500):
    chunk, size = [], 0
    for line in lines:
        extra = len(line) + (1 if chunk else 0)
        if chunk and size + extra > limit:
            yield "\n".join(chunk)
            chunk, size = [], 0
            extra = len(line)
        chunk.append(line)
        size += extra
    if chunk:
        yield "\n".join(chunk)


async def send_recap(bot, chat_id, thread_id=1, since=None):
    since = since or (datetime.now(timezone.utc) - timedelta(days=7))
    lines = build_recap(chat_id, since)
    if not lines:
        return False
    for chunk in _chunks(lines):
        await bot.send_message(
            chat_id=chat_id, message_thread_id=thread_id if thread_id != 1 else None,
            text=chunk, parse_mode=ParseMode.HTML,
        )
    return True


async def weekly_recap_job(context):
    chat_id = allowed_chat_id()
    if not chat_id:
        log.info("weekly recap skipped: group is not locked")
        return
    try:
        sent = await send_recap(context.bot, chat_id)
        if sent:
            log.info("weekly community recap posted in %s", chat_id)
    except Exception:
        log.exception("weekly community recap failed")
        if getattr(context, "job_queue", None):
            for job in context.job_queue.jobs():
                if job.name == RETRY_JOB_NAME:
                    job.schedule_removal()
            context.job_queue.run_once(weekly_recap_job, when=900, name=RETRY_JOB_NAME)


async def cmd_recapnow(update, context):
    sent = await send_recap(
        context.bot, update.effective_chat.id, get_thread_id(update.effective_message),
    )
    if not sent:
        await update.effective_message.reply_text("No tracked community activity in the last seven days yet.")


async def cmd_recaptime(update, context):
    day, hhmm = get_recap_schedule()
    if not context.args:
        await update.effective_message.reply_text(
            f"🗓 Weekly recap: <b>{day.title()} {hhmm} UTC</b>.\n"
            "Use /recaptime <day> <HH:MM> to change it.", parse_mode=ParseMode.HTML,
        )
        return
    if len(context.args) != 2 or context.args[0].lower() not in _DAYS or not _TIME_RE.fullmatch(context.args[1]):
        await update.effective_message.reply_text("Usage: /recaptime <monday…sunday> <HH:MM UTC>")
        return
    day = context.args[0].lower()
    match = _TIME_RE.fullmatch(context.args[1])
    hhmm = f"{int(match.group(1)):02d}:{match.group(2)}"
    db.set_setting("recap_day", day)
    db.set_setting("recap_time_utc", hhmm)
    reschedule_recap(context.job_queue, day, hhmm)
    await update.effective_message.reply_text(f"✅ Weekly recap set for <b>{day.title()} {hhmm} UTC</b>.", parse_mode=ParseMode.HTML)


cmd_recapnow = admin_command()(cmd_recapnow)
cmd_recaptime = admin_command()(cmd_recaptime)


def build_handlers():
    return [
        CommandHandler("recapnow", cmd_recapnow),
        CommandHandler("recaptime", cmd_recaptime),
    ]
