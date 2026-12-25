"""SQLite storage for BBbot.

The schema is migrated in place. Legacy table names (raffles/participants) are
kept for compatibility, while new giveaway, feed-health, deduplication, and
reliable-delivery records are additive.
"""

import hashlib
import json
import os
import secrets
import sqlite3
import threading
from datetime import datetime, timezone

from net_utils import canonicalize_url, normalize_title, titles_similar

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "bbbot.db")
_LOCK = threading.RLock()
_conn_obj = None


def utcnow():
    return datetime.now(timezone.utc)


def iso_now():
    return utcnow().isoformat()


SCHEMA = """
CREATE TABLE IF NOT EXISTS topics (
    chat_id INTEGER NOT NULL, thread_id INTEGER NOT NULL, title TEXT,
    PRIMARY KEY (chat_id, thread_id)
);
CREATE TABLE IF NOT EXISTS subscriptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL, thread_id INTEGER NOT NULL,
    url TEXT NOT NULL, title TEXT,
    delivery_mode TEXT NOT NULL DEFAULT '',
    include_keywords TEXT NOT NULL DEFAULT '',
    exclude_keywords TEXT NOT NULL DEFAULT '',
    breaking_keywords TEXT NOT NULL DEFAULT '',
    etag TEXT, last_modified TEXT,
    last_checked_at TEXT, last_success_at TEXT, last_error TEXT,
    failure_count INTEGER NOT NULL DEFAULT 0,
    next_poll_at TEXT, poll_seconds INTEGER,
    max_instant_per_hour INTEGER NOT NULL DEFAULT 5,
    source_weight REAL NOT NULL DEFAULT 1.0,
    created_at TEXT,
    UNIQUE (chat_id, thread_id, url)
);
CREATE TABLE IF NOT EXISTS seen_links (
    sub_id INTEGER NOT NULL REFERENCES subscriptions(id) ON DELETE CASCADE,
    link TEXT NOT NULL, PRIMARY KEY (sub_id, link)
);
CREATE TABLE IF NOT EXISTS seen_entries (
    sub_id INTEGER NOT NULL REFERENCES subscriptions(id) ON DELETE CASCADE,
    entry_key TEXT NOT NULL,
    canonical_link TEXT,
    normalized_title TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    PRIMARY KEY (sub_id, entry_key)
);
CREATE INDEX IF NOT EXISTS idx_seen_entries_link
    ON seen_entries(sub_id, canonical_link);
CREATE TABLE IF NOT EXISTS story_index (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL, thread_id INTEGER NOT NULL,
    canonical_link TEXT NOT NULL,
    title TEXT, normalized_title TEXT,
    first_seen_at TEXT NOT NULL,
    UNIQUE(chat_id, thread_id, canonical_link)
);
CREATE INDEX IF NOT EXISTS idx_story_topic ON story_index(chat_id, thread_id, id);
CREATE TABLE IF NOT EXISTS topic_settings (
    chat_id INTEGER NOT NULL, thread_id INTEGER NOT NULL,
    delivery_mode TEXT NOT NULL DEFAULT 'digest',
    quiet_start TEXT, quiet_end TEXT,
    timezone TEXT NOT NULL DEFAULT 'UTC',
    PRIMARY KEY(chat_id, thread_id)
);
CREATE TABLE IF NOT EXISTS raffles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL, thread_id INTEGER NOT NULL,
    name TEXT NOT NULL, description TEXT, image_file_id TEXT,
    mode TEXT NOT NULL DEFAULT 'join',
    announcement_message_id INTEGER,
    ends_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'running',
    winner_user_id INTEGER, winner_name TEXT,
    result_message_id INTEGER,
    winners_count INTEGER NOT NULL DEFAULT 1,
    starts_at TEXT, claim_minutes INTEGER NOT NULL DEFAULT 0,
    exclude_admins INTEGER NOT NULL DEFAULT 0,
    draw_seed TEXT, draw_commitment TEXT, participants_hash TEXT,
    created_by INTEGER, created_at TEXT, finished_at TEXT
);
CREATE TABLE IF NOT EXISTS prizes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    raffle_id INTEGER NOT NULL REFERENCES raffles(id) ON DELETE CASCADE,
    title TEXT NOT NULL, quantity INTEGER NOT NULL DEFAULT 1,
    position INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS winners (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    raffle_id INTEGER NOT NULL REFERENCES raffles(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL, display_name TEXT,
    prize_id INTEGER, prize_name TEXT,
    position INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    draw_seed TEXT, drawn_at TEXT NOT NULL,
    claimed_at TEXT, claim_by TEXT,
    replaced_by INTEGER, replaced_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_winners_raffle ON winners(raffle_id, position, status);
CREATE TABLE IF NOT EXISTS giveaway_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    raffle_id INTEGER NOT NULL REFERENCES raffles(id) ON DELETE CASCADE,
    event TEXT NOT NULL, actor_id INTEGER, details TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pending_articles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL, thread_id INTEGER NOT NULL,
    link TEXT NOT NULL, title TEXT, image_url TEXT, added_at TEXT NOT NULL,
    sub_id INTEGER REFERENCES subscriptions(id) ON DELETE CASCADE,
    entry_key TEXT, canonical_link TEXT, source_title TEXT,
    excerpt TEXT, published_at TEXT,
    delivery_kind TEXT NOT NULL DEFAULT 'digest',
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT,
    batch_id INTEGER, position INTEGER, summary TEXT, updated_at TEXT,
    UNIQUE (chat_id, thread_id, link)
);
CREATE TABLE IF NOT EXISTS digest_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL, thread_id INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'processing',
    created_at TEXT NOT NULL, completed_at TEXT, last_error TEXT
);
CREATE TABLE IF NOT EXISTS media_library (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL, thread_id INTEGER NOT NULL DEFAULT 1,
    user_id INTEGER NOT NULL, display_name TEXT,
    media_type TEXT NOT NULL, external_key TEXT NOT NULL,
    title TEXT NOT NULL, url TEXT,
    status TEXT NOT NULL DEFAULT 'planned',
    progress INTEGER NOT NULL DEFAULT 0, rating INTEGER,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    UNIQUE(chat_id, user_id, media_type, external_key)
);
CREATE INDEX IF NOT EXISTS idx_media_library_user
    ON media_library(chat_id, user_id, status, media_type);
CREATE INDEX IF NOT EXISTS idx_media_library_updated
    ON media_library(chat_id, updated_at);
CREATE TABLE IF NOT EXISTS snippets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL, thread_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL, display_name TEXT,
    name TEXT NOT NULL COLLATE NOCASE, language TEXT NOT NULL DEFAULT '',
    code TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    UNIQUE(chat_id, thread_id, name)
);
CREATE TABLE IF NOT EXISTS personal_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL, thread_id INTEGER NOT NULL DEFAULT 1,
    user_id INTEGER NOT NULL, display_name TEXT, category TEXT NOT NULL,
    name TEXT NOT NULL COLLATE NOCASE, url TEXT, notes TEXT,
    shared INTEGER NOT NULL DEFAULT 0, shared_at TEXT,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    UNIQUE(chat_id, user_id, category, name)
);
CREATE INDEX IF NOT EXISTS idx_personal_items_shared
    ON personal_items(chat_id, shared, shared_at);
CREATE TABLE IF NOT EXISTS trivia_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL, thread_id INTEGER NOT NULL,
    poll_id TEXT NOT NULL UNIQUE, question_key TEXT NOT NULL,
    category TEXT NOT NULL, correct_option INTEGER NOT NULL,
    created_by INTEGER NOT NULL, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_trivia_sessions_chat
    ON trivia_sessions(chat_id, id);
CREATE TABLE IF NOT EXISTS trivia_answers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES trivia_sessions(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL, display_name TEXT,
    option_id INTEGER NOT NULL, correct INTEGER NOT NULL,
    answered_at TEXT NOT NULL,
    UNIQUE(session_id, user_id)
);
CREATE TABLE IF NOT EXISTS quiz_scores (
    chat_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
    display_name TEXT, correct INTEGER NOT NULL DEFAULT 0,
    total INTEGER NOT NULL DEFAULT 0, current_streak INTEGER NOT NULL DEFAULT 0,
    best_streak INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL,
    PRIMARY KEY(chat_id, user_id)
);
CREATE TABLE IF NOT EXISTS brackets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER NOT NULL, thread_id INTEGER NOT NULL,
    title TEXT NOT NULL, entries_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'running',
    current_round INTEGER NOT NULL DEFAULT 1,
    current_match INTEGER NOT NULL DEFAULT 1,
    winner TEXT, created_by INTEGER NOT NULL,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS bracket_matches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bracket_id INTEGER NOT NULL REFERENCES brackets(id) ON DELETE CASCADE,
    round INTEGER NOT NULL, position INTEGER NOT NULL,
    option_a TEXT NOT NULL, option_b TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open', winner TEXT,
    message_id INTEGER, created_at TEXT NOT NULL, completed_at TEXT,
    UNIQUE(bracket_id, round, position)
);
CREATE TABLE IF NOT EXISTS bracket_votes (
    match_id INTEGER NOT NULL REFERENCES bracket_matches(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL, choice INTEGER NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(match_id, user_id)
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS participants (
    raffle_id INTEGER NOT NULL REFERENCES raffles(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL, display_name TEXT,
    joined_at TEXT,
    UNIQUE (raffle_id, user_id)
);
"""


