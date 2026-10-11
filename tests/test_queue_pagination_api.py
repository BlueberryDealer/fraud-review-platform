"""Pagination API keeps the existing list endpoint compatible."""

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from analyst_workspace import create_workspace_app
from test_queue_pagination import populate_queue


class QueuePaginationApiTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ))
        for name in ("DATABASE_URL", "INVESTIGATION_QUEUE_URL", "ALLOWED_HOSTS", "ALLOWED_ORIGINS",
                     "INGEST_KEY", "WORKSPACE_WRITE_TOKEN"):
            os.environ.pop(name, None)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        app = create_workspace_app(scoring="fixture", database_path=Path(directory.name) / "reviews.sqlite")
        self.client = self.enterContext(TestClient(app, base_url="http://127.0.0.1:8765"))
        populate_queue(app.state.store)

    def test_original_endpoint_remains_a_bounded_list_and_accepts_offset(self):
        first = self.client.get("/api/cases")
        self.assertEqual(first.status_code, 200)
        self.assertIsInstance(first.json(), list)
        self.assertEqual(len(first.json()), 500)
        next_page = self.client.get("/api/cases", params={"offset": 500})
        self.assertEqual(next_page.status_code, 200)
        self.assertIn("case-0602", {item["transaction_id"] for item in next_page.json()})

    def test_page_route_returns_total_and_globally_sorted_items(self):
        response = self.client.get("/api/cases/page", params={"limit": 10, "sort": "received"})
        self.assertEqual(response.status_code, 200)
        page = response.json()
        self.assertEqual((page["total"], page["limit"], page["offset"]), (604, 10, 0))
        # Seeded demo timestamps vary, but all 103 newer received rows outrank the 500 older closed rows.
        self.assertTrue(all(item["transaction_id"] == "demo-transaction-001" or
                            int(item["transaction_id"].split("-")[1]) >= 500 for item in page["items"]))

    def test_invalid_page_queries_return_validation_errors(self):
        for path in ("/api/cases", "/api/cases/page"):
            for query in ({"limit": 0}, {"limit": 501}, {"offset": -1},
                          {"sort": "unsupported"}, {"direction": "unsupported"}):
                with self.subTest(path=path, query=query):
                    self.assertEqual(self.client.get(path, params=query).status_code, 422)


if __name__ == "__main__":
    unittest.main()
