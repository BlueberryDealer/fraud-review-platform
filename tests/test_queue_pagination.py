"""Queue pages keep cases beyond the old 500-row cutoff reachable."""

from contextlib import closing
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from workspace_store import WorkspaceStore


def populate_queue(store, count=603):
    """Seed listing projections; case snapshots are not needed for listing tests."""
    with closing(store.connect()) as conn, conn:
        for number in range(count):
            identifier = f"case-{number:04d}"
            closed = number < 500
            conn.execute("INSERT INTO workspace_cases VALUES (?,?,?,?,?)",
                         (identifier, "{}", "unused", "closed_no_action" if closed else "awaiting_review", 0))
            conn.execute("INSERT INTO workspace_queue VALUES (?,?,?,?,?,?,?)",
                         (identifier, 0.99 if closed else 0.2, "High" if closed else "Low", "25.00", 0,
                          "received", "2026-10-10T00:00:00+00:00" if closed else "2026-10-11T00:00:00+00:00"))


class QueuePaginationTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ))
        os.environ.pop("DATABASE_URL", None)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = WorkspaceStore.__new__(WorkspaceStore)
        self.store.path = Path(directory.name) / "queue.sqlite"
        with closing(self.store.connect()) as conn, conn:
            conn.execute("CREATE TABLE workspace_cases (id TEXT PRIMARY KEY, snapshot TEXT, fingerprint TEXT, "
                         "status TEXT, revision INTEGER)")
            conn.execute("CREATE TABLE workspace_queue (case_id TEXT PRIMARY KEY REFERENCES workspace_cases(id), "
                         "fraud_score REAL, risk_band TEXT, amount TEXT, identity_present INTEGER, source TEXT, "
                         "received_utc TEXT)")
            conn.execute("CREATE TABLE workspace_investigations (case_id TEXT PRIMARY KEY, status TEXT)")
        populate_queue(self.store)

    def test_open_cases_below_500_closed_cases_are_reachable(self):
        original_page = self.store.list_cases()
        self.assertEqual(len(original_page), 500)
        self.assertTrue(all(item["review_status"] == "closed_no_action" for item in original_page))
        page = self.store.list_case_page(offset=500)
        self.assertEqual(page["total"], 603)
        self.assertEqual(page["items"][0]["transaction_id"], "case-0500")
        self.assertTrue(all(item["review_status"] == "awaiting_review" for item in page["items"]))
        self.assertEqual(self.store.list_cases(offset=500)[-1]["transaction_id"], "case-0602")

    def test_pages_visit_every_case_once_in_stable_order(self):
        identifiers = []
        for offset in range(0, 603, 100):
            page = self.store.list_case_page(offset=offset)
            self.assertLessEqual(len(page["items"]), 100)
            identifiers.extend(item["transaction_id"] for item in page["items"])
        self.assertEqual(identifiers, [f"case-{number:04d}" for number in range(603)])
        self.assertEqual(len(set(identifiers)), 603)

    def test_sorting_uses_the_complete_queue_before_paging(self):
        for sort, direction, expected in (("received", "desc", "case-0500"),
                                          ("score", "asc", "case-0500"),
                                          ("id", "desc", "case-0602"),
                                          ("id", "asc", "case-0000")):
            with self.subTest(sort=sort, direction=direction):
                page = self.store.list_case_page(limit=10, sort=sort, direction=direction)
                self.assertEqual(page["items"][0]["transaction_id"], expected)

    def test_paging_past_the_end_keeps_total_and_returns_no_items(self):
        page = self.store.list_case_page(offset=1000)
        self.assertEqual(page, {"items": [], "total": 603, "offset": 1000, "limit": 100})

    def test_invalid_bounds_and_sort_sql_are_rejected(self):
        for arguments in ({"limit": 0}, {"limit": 501}, {"limit": -1}, {"limit": True},
                          {"offset": -1}, {"offset": 1.5}, {"sort": "score; DROP TABLE workspace_queue"},
                          {"direction": "DESC; DROP TABLE workspace_queue"}):
            with self.subTest(arguments=arguments):
                with self.assertRaises(ValueError):
                    self.store.list_case_page(**arguments)
        self.assertEqual(self.store.list_case_page()["total"], 603)


if __name__ == "__main__":
    unittest.main()
