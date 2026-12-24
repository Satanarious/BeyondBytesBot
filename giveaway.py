"""Configurable, auditable Telegram giveaways.

Draws use a committed random seed: SHA256(seed) is shown before entries close,
and the revealed seed plus deterministic HMAC ranking can be verified afterwards.
Database status transitions are atomic so duplicate jobs cannot draw twice.
"""

import csv
import hashlib
import hmac
import html
import io
import json
import logging
import os
import re
import secrets
from datetime import datetime, timedelta, timezone

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, InputFile, Update
from telegram.constants import ParseMode
from telegram.ext import (
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

import db
from guard import admin_command, group_command, is_meant_for
from utils import get_thread_id, humanize_duration

log = logging.getLogger("bbbot.giveaway")

NAME, DESC, IMAGE, START, DURATION, CLAIM, CONFIRM = range(7)
MIN_DURATION = 5 * 60
MAX_DURATION = 90 * 86400
MAX_START_DELAY = 180 * 86400
JOB_NAME_FMT = "raffle:{}"
START_JOB_FMT = "gwstart:{}"
RESULT_JOB_FMT = "gwresult:{}"
REFRESH_JOB_FMT = "gwrefresh:{}"
REMINDER_JOB_FMT = "gwrem:{}:{}"
CLAIM_JOB_FMT = "gwclaim:{}:{}:{}"
_DURATION_PART = re.compile(r"\s*(\d+)\s*([dhms])\s*", re.I)
_TIME_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2})(?::\d{2})?(?:\s*(UTC|Z))?$",
    re.I,
)


def parse_duration(text, *, minimum=MIN_DURATION, maximum=MAX_DURATION):
    """Parse combinations such as '1d 12h 30m'; reject trailing junk."""
    value = str(text or "").strip()
    if not value:
        return None
    tokens = _DURATION_PART.findall(value)
    rebuilt = "".join(f"{number}{unit}" for number, unit in tokens)
    compact = re.sub(r"\s+", "", value).lower()
    if not tokens or rebuilt.lower() != compact:
        return None
    seconds = sum(
        int(number) * {"d": 86400, "h": 3600, "m": 60, "s": 1}[unit.lower()]
        for number, unit in tokens
    )
    return seconds if minimum <= seconds <= maximum else None


def _parse_start(text):
    value = str(text or "").strip()
    if value.lower() in ("now", "immediately", "start now"):
        return datetime.now(timezone.utc)
    match = _TIME_RE.match(value)
    if not match:
        return None
    try:
        parsed = datetime.fromisoformat(f"{match.group(1)}T{match.group(2)}:00+00:00")
    except ValueError:
        return None
    now = datetime.now(timezone.utc)
    if parsed < now - timedelta(seconds=30) or parsed > now + timedelta(seconds=MAX_START_DELAY):
        return None
    return parsed


def _parse_prizes(text):
    prizes = []
    for line in str(text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        title, separator, raw_quantity = line.rpartition("|")
        if separator:
            title = title.strip()
            if not raw_quantity.strip().isdigit():
                return None
            quantity = int(raw_quantity)
        else:
            title = raw_quantity.strip()
            quantity = 1
        if not title or len(title) > 120 or not 1 <= quantity <= 100:
            return None
        prizes.append({"title": title, "quantity": quantity})
        if len(prizes) > 10:
            return None
    if not prizes or sum(prize["quantity"] for prize in prizes) > 100:
        return None
    return prizes


def _giveaway_name(prizes):
    if len(prizes) == 1:
        return prizes[0]["title"]
    return f"{prizes[0]['title']} + {len(prizes) - 1} more prize(s)"


def _thread_for(giveaway):
    return giveaway["thread_id"] if giveaway["thread_id"] != 1 else None


def _display_name(user):
    return f"@{user.username}" if user.username else (user.full_name or str(user.id))


def _mention(user_id, display_name):
    return f'<a href="tg://user?id={user_id}">{html.escape(display_name or str(user_id))}</a>'


def _participants_hash(parts):
    payload = "\n".join(str(user_id) for user_id in sorted({int(p["user_id"]) for p in parts}))
    return hashlib.sha256(payload.encode("ascii")).hexdigest()


def _rank_participants(giveaway, parts, salt=""):
    try:
        seed = bytes.fromhex(giveaway["draw_seed"])
    except (TypeError, ValueError):
        # Only legacy rows whose migration was interrupted should arrive here.
        seed = hashlib.sha256(str(giveaway["id"]).encode("ascii")).digest()

    def score(participant):
        message = f"{salt}:{participant['user_id']}".encode("ascii")
        return hmac.new(seed, message, hashlib.sha256).digest(), participant["user_id"]

    return sorted(parts, key=score)


def _prize_slots(giveaway):
    prizes = db.prizes_for_raffle(giveaway["id"])
    if not prizes:
        prizes = [{
            "id": None, "title": giveaway["name"],
            "quantity": giveaway.get("winners_count") or 1,
        }]
    slots = []
    for prize in prizes:
        for _ in range(max(int(prize["quantity"]), 1)):
            slots.append({"prize_id": prize.get("id"), "prize_name": prize["title"]})
    return slots[:giveaway.get("winners_count") or len(slots)]


# --------------------------------------------------------------- rendering --

def _announcement_html(giveaway):
    prizes = db.prizes_for_raffle(giveaway["id"])
    winners_count = giveaway.get("winners_count") or 1
    lines = [f"🎁 <b>{html.escape(giveaway['name'])}</b>"]
    if giveaway.get("description"):
        lines.extend(["", html.escape(giveaway["description"])])
    if len(prizes) > 1 or (prizes and prizes[0]["quantity"] > 1):
        lines.extend(["", "<b>Prizes</b>"])
        for prize in prizes:
            lines.append(f"• {html.escape(prize['title'])} — <b>{prize['quantity']} winner(s)</b>")
    lines.extend([
        "",
        f"🏆 Winners: <b>{winners_count}</b>",
        f"🎟 Participants: <b>{db.participant_count(giveaway['id'])}</b>",
    ])
    if giveaway["status"] == "scheduled":
        lines.append(f"🚀 Starts: <b>{giveaway['starts_at'][:16]} UTC</b>")
    lines.append(f"⏳ Ends: <b>{giveaway['ends_at'][:16]} UTC</b>")
    if giveaway.get("claim_minutes"):
        lines.append(f"📨 Winners must claim within <b>{humanize_duration(giveaway['claim_minutes'] * 60)}</b>.")
    if giveaway.get("exclude_admins"):
        lines.append("👥 Group administrators are excluded.")
    lines.extend([
        "",
        "🏁 <b>Draw complete — see the result announcement below.</b>" if giveaway["status"] == "finished"
        else "Tap <b>Join</b> to enter or <b>Leave</b> before the draw.",
        "<blockquote expandable>🔐 <b>Fair-draw commitment (SHA256 of the secret seed)</b>\n"
        f"<code>{giveaway.get('draw_commitment') or ''}</code></blockquote>",
    ])
    if giveaway["status"] == "finished":
        winners = db.active_winners(giveaway["id"])
        if winners:
            lines.insert(-1, "🏆 " + ", ".join(
                _mention(w["user_id"], w.get("display_name")) for w in winners[:3]
            ) + (f" +{len(winners) - 3} more" if len(winners) > 3 else ""))
    return "\n".join(lines)


def _plain_excerpt(value, limit):
    """Shorten plain text before escaping it, never the rendered HTML."""
    text = " ".join(str(value or "").split())
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    if limit == 1:
        return "…"
    return text[:limit - 1].rstrip() + "…"


def _photo_caption(giveaway):
    announcement = _announcement_html(giveaway)
    if len(announcement) <= 1000:
        return announcement

    def compact_caption(description_limit, name_limit, prize_limit, include_prize_names=True):
        prizes = db.prizes_for_raffle(giveaway["id"])
        winners_count = giveaway.get("winners_count") or 1
        name = _plain_excerpt(giveaway["name"], name_limit)
        lines = [f"🎁 <b>{html.escape(name)}</b>"]
        description = _plain_excerpt(giveaway.get("description"), description_limit)
        if description:
            lines.extend(["", html.escape(description)])
        if len(prizes) > 1 or (prizes and prizes[0]["quantity"] > 1):
            lines.extend(["", "<b>Prizes</b>"])
            if include_prize_names:
                for prize in prizes:
                    title = _plain_excerpt(prize["title"], prize_limit)
                    lines.append(f"• {html.escape(title)} — <b>{prize['quantity']} winner(s)</b>")
            else:
                lines.append(f"• {len(prizes)} prize(s) — <b>{winners_count} total winner(s)</b>")
        lines.extend([
            "",
            f"🏆 Winners: <b>{winners_count}</b>",
            f"🎟 Participants: <b>{db.participant_count(giveaway['id'])}</b>",
        ])
        if giveaway["status"] == "scheduled":
            lines.append(f"🚀 Starts: <b>{giveaway['starts_at'][:16]} UTC</b>")
        lines.append(f"⏳ Ends: <b>{giveaway['ends_at'][:16]} UTC</b>")
        if giveaway.get("claim_minutes"):
            lines.append(f"📨 Winners must claim within <b>{humanize_duration(giveaway['claim_minutes'] * 60)}</b>.")
        if giveaway.get("exclude_admins"):
            lines.append("👥 Group administrators are excluded.")
        lines.extend([
            "",
            "🏁 <b>Draw complete — see the result announcement below.</b>" if giveaway["status"] == "finished"
            else "Tap <b>Join</b> to enter or <b>Leave</b> before the draw.",
            "<blockquote expandable>🔐 <b>Fair-draw commitment (SHA256 of the secret seed)</b>\n"
            f"<code>{giveaway.get('draw_commitment') or ''}</code></blockquote>",
        ])
        return "\n".join(lines)

    # Progressively condense user-controlled fields while retaining the full commitment.
    for name_limit, prize_limit in ((120, 48), (80, 32), (40, 16), (20, 8)):
        for description_limit in (350, 200, 100, 0):
            caption = compact_caption(description_limit, name_limit, prize_limit)
            if len(caption) <= 1000:
                return caption
    return compact_caption(0, 12, 0, include_prize_names=False)


def _join_keyboard(giveaway_id):
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("🎟 Join", callback_data=f"rjoin:{giveaway_id}"),
        InlineKeyboardButton("↩️ Leave", callback_data=f"gleave:{giveaway_id}"),
    ]])


