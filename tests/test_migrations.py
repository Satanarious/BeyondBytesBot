import unittest
from datetime import datetime, timedelta, timezone

import db
from tests.common import DatabaseMixin


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self._old_path = db.DB_PATH
        if db._conn_obj is not None:
            db._conn_obj.close()
        db._conn_obj = None
        db.DB_PATH = ":memory:"
        conn = db._conn()
        conn.executescript("""
        CREATE TABLE topics(chat_id INTEGER NOT NULL,thread_id INTEGER NOT NULL,title TEXT,PRIMARY KEY(chat_id,thread_id));
        CREATE TABLE subscriptions(id INTEGER PRIMARY KEY AUTOINCREMENT,chat_id INTEGER NOT NULL,thread_id INTEGER NOT NULL,url TEXT NOT NULL,title TEXT,UNIQUE(chat_id,thread_id,url));
        CREATE TABLE seen_links(sub_id INTEGER NOT NULL,link TEXT NOT NULL,PRIMARY KEY(sub_id,link));
        CREATE TABLE raffles(id INTEGER PRIMARY KEY AUTOINCREMENT,chat_id INTEGER NOT NULL,thread_id INTEGER NOT NULL,name TEXT NOT NULL,description TEXT,image_file_id TEXT,mode TEXT NOT NULL DEFAULT 'join',announcement_message_id INTEGER,ends_at TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'running',winner_user_id INTEGER,winner_name TEXT);
        CREATE TABLE pending_articles(id INTEGER PRIMARY KEY AUTOINCREMENT,chat_id INTEGER NOT NULL,thread_id INTEGER NOT NULL,link TEXT NOT NULL,title TEXT,image_url TEXT,added_at TEXT NOT NULL,UNIQUE(chat_id,thread_id,link));
        CREATE TABLE settings(key TEXT PRIMARY KEY,value TEXT);
        CREATE TABLE participants(raffle_id INTEGER NOT NULL,user_id INTEGER NOT NULL,display_name TEXT,UNIQUE(raffle_id,user_id));
        """)
        conn.execute("INSERT INTO subscriptions(chat_id,thread_id,url) VALUES(-100,1,'https://example.com/feed')")
        conn.execute("INSERT INTO seen_links VALUES(1,'https://example.com/story?utm_source=old')")
        end = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        conn.execute("INSERT INTO raffles(chat_id,thread_id,name,mode,ends_at,status) VALUES(-100,1,'Old','join',?,'running')", (end,))
        conn.execute("INSERT INTO raffles(chat_id,thread_id,name,mode,ends_at,status) VALUES(-100,1,'Done','join',?,'finished')", (end,))
        conn.commit()

    def tearDown(self):
        if db._conn_obj is not None:
            db._conn_obj.close()
            db._conn_obj = None
        db.DB_PATH = self._old_path

    def test_legacy_schema_upgrades_without_data_loss(self):
        db.init_db()
        subscription = db.get_subscription(1)
        self.assertEqual(subscription["max_instant_per_hour"], 5)
        self.assertTrue(db.seen_links(1))
        running = db.get_raffle(1)
        self.assertEqual(running["winners_count"], 1)
        self.assertTrue(running["draw_seed"])
        self.assertTrue(running["draw_commitment"])
        self.assertEqual(db.get_raffle(2)["result_message_id"], -1)
        db.init_db()  # Migrations are idempotent.


if __name__ == "__main__":
    unittest.main()
