import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from telegram.ext import CommandHandler

import coding
import community
import digest
import giveaway
import help_command
import media
import recap


class HelpCatalogTests(unittest.TestCase):
    def test_catalog_is_unique_and_covers_every_registered_command(self):
        catalog = {command.name for command in help_command.COMMANDS}
        self.assertEqual(len(catalog), len(help_command.COMMANDS))

        registered = {
            # Handlers registered directly in bot.main().
            "help", "updatetime", "subscribe", "unsubscribe", "list", "feeds",
            "listall", "feedhealth", "feedtest", "feedmode", "feedfilter",
            "feedinterval", "feedrate", "feedweight", "feedquiet", "digestnow",
            "listgiveaways", "cancelgiveaway", "endgiveaway", "extendgiveaway",
            "rerollgiveaway", "giveawayhistory", "exportgiveaway", "giveawayaudit",
            "verifygiveaway",
        }
        handlers = (
            media.build_handlers()
            + community.build_handlers()
            + coding.build_handlers()
            + recap.build_handlers()
            + [digest.build_handler()]
        )
        loop = asyncio.new_event_loop()
        try:
            asyncio.set_event_loop(loop)
            conversation = giveaway.build_conversation()
        finally:
            asyncio.set_event_loop(None)
            loop.close()
        handlers += list(conversation.entry_points) + list(conversation.fallbacks)
        for state_handlers in conversation.states.values():
            handlers += list(state_handlers)
        for handler in handlers:
            if isinstance(handler, CommandHandler):
                registered.update(handler.commands)

        self.assertEqual(catalog, registered)

    def test_full_guide_has_description_usage_and_telegram_safe_lengths(self):
        messages = help_command.build_help_messages()
        text = "\n".join(messages)
        for message in messages:
            self.assertLessEqual(len(message), 4096)
        for command in help_command.COMMANDS:
            with self.subTest(command=command.name):
                self.assertIn(f"/{command.name} — {command.description}", text)
                self.assertIn(f"Usage: {command.usage}", text)

    def test_category_command_and_unknown_topic(self):
        rss = "\n".join(help_command.build_help_messages("rss"))
        self.assertIn("/subscribe", rss)
        self.assertNotIn("/anime —", rss)

        anime = help_command.build_help_messages("/anime")
        self.assertEqual(len(anime), 1)
        self.assertIn("Usage: /anime <title>", anime[0])

        unknown = help_command.build_help_messages("not-a-command")
        self.assertIn("Unknown help topic", unknown[0])


class HelpHandlerTests(unittest.IsolatedAsyncioTestCase):
    def _update(self):
        return SimpleNamespace(
            effective_chat=SimpleNamespace(id=-100123, type="supergroup"),
            effective_message=SimpleNamespace(reply_text=AsyncMock()),
        )

    async def test_handler_sends_every_full_guide_message(self):
        update = self._update()
        context = SimpleNamespace(args=[])
        with patch("guard.is_meant_for", return_value=True):
            await help_command.cmd_help(update, context)
        expected = help_command.build_help_messages()
        self.assertEqual(update.effective_message.reply_text.await_count, len(expected))
        actual = [call.args[0] for call in update.effective_message.reply_text.await_args_list]
        self.assertEqual(actual, expected)

    async def test_handler_can_return_one_command(self):
        update = self._update()
        context = SimpleNamespace(args=["repo"])
        with patch("guard.is_meant_for", return_value=True):
            await help_command.cmd_help(update, context)
        update.effective_message.reply_text.assert_awaited_once()
        self.assertIn("Usage: /repo <owner/repository>", update.effective_message.reply_text.await_args.args[0])


if __name__ == "__main__":
    unittest.main()
