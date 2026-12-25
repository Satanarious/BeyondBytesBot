"""Member libraries, ratings, polls, trivia, and bracket tournaments."""

import html
import json
import logging
import random
import re
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Poll, Update
from telegram.constants import ParseMode
from telegram.ext import CallbackQueryHandler, CommandHandler, PollAnswerHandler

import db
import media
from guard import admin_command, check_admin, group_command, is_meant_for
from utils import get_thread_id

log = logging.getLogger("bbbot.community")

_STATUSES = {"planned", "in_progress", "completed", "dropped"}
_STATUS_LABELS = {
    "planned": "➕ Planned", "in_progress": "▶️ In progress",
    "completed": "✅ Completed", "dropped": "⏹ Dropped",
}
_MEDIA_TYPES = {"anime", "eac", "comic", "book", "tmdb", "other"}
_TRIVIA_PATH = Path(__file__).with_name("trivia_data.json")
_NAME_CLEAN = re.compile(r"\s+")


def _display_name(user):
    return f"@{user.username}" if user.username else (user.full_name or str(user.id))


def _thread(message):
    return get_thread_id(message)


def _title_link(item):
    title = html.escape(item["title"])
    url = str(item.get("url") or "")
    if url.startswith(("https://", "http://")):
        return f'<a href="{html.escape(url, quote=True)}">{title}</a>'
    return title


def _line_chunks(lines, limit=3500):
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


async def _reply_lines(message, lines):
    for chunk in _line_chunks(lines):
        await message.reply_text(chunk, parse_mode=ParseMode.HTML)


# ---------------------------------------------------------- media library ---

async def on_library_callback(update: Update, context):
    query = update.callback_query
    try:
        action, token = (query.data or "").split(":", 2)[1:]
    except ValueError:
        return
    chat = update.effective_chat
    if not chat or not is_meant_for(chat.id):
        await query.answer("Not meant for this group.", show_alert=True)
        return
    entry = media.get_cached_detail(token)
    if not entry or entry.get("chat_id") != chat.id:
        await query.answer("These buttons expired. Run the media search again.", show_alert=True)
        return
    if action in {"rate", "back"}:
        try:
            await query.edit_message_reply_markup(reply_markup=media.library_keyboard(token, rating=action == "rate"))
        except Exception:
            pass
        await query.answer()
        return

    statuses = {"plan": "planned", "start": "in_progress", "done": "completed"}
    rating = int(action[1:]) if re.fullmatch(r"r(?:10|[1-9])", action) else None
    if action not in statuses and rating is None:
        return
    row = entry["row"]
    title = str(row["title"])
    external_key = str(row.get("url") or f"title:{_NAME_CLEAN.sub(' ', title).strip().casefold()}")
    item = db.save_media_item(
        chat.id, entry["thread"], query.from_user.id, _display_name(query.from_user),
        entry["media_type"], external_key, title, row.get("url"),
        status=statuses.get(action), rating=rating,
    )
    if rating is not None:
        await query.answer(f"Saved your {rating}/10 rating for {title[:60]}.")
    else:
        await query.answer(f"{title[:60]}: {_STATUS_LABELS[item['status']]}")


def _manual_media(update, title, *, rating=None, progress=None):
    user = update.effective_user
    clean_title = _NAME_CLEAN.sub(" ", title).strip()
    key = "manual:" + clean_title.casefold()
    return db.save_media_item(
        update.effective_chat.id, _thread(update.effective_message), user.id,
        _display_name(user), "other", key, clean_title[:300],
        rating=rating, progress=progress,
        status="in_progress" if progress is not None else None,
    )


