import asyncio
import hashlib
import unittest
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from types import SimpleNamespace

import db
import giveaway
from tests.common import DatabaseMixin


class FakeBot:
    def __init__(self):
        self.messages = []
        self.photos = []
        self.caption_edits = []
        self.text_edits = []

    async def send_message(self, **kwargs):
        self.messages.append(kwargs)
        return SimpleNamespace(message_id=1000 + len(self.messages))

    async def send_photo(self, **kwargs):
        self.photos.append(kwargs)
        return SimpleNamespace(message_id=2000 + len(self.photos))

    async def edit_message_caption(self, **kwargs):
        self.caption_edits.append(kwargs)
        return True

    async def edit_message_text(self, **kwargs):
        self.text_edits.append(kwargs)
        return True

    async def edit_message_reply_markup(self, **kwargs):
        return True


class FakeJob:
    def __init__(self, name):
        self.name = name
        self.removed = False

    def schedule_removal(self):
        self.removed = True


class FakeQueue:
    def __init__(self, names=()):
        self.items = [FakeJob(name) for name in names]

    def jobs(self):
        return self.items


class BalancedHTMLParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []

    def handle_starttag(self, tag, attrs):
        self.stack.append(tag)

    def handle_endtag(self, tag):
        if not self.stack or self.stack.pop() != tag:
            raise ValueError(f"Unbalanced closing tag: {tag}")


def make_giveaway(winners=2, participants=5, **overrides):
    now = datetime.now(timezone.utc)
    prizes = overrides.pop("prizes", [{"title": "Grand prize", "quantity": winners}])
    description = overrides.pop("description", "Description")
    image_file_id = overrides.pop("image_file_id", None)
    gid = db.create_raffle(
        -100, 7, "Test giveaway", description, image_file_id, "join",
        (now + timedelta(hours=1)).isoformat(),
        starts_at=(now - timedelta(minutes=1)).isoformat(),
        winners_count=winners, prizes=prizes, **overrides,
    )
    for user_id in range(1, participants + 1):
        assert db.join_raffle(gid, user_id, f"User {user_id}") == "added"
    return gid