def _claim_keyboard(raffle_id, winners):
    rows = []
    for winner in winners:
        if winner["status"] != "pending" or winner["position"] is None:
            continue
        label = f"✅ Claim #{winner['position']} — {winner.get('prize_name') or 'Prize'}"
        rows.append([InlineKeyboardButton(
            label[:60], callback_data=f"gclaim:{raffle_id}:{winner['position']}"
        )])
    return InlineKeyboardMarkup(rows) if rows else None


def _result_html(giveaway, winners, *, include_proof=True, part=None, parts=1):
    if not winners:
        return (
            f"🎲 <b>{html.escape(giveaway['name'])}</b> — time's up!\n\n"
            "Nobody joined, so there are no winners this time."
        )
    suffix = f" · {part}/{parts}" if parts > 1 else ""
    lines = [
        f"🎉 <b>{html.escape(giveaway['name'])} — draw complete{suffix}!</b>",
        "",
    ]
    for winner in winners:
        lines.append(
            f"🏆 <b>#{winner['position']} · {html.escape(winner.get('prize_name') or giveaway['name'])}</b>\n"
            f"{_mention(winner['user_id'], winner.get('display_name'))}"
        )
    if giveaway.get("claim_minutes"):
        lines.extend(["", "Winners: tap your prize button below to claim before the deadline. Unclaimed prizes are rerolled automatically."])
    if include_proof:
        lines.extend([
            "",
            "<blockquote expandable>🔐 <b>Fair-draw proof</b>\n"
            f"Seed: <code>{giveaway.get('draw_seed') or ''}</code>\n"
            f"Participants SHA-256: <code>{giveaway.get('participants_hash') or _participants_hash(db.participants(giveaway['id']))}</code>\n"
            "Use /verifygiveaway to verify the initial draw.</blockquote>",
        ])
    return "\n".join(lines)


# -------------------------------------------------------------- scheduling --

def _remove_jobs(job_queue, prefixes):
    if not job_queue:
        return
    for job in list(job_queue.jobs()):
        if any(job.name == prefix or (prefix.endswith(":") and job.name.startswith(prefix))
               for prefix in prefixes):
            job.schedule_removal()


def remove_giveaway_jobs(job_queue, giveaway_id):
    _remove_jobs(job_queue, [
        JOB_NAME_FMT.format(giveaway_id), START_JOB_FMT.format(giveaway_id),
        REFRESH_JOB_FMT.format(giveaway_id), f"gwrem:{giveaway_id}:",
        f"gwclaim:{giveaway_id}:", RESULT_JOB_FMT.format(giveaway_id),
    ])


def _schedule_claim(job_queue, winner):
    if not job_queue or not winner.get("claim_by") or winner["status"] != "pending":
        return
    delay = max((datetime.fromisoformat(winner["claim_by"]) - datetime.now(timezone.utc)).total_seconds(), 1)
    name = CLAIM_JOB_FMT.format(winner["raffle_id"], winner["position"], winner["id"])
    _remove_jobs(job_queue, [name])
    job_queue.run_once(
        claim_expiry_job, when=delay, name=name,
        data={"winner_id": winner["id"]},
    )