def _conn():
    global _conn_obj
    if _conn_obj is None:
        if DB_PATH != ":memory:":
            os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
        conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        _conn_obj = conn
    return _conn_obj


def _run(sql, params=(), *, one=False, all_rows=False):
    with _LOCK:
        cur = _conn().execute(sql, params)
        result = None
        if one:
            row = cur.fetchone()
            result = dict(row) if row is not None else None
        elif all_rows:
            result = [dict(row) for row in cur.fetchall()]
        _conn().commit()
    return result if (one or all_rows) else cur


def _ensure_columns(table, columns):
    existing = {row["name"] for row in _conn().execute(f"PRAGMA table_info({table})")}
    added = set()
    for name, definition in columns.items():
        if name not in existing:
            _conn().execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
            added.add(name)
    return added


def init_db():
    with _LOCK:
        _conn().executescript(SCHEMA)
        _ensure_columns("subscriptions", {
            "delivery_mode": "TEXT NOT NULL DEFAULT ''",
            "include_keywords": "TEXT NOT NULL DEFAULT ''",
            "exclude_keywords": "TEXT NOT NULL DEFAULT ''",
            "breaking_keywords": "TEXT NOT NULL DEFAULT ''",
            "etag": "TEXT", "last_modified": "TEXT",
            "last_checked_at": "TEXT", "last_success_at": "TEXT", "last_error": "TEXT",
            "failure_count": "INTEGER NOT NULL DEFAULT 0",
            "next_poll_at": "TEXT", "poll_seconds": "INTEGER",
            "max_instant_per_hour": "INTEGER NOT NULL DEFAULT 5",
            "source_weight": "REAL NOT NULL DEFAULT 1.0", "created_at": "TEXT",
        })
        raffle_columns = _ensure_columns("raffles", {
            "result_message_id": "INTEGER",
            "winners_count": "INTEGER NOT NULL DEFAULT 1",
            "starts_at": "TEXT", "claim_minutes": "INTEGER NOT NULL DEFAULT 0",
            "exclude_admins": "INTEGER NOT NULL DEFAULT 0",
            "draw_seed": "TEXT", "draw_commitment": "TEXT", "participants_hash": "TEXT",
            "created_by": "INTEGER", "created_at": "TEXT", "finished_at": "TEXT",
        })
        _ensure_columns("participants", {"joined_at": "TEXT"})
        _ensure_columns("pending_articles", {
            "image_url": "TEXT",
            "sub_id": "INTEGER REFERENCES subscriptions(id) ON DELETE CASCADE",
            "entry_key": "TEXT", "canonical_link": "TEXT", "source_title": "TEXT",
            "excerpt": "TEXT", "published_at": "TEXT",
            "delivery_kind": "TEXT NOT NULL DEFAULT 'digest'",
            "status": "TEXT NOT NULL DEFAULT 'pending'",
            "attempts": "INTEGER NOT NULL DEFAULT 0", "last_error": "TEXT",
            "batch_id": "INTEGER", "position": "INTEGER", "summary": "TEXT",
            "updated_at": "TEXT",
        })
        _ensure_columns("personal_items", {"display_name": "TEXT"})
        _conn().execute(
            "CREATE INDEX IF NOT EXISTS idx_pending_delivery "
            "ON pending_articles(delivery_kind,status,chat_id,thread_id)"
        )
        _conn().execute(
            "CREATE INDEX IF NOT EXISTS idx_pending_batch ON pending_articles(batch_id,position)"
        )
        now = iso_now()
        if "result_message_id" in raffle_columns:
            _conn().execute(
                "UPDATE raffles SET result_message_id=-1 WHERE status='finished' AND result_message_id IS NULL"
            )
        _conn().execute("UPDATE subscriptions SET created_at=? WHERE created_at IS NULL", (now,))
        _conn().execute("UPDATE raffles SET created_at=? WHERE created_at IS NULL", (now,))
        _conn().execute(
            "UPDATE raffles SET starts_at=COALESCE(starts_at, created_at, ?) "
            "WHERE starts_at IS NULL", (now,)
        )
        _conn().execute(
            "UPDATE pending_articles SET canonical_link=link WHERE canonical_link IS NULL"
        )
        # Existing active giveaways receive a commitment without changing their end time.
        for row in _conn().execute(
            "SELECT id FROM raffles WHERE status IN ('scheduled','running','drawing') "
            "AND (draw_seed IS NULL OR draw_commitment IS NULL)"
        ).fetchall():
            seed = secrets.token_hex(32)
            commitment = hashlib.sha256(bytes.fromhex(seed)).hexdigest()
            _conn().execute(
                "UPDATE raffles SET draw_seed=?, draw_commitment=? WHERE id=?",
                (seed, commitment, row["id"]),
            )
        # Preserve legacy dedup history in the richer entry table.
        for row in _conn().execute("SELECT sub_id, link FROM seen_links").fetchall():
            canonical = canonicalize_url(row["link"])
            _conn().execute(
                "INSERT OR IGNORE INTO seen_entries "
                "(sub_id,entry_key,canonical_link,first_seen_at,last_seen_at) VALUES(?,?,?,?,?)",
                (row["sub_id"], "url:" + canonical, canonical, now, now),
            )
        _conn().commit()


# ---------------------------------------------------------------- topics ---

def upsert_topic(chat_id, thread_id, title):
    _run(
        "INSERT INTO topics(chat_id,thread_id,title) VALUES(?,?,?) "
        "ON CONFLICT(chat_id,thread_id) DO UPDATE SET title=excluded.title",
        (chat_id, thread_id, title),
    )


def topics_for_chat(chat_id):
    return _run("SELECT thread_id,title FROM topics WHERE chat_id=?", (chat_id,), all_rows=True) or []


