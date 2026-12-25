import html
import unittest
from types import SimpleNamespace

import coding
import community
import db
import media
from tests.common import DatabaseMixin


class CommunityTests(DatabaseMixin, unittest.TestCase):
    def test_media_progress_ratings_and_recommendations(self):
        first = db.save_media_item(
            -100, 7, 1, "Alice", "anime", "url:frieren", "Frieren",
            "https://example.com/frieren", status="in_progress", progress=8,
        )
        rated = db.save_media_item(
            -100, 7, 1, "Alice", "anime", "url:frieren", "Frieren",
            "https://example.com/frieren", rating=9,
        )
        self.assertEqual(rated["status"], "in_progress")
        self.assertEqual(rated["progress"], 8)
        self.assertEqual(rated["rating"], 9)
        db.save_media_item(
            -100, 7, 2, "Bob", "anime", "url:frieren", "Frieren",
            "https://example.com/frieren", rating=7,
        )
        db.save_media_item(
            -100, 7, 2, "Bob", "anime", "url:monster", "Monster",
            "https://example.com/monster", status="completed", rating=10,
        )
        favorites = db.media_favorites(-100, "anime")
        self.assertEqual(favorites[0]["title"], "Monster")
        frieren = next(item for item in favorites if item["title"] == "Frieren")
        self.assertEqual(frieren["average"], 8)
        self.assertEqual(frieren["ratings"], 2)
        recommendations = db.media_favorites(-100, "anime", exclude_user=1)
        self.assertEqual([item["title"] for item in recommendations], ["Monster"])
        self.assertEqual(first["id"], rated["id"])

    def test_trivia_answers_are_scored_only_once(self):
        session_id = db.create_trivia_session(-100, 7, "poll-1", "coding-git-01", "coding", 2, 99)
        result = db.record_trivia_answer("poll-1", 1, "Alice", 2)
        self.assertTrue(result["correct"])
        self.assertFalse(db.record_trivia_answer("poll-1", 1, "Alice changed", 1))
        wrong = db.record_trivia_answer("poll-1", 2, "Bob", 0)
        self.assertFalse(wrong["correct"])
        self.assertTrue(db.record_trivia_answer("poll-1", 1, "Alice", 2) is False)
        scores = db.quiz_leaderboard(-100)
        alice = next(score for score in scores if score["user_id"] == 1)
        bob = next(score for score in scores if score["user_id"] == 2)
        self.assertEqual((alice["correct"], alice["total"], alice["best_streak"]), (1, 1, 1))
        self.assertEqual((bob["correct"], bob["total"], bob["current_streak"]), (0, 1, 0))
        self.assertEqual(session_id, 1)

    def test_snippet_permissions_and_safe_code_chunks(self):
        saved = db.save_snippet(-100, 7, 1, "Alice", "hello", "python", "print('hello')")
        self.assertIsNotNone(saved)
        self.assertIsNone(db.save_snippet(-100, 7, 2, "Bob", "hello", "python", "print('takeover')"))
        self.assertEqual(db.get_snippet(-100, 7, "hello")["code"], "print('hello')")
        self.assertIsNotNone(db.save_snippet(
            -100, 7, 2, "Admin", "hello", "python", "print('fixed')", allow_replace=True,
        ))
        self.assertFalse(db.delete_snippet(-100, 7, "hello", 2, False))
        self.assertTrue(db.delete_snippet(-100, 7, "hello", 2, True))
        for chunk in coding._code_chunks("<&>" * 3000):
            self.assertLessEqual(len(html.escape(chunk)), 3400)

    def test_bracket_votes_change_and_winners_feed_next_round(self):
        bracket_id = db.create_bracket(-100, 7, "Best anime", ["A", "B", "C", "D"], 99)
        first = db.create_bracket_match(bracket_id, 1, 1, "A", "B")
        second = db.create_bracket_match(bracket_id, 1, 2, "C", "D")
        db.vote_bracket_match(first, 1, 0)
        db.vote_bracket_match(first, 2, 1)
        db.vote_bracket_match(first, 1, 1)
        counts = {row["choice"]: row["votes"] for row in db.bracket_vote_counts(first)}
        self.assertEqual(counts, {1: 2})
        self.assertTrue(db.close_bracket_match(first, "B"))
        self.assertTrue(db.close_bracket_match(second, "C"))
        bracket = db.get_bracket(bracket_id)
        self.assertEqual(community._entrants(bracket, 2, 1), ["B", "C"])
        final = db.create_bracket_match(bracket_id, 2, 1, "B", "C")
        db.close_bracket_match(final, "C")
        db.update_bracket(bracket_id, status="finished", winner="C")
        self.assertEqual(db.get_bracket(bracket_id)["winner"], "C")

    def test_personal_collections_are_owner_scoped(self):
        item = db.save_personal_item(
            -100, 7, 1, "Alice", "app", "Signal", "https://signal.org", "Private messaging",
        )
        self.assertIsNone(db.get_personal_item(item["id"], -100, 2))
        self.assertEqual(db.personal_items(-100, 1, category="app")[0]["name"], "Signal")
        self.assertFalse(db.delete_personal_item(item["id"], -100, 2))
        self.assertTrue(db.share_personal_item(item["id"], -100, 7, 1, True))
        self.assertTrue(db.get_personal_item(item["id"], -100, 1)["shared"])
        self.assertTrue(db.delete_personal_item(item["id"], -100, 1))

    def test_trivia_data_is_valid(self):
        questions = community._trivia_questions()
        self.assertGreaterEqual(len(questions), 20)
        self.assertEqual(len({question["key"] for question in questions}), len(questions))
        for question in questions:
            self.assertEqual(len(question["options"]), 4)
            self.assertIn(question["answer"], range(4))