async def cmd_mylist(update, context):
    args = [arg.lower() for arg in context.args]
    status = next((arg for arg in args if arg in _STATUSES), None)
    media_type = next((arg for arg in args if arg in _MEDIA_TYPES), None)
    items = db.media_items(update.effective_chat.id, update.effective_user.id, status, media_type)
    if not items:
        await update.effective_message.reply_text(
            "📚 Your list is empty. Use the buttons on an /anime, /eac, /tmdb, /comics, or /books result."
        )
        return
    lines = ["📚 <b>Your library</b>"]
    for item in items:
        extras = [_STATUS_LABELS.get(item["status"], item["status"])]
        if item["progress"]:
            extras.append(f"progress {item['progress']}")
        if item["rating"]:
            extras.append(f"⭐ {item['rating']}/10")
        lines.append(f"• {_title_link(item)} — {' · '.join(extras)}")
    await _reply_lines(update.effective_message, lines)


async def cmd_rate(update, context):
    if len(context.args) < 2:
        await update.effective_message.reply_text("Usage: /rate <title> <1–10>")
        return
    try:
        rating = int(context.args[-1])
    except ValueError:
        rating = 0
    title = " ".join(context.args[:-1]).strip()
    if not title or not 1 <= rating <= 10:
        await update.effective_message.reply_text("Usage: /rate <title> <1–10>")
        return
    item = _manual_media(update, title, rating=rating)
    await update.effective_message.reply_text(
        f"⭐ Rated {_title_link(item)} <b>{rating}/10</b>.", parse_mode=ParseMode.HTML
    )


async def cmd_progress(update, context):
    if len(context.args) < 2:
        await update.effective_message.reply_text("Usage: /progress <title> <episode/chapter number>")
        return
    try:
        progress = int(context.args[-1])
    except ValueError:
        progress = -1
    title = " ".join(context.args[:-1]).strip()
    if not title or progress < 0:
        await update.effective_message.reply_text("Usage: /progress <title> <episode/chapter number>")
        return
    item = _manual_media(update, title, progress=progress)
    await update.effective_message.reply_text(
        f"▶️ {_title_link(item)} — progress <b>{progress}</b>.", parse_mode=ParseMode.HTML
    )


async def cmd_groupfavorites(update, context):
    media_type = context.args[0].lower() if context.args and context.args[0].lower() in _MEDIA_TYPES else None
    items = db.media_favorites(update.effective_chat.id, media_type, limit=10)
    if not items:
        await update.effective_message.reply_text("⭐ No community ratings yet. Rate a title from its search card or with /rate.")
        return
    lines = ["⭐ <b>Community favorites</b>"]
    for item in items:
        lines.append(f"• {_title_link(item)} — <b>{item['average']:.1f}/10</b> ({item['ratings']} rating(s))")
    await _reply_lines(update.effective_message, lines)


async def cmd_recommend(update, context):
    media_type = context.args[0].lower() if context.args and context.args[0].lower() in _MEDIA_TYPES else None
    items = db.media_favorites(
        update.effective_chat.id, media_type, limit=5, exclude_user=update.effective_user.id,
    )
    if not items:
        await update.effective_message.reply_text("🔎 No new community-rated recommendations yet. Try /groupfavorites or rate more titles.")
        return
    lines = ["💡 <b>Recommended by the community</b>"]
    for item in items:
        lines.append(f"• {_title_link(item)} — ⭐ {item['average']:.1f}/10 from {item['ratings']} member(s)")
    await _reply_lines(update.effective_message, lines)


async def cmd_roulette(update, context):
    media_type = context.args[0].lower() if context.args and context.args[0].lower() in _MEDIA_TYPES else None
    items = db.media_items(
        update.effective_chat.id, update.effective_user.id, status="planned", media_type=media_type,
    )
    if not items:
        await update.effective_message.reply_text("🎲 Your planned list is empty. Add titles using ➕ Plan on a media card.")
        return
    item = random.choice(items)
    await update.effective_message.reply_text(
        f"🎲 Your backlog picked: {_title_link(item)}", parse_mode=ParseMode.HTML
    )


# -------------------------------------------------------------------- polls ---