def get_topic_settings(chat_id, thread_id):
    row = _run(
        "SELECT * FROM topic_settings WHERE chat_id=? AND thread_id=?",
        (chat_id, thread_id), one=True,
    )
    return row or {
        "chat_id": chat_id, "thread_id": thread_id, "delivery_mode": "digest",
        "quiet_start": None, "quiet_end": None, "timezone": "UTC",
    }


def update_topic_settings(chat_id, thread_id, **fields):
    allowed = {"delivery_mode", "quiet_start", "quiet_end", "timezone"}
    values = {key: value for key, value in fields.items() if key in allowed}
    if not values:
        return get_topic_settings(chat_id, thread_id)
    current = get_topic_settings(chat_id, thread_id)
    current.update(values)
    _run(
        "INSERT INTO topic_settings(chat_id,thread_id,delivery_mode,quiet_start,quiet_end,timezone) "
        "VALUES(?,?,?,?,?,?) ON CONFLICT(chat_id,thread_id) DO UPDATE SET "
        "delivery_mode=excluded.delivery_mode,quiet_start=excluded.quiet_start,"
        "quiet_end=excluded.quiet_end,timezone=excluded.timezone",
        (chat_id, thread_id, current["delivery_mode"], current.get("quiet_start"),
         current.get("quiet_end"), current.get("timezone") or "UTC"),
    )
    return get_topic_settings(chat_id, thread_id)


# ----------------------------------------------------------- subscriptions ---

def add_subscription(chat_id, thread_id, url, title=None, delivery_mode=""):
    with _LOCK:
        cur = _conn().execute(
            "INSERT OR IGNORE INTO subscriptions"
            "(chat_id,thread_id,url,title,delivery_mode,created_at) VALUES(?,?,?,?,?,?)",
            (chat_id, thread_id, url, title, delivery_mode, iso_now()),
        )
        _conn().commit()
        if cur.rowcount:
            return cur.lastrowid
        row = _conn().execute(
            "SELECT id FROM subscriptions WHERE chat_id=? AND thread_id=? AND url=?",
            (chat_id, thread_id, url),
        ).fetchone()
    return row["id"] if row else None


def get_subscription(sub_id, chat_id=None):
    sql, params = "SELECT * FROM subscriptions WHERE id=?", [sub_id]
    if chat_id is not None:
        sql += " AND chat_id=?"
        params.append(chat_id)
    return _run(sql, tuple(params), one=True)


def update_subscription(sub_id, **fields):
    allowed = {
        "title", "delivery_mode", "include_keywords", "exclude_keywords",
        "breaking_keywords", "poll_seconds", "max_instant_per_hour", "source_weight",
        "next_poll_at",
    }
    values = {key: value for key, value in fields.items() if key in allowed}
    if not values:
        return
    sql = ",".join(f"{key}=?" for key in values)
    _run(f"UPDATE subscriptions SET {sql} WHERE id=?", (*values.values(), sub_id))


def update_subscription_title(sub_id, title):
    update_subscription(sub_id, title=title)


def subscriptions_for_topic(chat_id, thread_id):
    return _run(
        "SELECT * FROM subscriptions WHERE chat_id=? AND thread_id=? ORDER BY id",
        (chat_id, thread_id), all_rows=True,
    ) or []


def subscriptions_for_chat(chat_id):
    return _run(
        "SELECT * FROM subscriptions WHERE chat_id=? ORDER BY thread_id,id",
        (chat_id,), all_rows=True,
    ) or []


def all_subscriptions():
    return _run("SELECT * FROM subscriptions ORDER BY id", all_rows=True) or []


def due_subscriptions(now=None):
    return _run(
        "SELECT * FROM subscriptions WHERE delivery_mode!='paused' "
        "AND (next_poll_at IS NULL OR next_poll_at<=?) ORDER BY id",
        (now or iso_now(),), all_rows=True,
    ) or []


def delete_subscription(chat_id, sub_id):
    cur = _run("DELETE FROM subscriptions WHERE chat_id=? AND id=?", (chat_id, sub_id))
    return cur.rowcount > 0


def record_feed_success(sub_id, etag=None, last_modified=None, next_poll_at=None):
    now = iso_now()
    _run(
        "UPDATE subscriptions SET last_checked_at=?,"
        "last_success_at=?,last_error=NULL,failure_count=0,etag=COALESCE(?,etag),"
        "last_modified=COALESCE(?,last_modified),next_poll_at=? WHERE id=?",
        (now, now, etag, last_modified, next_poll_at, sub_id),
    )


def record_feed_failure(sub_id, error, next_poll_at=None):
    now = iso_now()
    _run(
        "UPDATE subscriptions SET last_checked_at=?,last_error=?,failure_count=failure_count+1,"
        "next_poll_at=? WHERE id=?",
        (now, str(error)[:1000], next_poll_at, sub_id),
    )


# ------------------------------------------------------------- seen links ---

def seen_links(sub_id):
    rows = _run(
        "SELECT canonical_link AS link FROM seen_entries WHERE sub_id=? "
        "UNION SELECT link FROM seen_links WHERE sub_id=? LIMIT 5000",
        (sub_id, sub_id), all_rows=True,
    ) or []
    return {row["link"] for row in rows if row["link"]}


def entry_seen(sub_id, entry_key, canonical_link=None):
    return _run(
        "SELECT 1 AS found FROM seen_entries WHERE sub_id=? AND (entry_key=? OR "
        "(canonical_link IS NOT NULL AND canonical_link=?)) LIMIT 1",
        (sub_id, entry_key, canonical_link or ""), one=True,
    ) is not None


def add_seen_entry(sub_id, entry):
    now = iso_now()
    key = entry["entry_key"]
    canonical = entry.get("canonical_link") or canonicalize_url(entry.get("link"))
    normalized = normalize_title(entry.get("title"))
    with _LOCK:
        _conn().execute(
            "INSERT INTO seen_entries(sub_id,entry_key,canonical_link,normalized_title,"
            "first_seen_at,last_seen_at) VALUES(?,?,?,?,?,?) "
            "ON CONFLICT(sub_id,entry_key) DO UPDATE SET last_seen_at=excluded.last_seen_at,"
            "canonical_link=COALESCE(seen_entries.canonical_link,excluded.canonical_link)",
            (sub_id, key, canonical, normalized, now, now),
        )
        # A generous bound prevents unbounded growth without the old 500-link amnesia.
        _conn().execute(
            "DELETE FROM seen_entries WHERE sub_id=? AND entry_key NOT IN "
            "(SELECT entry_key FROM seen_entries WHERE sub_id=? ORDER BY rowid DESC LIMIT 5000)",
            (sub_id, sub_id),
        )
        _conn().commit()


def add_seen_link(sub_id, link):
    canonical = canonicalize_url(link)
    add_seen_entry(sub_id, {"entry_key": "url:" + canonical, "canonical_link": canonical, "link": link})


def story_duplicate(chat_id, thread_id, canonical_link, title):
    normalized = normalize_title(title)
    if not normalized and not canonical_link:
        return False
    with _LOCK:
        exact = _conn().execute(
            "SELECT 1 FROM story_index WHERE chat_id=? AND thread_id=? AND "
            "(canonical_link=? OR (normalized_title!='' AND normalized_title=?)) LIMIT 1",
            (chat_id, thread_id, canonical_link, normalized),
        ).fetchone()
        if exact:
            return True
        rows = _conn().execute(
            "SELECT title FROM story_index WHERE chat_id=? AND thread_id=? ORDER BY id DESC LIMIT 250",
            (chat_id, thread_id),
        ).fetchall()
    return any(titles_similar(title, row["title"]) for row in rows)


