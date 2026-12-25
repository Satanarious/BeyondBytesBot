"""BBbot — BeyondBytes Telegram bot."""

import logging
import os
import shutil

from dotenv import load_dotenv
from telegram import BotCommand, Update
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    Defaults,
    MessageHandler,
    filters,
)

import db
import digest
import community
import coding
import giveaway
import guard
import help_command
import media
import recap
import rss

log = logging.getLogger("bbbot")
PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))


def ensure_runtime_files(root=None):
    """Create local-only runtime files without overwriting existing state.

    The open-source repository contains .env.example and data/.gitkeep, never
    real credentials or a live database. db.init_db() creates/migrates the
    actual SQLite file after the Telegram application starts.
    """
    root = root or PROJECT_ROOT
    data_dir = os.path.join(root, "data")
    os.makedirs(data_dir, exist_ok=True)
    env_path = os.path.join(root, ".env")
    example_path = os.path.join(root, ".env.example")
    created = []
    if not os.path.exists(env_path) and os.path.exists(example_path):
        shutil.copyfile(example_path, env_path)
        created.append(env_path)
    return created


async def post_init(app):
    db.init_db()
    db.reset_stale_instant_deliveries()

    try:
        default_interval = max(int(os.getenv("RSS_POLL_SECONDS", "300")), 60)
    except ValueError:
        default_interval = 300
    if db.get_setting("rss_poll_seconds") is None:
        db.set_setting("rss_poll_seconds", default_interval)
    interval = rss.get_poll_interval(default_interval)
    rss.reschedule_poll(app.job_queue, interval)

    locked = guard.auto_lock_if_possible()
    log.info("group lock: %s", locked or "not locked")
    digest_hhmm = digest.reschedule_digest(app.job_queue)
    recap_day, recap_hhmm = recap.reschedule_recap(app.job_queue)
    restored_digests = digest.restore_digest_retries(app.job_queue)
    restored = giveaway.restore_giveaways(app.job_queue)
    log.info(
        "BBbot ready | RSS %ss | digest %s UTC | recap %s %s UTC | restored giveaways %s | digest retries %s | Gemini key %s",
        interval, digest_hhmm, recap_day, recap_hhmm, restored, restored_digests,
        "loaded" if os.getenv("GEMINI_API_KEY") else "missing",
    )

    await app.bot.set_my_commands([
        BotCommand("help", "Show every command with description and usage"),
        BotCommand("subscribe", "Preview and subscribe to an RSS feed"),
        BotCommand("unsubscribe", "Remove a feed: /unsubscribe <id|url>"),
        BotCommand("list", "Manage RSS sources in this topic"),
        BotCommand("listall", "List RSS sources in all topics"),
        BotCommand("feeds", "Manage RSS sources in this topic"),
        BotCommand("updatetime", "Set default RSS interval: /updatetime 5m"),
        BotCommand("feedhealth", "Show feed errors and polling health"),
        BotCommand("feedtest", "Test a feed: /feedtest <id>"),
        BotCommand("feedmode", "Set delivery: /feedmode <id|topic> <mode>"),
        BotCommand("feedfilter", "Set include/exclude/breaking keywords"),
        BotCommand("feedinterval", "Override one feed's polling interval"),
        BotCommand("feedrate", "Limit immediate posts per hour"),
        BotCommand("feedweight", "Set digest source ranking weight"),
        BotCommand("feedquiet", "Set quiet hours for immediate posts"),
        BotCommand("timetopost", "Set daily digest time (UTC)"),
        BotCommand("digestnow", "Build this topic's digest now"),
        BotCommand("createnewgiveaway", "Create a configurable giveaway"),
        BotCommand("listgiveaways", "List active giveaways"),
        BotCommand("cancelgiveaway", "Cancel: /cancelgiveaway <id>"),
        BotCommand("endgiveaway", "Draw now: /endgiveaway <id>"),
        BotCommand("extendgiveaway", "Extend: /extendgiveaway <id> <time>"),
        BotCommand("rerollgiveaway", "Reroll: /rerollgiveaway <id> <n|all>"),
        BotCommand("giveawayhistory", "Show finished and cancelled giveaways"),
        BotCommand("exportgiveaway", "Export winner history as CSV"),
        BotCommand("giveawayaudit", "Show the giveaway audit trail"),
        BotCommand("verifygiveaway", "Verify a completed fair draw"),
        BotCommand("cancel", "Cancel the current operation"),
        BotCommand("anime", "Anime info: /anime <title>"),
        BotCommand("eac", "Manga/manhwa/manhua: /eac <title>"),
        BotCommand("books", "Book info: /books <title>"),
        BotCommand("comics", "Comic info: /comics <title>"),
        BotCommand("tmdb", "Movies & TV: /tmdb <title>"),
        BotCommand("mylist", "Your media library and progress"),
        BotCommand("rate", "Rate a title: /rate <title> <1-10>"),
        BotCommand("progress", "Update episode/chapter progress"),
        BotCommand("groupfavorites", "See community-rated favorites"),
        BotCommand("recommend", "Get community-powered recommendations"),
        BotCommand("roulette", "Pick something from your planned list"),
        BotCommand("poll", "Create a poll: /poll <q> | <a> | <b>"),
        BotCommand("trivia", "Start a scored trivia quiz"),
        BotCommand("quizleaderboard", "Show trivia scores and streaks"),
        BotCommand("bracket", "Manage or view a community tournament"),
        BotCommand("repo", "GitHub repository info: /repo <owner/repo>"),
        BotCommand("changelog", "Recent GitHub releases"),
        BotCommand("snippet", "Save, retrieve, or delete a code snippet"),
        BotCommand("snippets", "List shared snippets in this topic"),
        BotCommand("explain", "Admin: Explain replied-to code or a concept"),
        BotCommand("review", "Admin: Review code for bugs and improvements"),
        BotCommand("debug", "Admin: Get structured debugging help"),
        BotCommand("compare", "Admin: Compare technologies or platforms"),
        BotCommand("stash", "Manage personal app/software/repo collections"),
        BotCommand("recapnow", "Post the last seven days' community recap"),
        BotCommand("recaptime", "Set weekly recap day and UTC time"),
    ])


