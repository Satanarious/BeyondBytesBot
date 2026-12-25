import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import coding


class AIAccessTests(unittest.IsolatedAsyncioTestCase):
    async def test_ai_assistant_commands_require_admin(self):
        commands = {
            "explain": coding.cmd_explain,
            "review": coding.cmd_review,
            "debug": coding.cmd_debug,
            "compare": coding.cmd_compare,
        }
        for name, command in commands.items():
            with self.subTest(command=name), patch(
                "guard.check_admin", new=AsyncMock(return_value=False)
            ) as check:
                result = await command(SimpleNamespace(), SimpleNamespace())
                self.assertIsNone(result)
                check.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