def schedule_giveaway_jobs(job_queue, giveaway):
    if not job_queue:
        return
    now = datetime.now(timezone.utc)
    gid = giveaway["id"]
    remove_giveaway_jobs(job_queue, gid)
    if giveaway["status"] == "scheduled":
        starts = datetime.fromisoformat(giveaway["starts_at"])
        job_queue.run_once(
            start_job, when=max((starts - now).total_seconds(), 1),
            data={"raffle_id": gid}, name=START_JOB_FMT.format(gid),
        )
    if giveaway["status"] in ("scheduled", "running", "drawing"):
        ends = datetime.fromisoformat(giveaway["ends_at"])
        job_queue.run_once(
            draw_job, when=max((ends - now).total_seconds(), 1),
            data={"raffle_id": gid}, name=JOB_NAME_FMT.format(gid),
        )
        if giveaway["status"] == "running":
            remaining = (ends - now).total_seconds()
            for threshold in (86400, 3600):
                if remaining > threshold + 60:
                    job_queue.run_once(
                        reminder_job, when=remaining - threshold,
                        data={"raffle_id": gid, "threshold": threshold},
                        name=REMINDER_JOB_FMT.format(gid, threshold),
                    )
    for winner in db.active_winners(gid):
        _schedule_claim(job_queue, winner)


# -------------------------------------------------------------- wizard -----

async def _precheck(update, ctx, state):
    draft = ctx.user_data.get("giveaway_draft")
    if draft is None:
        if update.callback_query:
            await update.callback_query.answer("This giveaway draft has expired.", show_alert=True)
        else:
            await update.effective_message.reply_text(
                "⚠️ No giveaway creation in progress. Start one with /createnewgiveaway."
            )
        return ConversationHandler.END
    if get_thread_id(update.effective_message) != draft["thread_id"]:
        if update.callback_query:
            await update.callback_query.answer("Continue in the original topic.", show_alert=True)
        else:
            await update.effective_message.reply_text(
                "⛔ This giveaway is being created in a different topic. Continue it there, or /cancel."
            )
        return state
    return None


def _track_user_msg(update, ctx):
    draft = ctx.user_data.get("giveaway_draft")
    if draft is not None and update.effective_message:
        draft.setdefault("cleanup", []).append(update.effective_message.message_id)


async def _send_prompt(update, ctx, text, reply_markup=None):
    draft = ctx.user_data["giveaway_draft"]
    thread = draft["thread_id"] if draft["thread_id"] != 1 else None
    sent = await update.get_bot().send_message(
        chat_id=update.effective_chat.id, text=text, parse_mode=ParseMode.HTML,
        message_thread_id=thread, reply_markup=reply_markup,
    )
    draft.setdefault("cleanup", []).append(sent.message_id)
    return sent


async def _cleanup_wizard(bot, chat, draft):
    for message_id in draft.pop("cleanup", []):
        try:
            await bot.delete_message(chat_id=chat.id, message_id=message_id)
        except Exception as exc:
            log.debug("could not delete wizard message %s: %s", message_id, exc)


async def cmd_new(update, ctx):
    previous = ctx.user_data.pop("giveaway_draft", None)
    if previous:
        await _cleanup_wizard(update.get_bot(), update.effective_chat, previous)
    seed = secrets.token_hex(32)
    ctx.user_data["giveaway_draft"] = {
        "thread_id": get_thread_id(update.effective_message),
        "image_file_id": None, "description": None,
        "starts_at": datetime.now(timezone.utc).isoformat(),
        "claim_minutes": 0, "exclude_admins": False,
        "created_by": update.effective_user.id,
        "draw_seed": seed,
        "draw_commitment": hashlib.sha256(bytes.fromhex(seed)).hexdigest(),
    }
    _track_user_msg(update, ctx)
    await _send_prompt(
        update, ctx,
        "🎁 <b>New giveaway · Step 1/6 — Prize(s)</b>\n\n"
        "Send one prize name, or one prize per line.\n"
        "For quantities use <code>Prize name | 3</code>. Up to 10 prizes / 100 winners.",
    )
    return NAME


async def _show_preview(update, ctx):
    draft = ctx.user_data["giveaway_draft"]
    prizes = draft["prizes"]
    winners_count = sum(prize["quantity"] for prize in prizes)
    start = datetime.fromisoformat(draft["starts_at"])
    end = start + timedelta(seconds=draft["duration_s"])
    text = (
        "🎁 <b>Giveaway preview</b>\n\n"
        f"<b>{html.escape(_giveaway_name(prizes))}</b>\n"
        + (f"{html.escape(draft['description'])}\n" if draft.get("description") else "")
        + "\n<b>Prizes</b>\n"
        + "\n".join(f"• {html.escape(p['title'])} × {p['quantity']}" for p in prizes)
        + f"\n\n🏆 Total winners: <b>{winners_count}</b>"
        + f"\n🚀 Start: <b>{start:%Y-%m-%d %H:%M} UTC</b>"
        + f"\n⏳ End: <b>{end:%Y-%m-%d %H:%M} UTC</b>"
        + f"\n📨 Claim window: <b>{humanize_duration(draft['claim_minutes'] * 60) if draft['claim_minutes'] else 'off'}</b>"
        + f"\n👥 Admins: <b>{'excluded' if draft['exclude_admins'] else 'allowed'}</b>"
        + f"\n🖼 Image: <b>{'attached' if draft.get('image_file_id') else 'none'}</b>"
        + f"\n\n🔐 Commitment: <code>{draft['draw_commitment']}</code>"
    )
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Publish", callback_data="gw:publish"),
         InlineKeyboardButton("👥 Toggle admin eligibility", callback_data="gw:toggleadmins")],
        [InlineKeyboardButton("✏️ Prizes", callback_data="gw:edit:prizes"),
         InlineKeyboardButton("✏️ Description", callback_data="gw:edit:description")],
        [InlineKeyboardButton("✏️ Image", callback_data="gw:edit:image"),
         InlineKeyboardButton("✏️ Schedule", callback_data="gw:edit:schedule")],
        [InlineKeyboardButton("✏️ Claim window", callback_data="gw:edit:claim"),
         InlineKeyboardButton("❌ Cancel", callback_data="gw:cancel")],
    ])
    await _send_prompt(update, ctx, text, keyboard)
    return CONFIRM


async def got_name(update, ctx):
    block = await _precheck(update, ctx, NAME)
    if block is not None:
        return block
    _track_user_msg(update, ctx)
    prizes = _parse_prizes(update.effective_message.text)
    if not prizes:
        await _send_prompt(update, ctx, "⚠️ Use <code>Prize</code> or <code>Prize | 2</code>, one per line; maximum 100 total winners.")
        return NAME
    draft = ctx.user_data["giveaway_draft"]
    draft["prizes"] = prizes
    draft["winners_count"] = sum(prize["quantity"] for prize in prizes)
    if draft.pop("editing", None):
        return await _show_preview(update, ctx)
    await _send_prompt(update, ctx, "<b>Step 2/6 — Description:</b> describe the giveaway briefly, or /skip.")
    return DESC


async def got_desc(update, ctx):
    block = await _precheck(update, ctx, DESC)
    if block is not None:
        return block
    _track_user_msg(update, ctx)
    ctx.user_data["giveaway_draft"]["description"] = update.effective_message.text.strip()[:800]
    if ctx.user_data["giveaway_draft"].pop("editing", None):
        return await _show_preview(update, ctx)
    await _send_prompt(update, ctx, "<b>Step 3/6 — Image:</b> send a picture, or /skip.")
    return IMAGE


