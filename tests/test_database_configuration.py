"""Configured PostgreSQL must not silently fall back to local SQLite."""

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import database


class DatabaseConfigurationTests(unittest.TestCase):
    def test_unset_url_uses_sqlite(self):
        with patch.dict(os.environ, {}, clear=True), tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(database.database_url())
            self.assertEqual(database.dialect(), "sqlite")

            conn = database.get_db_connection(Path(tmp) / "reviews.sqlite")
            try:
                self.assertEqual(conn.execute("SELECT 1").fetchone()[0], 1)
            finally:
                conn.close()

    def test_both_postgres_url_schemes_are_preserved(self):
        for scheme in ("postgresql", "postgres"):
            url = f"{scheme}://reviewer@db.invalid/reviews"
            with self.subTest(scheme=scheme), patch.dict(
                os.environ, {"DATABASE_URL": url}
            ):
                self.assertEqual(database.database_url(), url)
                self.assertEqual(database.dialect(), "postgresql")

    def test_outer_whitespace_is_trimmed(self):
        url = "postgresql://reviewer@db.invalid/reviews"
        with patch.dict(os.environ, {"DATABASE_URL": f"  {url}\n"}):
            self.assertEqual(database.database_url(), url)

    def test_blank_and_unsupported_urls_are_rejected(self):
        values = (
            "",
            "  ",
            "sqlite:///reviews.db",
            "https://db.invalid",
            "postgresql:/broken",
            "not-a-url",
        )
        for value in values:
            with self.subTest(value=value), patch.dict(
                os.environ, {"DATABASE_URL": value}
            ):
                with self.assertRaisesRegex(ValueError, "DATABASE_URL must"):
                    database.database_url()
                with self.assertRaises(ValueError):
                    database.dialect()

    def test_invalid_url_never_opens_or_creates_sqlite(self):
        with patch.dict(os.environ, {"DATABASE_URL": "invalid"}), \
                patch.object(database.sqlite3, "connect") as connect, \
                tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "new-directory" / "reviews.sqlite"

            with self.assertRaises(ValueError):
                database.get_db_connection(path)

            connect.assert_not_called()
            self.assertFalse(path.parent.exists())

    def test_error_does_not_echo_the_configured_value(self):
        value = "invalid://user:private-test-password@db.invalid/reviews"
        with patch.dict(os.environ, {"DATABASE_URL": value}):
            with self.assertRaises(ValueError) as caught:
                database.database_url()

        self.assertNotIn(value, str(caught.exception))
        self.assertNotIn("private-test-password", str(caught.exception))

    def test_missing_postgres_driver_never_falls_back(self):
        with patch.dict(
            os.environ,
            {"DATABASE_URL": "postgresql://reviewer@db.invalid/reviews"},
        ), patch.object(database, "psycopg", None), \
                patch.object(database.sqlite3, "connect") as connect:
            with self.assertRaisesRegex(RuntimeError, "psycopg is not installed"):
                database.get_db_connection()

            connect.assert_not_called()


if __name__ == "__main__":
    unittest.main()