def register_story(chat_id, thread_id, canonical_link, title):
    if not canonical_link:
        return
    now = iso_now()
    _run(
        "INSERT INTO story_index(chat_id,thread_id,canonical_link,title,normalized_title,first_seen_at) "
        "VALUES(?,?,?,?,?,?) ON CONFLICT(chat_id,thread_id,canonical_link) DO NOTHING",
        (chat_id, thread_id, canonical_link, title, normalize_title(title), now),
    )
    _run(
        "DELETE FROM story_index WHERE chat_id=? AND thread_id=? AND id NOT IN "
        "(SELECT id FROM story_index WHERE chat_id=? AND thread_id=? ORDER BY id DESC LIMIT 5000)",
        (chat_id, thread_id, chat_id, thread_id),
    )


# ---------------------------------------------------- pending articles -----

PENDING_CAP = 100


def queue_article(chat_id, thread_id, link, title, image_url=None, **fields):
    """Queue an article once. Returns (id, newly_created)."""
    now = iso_now()
    canonical = fields.get("canonical_link") or canonicalize_url(link)
    with _LOCK:
        existing = _conn().execute(
            "SELECT id,status FROM pending_articles WHERE chat_id=? AND thread_id=? AND link=?",
            (chat_id, thread_id, link),
        ).fetchone()
        if existing:
            _conn().execute(
                "UPDATE pending_articles SET image_url=COALESCE(NULLIF(image_url,''),?),"
                "excerpt=COALESCE(NULLIF(excerpt,''),?),updated_at=? WHERE id=?",
                (image_url or "", fields.get("excerpt") or "", now, existing["id"]),
            )
            _conn().commit()
            return existing["id"], False
        cur = _conn().execute(
            "INSERT INTO pending_articles(chat_id,thread_id,link,title,image_url,added_at,sub_id,"
            "entry_key,canonical_link,source_title,excerpt,published_at,delivery_kind,status,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,'pending',?)",
            (chat_id, thread_id, link, title, image_url, fields.get("added_at") or now,
             fields.get("sub_id"), fields.get("entry_key"), canonical,
             fields.get("source_title"), fields.get("excerpt"), fields.get("published_at"),
             fields.get("delivery_kind") or "digest", now),
        )
        pending_id = cur.lastrowid
        _conn().execute(
            "DELETE FROM pending_articles WHERE chat_id=? AND thread_id=? AND status IN ('sent','skipped','failed') "
            "AND id NOT IN (SELECT id FROM pending_articles WHERE chat_id=? AND thread_id=? "
            "AND status IN ('sent','skipped','failed') ORDER BY id DESC LIMIT ?)",
            (chat_id, thread_id, chat_id, thread_id, PENDING_CAP * 4),
        )
        _conn().commit()
        return pending_id, True


def add_pending(chat_id, thread_id, link, title, image_url=None, **fields):
    return queue_article(chat_id, thread_id, link, title, image_url, **fields)[0]


def pending_topics(delivery_kind="digest"):
    return _run(
        "SELECT DISTINCT chat_id,thread_id FROM pending_articles WHERE status='pending' "
        "AND delivery_kind=? ORDER BY chat_id,thread_id",
        (delivery_kind,), all_rows=True,
    ) or []


def digest_work_topics():
    return _run(
        "SELECT DISTINCT chat_id,thread_id FROM pending_articles "
        "WHERE status='pending' AND delivery_kind='digest' "
        "UNION SELECT chat_id,thread_id FROM digest_batches WHERE status='processing' "
        "ORDER BY chat_id,thread_id", all_rows=True,
    ) or []


def get_pending(chat_id, thread_id, delivery_kind="digest", limit=PENDING_CAP):
    return _run(
        "SELECT p.*,COALESCE(s.source_weight,1.0) AS source_weight,"
        "COALESCE(s.include_keywords,'') AS include_keywords "
        "FROM pending_articles p LEFT JOIN subscriptions s ON s.id=p.sub_id "
        "WHERE p.chat_id=? AND p.thread_id=? AND p.delivery_kind=? AND p.status='pending' "
        "ORDER BY p.id DESC LIMIT ?",
        (chat_id, thread_id, delivery_kind, limit), all_rows=True,
    ) or []


def get_pending_by_id(pending_id):
    return _run("SELECT * FROM pending_articles WHERE id=?", (pending_id,), one=True)


def due_instant_articles(limit=50):
    return _run(
        "SELECT p.*,s.url AS feed_url,s.delivery_mode AS feed_mode,s.max_instant_per_hour "
        "FROM pending_articles p JOIN subscriptions s ON s.id=p.sub_id "
        "WHERE p.delivery_kind IN ('instant','breaking') AND p.status='pending' "
        "ORDER BY p.id LIMIT ?", (limit,), all_rows=True,
    ) or []


def claim_pending(pending_id):
    with _LOCK:
        cur = _conn().execute(
            "UPDATE pending_articles SET status='processing',attempts=attempts+1,updated_at=?,"
            "last_error=NULL WHERE id=? AND status='pending'",
            (iso_now(), pending_id),
        )
        _conn().commit()
        if not cur.rowcount:
            return None
        row = _conn().execute("SELECT * FROM pending_articles WHERE id=?", (pending_id,)).fetchone()
        return dict(row) if row else None


def mark_pending_sent(pending_id):
    _run(
        "UPDATE pending_articles SET status='sent',updated_at=?,last_error=NULL WHERE id=?",
        (iso_now(), pending_id),
    )


def mark_pending_failed(pending_id, error, *, retry=True):
    _run(
        "UPDATE pending_articles SET status=?,last_error=?,updated_at=? WHERE id=?",
        ("pending" if retry else "failed", str(error)[:1000], iso_now(), pending_id),
    )


def instant_sent_last_hour(sub_id):
    row = _run(
        "SELECT COUNT(*) AS n FROM pending_articles WHERE sub_id=? AND delivery_kind IN "
        "('instant','breaking') AND status='sent' AND updated_at>=?",
        (sub_id, datetime.fromtimestamp(utcnow().timestamp() - 3600, timezone.utc).isoformat()),
        one=True,
    )
    return row["n"] if row else 0


def clear_pending(chat_id, thread_id):
    # Legacy administrative helper: remove only unsent digest candidates.
    _run(
        "DELETE FROM pending_articles WHERE chat_id=? AND thread_id=? AND delivery_kind='digest' "
        "AND status IN ('pending','failed')", (chat_id, thread_id),
    )


# ---------------------------------------------------------- digest batches --

def create_digest_batch(chat_id, thread_id, limit=PENDING_CAP):
    now = iso_now()
    with _LOCK:
        rows = _conn().execute(
            "SELECT p.*,COALESCE(s.source_weight,1.0) AS source_weight,"
            "COALESCE(s.include_keywords,'') AS include_keywords FROM pending_articles p "
            "LEFT JOIN subscriptions s ON s.id=p.sub_id WHERE p.chat_id=? AND p.thread_id=? "
            "AND p.delivery_kind='digest' AND p.status='pending' ORDER BY p.id DESC LIMIT ?",
            (chat_id, thread_id, limit),
        ).fetchall()
        if not rows:
            return None, []
        cur = _conn().execute(
            "INSERT INTO digest_batches(chat_id,thread_id,status,created_at) VALUES(?,?, 'processing',?)",
            (chat_id, thread_id, now),
        )
        batch_id = cur.lastrowid
        ids = [row["id"] for row in rows]
        _conn().execute(
            f"UPDATE pending_articles SET status='processing',batch_id=?,attempts=attempts+1,"
            f"updated_at=? WHERE id IN ({','.join('?' * len(ids))})",
            (batch_id, now, *ids),
        )
        _conn().commit()
        return batch_id, [dict(row) for row in rows]