async def skip_desc(update, ctx):
    block = await _precheck(update, ctx, DESC)
    if block is not None:
        return block
    _track_user_msg(update, ctx)
    ctx.user_data["giveaway_draft"]["description"] = None
    if ctx.user_data["giveaway_draft"].pop("editing", None):
        return await _show_preview(update, ctx)
    await _send_prompt(update, ctx, "<b>Step 3/6 — Image:</b> send a picture, or /skip.")
    return IMAGE


async def _after_image(update, ctx):
    draft = ctx.user_data["giveaway_draft"]
    if draft.pop("editing", None):
        return await _show_preview(update, ctx)
    await _send_prompt(
        update, ctx,
        "<b>Step 4/6 — Start:</b> send <code>now</code>, or a UTC time such as "
        "<code>2026-12-25 18:30</code> (up to 180 days ahead).",
    )
    return START


async def got_image(update, ctx):
    block = await _precheck(update, ctx, IMAGE)
    if block is not None:
        return block
    _track_user_msg(update, ctx)
    ctx.user_data["giveaway_draft"]["image_file_id"] = update.effective_message.photo[-1].file_id
    return await _after_image(update, ctx)


async def skip_image(update, ctx):
    block = await _precheck(update, ctx, IMAGE)
    if block is not None:
        return block
    _track_user_msg(update, ctx)
    ctx.user_data["giveaway_draft"]["image_file_id"] = None
    return await _after_image(update, ctx)


async def got_start(update, ctx):
    block = await _precheck(update, ctx, START)
    if block is not None:
        return block
    _track_user_msg(update, ctx)
    start = _parse_start(update.effective_message.text)
    if not start:
        await _send_prompt(update, ctx, "⚠️ Send <code>now</code> or a future UTC time: <code>YYYY-MM-DD HH:MM</code>.")
        return START
    ctx.user_data["giveaway_draft"]["starts_at"] = start.isoformat()
    if ctx.user_data["giveaway_draft"].pop("editing", None):
        return await _show_preview(update, ctx)
    await _send_prompt(update, ctx, "<b>Step 5/6 — Duration:</b> e.g. <code>45m</code>, <code>2h</code>, or <code>1d 12h</code> (5 minutes–90 days).")
    return DURATION


async def got_duration(update, ctx):
    block = await _precheck(update, ctx, DURATION)
    if block is not None:
        return block
    _track_user_msg(update, ctx)
    seconds = parse_duration(update.effective_message.text)
    if seconds is None:
        await _send_prompt(update, ctx, "⚠️ Invalid duration. Try <code>30m</code>, <code>2h</code>, or <code>3d</code>.")
        return DURATION
    ctx.user_data["giveaway_draft"]["duration_s"] = seconds
    if ctx.user_data["giveaway_draft"].pop("editing", None):
        return await _show_preview(update, ctx)
    await _send_prompt(update, ctx, "<b>Step 6/6 — Claim window:</b> e.g. <code>24h</code>, or <code>0</code> to disable automatic claim expiry.")
    return CLAIM