class FakeMessage:
    def __init__(self, thread_id=7):
        self.message_thread_id = thread_id
        self.replies = []
        self.reply_to_message = None

    async def reply_text(self, text, **kwargs):
        self.replies.append((text, kwargs))
        return SimpleNamespace(message_id=100 + len(self.replies), poll=SimpleNamespace(id="reply-poll"))


class FakeBot:
    def __init__(self):
        self.polls = []
        self.messages = []

    async def send_poll(self, **kwargs):
        self.polls.append(kwargs)
        return SimpleNamespace(poll=SimpleNamespace(id=f"poll-{len(self.polls)}"))

    async def send_message(self, **kwargs):
        self.messages.append(kwargs)
        return SimpleNamespace(message_id=500 + len(self.messages))


class FakeQuery:
    def __init__(self, data, user):
        self.data = data
        self.from_user = user
        self.answers = []

    async def answer(self, text="", **kwargs):
        self.answers.append((text, kwargs))

    async def edit_message_reply_markup(self, **kwargs):
        return True


class CommunityCommandTests(DatabaseMixin, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        self.chat = SimpleNamespace(id=-100, type="supergroup")
        self.user = SimpleNamespace(id=42, username="alice", full_name="Alice")

    async def test_media_card_button_saves_library_item(self):
        row = {"title": "Frieren", "url": "https://example.com/frieren"}
        token = media._cache_detail(row, "anime", 7, -100)
        query = FakeQuery(f"lib:plan:{token}", self.user)
        update = SimpleNamespace(callback_query=query, effective_chat=self.chat)

        await community.on_library_callback(update, SimpleNamespace())

        items = db.media_items(-100, self.user.id)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["title"], "Frieren")
        self.assertEqual(items[0]["status"], "planned")
        self.assertEqual(items[0]["display_name"], "@alice")

    async def test_trivia_command_delivers_quiz_and_persists_answer_key(self):
        message = FakeMessage()
        update = SimpleNamespace(
            effective_chat=self.chat, effective_user=self.user, effective_message=message,
        )
        context = SimpleNamespace(args=["coding"], bot=FakeBot())

        await community.cmd_trivia(update, context)

        self.assertEqual(len(context.bot.polls), 1)
        poll = context.bot.polls[0]
        session = db.trivia_session_by_poll("poll-1")
        self.assertEqual(session["category"], "coding")
        self.assertEqual(session["correct_option"], poll["correct_option_id"])
        self.assertEqual(poll["message_thread_id"], 7)
        self.assertEqual(len(poll["options"]), 4)


if __name__ == "__main__":
    unittest.main()