class GiveawayTests(DatabaseMixin, unittest.IsolatedAsyncioTestCase):
    def test_duration_and_prize_parsing(self):
        self.assertEqual(giveaway.parse_duration("1d 2h 3m"), 93780)
        self.assertEqual(giveaway.parse_duration("45m"), 2700)
        self.assertIsNone(giveaway.parse_duration("2h garbage"))
        self.assertIsNone(giveaway.parse_duration("1m"))
        prizes = giveaway._parse_prizes("Keyboard | 2\nMouse\nHeadset | 1")
        self.assertEqual(sum(p["quantity"] for p in prizes), 4)
        self.assertIsNone(giveaway._parse_prizes("Prize | nope"))

    async def test_photo_announcement_is_one_message(self):
        gid = make_giveaway(image_file_id="photo-file")
        raffle = db.get_raffle(gid)
        bot = FakeBot()

        sent = await giveaway._publish_announcement(bot, raffle)

        self.assertEqual(len(bot.photos), 1)
        self.assertEqual(len(bot.messages), 0)
        photo = bot.photos[0]
        self.assertIn("Description", photo["caption"])
        self.assertIn(raffle["draw_commitment"], photo["caption"])
        self.assertEqual(
            photo["reply_markup"].to_dict(),
            giveaway._join_keyboard(gid).to_dict(),
        )
        self.assertEqual(db.get_raffle(gid)["announcement_message_id"], sent.message_id)

    def test_long_photo_caption_is_safe_and_balanced(self):
        prizes = [
            {"title": f"Prize {index} " + "<&>" * 30, "quantity": 1}
            for index in range(10)
        ]
        gid = make_giveaway(
            winners=10, participants=0, prizes=prizes, image_file_id="photo-file",
            description="Long <description> & important details. " * 80,
        )
        raffle = db.get_raffle(gid)

        caption = giveaway._photo_caption(raffle)

        self.assertLessEqual(len(caption), 1000)
        self.assertEqual(len(raffle["draw_commitment"]), 64)
        self.assertIn(raffle["draw_commitment"], caption)
        parser = BalancedHTMLParser()
        parser.feed(caption)
        parser.close()
        self.assertEqual(parser.stack, [])

    async def test_photo_refresh_and_draw_edit_the_caption(self):
        gid = make_giveaway(image_file_id="photo-file")
        bot = FakeBot()
        await giveaway._publish_announcement(bot, db.get_raffle(gid))
        context = SimpleNamespace(
            bot=bot, job=SimpleNamespace(data={"raffle_id": gid}),
        )

        await giveaway.refresh_announcement_job(context)
        await giveaway.perform_draw(bot, None, gid)

        self.assertEqual(len(bot.caption_edits), 2)
        self.assertEqual(len(bot.text_edits), 0)
        self.assertIsNone(bot.caption_edits[-1]["reply_markup"])
        self.assertIn(db.get_raffle(gid)["draw_commitment"], bot.caption_edits[-1]["caption"])

    async def test_atomic_multiwinner_draw_and_verification_data(self):
        gid = make_giveaway(winners=2, participants=5)
        bot = FakeBot()
        self.assertTrue(await giveaway.perform_draw(bot, None, gid))
        raffle = db.get_raffle(gid)
        winners = db.active_winners(gid)
        self.assertEqual(raffle["status"], "finished")
        self.assertEqual(len(winners), 2)
        self.assertEqual(len({w["user_id"] for w in winners}), 2)
        self.assertEqual(raffle["participants_hash"], giveaway._participants_hash(db.participants(gid)))
        self.assertEqual(
            hashlib.sha256(bytes.fromhex(raffle["draw_seed"])).hexdigest(),
            raffle["draw_commitment"],
        )
        self.assertFalse(await giveaway.perform_draw(bot, None, gid))
        self.assertEqual(len(db.all_winners(gid)), 2)
        self.assertEqual(len(bot.messages), 1)

    async def test_join_leave_and_end_deadline(self):
        gid = make_giveaway(participants=1)
        self.assertEqual(db.join_raffle(gid, 1, "duplicate"), "duplicate")
        self.assertEqual(db.leave_raffle(gid, 1), "left")
        self.assertEqual(db.leave_raffle(gid, 1), "not_joined")
        self.assertEqual(db.join_raffle(gid, 2, "User 2"), "added")
        db._run("UPDATE raffles SET ends_at=? WHERE id=?", (
            (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(), gid,
        ))
        self.assertEqual(db.join_raffle(gid, 3, "Late"), "ended")

    async def test_claim_and_manual_reroll(self):
        gid = make_giveaway(winners=1, participants=3, claim_minutes=30)
        bot = FakeBot()
        await giveaway.perform_draw(bot, None, gid)
        old = db.active_winners(gid)[0]
        self.assertEqual(db.claim_winner(gid, 1, old["user_id"] + 999), "wrong_user")
        self.assertEqual(db.claim_winner(gid, 1, old["user_id"]), "claimed")
        raffle = db.get_raffle(gid)
        new = await giveaway._reroll_position(bot, None, raffle, 1)
        self.assertIsNotNone(new)
        self.assertNotEqual(new["user_id"], old["user_id"])
        self.assertEqual(db.get_winner(old["id"])["status"], "replaced")

    async def test_hundred_winner_results_are_chunked(self):
        gid = make_giveaway(winners=100, participants=100)
        bot = FakeBot()
        await giveaway.perform_draw(bot, None, gid)
        self.assertEqual(len(db.active_winners(gid)), 100)
        self.assertEqual(len(bot.messages), 7)
        self.assertTrue(all(len(message["text"]) <= 4096 for message in bot.messages))

    def test_job_removal_does_not_collide_across_ids(self):
        queue = FakeQueue(["raffle:1", "raffle:10", "gwrem:1:3600", "gwrem:10:3600"])
        giveaway.remove_giveaway_jobs(queue, 1)
        removed = {job.name for job in queue.items if job.removed}
        self.assertIn("raffle:1", removed)
        self.assertIn("gwrem:1:3600", removed)
        self.assertNotIn("raffle:10", removed)
        self.assertNotIn("gwrem:10:3600", removed)


if __name__ == "__main__":
    unittest.main()