async def got_claim(update, ctx):
    block = await _precheck(update, ctx, CLAIM)
    if block is not None:
        return block
    _track_user_msg(update, ctx)
    raw = update.effective_message.text.strip()
    if raw.lower() in ("0", "off", "none", "no"):
        minutes = 0
    else:
        seconds = parse_duration(raw, minimum=300, maximum=30 * 86400)
        if seconds is None:
            await _send_prompt(update, ctx, "⚠️ Use a duration from 5 minutes to 30 days, or <code>0</code>.")
            return CLAIM
        minutes = max(1, seconds // 60)
    ctx.user_data["giveaway_draft"]["claim_minutes"] = minutes
    ctx.user_data["giveaway_draft"].pop("editing", None)
    return await _show_preview(update, ctx)


async def on_wizard_button(update, ctx):
    query = update.callback_query
    block = await _precheck(update, ctx, CONFIRM)
    if block is not None:
        return block
    await query.answer()
    draft = ctx.user_data["giveaway_draft"]
    action = query.data.split(":", 1)[1]
    if action == "toggleadmins":
        draft["exclude_admins"] = not draft["exclude_admins"]
        return await _show_preview(update, ctx)
    if action == "publish":
        try:
            gid = await _create_giveaway(update.get_bot(), ctx.job_queue, update.effective_chat, draft)
        except Exception:
            log.exception("could not publish giveaway")
            await query.message.reply_text("❌ Publishing failed. Your draft is still open; please try Publish again.")
            return CONFIRM
        ctx.user_data.pop("giveaway_draft", None)
        await _cleanup_wizard(update.get_bot(), update.effective_chat, draft)
        g = db.get_raffle(gid)
        await update.get_bot().send_message(
            chat_id=update.effective_chat.id,
            message_thread_id=_thread_for(g),
            text=(f"✅ Giveaway <code>{gid}</code> published." if g["status"] == "running"
                  else f"🗓 Giveaway <code>{gid}</code> scheduled for {g['starts_at'][:16]} UTC."),
            parse_mode=ParseMode.HTML,
        )
        return ConversationHandler.END
    if action == "cancel":
        ctx.user_data.pop("giveaway_draft", None)
        await _cleanup_wizard(update.get_bot(), update.effective_chat, draft)
        await query.message.reply_text("❌ Giveaway creation cancelled.")
        return ConversationHandler.END
    if action.startswith("edit:"):
        target = action.split(":", 1)[1]
        draft["editing"] = target
        prompts = {
            "prizes": ("✏️ Send the replacement prize list.", NAME),
            "description": ("✏️ Send the replacement description, or /skip.", DESC),
            "image": ("✏️ Send the replacement image, or /skip for none.", IMAGE),
            "schedule": ("✏️ Send a new start time (<code>now</code> or UTC <code>YYYY-MM-DD HH:MM</code>).", START),
            "claim": ("✏️ Send a new claim window, or <code>0</code>.", CLAIM),
        }
        text, state = prompts[target]
        await _send_prompt(update, ctx, text)
        return state
    return CONFIRM


async def _create_giveaway(bot, job_queue, chat, draft):
    start = datetime.fromisoformat(draft["starts_at"])
    # A long editing session can turn an original 'now' start into the past.
    if start < datetime.now(timezone.utc) - timedelta(seconds=30):
        start = datetime.now(timezone.utc)
    end = start + timedelta(seconds=draft["duration_s"])
    gid = db.create_raffle(
        chat.id, draft["thread_id"], _giveaway_name(draft["prizes"]),
        draft.get("description"), draft.get("image_file_id"), "join", end.isoformat(),
        starts_at=start.isoformat(), winners_count=draft["winners_count"],
        claim_minutes=draft["claim_minutes"], exclude_admins=draft["exclude_admins"],
        draw_seed=draft["draw_seed"], draw_commitment=draft["draw_commitment"],
        created_by=draft["created_by"], prizes=draft["prizes"],
    )
    giveaway = db.get_raffle(gid)
    if giveaway["status"] == "running":
        try:
            await _publish_announcement(bot, giveaway)
        except Exception:
            db.cancel_raffle(gid, draft.get("created_by"))
            remove_giveaway_jobs(job_queue, gid)
            raise
        giveaway = db.get_raffle(gid)
    schedule_giveaway_jobs(job_queue, giveaway)
    log.info("giveaway %s created in chat %s topic %s (%s winners)",
             gid, chat.id, draft["thread_id"], draft["winners_count"])
    return gid


async def _publish_announcement(bot, giveaway):
    thread = _thread_for(giveaway)
    keyboard = _join_keyboard(giveaway["id"])
    if giveaway.get("image_file_id"):
        sent = await bot.send_photo(
            chat_id=giveaway["chat_id"], photo=giveaway["image_file_id"],
            caption=_photo_caption(giveaway), parse_mode=ParseMode.HTML,
            message_thread_id=thread, reply_markup=keyboard,
        )
    else:
        sent = await bot.send_message(
            chat_id=giveaway["chat_id"], text=_announcement_html(giveaway),
            parse_mode=ParseMode.HTML, message_thread_id=thread, reply_markup=keyboard,
        )
    db.set_announcement_message(giveaway["id"], sent.message_id)
    db.add_audit(giveaway["id"], "announcement_posted", details={"message_id": sent.message_id})
    return sent


# ---------------------------------------------------------- participant UI --

async def _membership_status(bot, chat_id, user_id):
    try:
        return await bot.get_chat_member(chat_id, user_id)
    except Exception as exc:
        log.warning("membership check failed for %s in %s: %s", user_id, chat_id, exc)
        return None


async def on_participant_button(update, ctx):
    query = update.callback_query
    chat = update.effective_chat
    if chat is None or not is_meant_for(chat.id):
        await query.answer("❌ Not meant for this group.", show_alert=True)
        return
    try:
        action, raw_id = query.data.split(":", 1)
        gid = int(raw_id)
    except (ValueError, AttributeError):
        return
    giveaway = db.get_raffle(gid)
    message = query.message
    if (not giveaway or giveaway["chat_id"] != chat.id or not message
            or message.message_id != giveaway.get("announcement_message_id")):
        await query.answer("This button is not attached to the active announcement.", show_alert=True)
        return
    if giveaway["status"] != "running":
        await query.answer("This giveaway is not open for entries.", show_alert=True)
        return
    user = query.from_user
    if user.is_bot:
        await query.answer("Bots cannot enter giveaways.", show_alert=True)
        return
    member = await _membership_status(ctx.bot, giveaway["chat_id"], user.id)
    status = getattr(member, "status", None)
    if status not in ("member", "administrator", "creator", "restricted"):
        await query.answer("Join the group before entering. Membership could not be verified.", show_alert=True)
        return
    if status == "restricted" and not getattr(member, "is_member", False):
        await query.answer("Join the group before entering.", show_alert=True)
        return
    if giveaway.get("exclude_admins") and status in ("administrator", "creator"):
        await query.answer("Administrators are excluded from this giveaway.", show_alert=True)
        return
    display = _display_name(user)
    if action == "rjoin":
        result = db.join_raffle(gid, user.id, display)
        messages = {
            "added": "🎟 You're in — good luck!", "duplicate": "You are already enrolled 🎟",
            "ended": "Entries have closed.", "not_open": "This giveaway is not open.",
        }
        await query.answer(messages[result], show_alert=result in ("ended", "not_open"))
    else:
        result = db.leave_raffle(gid, user.id)
        await query.answer({
            "left": "You have left this giveaway.", "not_joined": "You were not enrolled.",
            "not_open": "Entries are closed.",
        }[result])
    _queue_refresh(ctx.job_queue, gid)


async def on_join_button(update, ctx):
    """Compatibility entry point for the original rjoin callback."""
    return await on_participant_button(update, ctx)


def _queue_refresh(job_queue, giveaway_id):
    if not job_queue:
        return
    name = REFRESH_JOB_FMT.format(giveaway_id)
    _remove_jobs(job_queue, [name])
    job_queue.run_once(refresh_announcement_job, when=2, name=name, data={"raffle_id": giveaway_id})


async def refresh_announcement_job(context):
    gid = context.job.data["raffle_id"]
    giveaway = db.get_raffle(gid)
    if not giveaway or giveaway["status"] != "running" or not giveaway.get("announcement_message_id"):
        return
    kwargs = {
        "chat_id": giveaway["chat_id"], "message_id": giveaway["announcement_message_id"],
        "parse_mode": ParseMode.HTML, "reply_markup": _join_keyboard(gid),
    }
    try:
        if giveaway.get("image_file_id"):
            await context.bot.edit_message_caption(caption=_photo_caption(giveaway), **kwargs)
        else:
            await context.bot.edit_message_text(text=_announcement_html(giveaway), **kwargs)
    except Exception as exc:
        log.debug("announcement refresh skipped for %s: %s", gid, exc)


async def reminder_job(context):
    gid = context.job.data["raffle_id"]
    giveaway = db.get_raffle(gid)
    if not giveaway or giveaway["status"] != "running":
        return
    threshold = context.job.data["threshold"]
    await context.bot.send_message(
        chat_id=giveaway["chat_id"], message_thread_id=_thread_for(giveaway),
        text=(f"⏰ <b>{html.escape(giveaway['name'])}</b> closes in "
              f"<b>{humanize_duration(threshold)}</b>!\n"
              f"🎟 {db.participant_count(gid)} participant(s) so far.\n"
              "Use Join on the original announcement to enter."),
        parse_mode=ParseMode.HTML,
    )


# ------------------------------------------------------------------ draw ---

async def start_job(context):
    gid = context.job.data["raffle_id"]
    if not db.start_raffle(gid):
        return
    giveaway = db.get_raffle(gid)
    try:
        await _publish_announcement(context.bot, giveaway)
    except Exception:
        db.reschedule_raffle(gid)
        context.job_queue.run_once(start_job, when=30, data={"raffle_id": gid}, name=START_JOB_FMT.format(gid))
        raise
    schedule_giveaway_jobs(context.job_queue, db.get_raffle(gid))


async def missing_announcement_job(context):
    gid = context.job.data["raffle_id"]
    giveaway = db.get_raffle(gid)
    if giveaway and giveaway["status"] == "running" and not giveaway.get("announcement_message_id"):
        await _publish_announcement(context.bot, giveaway)


async def draw_job(context):
    await perform_draw(context.bot, context.job_queue, context.job.data["raffle_id"])


async def _perform_draw_unsafe(bot, job_queue, giveaway_id):
    if not db.claim_raffle_for_draw(giveaway_id):
        return False
    giveaway = db.get_raffle(giveaway_id)
    parts = db.participants(giveaway_id)
    participant_hash = _participants_hash(parts)
    ranked = _rank_participants(giveaway, parts)
    slots = _prize_slots(giveaway)
    selected = []
    for index, participant in enumerate(ranked[:len(slots)]):
        selected.append({
            **participant, **slots[index], "position": index + 1,
        })
    claim_by = None
    if giveaway.get("claim_minutes"):
        claim_by = (datetime.now(timezone.utc) + timedelta(minutes=giveaway["claim_minutes"])).isoformat()
    if not db.record_draw(giveaway_id, selected, participant_hash,
                          giveaway.get("claim_minutes") or 0, claim_by):
        return False
    _remove_jobs(job_queue, [REFRESH_JOB_FMT.format(giveaway_id), f"gwrem:{giveaway_id}:"])
    giveaway = db.get_raffle(giveaway_id)
    try:
        if giveaway.get("announcement_message_id"):
            kwargs = {
                "chat_id": giveaway["chat_id"], "message_id": giveaway["announcement_message_id"],
                "parse_mode": ParseMode.HTML, "reply_markup": None,
            }
            if giveaway.get("image_file_id"):
                await bot.edit_message_caption(caption=_photo_caption(giveaway), **kwargs)
            else:
                await bot.edit_message_text(text=_announcement_html(giveaway), **kwargs)
    except Exception as exc:
        log.debug("could not close giveaway announcement %s: %s", giveaway_id, exc)
    for winner in db.active_winners(giveaway_id):
        if winner["status"] == "pending":
            _schedule_claim(job_queue, winner)
    try:
        await announce_result(bot, giveaway)
    except Exception:
        log.exception("result announcement failed for giveaway %s", giveaway_id)
        if job_queue:
            job_queue.run_once(result_job, when=60, data={"raffle_id": giveaway_id},
                               name=RESULT_JOB_FMT.format(giveaway_id))
    return True


async def perform_draw(bot, job_queue, giveaway_id):
    try:
        return await _perform_draw_unsafe(bot, job_queue, giveaway_id)
    except Exception:
        giveaway = db.get_raffle(giveaway_id)
        if giveaway and giveaway["status"] == "drawing":
            db.restore_interrupted_draw(giveaway_id)
        raise


async def announce_result(bot, giveaway):
    if giveaway.get("result_message_id"):
        return
    winners = db.active_winners(giveaway["id"])
    chunks = [winners[index:index + 15] for index in range(0, len(winners), 15)] or [[]]
    last_sent = None
    for index, chunk in enumerate(chunks, 1):
        last_sent = await bot.send_message(
            chat_id=giveaway["chat_id"], message_thread_id=_thread_for(giveaway),
            text=_result_html(giveaway, chunk, include_proof=index == len(chunks),
                              part=index, parts=len(chunks)),
            parse_mode=ParseMode.HTML,
            reply_markup=_claim_keyboard(giveaway["id"], chunk),
        )
    db.set_result_message(giveaway["id"], last_sent.message_id)
    if os.getenv("GIVEAWAY_PIN_RESULTS", "").lower() in {"1", "true", "yes", "on"}:
        try:
            await bot.pin_chat_message(
                chat_id=giveaway["chat_id"], message_id=last_sent.message_id,
                disable_notification=True,
            )
        except Exception as exc:
            log.warning("could not pin giveaway %s result: %s", giveaway["id"], exc)


async def result_job(context):
    giveaway = db.get_raffle(context.job.data["raffle_id"])
    if giveaway and giveaway["status"] == "finished":
        try:
            await announce_result(context.bot, giveaway)
        except Exception:
            context.job_queue.run_once(result_job, when=300, data={"raffle_id": giveaway["id"]},
                                       name=RESULT_JOB_FMT.format(giveaway["id"]))
            raise


async def cancel_giveaway_job(job_queue, giveaway_id, status="cancelled", actor_id=None):
    if status == "cancelled":
        changed = db.cancel_raffle(giveaway_id, actor_id)
    else:
        db.finish_raffle(giveaway_id, status)
        changed = True
    if changed:
        remove_giveaway_jobs(job_queue, giveaway_id)
    return changed


# ----------------------------------------------------------- claims/reroll --

async def on_claim_button(update, ctx):
    query = update.callback_query
    try:
        _, raw_gid, raw_position = query.data.split(":")
        gid, position = int(raw_gid), int(raw_position)
    except (ValueError, AttributeError):
        return
    giveaway = db.get_raffle(gid)
    if not giveaway or update.effective_chat.id != giveaway["chat_id"] or not is_meant_for(giveaway["chat_id"]):
        await query.answer("This claim button is not valid here.", show_alert=True)
        return
    result = db.claim_winner(gid, position, query.from_user.id)
    messages = {
        "claimed": "🎉 Prize claimed!", "wrong_user": "Only this winner can claim that prize.",
        "not_pending": "This prize has already been claimed or replaced.",
        "expired": "The claim window has expired.",
    }
    await query.answer(messages[result], show_alert=result != "claimed")
    if result == "claimed":
        winner = db.winner_at(gid, position)
        _remove_jobs(ctx.job_queue, [f"gwclaim:{gid}:{position}:"])
        await ctx.bot.send_message(
            chat_id=giveaway["chat_id"], message_thread_id=_thread_for(giveaway),
            text=f"✅ {_mention(winner['user_id'], winner['display_name'])} claimed "
                 f"<b>{html.escape(winner.get('prize_name') or giveaway['name'])}</b>!",
            parse_mode=ParseMode.HTML,
        )


async def _reroll_position(bot, job_queue, giveaway, position, *, old_winner=None,
                           actor_id=None, automatic=False):
    old_winner = old_winner or db.winner_at(giveaway["id"], position)
    excluded = db.prior_winner_ids(giveaway["id"])
    eligible = [p for p in db.participants(giveaway["id"]) if p["user_id"] not in excluded]
    if not eligible:
        if old_winner and automatic:
            db.expire_winner(old_winner["id"])
        await bot.send_message(
            chat_id=giveaway["chat_id"], message_thread_id=_thread_for(giveaway),
            text=f"⚠️ No eligible backup participant remains for prize #{position} of "
                 f"<b>{html.escape(giveaway['name'])}</b>.", parse_mode=ParseMode.HTML,
        )
        return None
    salt = f"reroll:{position}:{(old_winner or {}).get('id', 0)}:{len(excluded)}"
    participant = _rank_participants(giveaway, eligible, salt=salt)[0]
    prize_name = (old_winner or {}).get("prize_name") or giveaway["name"]
    new_winner = {
        **participant, "position": position, "prize_id": (old_winner or {}).get("prize_id"),
        "prize_name": prize_name,
    }
    claim_by = None
    if giveaway.get("claim_minutes"):
        claim_by = (datetime.now(timezone.utc) + timedelta(minutes=giveaway["claim_minutes"])).isoformat()
    new_id = db.record_reroll(
        giveaway["id"], (old_winner or {}).get("id"), new_winner,
        claim_by=claim_by, actor_id=actor_id, automatic=automatic,
    )
    stored = db.get_winner(new_id)
    _schedule_claim(job_queue, stored)
    await bot.send_message(
        chat_id=giveaway["chat_id"], message_thread_id=_thread_for(giveaway),
        text=("🔄 <b>Automatic reroll</b>\n" if automatic else "🔄 <b>Winner rerolled</b>\n")
             + f"#{position} · <b>{html.escape(prize_name)}</b>: "
             + _mention(new_winner["user_id"], new_winner.get("display_name")),
        parse_mode=ParseMode.HTML,
        reply_markup=_claim_keyboard(giveaway["id"], [stored]),
    )
    return stored


async def claim_expiry_job(context):
    winner = db.get_winner(context.job.data["winner_id"])
    if not winner or winner["status"] != "pending" or not db.expire_winner(winner["id"]):
        return
    giveaway = db.get_raffle(winner["raffle_id"])
    await _reroll_position(
        context.bot, context.job_queue, giveaway, winner["position"],
        old_winner=winner, automatic=True,
    )


# --------------------------------------------------------------- commands --

async def cmd_listgiveaways(update, ctx):
    giveaways = db.active_raffles(chat_id=update.effective_chat.id)
    if not giveaways:
        await update.effective_message.reply_text("🎁 No active giveaways. Start one with /createnewgiveaway!")
        return
    titles = {t["thread_id"]: t["title"] for t in db.topics_for_chat(update.effective_chat.id)}
    lines = ["🎁 <b>Active giveaways</b>", ""]
    now = datetime.now(timezone.utc)
    for g in giveaways:
        label = titles.get(g["thread_id"], f"Topic #{g['thread_id']}" if g["thread_id"] != 1 else "General")
        remaining = humanize_duration(max((datetime.fromisoformat(g["ends_at"]) - now).total_seconds(), 0))
        lines.append(
            f"<code>{g['id']}</code> · <b>{html.escape(g['name'])}</b> — {html.escape(label)}\n"
            f"  {g['status']}; ends in {remaining}; {db.participant_count(g['id'])} enrolled; "
            f"{g.get('winners_count') or 1} winner(s)"
        )
    await update.effective_message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


async def cmd_cancelgiveaway(update, ctx):
    if not ctx.args or not ctx.args[0].isdigit():
        await update.effective_message.reply_text("Usage: /cancelgiveaway <id>")
        return
    gid = int(ctx.args[0])
    giveaway = db.get_raffle(gid)
    if not giveaway or giveaway["chat_id"] != update.effective_chat.id:
        await update.effective_message.reply_text("Giveaway not found in this group.")
        return
    if not await cancel_giveaway_job(ctx.job_queue, gid, actor_id=update.effective_user.id):
        await update.effective_message.reply_text("Only scheduled or running giveaways can be cancelled.")
        return
    if giveaway.get("announcement_message_id"):
        try:
            await ctx.bot.edit_message_reply_markup(chat_id=giveaway["chat_id"], message_id=giveaway["announcement_message_id"], reply_markup=None)
        except Exception:
            pass
    await update.effective_message.reply_text(f"✅ Giveaway <code>{gid}</code> cancelled.", parse_mode=ParseMode.HTML)


async def cmd_endgiveaway(update, ctx):
    if not ctx.args or not ctx.args[0].isdigit():
        await update.effective_message.reply_text("Usage: /endgiveaway <id>")
        return
    gid = int(ctx.args[0])
    giveaway = db.get_raffle(gid)
    if not giveaway or giveaway["chat_id"] != update.effective_chat.id or giveaway["status"] != "running":
        await update.effective_message.reply_text("No running giveaway with that ID.")
        return
    db.add_audit(gid, "ended_early", update.effective_user.id)
    _remove_jobs(ctx.job_queue, [JOB_NAME_FMT.format(gid)])
    await perform_draw(ctx.bot, ctx.job_queue, gid)
    await update.effective_message.reply_text(f"✅ Draw completed for giveaway <code>{gid}</code>.", parse_mode=ParseMode.HTML)


async def cmd_extendgiveaway(update, ctx):
    if len(ctx.args) < 2 or not ctx.args[0].isdigit():
        await update.effective_message.reply_text("Usage: /extendgiveaway <id> <duration> — e.g. /extendgiveaway 4 2h")
        return
    seconds = parse_duration(" ".join(ctx.args[1:]), minimum=60, maximum=90 * 86400)
    if not seconds:
        await update.effective_message.reply_text("Duration must be between 1 minute and 90 days.")
        return
    gid = int(ctx.args[0])
    giveaway = db.get_raffle(gid)
    if not giveaway or giveaway["chat_id"] != update.effective_chat.id or giveaway["status"] != "running":
        await update.effective_message.reply_text("No running giveaway with that ID.")
        return
    old_end = datetime.fromisoformat(giveaway["ends_at"])
    new_end = max(old_end, datetime.now(timezone.utc)) + timedelta(seconds=seconds)
    db.extend_raffle(gid, new_end.isoformat())
    db.add_audit(gid, "extended", update.effective_user.id, {"old_end": giveaway["ends_at"], "new_end": new_end.isoformat()})
    schedule_giveaway_jobs(ctx.job_queue, db.get_raffle(gid))
    _queue_refresh(ctx.job_queue, gid)
    await update.effective_message.reply_text(f"✅ Giveaway {gid} extended to {new_end:%Y-%m-%d %H:%M} UTC.")


async def cmd_rerollgiveaway(update, ctx):
    if len(ctx.args) != 2 or not ctx.args[0].isdigit() or (ctx.args[1] != "all" and not ctx.args[1].isdigit()):
        await update.effective_message.reply_text("Usage: /rerollgiveaway <id> <position|all>")
        return
    gid = int(ctx.args[0])
    giveaway = db.get_raffle(gid)
    if not giveaway or giveaway["chat_id"] != update.effective_chat.id or giveaway["status"] != "finished":
        await update.effective_message.reply_text("Rerolls are available for finished giveaways in this group.")
        return
    winners = db.active_winners(gid)
    positions = [w["position"] for w in winners] if ctx.args[1] == "all" else [int(ctx.args[1])]
    changed = 0
    for position in positions:
        if await _reroll_position(ctx.bot, ctx.job_queue, giveaway, position,
                                  actor_id=update.effective_user.id):
            changed += 1
    await update.effective_message.reply_text(f"✅ Rerolled {changed} position(s)." if changed else "No eligible backup participants were available.")


async def cmd_giveawayhistory(update, ctx):
    rows = db.raffle_history(update.effective_chat.id, 10)
    if not rows:
        await update.effective_message.reply_text("No finished or cancelled giveaways yet.")
        return
    lines = ["🎁 <b>Giveaway history</b>", ""]
    for g in rows:
        winners = db.active_winners(g["id"])
        names = [w.get("display_name") or str(w["user_id"]) for w in winners[:3]]
        winner_text = ", ".join(names) + (f" +{len(winners) - 3} more" if len(winners) > 3 else "") if winners else "—"
        lines.append(f"<code>{g['id']}</code> · <b>{html.escape(g['name'])}</b> · {g['status']}\n  {html.escape(winner_text)}")
    await update.effective_message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


async def cmd_exportgiveaway(update, ctx):
    if not ctx.args or not ctx.args[0].isdigit():
        await update.effective_message.reply_text("Usage: /exportgiveaway <id>")
        return
    gid = int(ctx.args[0])
    giveaway = db.get_raffle(gid)
    if not giveaway or giveaway["chat_id"] != update.effective_chat.id:
        await update.effective_message.reply_text("Giveaway not found.")
        return
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["position", "prize", "user_id", "display_name", "status", "drawn_at", "claimed_at", "claim_by", "replaced_by"])
    for winner in db.all_winners(gid):
        writer.writerow([winner["position"], winner.get("prize_name"), winner["user_id"], winner.get("display_name"), winner["status"], winner["drawn_at"], winner.get("claimed_at"), winner.get("claim_by"), winner.get("replaced_by")])
    payload = io.BytesIO(output.getvalue().encode("utf-8-sig"))
    payload.name = f"giveaway-{gid}-winners.csv"
    await ctx.bot.send_document(
        chat_id=update.effective_chat.id, message_thread_id=get_thread_id(update.effective_message),
        document=InputFile(payload, filename=payload.name),
        caption=f"Giveaway {gid} winner history ({len(db.all_winners(gid))} draw records).",
    )


