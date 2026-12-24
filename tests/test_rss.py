import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import db
import rss
from net_utils import canonicalize_url, keywords_match, titles_similar, validate_remote_url
from tests.common import DatabaseMixin


def entry(key, title, link=None, excerpt=""):
    link = link or f"https://example.com/{key}?utm_source=test"
    return {
        "link": link, "canonical_link": canonicalize_url(link), "title": title,
        "entry_key": "guid:" + key, "guid": key, "image": None,
        "excerpt": excerpt, "published_at": None, "categories": "tech",
    }


class RSSTests(DatabaseMixin, unittest.IsolatedAsyncioTestCase):
    def test_url_title_and_keyword_normalization(self):
        self.assertEqual(
            canonicalize_url("HTTPS://Example.com/news/?b=2&utm_source=x&a=1#top"),
            "https://example.com/news/?a=1&b=2",
        )
        self.assertTrue(titles_similar(
            "Breaking: Example Company launches its brand new robot today",
            "Example Company launches brand new robot today!",
        ))
        self.assertTrue(keywords_match("A major AI release", ["ai release"]))
        self.assertFalse(keywords_match("A major AI release", ["hardware"]))

    async def test_private_urls_rejected(self):
        with self.assertRaises(ValueError):
            await validate_remote_url("http://127.0.0.1/feed", allow_private=False)
        with self.assertRaises(ValueError):
            await validate_remote_url("file:///etc/passwd", allow_private=True)

    async def test_poll_filters_and_cross_feed_deduplication(self):
        first = db.add_subscription(-100, 2, "https://one.example/feed", "One", "instant")
        second = db.add_subscription(-100, 2, "https://two.example/feed", "Two", "digest")
        sub1 = db.get_subscription(first)
        sub2 = db.get_subscription(second)
        item = entry("same", "A shared important story")
        document = {"title": "One", "entries": [item], "not_modified": False,
                    "etag": "e1", "last_modified": None}
        with patch("rss.fetch_feed_document", new=AsyncMock(return_value=document)):
            await rss.check_feed(None, sub1)
        pending = db.due_instant_articles()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["delivery_kind"], "instant")
        # Same story from a second source is acknowledged but not queued again.
        document2 = dict(document, title="Two")
        with patch("rss.fetch_feed_document", new=AsyncMock(return_value=document2)):
            await rss.check_feed(None, sub2)
        self.assertEqual(db.get_pending(-100, 2), [])
        self.assertTrue(db.entry_seen(second, item["entry_key"], item["canonical_link"]))

    async def test_breaking_keywords_route_items(self):
        sub_id = db.add_subscription(-100, 3, "https://example.com/feed", "News", "breaking")
        db.update_subscription(sub_id, breaking_keywords="urgent", include_keywords="ai")
        sub = db.get_subscription(sub_id)
        entries = [
            entry("urgent", "Urgent AI update"),
            entry("normal", "Normal AI update"),
            entry("other", "Urgent hardware update"),
        ]
        document = {"title": "News", "entries": entries, "not_modified": False,
                    "etag": None, "last_modified": None}
        with patch("rss.fetch_feed_document", new=AsyncMock(return_value=document)):
            await rss.check_feed(None, sub)
        rows = db._run("SELECT delivery_kind FROM pending_articles ORDER BY id", all_rows=True)
        self.assertEqual(sorted(row["delivery_kind"] for row in rows), ["breaking", "digest"])

    def test_retry_after_extends_backoff(self):
        sub_id = db.add_subscription(-100, 9, "https://example.com/feed", "News")
        sub = db.get_subscription(sub_id)
        error = type("Error", (), {"headers": {"Retry-After": "7200"}})()
        retry_at = datetime.fromisoformat(rss._next_poll_after_failure(sub, error))
        self.assertGreater((retry_at - datetime.now(timezone.utc)).total_seconds(), 7000)

    def test_interval_and_overnight_quiet_hours(self):
        self.assertEqual(rss._parse_interval("1h 30m"), 5400)
        self.assertIsNone(rss._parse_interval("1h garbage"))
        settings = {"quiet_start": "22:00", "quiet_end": "08:00", "timezone": "UTC"}
        with patch("rss.datetime", wraps=datetime) as mocked:
            mocked.now.return_value = datetime(2026, 1, 1, 23, 0, tzinfo=timezone.utc)
            self.assertTrue(rss._in_quiet_hours(settings))
            mocked.now.return_value = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
            self.assertFalse(rss._in_quiet_hours(settings))


if __name__ == "__main__":
    unittest.main()
