import os
import tempfile
import unittest

import bot
import db


class RuntimeFileTests(unittest.TestCase):
    def test_missing_environment_and_data_directory_are_created_safely(self):
        with tempfile.TemporaryDirectory(dir=bot.PROJECT_ROOT) as root:
            example = os.path.join(root, ".env.example")
            with open(example, "w", encoding="utf-8") as handle:
                handle.write("BOT_TOKEN=\n")
            created = bot.ensure_runtime_files(root)
            env_path = os.path.join(root, ".env")
            self.assertEqual(created, [env_path])
            self.assertTrue(os.path.isdir(os.path.join(root, "data")))
            with open(env_path, "w", encoding="utf-8") as handle:
                handle.write("BOT_TOKEN=server-secret\n")
            self.assertEqual(bot.ensure_runtime_files(root), [])
            with open(env_path, encoding="utf-8") as handle:
                self.assertEqual(handle.read(), "BOT_TOKEN=server-secret\n")

    def test_fresh_filesystem_database_is_created_with_schema(self):
        old_path = db.DB_PATH
        old_connection = db._conn_obj
        db._conn_obj = None
        try:
            with tempfile.TemporaryDirectory(dir=bot.PROJECT_ROOT) as root:
                db.DB_PATH = os.path.join(root, "nested", "data", "bbbot.db")
                db.init_db()
                self.assertTrue(os.path.isfile(db.DB_PATH))
                self.assertIsNotNone(db.get_setting("missing", "default"))
                tables = {
                    row["name"] for row in db._run(
                        "SELECT name FROM sqlite_master WHERE type='table'", all_rows=True,
                    )
                }
                self.assertIn("subscriptions", tables)
                self.assertIn("raffles", tables)
                self.assertIn("pending_articles", tables)
                db._conn_obj.close()
                db._conn_obj = None
        finally:
            db._conn_obj = old_connection
            db.DB_PATH = old_path


if __name__ == "__main__":
    unittest.main()