def open_digest_batch(chat_id, thread_id):
    batch = _run(
        "SELECT * FROM digest_batches WHERE chat_id=? AND thread_id=? AND status='processing' "
        "ORDER BY id LIMIT 1", (chat_id, thread_id), one=True,
    )
    if not batch:
        return None, []
    rows = _run(
        "SELECT p.*,COALESCE(s.source_weight,1.0) AS source_weight,"
        "COALESCE(s.include_keywords,'') AS include_keywords FROM pending_articles p "
        "LEFT JOIN subscriptions s ON s.id=p.sub_id WHERE p.batch_id=? ORDER BY "
        "CASE WHEN p.position IS NULL THEN 1 ELSE 0 END,p.position,p.id",
        (batch["id"],), all_rows=True,
    ) or []
    return batch, rows


def save_digest_selection(batch_id, selected, skipped_ids):
    """Persist AI output before attempting any Telegram delivery."""
    now = iso_now()
    with _LOCK:
        for position, item in enumerate(selected, 1):
            _conn().execute(
                "UPDATE pending_articles SET position=?,summary=?,title=?,updated_at=? "
                "WHERE id=? AND batch_id=?",
                (position, item.get("summary"), item.get("title"), now,
                 item["id"], batch_id),
            )
        if skipped_ids:
            _conn().execute(
                f"UPDATE pending_articles SET status='skipped',updated_at=? WHERE batch_id=? "
                f"AND id IN ({','.join('?' * len(skipped_ids))})",
                (now, batch_id, *skipped_ids),
            )
        _conn().commit()


def selected_batch_items(batch_id):
    return _run(
        "SELECT * FROM pending_articles WHERE batch_id=? AND position IS NOT NULL "
        "AND status IN ('processing','sent') ORDER BY position",
        (batch_id,), all_rows=True,
    ) or []


def update_pending_content(pending_id, **fields):
    allowed = {"image_url", "excerpt", "title", "summary"}
    values = {key: value for key, value in fields.items() if key in allowed}
    if values:
        sql = ",".join(f"{key}=?" for key in values)
        _run(f"UPDATE pending_articles SET {sql},updated_at=? WHERE id=?",
             (*values.values(), iso_now(), pending_id))


def record_batch_item_error(pending_id, error):
    _run(
        "UPDATE pending_articles SET status='processing',last_error=?,updated_at=? WHERE id=?",
        (str(error)[:1000], iso_now(), pending_id),
    )


def complete_digest_batch(batch_id, error=None):
    now = iso_now()
    with _LOCK:
        remaining = _conn().execute(
            "SELECT COUNT(*) AS n FROM pending_articles WHERE batch_id=? AND position IS NOT NULL "
            "AND status='processing'", (batch_id,),
        ).fetchone()["n"]
        status = "processing" if remaining else "posted"
        _conn().execute(
            "UPDATE digest_batches SET status=?,completed_at=?,last_error=? WHERE id=?",
            (status, None if remaining else now, error, batch_id),
        )
        _conn().commit()
        return not remaining


def reset_stale_instant_deliveries():
    _run(
        "UPDATE pending_articles SET status='pending',batch_id=NULL WHERE status='processing' "
        "AND delivery_kind IN ('instant','breaking') AND batch_id IS NULL"
    )


# --------------------------------------------------------------- settings ---

def get_setting(key, default=None):
    row = _run("SELECT value FROM settings WHERE key=?", (key,), one=True)
    return row["value"] if row else default


def set_setting(key, value):
    _run(
        "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, str(value)),
    )


# ---------------------------------------------------------------- raffles ---

def create_raffle(chat_id, thread_id, name, description, image_file_id, mode, ends_at, **fields):
    now = iso_now()
    starts_at = fields.get("starts_at") or now
    seed = fields.get("draw_seed") or secrets.token_hex(32)
    commitment = fields.get("draw_commitment") or hashlib.sha256(bytes.fromhex(seed)).hexdigest()
    status = fields.get("status") or ("scheduled" if starts_at > now else "running")
    with _LOCK:
        cur = _conn().execute(
            "INSERT INTO raffles(chat_id,thread_id,name,description,image_file_id,mode,ends_at,status,"
            "winners_count,starts_at,claim_minutes,exclude_admins,draw_seed,draw_commitment,created_by,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (chat_id, thread_id, name, description, image_file_id, mode, ends_at, status,
             fields.get("winners_count") or 1, starts_at, fields.get("claim_minutes") or 0,
             int(bool(fields.get("exclude_admins"))), seed, commitment,
             fields.get("created_by"), now),
        )
        raffle_id = cur.lastrowid
        prizes = fields.get("prizes") or [{"title": name, "quantity": fields.get("winners_count") or 1}]
        for position, prize in enumerate(prizes, 1):
            _conn().execute(
                "INSERT INTO prizes(raffle_id,title,quantity,position) VALUES(?,?,?,?)",
                (raffle_id, prize["title"], int(prize.get("quantity") or 1), position),
            )
        _conn().commit()
        add_audit(raffle_id, "created", fields.get("created_by"), {
            "starts_at": starts_at, "ends_at": ends_at, "draw_commitment": commitment,
            "winners_count": fields.get("winners_count") or 1,
        })
        return raffle_id


def set_announcement_message(raffle_id, message_id):
    _run("UPDATE raffles SET announcement_message_id=? WHERE id=?", (message_id, raffle_id))


def all_raffle_chats():
    return _run("SELECT DISTINCT chat_id FROM raffles", all_rows=True) or []


def get_raffle(raffle_id):
    return _run("SELECT * FROM raffles WHERE id=?", (raffle_id,), one=True)


def running_raffles(chat_id=None, thread_id=None, mode=None):
    sql, params = "SELECT * FROM raffles WHERE status='running'", []
    if chat_id is not None:
        sql += " AND chat_id=?"; params.append(chat_id)
    if thread_id is not None:
        sql += " AND thread_id=?"; params.append(thread_id)
    if mode is not None:
        sql += " AND mode=?"; params.append(mode)
    sql += " ORDER BY id"
    return _run(sql, tuple(params), all_rows=True) or []


def active_raffles(chat_id=None):
    sql = "SELECT * FROM raffles WHERE status IN ('scheduled','running','drawing')"
    params = []
    if chat_id is not None:
        sql += " AND chat_id=?"; params.append(chat_id)
    return _run(sql + " ORDER BY id", tuple(params), all_rows=True) or []


def raffle_history(chat_id, limit=20):
    return _run(
        "SELECT * FROM raffles WHERE chat_id=? AND status IN ('finished','cancelled') "
        "ORDER BY id DESC LIMIT ?", (chat_id, limit), all_rows=True,
    ) or []


def raffles_with_pending_claims():
    return _run(
        "SELECT DISTINCT r.* FROM raffles r JOIN winners w ON w.raffle_id=r.id "
        "WHERE w.status='pending' AND w.claim_by IS NOT NULL ORDER BY r.id",
        all_rows=True,
    ) or []


def unannounced_results():
    return _run(
        "SELECT * FROM raffles WHERE status='finished' AND result_message_id IS NULL ORDER BY id",
        all_rows=True,
    ) or []


def set_result_message(raffle_id, message_id):
    _run("UPDATE raffles SET result_message_id=? WHERE id=?", (message_id, raffle_id))


def prizes_for_raffle(raffle_id):
    return _run("SELECT * FROM prizes WHERE raffle_id=? ORDER BY position", (raffle_id,), all_rows=True) or []


def start_raffle(raffle_id):
    cur = _run(
        "UPDATE raffles SET status='running' WHERE id=? AND status='scheduled' AND starts_at<=?",
        (iso_now(), raffle_id),
    )
    return cur.rowcount > 0


def reschedule_raffle(raffle_id):
    _run("UPDATE raffles SET status='scheduled' WHERE id=? AND status='running'", (raffle_id,))


