"""Complete, categorized help for every registered BBbot command."""

from dataclasses import dataclass

from guard import group_command


@dataclass(frozen=True)
class CommandHelp:
    name: str
    category: str
    description: str
    usage: str
    admin_only: bool = False


CATEGORY_TITLES = {
    "basics": "🤖 BASICS",
    "media": "🎬 MEDIA LOOKUPS",
    "community": "📚 LIBRARY, POLLS & GAMES",
    "coding": "💻 CODING & PERSONAL COLLECTIONS",
    "rss": "📡 RSS & DIGESTS",
    "giveaways": "🎁 GIVEAWAYS",
    "recap": "🗓 WEEKLY COMMUNITY RECAP",
}

CATEGORY_ALIASES = {
    "basic": "basics",
    "library": "community",
    "games": "community",
    "polls": "community",
    "github": "coding",
    "collections": "coding",
    "digest": "rss",
    "giveaway": "giveaways",
    "recaps": "recap",
}

COMMANDS = (
    CommandHelp("help", "basics", "Show the full guide, one category, or one command.", "/help [category|command]"),

    CommandHelp("anime", "media", "Search for anime and open a detail card with library buttons.", "/anime <title>"),
    CommandHelp("eac", "media", "Search manga, manhwa, and manhua.", "/eac <title>"),
    CommandHelp("comic", "media", "Search for comics and collected editions.", "/comic <title>"),
    CommandHelp("comics", "media", "Plural alias for /comic.", "/comics <title>"),
    CommandHelp("book", "media", "Search for books and view available details.", "/book <title>"),
    CommandHelp("books", "media", "Plural alias for /book.", "/books <title>"),
    CommandHelp("tmdb", "media", "Search movies and TV shows through TMDB.", "/tmdb <title>"),
    CommandHelp("movie", "media", "Alias for /tmdb; searches both movies and TV.", "/movie <title>"),
    CommandHelp("movies", "media", "Alias for /tmdb; searches both movies and TV.", "/movies <title>"),

    CommandHelp("mylist", "community", "Show your saved titles, status, progress, and ratings; optionally filter them.", "/mylist [planned|in_progress|completed] [anime|eac|comic|book|tmdb|other]"),
    CommandHelp("library", "community", "Alias for /mylist.", "/library [status] [media type]"),
    CommandHelp("rate", "community", "Add or update a manual 1–10 rating for a title.", "/rate <title> <1-10>"),
    CommandHelp("progress", "community", "Set episode or chapter progress and mark a title in progress.", "/progress <title> <number>"),
    CommandHelp("groupfavorites", "community", "Show the group's highest community-rated titles.", "/groupfavorites [media type]"),
    CommandHelp("recommend", "community", "Recommend community-rated titles that are not in your library.", "/recommend [media type]"),
    CommandHelp("roulette", "community", "Pick a random title from your planned backlog.", "/roulette [media type]"),
    CommandHelp("poll", "community", "Create an anonymous poll with 2–10 options.", "/poll <question> | <option 1> | <option 2> [| more options]", True),
    CommandHelp("trivia", "community", "Start a scored quiz, optionally in one of the available categories.", "/trivia [anime|movies|tv|coding|comics|manga|tech|windows|mac|linux|android|ios|music]"),
    CommandHelp("quizleaderboard", "community", "Show cumulative trivia scores and best streaks.", "/quizleaderboard"),
    CommandHelp("bracket", "community", "View the current match; admins can create, advance, or cancel a 2/4/8/16-entry tournament.", "/bracket [status] | /bracket create <title> | <A> | <B> [...] | /bracket close [a|b] | /bracket cancel"),

    CommandHelp("repo", "coding", "Show a GitHub repository summary, statistics, language, and license.", "/repo <owner/repository>"),
    CommandHelp("changelog", "coding", "Show up to five recent published GitHub releases.", "/changelog <owner/repository>"),
    CommandHelp("snippet", "coding", "Retrieve, save, replace, or delete a shared code snippet; reply to code or provide it inline.", "/snippet <name> | /snippet list | /snippet save <name> [language] [code] | /snippet delete <name>"),
    CommandHelp("snippets", "coding", "List shared snippets in the current topic.", "/snippets"),
    CommandHelp("explain", "coding", "Use Gemini to explain typed or replied-to code or a technical concept.", "/explain [code or concept]", True),
    CommandHelp("review", "coding", "Use Gemini to review typed or replied-to code for bugs and improvements.", "/review [code]", True),
    CommandHelp("debug", "coding", "Use Gemini for structured debugging help with an error or code.", "/debug [error and/or code]", True),
    CommandHelp("compare", "coding", "Use Gemini to compare technologies, apps, devices, or platforms.", "/compare <A> vs <B>", True),
    CommandHelp("stash", "coding", "Manage your personal software, app, repo, tool, website, and recommendation collection.", "/stash [category|search <text>|add <category> <name> [| url] [| notes]|remove|delete|share|unshare <id>]"),

    CommandHelp("subscribe", "rss", "Preview and subscribe the current topic to an RSS feed.", "/subscribe <rss_url> [digest|instant|breaking]", True),
    CommandHelp("unsubscribe", "rss", "Remove a feed by its ID or exact URL, including its pending articles.", "/unsubscribe <id|url>", True),
    CommandHelp("list", "rss", "List and manage RSS sources in the current topic.", "/list", True),
    CommandHelp("feeds", "rss", "Alias for /list.", "/feeds", True),
    CommandHelp("listall", "rss", "List RSS sources across every topic in the group.", "/listall", True),
    CommandHelp("updatetime", "rss", "Show or set the default RSS polling interval.", "/updatetime [30s-24h] (example: /updatetime 5m)", True),
    CommandHelp("feedhealth", "rss", "Show feed errors, last success, and next polling time.", "/feedhealth", True),
    CommandHelp("feedtest", "rss", "Fetch a feed immediately and show a small preview.", "/feedtest <id>", True),
    CommandHelp("feedmode", "rss", "Set one feed's mode or the topic default; use default to inherit.", "/feedmode <id|topic> <digest|instant|breaking|paused|default>", True),
    CommandHelp("feedfilter", "rss", "Set or clear include, exclude, and breaking-keyword filters.", "/feedfilter <id> <include|exclude|breaking> <keywords> | /feedfilter <id> clear <include|exclude|breaking|all>", True),
    CommandHelp("feedinterval", "rss", "Override one feed's polling interval or restore the default.", "/feedinterval <id> <30s-24h|default>", True),
    CommandHelp("feedrate", "rss", "Limit immediate feed posts per hour; 0 holds immediate posts.", "/feedrate <id> <0-100>", True),
    CommandHelp("feedweight", "rss", "Change a source's digest ranking weight.", "/feedweight <id> <0.1-10>", True),
    CommandHelp("feedquiet", "rss", "Show, set, or disable quiet hours for immediate posts; digests are unaffected.", "/feedquiet [HH:MM-HH:MM [IANA timezone]|off]", True),
    CommandHelp("timetopost", "rss", "Show or set the global daily digest time in UTC.", "/timetopost [HH:MM]", True),
    CommandHelp("digestnow", "rss", "Build and deliver the current topic's digest queue immediately.", "/digestnow", True),

    CommandHelp("createnewgiveaway", "giveaways", "Start the guided giveaway wizard with preview and editing.", "/createnewgiveaway", True),
    CommandHelp("listgiveaways", "giveaways", "List scheduled, running, and drawing giveaways.", "/listgiveaways", True),
    CommandHelp("cancelgiveaway", "giveaways", "Cancel a scheduled or running giveaway.", "/cancelgiveaway <id>", True),
    CommandHelp("endgiveaway", "giveaways", "Close entries and draw a running giveaway immediately.", "/endgiveaway <id>", True),
    CommandHelp("extendgiveaway", "giveaways", "Extend a running giveaway by a duration.", "/extendgiveaway <id> <duration> (example: /extendgiveaway 4 2h)", True),
    CommandHelp("rerollgiveaway", "giveaways", "Replace one winner position or reroll every current position.", "/rerollgiveaway <id> <position|all>", True),
    CommandHelp("giveawayhistory", "giveaways", "Show recent finished and cancelled giveaways.", "/giveawayhistory", True),
    CommandHelp("exportgiveaway", "giveaways", "Download a giveaway's complete winner history as CSV.", "/exportgiveaway <id>", True),
    CommandHelp("giveawayaudit", "giveaways", "Show draw commitments, hashes, and lifecycle events.", "/giveawayaudit <id>", True),
    CommandHelp("verifygiveaway", "giveaways", "Independently verify a completed draw's commitment, participants, and initial ranking.", "/verifygiveaway <id>"),
    CommandHelp("skip", "giveaways", "During giveaway creation, skip the optional description or image step.", "/skip", True),
    CommandHelp("cancel", "giveaways", "Cancel the active giveaway-creation wizard.", "/cancel", True),

    CommandHelp("recapnow", "recap", "Post the last seven days of community activity in the current topic.", "/recapnow", True),
    CommandHelp("recaptime", "recap", "Show or configure the weekly recap weekday and UTC time.", "/recaptime [monday|tuesday|wednesday|thursday|friday|saturday|sunday] [HH:MM]", True),
)