async def cmd_giveawayaudit(update, ctx):
    if not ctx.args or not ctx.args[0].isdigit():
        await update.effective_message.reply_text("Usage: /giveawayaudit <id>")
        return
    gid = int(ctx.args[0])
    giveaway = db.get_raffle(gid)
    if not giveaway or giveaway["chat_id"] != update.effective_chat.id:
        await update.effective_message.reply_text("Giveaway not found.")
        return
    lines = [
        f"🔐 <b>Audit · giveaway {gid}</b>",
        f"Seed commitment: <code>{giveaway.get('draw_commitment')}</code>",
        f"Revealed seed: <code>{giveaway.get('draw_seed') if giveaway['status'] == 'finished' else 'hidden until draw'}</code>",
        f"Participants hash: <code>{giveaway.get('participants_hash') or 'not drawn'}</code>",
        "",
    ]
    for event in db.raffle_audit(gid):
        lines.append(f"• {event['created_at'][:19]} — <b>{html.escape(event['event'])}</b> (actor {event.get('actor_id') or 'system'})")
    await update.effective_message.reply_text("\n".join(lines)[:4000], parse_mode=ParseMode.HTML)


async def cmd_verifygiveaway(update, ctx):
    if not ctx.args or not ctx.args[0].isdigit():
        await update.effective_message.reply_text("Usage: /verifygiveaway <id>")
        return
    gid = int(ctx.args[0])
    giveaway = db.get_raffle(gid)
    if not giveaway or giveaway["chat_id"] != update.effective_chat.id or giveaway["status"] != "finished":
        await update.effective_message.reply_text("A finished giveaway with that ID was not found.")
        return
    parts = db.participants(gid)
    participant_hash = _participants_hash(parts)
    draw_events = [e for e in db.raffle_audit(gid) if e["event"] == "drawn"]
    if not draw_events:
        await update.effective_message.reply_text("This legacy giveaway has no deterministic draw record.")
        return
    details = json.loads(draw_events[0].get("details") or "{}")
    expected = details.get("winners") or []
    ranked = _rank_participants(giveaway, parts)
    actual = [{"user_id": p["user_id"], "position": i + 1} for i, p in enumerate(ranked[:len(expected)])]
    valid = (hmac.compare_digest(participant_hash, giveaway.get("participants_hash") or "")
             and actual == expected
             and hmac.compare_digest(
                 hashlib.sha256(bytes.fromhex(giveaway["draw_seed"])).hexdigest(),
                 giveaway["draw_commitment"],
             ))
    await update.effective_message.reply_text(
        ("✅ <b>Draw verified.</b> The seed commitment, participant snapshot, and initial winner ranking all match."
         if valid else "❌ <b>Verification failed.</b> Stored draw records do not match the current participant snapshot."),
        parse_mode=ParseMode.HTML,
    )


