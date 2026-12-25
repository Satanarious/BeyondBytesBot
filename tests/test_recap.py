import unittest
from datetime import datetime, timedelta, timezone

import db
import recap
from tests.common import DatabaseMixin


class FakeJob:
    def __init__(self, name):
        self.name = name
        self.removed = False

    def schedule_removal(self):
        self.removed = True


class FakeQueue:
    def __init__(self):
        self.daily = []
        self.items = [FakeJob(recap.JOB_NAME)]

    def jobs(self):
        return self.items

    def run_daily(self, callback, **kwargs):
        self.daily.append((callback, kwargs))


class RecapTests(DatabaseMixin, unittest.TestCase):
    def test_empty_week_has_no_recap(self):
        now = datetime.now(timezone.utc)
        self.assertIsNone(recap.build_recap(-100, now - timedelta(days=7), now))

    def test_recap_includes_activity_and_only_shared_recommendations(self):
        now = datetime.now(timezone.utc)
        since = now - timedelta(days=7)
        db.save_media_item(
            -100, 7, 1, "Alice", "anime", "url:monster", "Monster",
            "https://example.com/monster", status="completed", rating=10,
        )
        db.create_trivia_session(-100, 7, "poll-recap", "coding-git-01", "coding", 2, 1)
        db.record_trivia_answer("poll-recap", 1, "Alice", 2)
        db.save_snippet(-100, 7, 1, "Alice", "git-fix", "bash", "git status")
        bracket_id = db.create_bracket(-100, 7, "Best movie", ["A", "B"], 1)
        db.update_bracket(bracket_id, status="finished", winner="B")
        db.save_personal_item(-100, 7, 1, "Alice", "app", "PrivateApp")
        shared = db.save_personal_item(-100, 7, 1, "Alice", "repo", "PublicRepo", "https://example.com/repo")
        db.share_personal_item(shared["id"], -100, 7, 1, True)

        lines = recap.build_recap(-100, since, now)
        rendered = "\n".join(lines)

        self.assertIn("Monster", rendered)
        self.assertIn("Trivia leaders", rendered)
        self.assertIn("git-fix", rendered)
        self.assertIn("Best movie", rendered)
        self.assertIn("PublicRepo", rendered)
        self.assertNotIn("PrivateApp", rendered)
        self.assertLessEqual(max(len(chunk) for chunk in recap._chunks(lines)), 3500)

    def test_schedule_defaults_and_rescheduling(self):
        day, hhmm = recap.get_recap_schedule()
        self.assertEqual((day, hhmm), ("sunday", "18:00"))
        queue = FakeQueue()
        recap.reschedule_recap(queue, "friday", "20:30")
        self.assertTrue(queue.items[0].removed)
        callback, kwargs = queue.daily[0]
        self.assertEqual(callback, recap.weekly_recap_job)
        self.assertEqual(kwargs["days"], (4,))
        self.assertEqual((kwargs["time"].hour, kwargs["time"].minute), (20, 30))


if __name__ == "__main__":
    unittest.main()