async def cmd_poll(update, context):
    parts = [part.strip() for part in " ".join(context.args).split("|")]
    if len(parts) < 3 or len(parts) > 11 or not parts[0] or any(not option for option in parts[1:]):
        await update.effective_message.reply_text("Usage: /poll <question> | <option 1> | <option 2> [| more options]\nUse 2–10 options.")
        return
    question, options = parts[0], parts[1:11]
    if len(question) > 300 or any(len(option) > 100 for option in options):
        await update.effective_message.reply_text("Poll questions are limited to 300 characters; options to 100 each.")
        return
    await context.bot.send_poll(
        chat_id=update.effective_chat.id,
        message_thread_id=_thread(update.effective_message) if _thread(update.effective_message) != 1 else None,
        question=question, options=options, is_anonymous=True,
    )


# -------------------------------------------------------------------- trivia ---

def _trivia_questions():
    with _TRIVIA_PATH.open(encoding="utf-8") as handle:
        return json.load(handle)


async def cmd_trivia(update, context):
    questions = _trivia_questions()
    category = context.args[0].lower() if context.args else None
    if category:
        questions = [question for question in questions if question["category"] == category]
    if not questions:
        categories = ", ".join(sorted({q["category"] for q in _trivia_questions()}))
        await update.effective_message.reply_text(f"Unknown category. Choose: {categories}")
        return
    recent = db.recent_trivia_keys(update.effective_chat.id)
    available = [question for question in questions if question["key"] not in recent] or questions
    question = random.choice(available)
    indexed_options = list(enumerate(question["options"]))
    random.shuffle(indexed_options)
    options = [option for _, option in indexed_options]
    correct_option = next(index for index, (old, _) in enumerate(indexed_options) if old == question["answer"])
    thread = _thread(update.effective_message)
    sent = await context.bot.send_poll(
        chat_id=update.effective_chat.id, message_thread_id=thread if thread != 1 else None,
        question=f"🧠 {question['category'].title()}: {question['question']}"[:300],
        options=options, type=Poll.QUIZ, correct_option_id=correct_option,
        explanation=question.get("explanation", "")[:200], is_anonymous=False,
    )
    db.create_trivia_session(
        update.effective_chat.id, thread, sent.poll.id, question["key"],
        question["category"], correct_option, update.effective_user.id,
    )


async def on_poll_answer(update, context):
    answer = update.poll_answer
    if not answer or not answer.option_ids:
        return
    result = db.record_trivia_answer(
        answer.poll_id, answer.user.id, _display_name(answer.user), answer.option_ids[0],
    )
    if result is False:
        log.debug("duplicate or retracted trivia answer ignored for poll %s", answer.poll_id)


async def cmd_quizleaderboard(update, context):
    scores = db.quiz_leaderboard(update.effective_chat.id)
    if not scores:
        await update.effective_message.reply_text("🧠 No quiz scores yet. Start with /trivia.")
        return
    lines = ["🧠 <b>Trivia leaderboard</b>"]
    for index, score in enumerate(scores, 1):
        name = html.escape(score.get("display_name") or str(score["user_id"]))
        lines.append(
            f"{index}. {name} — <b>{score['correct']}</b>/{score['total']} correct · best streak {score['best_streak']}"
        )
    await _reply_lines(update.effective_message, lines)


# ------------------------------------------------------------------ brackets ---

def _vote_counts(match_id):
    return {row["choice"]: row["votes"] for row in db.bracket_vote_counts(match_id)}


def _bracket_keyboard(match):
    counts = _vote_counts(match["id"])
    return InlineKeyboardMarkup([[
        InlineKeyboardButton(
            f"{match['option_a'][:55]} · {counts.get(0, 0)}", callback_data=f"bv:{match['id']}:0",
        ),
        InlineKeyboardButton(
            f"{match['option_b'][:55]} · {counts.get(1, 0)}", callback_data=f"bv:{match['id']}:1",
        ),
    ]])


def _match_text(bracket, match):
    return (
        f"🏆 <b>{html.escape(bracket['title'])}</b>\n"
        f"Round {match['round']} · Match {match['position']}\n\n"
        f"<b>A:</b> {html.escape(match['option_a'])}\n"
        f"<b>B:</b> {html.escape(match['option_b'])}\n\n"
        "Tap to vote; changing your vote is allowed. An admin can use /bracket close after voting."
    )