def claim_raffle_for_draw(raffle_id):
    cur = _run("UPDATE raffles SET status='drawing' WHERE id=? AND status='running'", (raffle_id,))
    return cur.rowcount > 0


def restore_interrupted_draw(raffle_id):
    _run("UPDATE raffles SET status='running' WHERE id=? AND status='drawing'", (raffle_id,))


def extend_raffle(raffle_id, ends_at):
    cur = _run(
        "UPDATE raffles SET ends_at=?,finished_at=NULL WHERE id=? AND status='running'",
        (ends_at, raffle_id),
    )
    return cur.rowcount > 0


def finish_raffle(raffle_id, status, winner_user_id=None, winner_name=None):
    _run(
        "UPDATE raffles SET status=?,winner_user_id=?,winner_name=?,finished_at=? WHERE id=?",
        (status, winner_user_id, winner_name, iso_now(), raffle_id),
    )


def cancel_raffle(raffle_id, actor_id=None):
    with _LOCK:
        cur = _conn().execute(
            "UPDATE raffles SET status='cancelled',finished_at=? WHERE id=? AND status IN ('scheduled','running')",
            (iso_now(), raffle_id),
        )
        _conn().commit()
        if cur.rowcount:
            add_audit(raffle_id, "cancelled", actor_id)
        return cur.rowcount > 0


def add_participant(raffle_id, user_id, display_name):
    cur = _run(
        "INSERT OR IGNORE INTO participants(raffle_id,user_id,display_name,joined_at) VALUES(?,?,?,?)",
        (raffle_id, user_id, display_name, iso_now()),
    )
    return cur.rowcount > 0


def join_raffle(raffle_id, user_id, display_name):
    now = iso_now()
    with _LOCK:
        raffle = _conn().execute("SELECT * FROM raffles WHERE id=?", (raffle_id,)).fetchone()
        if not raffle or raffle["status"] != "running":
            return "not_open"
        if raffle["starts_at"] and raffle["starts_at"] > now:
            return "not_open"
        if raffle["ends_at"] <= now:
            return "ended"
        cur = _conn().execute(
            "INSERT OR IGNORE INTO participants(raffle_id,user_id,display_name,joined_at) VALUES(?,?,?,?)",
            (raffle_id, user_id, display_name, now),
        )
        _conn().commit()
        return "added" if cur.rowcount else "duplicate"


def leave_raffle(raffle_id, user_id):
    now = iso_now()
    with _LOCK:
        raffle = _conn().execute("SELECT status,starts_at,ends_at FROM raffles WHERE id=?", (raffle_id,)).fetchone()
        if not raffle or raffle["status"] != "running" or raffle["ends_at"] <= now:
            return "not_open"
        if raffle["starts_at"] and raffle["starts_at"] > now:
            return "not_open"
        cur = _conn().execute("DELETE FROM participants WHERE raffle_id=? AND user_id=?", (raffle_id, user_id))
        _conn().commit()
        return "left" if cur.rowcount else "not_joined"


def participants(raffle_id):
    return _run("SELECT * FROM participants WHERE raffle_id=? ORDER BY rowid", (raffle_id,), all_rows=True) or []


def participant_count(raffle_id):
    row = _run("SELECT COUNT(*) AS n FROM participants WHERE raffle_id=?", (raffle_id,), one=True)
    return row["n"] if row else 0


def record_draw(raffle_id, selected, participants_hash, claim_minutes=0, claim_by=None):
    """Atomically store a complete draw and close a drawing raffle."""
    now = iso_now()
    with _LOCK:
        raffle = _conn().execute("SELECT * FROM raffles WHERE id=?", (raffle_id,)).fetchone()
        if not raffle or raffle["status"] != "drawing":
            return False
        for winner in selected:
            _conn().execute(
                "INSERT INTO winners(raffle_id,user_id,display_name,prize_id,prize_name,position,"
                "status,draw_seed,drawn_at,claim_by) VALUES(?,?,?,?,?,?,'pending',?,?,?)",
                (raffle_id, winner["user_id"], winner.get("display_name"), winner.get("prize_id"),
                 winner.get("prize_name"), winner["position"], raffle["draw_seed"], now, claim_by),
            )
        first = selected[0] if selected else None
        _conn().execute(
            "UPDATE raffles SET status='finished',winner_user_id=?,winner_name=?,participants_hash=?,"
            "finished_at=? WHERE id=?",
            (first["user_id"] if first else None, first.get("display_name") if first else None,
             participants_hash, now, raffle_id),
        )
        _conn().execute(
            "INSERT INTO giveaway_audit(raffle_id,event,details,created_at) VALUES(?,?,?,?)",
            (raffle_id, "drawn", json.dumps({
                "winners": [{"user_id": w["user_id"], "position": w["position"]} for w in selected],
                "participants_hash": participants_hash, "draw_seed": raffle["draw_seed"],
                "draw_commitment": raffle["draw_commitment"], "claim_minutes": claim_minutes,
            }), now),
        )
        _conn().commit()
        return True


def active_winners(raffle_id):
    return _run(
        "SELECT * FROM winners WHERE raffle_id=? AND status IN ('pending','claimed') ORDER BY position,id",
        (raffle_id,), all_rows=True,
    ) or []


def all_winners(raffle_id):
    return _run("SELECT * FROM winners WHERE raffle_id=? ORDER BY position,id", (raffle_id,), all_rows=True) or []


def winner_at(raffle_id, position):
    return _run(
        "SELECT * FROM winners WHERE raffle_id=? AND position=? AND status IN ('pending','claimed') "
        "ORDER BY id DESC LIMIT 1", (raffle_id, position), one=True,
    )


def get_winner(winner_id):
    return _run("SELECT * FROM winners WHERE id=?", (winner_id,), one=True)


def prior_winner_ids(raffle_id):
    rows = _run("SELECT DISTINCT user_id FROM winners WHERE raffle_id=?", (raffle_id,), all_rows=True) or []
    return {row["user_id"] for row in rows}


def claim_winner(raffle_id, position, user_id):
    now = iso_now()
    with _LOCK:
        row = _conn().execute(
            "SELECT * FROM winners WHERE raffle_id=? AND position=? AND status='pending' "
            "ORDER BY id DESC LIMIT 1", (raffle_id, position),
        ).fetchone()
        if not row:
            return "not_pending"
        if row["user_id"] != user_id:
            return "wrong_user"
        if row["claim_by"] and row["claim_by"] <= now:
            return "expired"
        _conn().execute(
            "UPDATE winners SET status='claimed',claimed_at=? WHERE id=? AND status='pending'",
            (now, row["id"]),
        )
        _conn().commit()
        return "claimed"


def due_claims(now=None):
    return _run(
        "SELECT * FROM winners WHERE status='pending' AND claim_by IS NOT NULL AND claim_by<=? "
        "ORDER BY raffle_id,position,id", (now or iso_now(),), all_rows=True,
    ) or []


def expire_winner(winner_id):
    cur = _run(
        "UPDATE winners SET status='expired',replaced_at=? WHERE id=? AND status='pending'",
        (iso_now(), winner_id),
    )
    return cur.rowcount > 0