async def cmd_cancel_conversation(update, ctx):
    draft = ctx.user_data.pop("giveaway_draft", None)
    if draft is not None:
        await _cleanup_wizard(update.get_bot(), update.effective_chat, draft)
    await update.effective_message.reply_text("❌ Giveaway creation cancelled.")
    return ConversationHandler.END


async def on_group_message(update, ctx):
    msg, chat = update.effective_message, update.effective_chat
    if msg is None or chat is None or chat.type not in ("group", "supergroup") or not is_meant_for(chat.id):
        return
    if msg.forum_topic_created is not None:
        db.upsert_topic(chat.id, get_thread_id(msg), msg.forum_topic_created.name)


def build_conversation():
    return ConversationHandler(
        entry_points=[CommandHandler("createnewgiveaway", admin_command(ConversationHandler.END)(cmd_new))],
        states={
            NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, got_name)],
            DESC: [CommandHandler("skip", skip_desc), MessageHandler(filters.TEXT & ~filters.COMMAND, got_desc)],
            IMAGE: [CommandHandler("skip", skip_image), MessageHandler(filters.PHOTO, got_image)],
            START: [MessageHandler(filters.TEXT & ~filters.COMMAND, got_start)],
            DURATION: [MessageHandler(filters.TEXT & ~filters.COMMAND, got_duration)],
            CLAIM: [MessageHandler(filters.TEXT & ~filters.COMMAND, got_claim)],
            CONFIRM: [CallbackQueryHandler(on_wizard_button, pattern=r"^gw:")],
        },
        fallbacks=[
            CommandHandler("cancel", admin_command(ConversationHandler.END)(cmd_cancel_conversation)),
            CallbackQueryHandler(on_wizard_button, pattern=r"^gw:"),
        ],
        allow_reentry=True,
    )