async def _open_match(bot, bracket, round_number, position, option_a, option_b):
    match_id = db.create_bracket_match(bracket["id"], round_number, position, option_a, option_b)
    match = db.get_bracket_match(match_id)
    thread = bracket["thread_id"]
    sent = await bot.send_message(
        chat_id=bracket["chat_id"], message_thread_id=thread if thread != 1 else None,
        text=_match_text(bracket, match), parse_mode=ParseMode.HTML,
        reply_markup=_bracket_keyboard(match),
    )
    db.set_bracket_match_message(match_id, sent.message_id)
    return db.get_bracket_match(match_id)


def _entrants(bracket, round_number, position):
    if round_number == 1:
        entries = json.loads(bracket["entries_json"])
        return entries[(position - 1) * 2:position * 2]
    previous = {
        match["position"]: match for match in db.bracket_matches(bracket["id"])
        if match["round"] == round_number - 1
    }
    return [previous[position * 2 - 1]["winner"], previous[position * 2]["winner"]]


async def _close_current_match(update, context, bracket, tie_break=None):
    match = db.current_bracket_match(bracket["id"])
    if not match:
        await update.effective_message.reply_text("This bracket has no open match.")
        return
    counts = _vote_counts(match["id"])
    votes_a, votes_b = counts.get(0, 0), counts.get(1, 0)
    if votes_a == votes_b:
        if tie_break not in {"a", "b"}:
            await update.effective_message.reply_text(
                f"The match is tied {votes_a}–{votes_b}. Use /bracket close a or /bracket close b to break the tie."
            )
            return
        winner = match["option_a"] if tie_break == "a" else match["option_b"]
    else:
        winner = match["option_a"] if votes_a > votes_b else match["option_b"]
    if not db.close_bracket_match(match["id"], winner):
        return
    try:
        await context.bot.edit_message_reply_markup(
            chat_id=bracket["chat_id"], message_id=match["message_id"], reply_markup=None,
        )
    except Exception:
        pass
    await update.effective_message.reply_text(
        f"🏅 <b>{html.escape(winner)}</b> advances ({votes_a}–{votes_b}).", parse_mode=ParseMode.HTML
    )

    entries = json.loads(bracket["entries_json"])
    expected_matches = len(entries) // (2 ** match["round"])
    if match["position"] < expected_matches:
        next_round, next_position = match["round"], match["position"] + 1
    elif expected_matches == 1:
        db.update_bracket(bracket["id"], status="finished", winner=winner)
        await update.effective_message.reply_text(
            f"🏆 <b>{html.escape(bracket['title'])}</b> champion: <b>{html.escape(winner)}</b>!",
            parse_mode=ParseMode.HTML,
        )
        return
    else:
        next_round, next_position = match["round"] + 1, 1
    db.update_bracket(bracket["id"], current_round=next_round, current_match=next_position)
    option_a, option_b = _entrants(bracket, next_round, next_position)
    await _open_match(context.bot, bracket, next_round, next_position, option_a, option_b)