COMMAND_MAP = {command.name: command for command in COMMANDS}


def format_command(command):
    """Render one command with its access level, description, and usage."""
    access = "🔒 " if command.admin_only else ""
    return f"{access}/{command.name} — {command.description}\nUsage: {command.usage}"


def _category_messages(category, limit=3500):
    title = CATEGORY_TITLES[category]
    messages = []
    current = title
    for command in (item for item in COMMANDS if item.category == category):
        block = format_command(command)
        candidate = f"{current}\n\n{block}"
        if len(candidate) > limit and current != title:
            messages.append(current)
            current = f"{title} (continued)\n\n{block}"
        else:
            current = candidate
    messages.append(current)
    return messages


def build_help_messages(query=""):
    """Return Telegram-safe messages for all, a category, or one command."""
    query = (query or "").strip().lower().lstrip("/").split("@", 1)[0]
    if query and query != "all":
        if query in COMMAND_MAP:
            command = COMMAND_MAP[query]
            return [f"{CATEGORY_TITLES[command.category]}\n\n{format_command(command)}"]
        category = CATEGORY_ALIASES.get(query, query)
        if category in CATEGORY_TITLES:
            return _category_messages(category)
        return [
            "❓ Unknown help topic. Use /help for every command, /help <category> "
            "for one section, or /help <command> for one command.\n\n"
            "Categories: basics, media, community, coding, rss, giveaways, recap."
        ]

    messages = []
    for category in CATEGORY_TITLES:
        messages.extend(_category_messages(category))
    intro = (
        "🤖 BEYOND BYTES BOT — COMMAND GUIDE\n"
        "Every command includes its description and usage. 🔒 = admin only.\n"
        "Use /help <category> for one section or /help <command> for one command.\n"
        "Categories: basics, media, community, coding, rss, giveaways, recap."
    )
    messages[0] = f"{intro}\n\n{messages[0]}"
    return messages


async def cmd_help(update, context):
    args = getattr(context, "args", [])
    messages = build_help_messages(args[0] if args else "")
    for message in messages:
        await update.effective_message.reply_text(message)


cmd_help = group_command()(cmd_help)
