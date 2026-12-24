import unittest
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace

import db
import digest
from tests.common import DatabaseMixin


class FakeBot:
    def __init__(self, fail_titles=()):
        self.fail_titles = set(fail_titles)
        self.sent = []

    async def send_message(self, **kwargs):
        text = kwargs.get("text", "")
        if any(title in text for title in self.fail_titles):
            raise RuntimeError("simulated Telegram failure")
        self.sent.append(kwargs)
        return SimpleNamespace(message_id=len(self.sent))


class FakeContext:
    job_queue = None

    def __init__(self, bot):
        self.bot = bot


def queue_stories(count=6):
    sub_id = db.add_subscription(-100, 4, "https://example.com/feed", "Source")
    for index in range(count):
        db.queue_article(
            -100, 4, f"https://example.com/story-{index}", f"Story {index}",
            sub_id=sub_id, entry_key=f"url:{index}", canonical_link=f"https://example.com/story-{index}",
            source_title="Source", excerpt=f"Sentence one for story {index}. Sentence two with useful details.",
        )


class DigestTests(DatabaseMixin, unittest.IsolatedAsyncioTestCase):
    def test_candidate_selection_has_source_diversity(self):
        rows = [
            {"sub_id": 1, "link": "https://a/1", "title": "A1", "excerpt": "ai", "source_weight": 10},
            {"sub_id": 1, "link": "https://a/2", "title": "A2", "excerpt": "ai", "source_weight": 10},
            {"sub_id": 2, "link": "https://b/1", "title": "B1", "excerpt": "", "source_weight": 1},
            {"sub_id": 3, "link": "https://c/1", "title": "C1", "excerpt": "", "source_weight": 1},
        ]
        selected = digest.select_candidates(rows, 3)
        self.assertEqual({row["sub_id"] for row in selected}, {1, 2, 3})

    async def test_fallback_digest_persists_item_states(self):
        queue_stories(6)
        bot = FakeBot()
        with patch("digest._enrich_article_text", new=AsyncMock()), \
             patch("digest._enrich_images", new=AsyncMock()), \
             patch("digest.summarize_with_gemini", new=AsyncMock(side_effect=RuntimeError("no key"))), \
             patch("digest._send_rich", new=AsyncMock(side_effect=RuntimeError("unsupported"))):
            result = await digest.process_topic(FakeContext(bot), -100, 4)
        self.assertTrue(result)
        counts = db._run(
            "SELECT status,COUNT(*) AS n FROM pending_articles GROUP BY status", all_rows=True,
        )
        by_status = {row["status"]: row["n"] for row in counts}
        self.assertEqual(by_status.get("sent"), 5)
        self.assertEqual(by_status.get("skipped"), 1)
        self.assertEqual(len(bot.sent), 5)

    async def test_partial_failure_retries_only_unsent_item(self):
        queue_stories(1)
        bot = FakeBot(fail_titles=("Story 0",))
        context = FakeContext(bot)
        with patch("digest._enrich_article_text", new=AsyncMock()), \
             patch("digest._enrich_images", new=AsyncMock()), \
             patch("digest.summarize_with_gemini", new=AsyncMock(side_effect=RuntimeError("no key"))), \
             patch("digest._send_rich", new=AsyncMock(side_effect=RuntimeError("unsupported"))):
            first = await digest.process_topic(context, -100, 4)
            self.assertFalse(first)
            bot.fail_titles.clear()
            second = await digest.process_topic(context, -100, 4)
        self.assertTrue(second)
        self.assertEqual(len(bot.sent), 1)
        self.assertEqual(db.selected_batch_items(1)[0]["status"], "sent")


if __name__ == "__main__":
    unittest.main()