def restore_giveaways(job_queue):
    restored = 0
    for giveaway in db.active_raffles():
        if giveaway["status"] == "drawing":
            db.restore_interrupted_draw(giveaway["id"])
            giveaway = db.get_raffle(giveaway["id"])
        schedule_giveaway_jobs(job_queue, giveaway)
        if giveaway["status"] == "running" and not giveaway.get("announcement_message_id"):
            job_queue.run_once(missing_announcement_job, when=2, data={"raffle_id": giveaway["id"]})
        restored += 1
    for giveaway in db.raffles_with_pending_claims():
        for winner in db.active_winners(giveaway["id"]):
            _schedule_claim(job_queue, winner)
    for giveaway in db.unannounced_results():
        job_queue.run_once(result_job, when=5, data={"raffle_id": giveaway["id"]}, name=RESULT_JOB_FMT.format(giveaway["id"]))
    return restored


# Admin-only management; member entry/claim callbacks remain separate.
for _name in (
    "cmd_listgiveaways", "cmd_cancelgiveaway", "cmd_endgiveaway", "cmd_extendgiveaway",
    "cmd_rerollgiveaway", "cmd_giveawayhistory", "cmd_exportgiveaway",
    "cmd_giveawayaudit",
):
    globals()[_name] = admin_command()(globals()[_name])

cmd_verifygiveaway = group_command()(cmd_verifygiveaway)