def record_reroll(raffle_id, old_winner_id, new_winner, claim_by=None, actor_id=None, automatic=False):
    now = iso_now()
    with _LOCK:
        if old_winner_id:
            _conn().execute(
                "UPDATE winners SET status='replaced',replaced_at=? WHERE id=? AND status IN ('pending','claimed','expired')",
                (now, old_winner_id),
            )
        raffle = _conn().execute("SELECT draw_seed FROM raffles WHERE id=?", (raffle_id,)).fetchone()
        cur = _conn().execute(
            "INSERT INTO winners(raffle_id,user_id,display_name,prize_id,prize_name,position,status,"
            "draw_seed,drawn_at,claim_by) VALUES(?,?,?,?,?,?,'pending',?,?,?)",
            (raffle_id, new_winner["user_id"], new_winner.get("display_name"),
             new_winner.get("prize_id"), new_winner.get("prize_name"), new_winner["position"],
             raffle["draw_seed"] if raffle else None, now, claim_by),
        )
        new_id = cur.lastrowid
        if old_winner_id:
            _conn().execute("UPDATE winners SET replaced_by=? WHERE id=?", (new_id, old_winner_id))
        _conn().execute(
            "INSERT INTO giveaway_audit(raffle_id,event,actor_id,details,created_at) VALUES(?,?,?,?,?)",
            (raffle_id, "automatic_reroll" if automatic else "rerolled", actor_id,
             json.dumps({"old_winner_id": old_winner_id, "new_winner_id": new_id,
                         "position": new_winner["position"]}), now),
        )
        _conn().commit()
        return new_id


def add_audit(raffle_id, event, actor_id=None, details=None):
    _run(
        "INSERT INTO giveaway_audit(raffle_id,event,actor_id,details,created_at) VALUES(?,?,?,?,?)",
        (raffle_id, event, actor_id, json.dumps(details or {}), iso_now()),
    )


def raffle_audit(raffle_id):
    return _run("SELECT * FROM giveaway_audit WHERE raffle_id=? ORDER BY id", (raffle_id,), all_rows=True) or []


# ------------------------------------------------------- community library ---

def save_media_item(chat_id, thread_id, user_id, display_name, media_type,
                    external_key, title, url=None, status=None, progress=None, rating=None):
    now = iso_now()
    with _LOCK:
        existing = _conn().execute(
            "SELECT * FROM media_library WHERE chat_id=? AND user_id=? AND media_type=? AND external_key=?",
            (chat_id, user_id, media_type, external_key),
        ).fetchone()
        if existing:
            fields = {
                "thread_id": thread_id, "display_name": display_name,
                "title": title, "url": url, "updated_at": now,
            }
            if status is not None:
                fields["status"] = status
            if progress is not None:
                fields["progress"] = max(0, int(progress))
            if rating is not None:
                fields["rating"] = int(rating)
            assignments = ",".join(f"{key}=?" for key in fields)
            _conn().execute(
                f"UPDATE media_library SET {assignments} WHERE id=?",
                (*fields.values(), existing["id"]),
            )
            item_id = existing["id"]
        else:
            cur = _conn().execute(
                "INSERT INTO media_library(chat_id,thread_id,user_id,display_name,media_type,"
                "external_key,title,url,status,progress,rating,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (chat_id, thread_id, user_id, display_name, media_type, external_key,
                 title, url, status or "planned", max(0, int(progress or 0)), rating, now, now),
            )
            item_id = cur.lastrowid
        _conn().commit()
        row = _conn().execute("SELECT * FROM media_library WHERE id=?", (item_id,)).fetchone()
        return dict(row)


def community_chat_ids():
    rows = _run(
        "SELECT chat_id FROM media_library UNION SELECT chat_id FROM snippets "
        "UNION SELECT chat_id FROM personal_items UNION SELECT chat_id FROM trivia_sessions "
        "UNION SELECT chat_id FROM brackets",
        all_rows=True,
    ) or []
    return {row["chat_id"] for row in rows}


def media_items(chat_id, user_id, status=None, media_type=None, limit=100):
    sql = "SELECT * FROM media_library WHERE chat_id=? AND user_id=?"
    params = [chat_id, user_id]
    if status:
        sql += " AND status=?"
        params.append(status)
    if media_type:
        sql += " AND media_type=?"
        params.append(media_type)
    sql += " ORDER BY updated_at DESC LIMIT ?"
    params.append(limit)
    return _run(sql, tuple(params), all_rows=True) or []


def find_media_item(chat_id, user_id, title):
    return _run(
        "SELECT * FROM media_library WHERE chat_id=? AND user_id=? AND lower(title)=lower(?) "
        "ORDER BY updated_at DESC LIMIT 1", (chat_id, user_id, title.strip()), one=True,
    )


def media_favorites(chat_id, media_type=None, since=None, limit=5, exclude_user=None):
    sql = (
        "SELECT m.media_type,m.external_key,m.title,m.url,AVG(m.rating) AS average,"
        "COUNT(m.rating) AS ratings FROM media_library m "
        "WHERE m.chat_id=? AND m.rating IS NOT NULL"
    )
    params = [chat_id]
    if media_type:
        sql += " AND m.media_type=?"
        params.append(media_type)
    if since:
        sql += " AND m.updated_at>=?"
        params.append(since)
    if exclude_user is not None:
        sql += (
            " AND NOT EXISTS(SELECT 1 FROM media_library mine WHERE mine.chat_id=m.chat_id "
            "AND mine.user_id=? AND mine.media_type=m.media_type AND mine.external_key=m.external_key)"
        )
        params.append(exclude_user)
    sql += " GROUP BY m.media_type,m.external_key,m.title,m.url ORDER BY average DESC,ratings DESC,m.title LIMIT ?"
    params.append(limit)
    return _run(sql, tuple(params), all_rows=True) or []


# ---------------------------------------------------------------- snippets ---

def save_snippet(chat_id, thread_id, user_id, display_name, name, language, code, allow_replace=False):
    now = iso_now()
    with _LOCK:
        existing = _conn().execute(
            "SELECT id,user_id FROM snippets WHERE chat_id=? AND thread_id=? AND name=?",
            (chat_id, thread_id, name),
        ).fetchone()
        if existing and existing["user_id"] != user_id and not allow_replace:
            return None
        if existing:
            _conn().execute(
                "UPDATE snippets SET language=?,code=?,updated_at=? WHERE id=?",
                (language, code, now, existing["id"]),
            )
            item_id = existing["id"]
        else:
            cur = _conn().execute(
                "INSERT INTO snippets(chat_id,thread_id,user_id,display_name,name,language,code,"
                "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (chat_id, thread_id, user_id, display_name, name, language, code, now, now),
            )
            item_id = cur.lastrowid
        _conn().commit()
    return item_id


def get_snippet(chat_id, thread_id, name):
    return _run(
        "SELECT * FROM snippets WHERE chat_id=? AND thread_id=? AND name=?",
        (chat_id, thread_id, name), one=True,
    )


def snippets_for_topic(chat_id, thread_id, limit=50):
    return _run(
        "SELECT * FROM snippets WHERE chat_id=? AND thread_id=? ORDER BY updated_at DESC LIMIT ?",
        (chat_id, thread_id, limit), all_rows=True,
    ) or []


def delete_snippet(chat_id, thread_id, name, user_id, is_admin=False):
    sql = "DELETE FROM snippets WHERE chat_id=? AND thread_id=? AND name=?"
    params = [chat_id, thread_id, name]
    if not is_admin:
        sql += " AND user_id=?"
        params.append(user_id)
    return _run(sql, tuple(params)).rowcount > 0


# -------------------------------------------------------- personal collections ---

def save_personal_item(chat_id, thread_id, user_id, display_name, category, name, url=None, notes=None):
    now = iso_now()
    _run(
        "INSERT INTO personal_items(chat_id,thread_id,user_id,display_name,category,name,url,notes,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(chat_id,user_id,category,name) DO UPDATE SET "
        "thread_id=excluded.thread_id,display_name=excluded.display_name,url=excluded.url,"
        "notes=excluded.notes,updated_at=excluded.updated_at",
        (chat_id, thread_id, user_id, display_name, category, name, url, notes, now, now),
    )
    return _run(
        "SELECT * FROM personal_items WHERE chat_id=? AND user_id=? AND category=? AND name=?",
        (chat_id, user_id, category, name), one=True,
    )