async def post_shutdown(app):
    await rss.close_session()


def main():
    created = ensure_runtime_files()
    for path in created:
        log.info("Created local configuration file: %s", path)
    load_dotenv()
    token = os.getenv("BOT_TOKEN")
    if not token or "your" in token.lower():
        raise SystemExit("BOT_TOKEN is missing. Edit the local .env file and paste your BotFather token.")

    app = (
        ApplicationBuilder()
        .token(token)
        .defaults(Defaults(do_quote=False))
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )

    app.add_handler(CommandHandler("help", help_command.cmd_help))
    for command, callback in (
        ("updatetime", rss.cmd_updatetime),
        ("subscribe", rss.cmd_subscribe),
        ("unsubscribe", rss.cmd_unsubscribe),
        ("list", rss.cmd_list),
        ("feeds", rss.cmd_list),
        ("listall", rss.cmd_listall),
        ("feedhealth", rss.cmd_feedhealth),
        ("feedtest", rss.cmd_feedtest),
        ("feedmode", rss.cmd_feedmode),
        ("feedfilter", rss.cmd_feedfilter),
        ("feedinterval", rss.cmd_feedinterval),
        ("feedrate", rss.cmd_feedrate),
        ("feedweight", rss.cmd_feedweight),
        ("feedquiet", rss.cmd_feedquiet),
        ("listgiveaways", giveaway.cmd_listgiveaways),
        ("cancelgiveaway", giveaway.cmd_cancelgiveaway),
        ("endgiveaway", giveaway.cmd_endgiveaway),
        ("extendgiveaway", giveaway.cmd_extendgiveaway),
        ("rerollgiveaway", giveaway.cmd_rerollgiveaway),
        ("giveawayhistory", giveaway.cmd_giveawayhistory),
        ("exportgiveaway", giveaway.cmd_exportgiveaway),
        ("giveawayaudit", giveaway.cmd_giveawayaudit),
        ("verifygiveaway", giveaway.cmd_verifygiveaway),
    ):
        app.add_handler(CommandHandler(command, callback))
    app.add_handler(digest.build_handler())
    app.add_handler(CommandHandler("digestnow", digest.cmd_digestnow))
    app.add_handler(giveaway.build_conversation())  # group 0
    for handler in media.build_handlers():
        app.add_handler(handler)
    for handler in community.build_handlers():
        app.add_handler(handler)
    for handler in coding.build_handlers():
        app.add_handler(handler)
    for handler in recap.build_handlers():
        app.add_handler(handler)

    app.add_handler(CallbackQueryHandler(  # group 1
        giveaway.on_participant_button, pattern=r"^(?:rjoin|gleave):(\d+)$"
    ))
    app.add_handler(CallbackQueryHandler(
        giveaway.on_claim_button, pattern=r"^gclaim:(\d+):(\d+)$"
    ))
    app.add_handler(CallbackQueryHandler(
        rss.on_feed_callback, pattern=r"^(?:rss|rssub):"
    ))
    app.add_handler(CallbackQueryHandler(media.on_look_callback, pattern=r"^lk"))
    app.add_handler(  # group 2
        MessageHandler(filters.ChatType.GROUPS & ~filters.COMMAND, giveaway.on_group_message)
    )
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("apscheduler").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    main()
