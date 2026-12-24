"""Test helpers using isolated in-memory SQLite databases."""

import db


class DatabaseMixin:
    def setUp(self):
        super().setUp()
        self._old_db_path = db.DB_PATH
        if db._conn_obj is not None:
            db._conn_obj.close()
            db._conn_obj = None
        db.DB_PATH = ":memory:"
        db.init_db()

    def tearDown(self):
        if db._conn_obj is not None:
            db._conn_obj.close()
            db._conn_obj = None
        db.DB_PATH = self._old_db_path
        super().tearDown()