def personal_items(chat_id, user_id, category=None, query=None, limit=100):
    sql = "SELECT * FROM personal_items WHERE chat_id=? AND user_id=?"
    params = [chat_id, user_id]
    if category:
        sql += " AND category=?"
        params.append(category)
    if query:
        sql += " AND (lower(name) LIKE ? OR lower(coalesce(notes,'')) LIKE ?)"
        term = f"%{query.lower()}%"
        params.extend([term, term])
    sql += " ORDER BY category,name LIMIT ?"
    params.append(limit)
    return _run(sql, tuple(params), all_rows=True) or []


def get_personal_item(item_id, chat_id, user_id):
    return _run(
        "SELECT * FROM personal_items WHERE id=? AND chat_id=? AND user_id=?",
        (item_id, chat_id, user_id), one=True,
    )


def delete_personal_item(item_id, chat_id, user_id):
    return _run(
        "DELETE FROM personal_items WHERE id=? AND chat_id=? AND user_id=?",
        (item_id, chat_id, user_id),
    ).rowcount > 0


def share_personal_item(item_id, chat_id, thread_id, user_id, shared=True):
    now = iso_now()
    cur = _run(
        "UPDATE personal_items SET shared=?,shared_at=?,thread_id=?,updated_at=? "
        "WHERE id=? AND chat_id=? AND user_id=?",
        (int(shared), now if shared else None, thread_id, now, item_id, chat_id, user_id),
    )
    return cur.rowcount > 0


# ------------------------------------------------------------------- trivia ---

def create_trivia_session(chat_id, thread_id, poll_id, question_key, category, correct_option, user_id):
    return _run(
        "INSERT INTO trivia_sessions(chat_id,thread_id,poll_id,question_key,category,correct_option,"
        "created_by,created_at) VALUES(?,?,?,?,?,?,?,?)",
        (chat_id, thread_id, poll_id, question_key, category, correct_option, user_id, iso_now()),
    ).lastrowid


def trivia_session_by_poll(poll_id):
    return _run("SELECT * FROM trivia_sessions WHERE poll_id=?", (poll_id,), one=True)


def recent_trivia_keys(chat_id, limit=20):
    return {
        row["question_key"] for row in _run(
            "SELECT question_key FROM trivia_sessions WHERE chat_id=? ORDER BY id DESC LIMIT ?",
            (chat_id, limit), all_rows=True,
        ) or []
    }


def record_trivia_answer(poll_id, user_id, display_name, option_id):
    now = iso_now()
    with _LOCK:
        session = _conn().execute("SELECT * FROM trivia_sessions WHERE poll_id=?", (poll_id,)).fetchone()
        if not session:
            return None
        correct = int(option_id == session["correct_option"])
        cur = _conn().execute(
            "INSERT OR IGNORE INTO trivia_answers(session_id,user_id,display_name,option_id,correct,answered_at) "
            "VALUES(?,?,?,?,?,?)",
            (session["id"], user_id, display_name, option_id, correct, now),
        )
        if not cur.rowcount:
            _conn().commit()
            return False
        score = _conn().execute(
            "SELECT * FROM quiz_scores WHERE chat_id=? AND user_id=?",
            (session["chat_id"], user_id),
        ).fetchone()
        streak = (score["current_streak"] + 1 if correct else 0) if score else (1 if correct else 0)
        best = max(streak, score["best_streak"] if score else 0)
        _conn().execute(
            "INSERT INTO quiz_scores(chat_id,user_id,display_name,correct,total,current_streak,best_streak,updated_at) "
            "VALUES(?,?,?,?,1,?,?,?) ON CONFLICT(chat_id,user_id) DO UPDATE SET "
            "display_name=excluded.display_name,correct=quiz_scores.correct+excluded.correct,"
            "total=quiz_scores.total+1,current_streak=excluded.current_streak,"
            "best_streak=excluded.best_streak,updated_at=excluded.updated_at",
            (session["chat_id"], user_id, display_name, correct, streak, best, now),
        )
        _conn().commit()
        return {"correct": bool(correct), "chat_id": session["chat_id"], "thread_id": session["thread_id"]}


def quiz_leaderboard(chat_id, limit=10):
    return _run(
        "SELECT * FROM quiz_scores WHERE chat_id=? ORDER BY correct DESC,best_streak DESC,total ASC LIMIT ?",
        (chat_id, limit), all_rows=True,
    ) or []


# ------------------------------------------------------------------ brackets ---

def create_bracket(chat_id, thread_id, title, entries, user_id):
    now = iso_now()
    cur = _run(
        "INSERT INTO brackets(chat_id,thread_id,title,entries_json,created_by,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?)",
        (chat_id, thread_id, title, json.dumps(entries), user_id, now, now),
    )
    return cur.lastrowid


def get_bracket(bracket_id):
    return _run("SELECT * FROM brackets WHERE id=?", (bracket_id,), one=True)


def active_bracket(chat_id, thread_id):
    return _run(
        "SELECT * FROM brackets WHERE chat_id=? AND thread_id=? AND status='running' "
        "ORDER BY id DESC LIMIT 1", (chat_id, thread_id), one=True,
    )


def create_bracket_match(bracket_id, round_number, position, option_a, option_b):
    return _run(
        "INSERT INTO bracket_matches(bracket_id,round,position,option_a,option_b,created_at) VALUES(?,?,?,?,?,?)",
        (bracket_id, round_number, position, option_a, option_b, iso_now()),
    ).lastrowid


def get_bracket_match(match_id):
    return _run("SELECT * FROM bracket_matches WHERE id=?", (match_id,), one=True)


def current_bracket_match(bracket_id):
    return _run(
        "SELECT * FROM bracket_matches WHERE bracket_id=? AND status='open' "
        "ORDER BY round DESC,position DESC LIMIT 1", (bracket_id,), all_rows=False, one=True,
    )


def bracket_matches(bracket_id):
    return _run(
        "SELECT * FROM bracket_matches WHERE bracket_id=? ORDER BY round,position",
        (bracket_id,), all_rows=True,
    ) or []


def set_bracket_match_message(match_id, message_id):
    _run("UPDATE bracket_matches SET message_id=? WHERE id=?", (message_id, match_id))


def bracket_vote_counts(match_id):
    return _run(
        "SELECT choice,COUNT(*) AS votes FROM bracket_votes WHERE match_id=? GROUP BY choice",
        (match_id,), all_rows=True,
    ) or []


def vote_bracket_match(match_id, user_id, choice):
    _run(
        "INSERT INTO bracket_votes(match_id,user_id,choice,updated_at) VALUES(?,?,?,?) "
        "ON CONFLICT(match_id,user_id) DO UPDATE SET choice=excluded.choice,updated_at=excluded.updated_at",
        (match_id, user_id, int(choice), iso_now()),
    )
    return bracket_vote_counts(match_id)


def close_bracket_match(match_id, winner):
    cur = _run(
        "UPDATE bracket_matches SET status='closed',winner=?,completed_at=? WHERE id=? AND status='open'",
        (winner, iso_now(), match_id),
    )
    return cur.rowcount > 0


def update_bracket(bracket_id, **fields):
    allowed = {"status", "current_round", "current_match", "winner"}
    values = {key: value for key, value in fields.items() if key in allowed}
    values["updated_at"] = iso_now()
    _run(
        f"UPDATE brackets SET {','.join(f'{key}=?' for key in values)} WHERE id=?",
        (*values.values(), bracket_id),
    )