async def cmd_bracket(update, context):
    subcommand = context.args[0].lower() if context.args else "status"
    thread = _thread(update.effective_message)
    bracket = db.active_bracket(update.effective_chat.id, thread)
    if subcommand == "status":
        if not bracket:
            await update.effective_message.reply_text(
                "No active bracket here. Admins: /bracket create <title> | <A> | <B> | <C> | <D>"
            )
            return
        match = db.current_bracket_match(bracket["id"])
        await update.effective_message.reply_text(
            _match_text(bracket, match), parse_mode=ParseMode.HTML, reply_markup=_bracket_keyboard(match),
        )
        return
    if not await check_admin(update, context):
        return
    if subcommand == "create":
        if bracket:
            await update.effective_message.reply_text("Finish or cancel the active bracket in this topic first.")
            return
        raw = " ".join(context.args[1:])
        parts = [_NAME_CLEAN.sub(" ", part).strip() for part in raw.split("|")]
        if len(parts) < 3:
            await update.effective_message.reply_text(
                "Usage: /bracket create <title> | <A> | <B> | <C> | <D>\nUse 2, 4, 8, or 16 entries."
            )
            return
        title, entries = parts[0][:200], parts[1:]
        if len(entries) not in {2, 4, 8, 16} or any(not entry for entry in entries):
            await update.effective_message.reply_text("Use 2, 4, 8, or 16 non-empty entries.")
            return
        if len({entry.casefold() for entry in entries}) != len(entries):
            await update.effective_message.reply_text("Bracket entries must be unique.")
            return
        random.shuffle(entries)
        bracket_id = db.create_bracket(
            update.effective_chat.id, thread, title, entries, update.effective_user.id,
        )
        bracket = db.get_bracket(bracket_id)
        await _open_match(context.bot, bracket, 1, 1, entries[0], entries[1])
        return
    if not bracket:
        await update.effective_message.reply_text("No active bracket in this topic.")
        return
    if subcommand == "close":
        tie_break = context.args[1].lower() if len(context.args) > 1 else None
        await _close_current_match(update, context, bracket, tie_break)
        return
    if subcommand == "cancel":
        match = db.current_bracket_match(bracket["id"])
        db.update_bracket(bracket["id"], status="cancelled")
        if match:
            db.close_bracket_match(match["id"], "Cancelled")
            try:
                await context.bot.edit_message_reply_markup(
                    chat_id=bracket["chat_id"], message_id=match["message_id"], reply_markup=None,
                )
            except Exception:
                pass
        await update.effective_message.reply_text("Bracket cancelled.")
        return
    await update.effective_message.reply_text("Usage: /bracket [status|create|close|cancel]")


async def on_bracket_vote(update, context):
    query = update.callback_query
    try:
        _, raw_match, raw_choice = query.data.split(":")
        match_id, choice = int(raw_match), int(raw_choice)
    except (ValueError, AttributeError):
        return
    match = db.get_bracket_match(match_id)
    if not match or match["status"] != "open" or choice not in {0, 1}:
        await query.answer("This match is closed.", show_alert=True)
        return
    bracket = db.get_bracket(match["bracket_id"])
    if not bracket or update.effective_chat.id != bracket["chat_id"] or not is_meant_for(bracket["chat_id"]):
        await query.answer("This vote is not valid here.", show_alert=True)
        return
    counts = db.vote_bracket_match(match_id, query.from_user.id, choice)
    match = db.get_bracket_match(match_id)
    try:
        await query.edit_message_reply_markup(reply_markup=_bracket_keyboard(match))
    except Exception:
        pass
    total = sum(row["votes"] for row in counts)
    await query.answer(f"Vote saved. {total} vote(s) so far.")


# ------------------------------------------------------------------ handlers ---

cmd_poll = admin_command()(cmd_poll)
cmd_mylist = group_command()(cmd_mylist)
cmd_rate = group_command()(cmd_rate)
cmd_progress = group_command()(cmd_progress)
cmd_groupfavorites = group_command()(cmd_groupfavorites)
cmd_recommend = group_command()(cmd_recommend)
cmd_roulette = group_command()(cmd_roulette)
cmd_trivia = group_command()(cmd_trivia)
cmd_quizleaderboard = group_command()(cmd_quizleaderboard)
cmd_bracket = group_command()(cmd_bracket)


def build_handlers():
    return [
        CommandHandler("mylist", cmd_mylist),
        CommandHandler("library", cmd_mylist),
        CommandHandler("rate", cmd_rate),
        CommandHandler("progress", cmd_progress),
        CommandHandler("groupfavorites", cmd_groupfavorites),
        CommandHandler("recommend", cmd_recommend),
        CommandHandler("roulette", cmd_roulette),
        CommandHandler("poll", cmd_poll),
        CommandHandler("trivia", cmd_trivia),
        CommandHandler("quizleaderboard", cmd_quizleaderboard),
        CommandHandler("bracket", cmd_bracket),
        CallbackQueryHandler(on_library_callback, pattern=r"^lib:"),
        CallbackQueryHandler(on_bracket_vote, pattern=r"^bv:"),
        PollAnswerHandler(on_poll_answer),
    ]
