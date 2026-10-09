"""The replay chooses test-period transactions in time order and sends them safely."""

import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests/scripts"))
sys.path.insert(0, str(ROOT / "tests"))
import replay_transactions
from test_functional_check import LiveServer

KEY = "k" * 40
TEMPLATE = json.loads((ROOT / "src/models/scoring-model-v3/synthetic-request.json").read_text(encoding="utf-8"))[0]


def record(tid, dt):
    transaction = copy.deepcopy(TEMPLATE["transaction"])
    transaction.update(card1="1234", TransactionAmt="25.00")
    return {"TransactionID": tid, "TransactionDT": dt, "transaction": transaction, "identity": None}


class ChooseTests(unittest.TestCase):
    def test_only_the_test_period_is_chosen_earliest_first(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "assignments.csv").write_text(
                "TransactionID,split\n1,train\n2,validation\n3,test\n4,test\n5,test\n6,test\n", encoding="utf-8")
            (root / "train_transaction.csv").write_text(
                "TransactionID,TransactionDT,TransactionAmt\n1,10,1\n2,20,1\n3,400,1\n4,300,1\n5,500,1\n6,300,1\n",
                encoding="utf-8")
            chosen = replay_transactions.choose(root, root / "assignments.csv", start=1, count=2)
        self.assertEqual(chosen, [("6", 300.0), ("3", 400.0)])

    def test_an_empty_range_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "assignments.csv").write_text("TransactionID,split\n3,test\n", encoding="utf-8")
            (root / "train_transaction.csv").write_text("TransactionID,TransactionDT\n3,400\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                replay_transactions.choose(root, root / "assignments.csv", start=5, count=2)


class SendTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.enterContext(patch.dict(os.environ, {"INGEST_KEY": KEY}))
        self.records = [record(str(3_000_001 + n), 1_000.0 * (n + 1)) for n in range(5)]

    def test_records_are_sent_in_batches_and_resending_is_harmless(self):
        with LiveServer(self.directory.name) as base:
            first = replay_transactions.send(base, KEY, self.records, batch=2, pause=0, progress=lambda _: None)
            again = replay_transactions.send(base, KEY, self.records, batch=5, pause=0, progress=lambda _: None)
        self.assertEqual([r["status"] for r in first], ["created"] * 5)
        self.assertEqual([r["status"] for r in again], ["duplicate"] * 5)

    def test_the_insecure_option_still_sends_over_plain_http(self):
        with LiveServer(self.directory.name) as base:
            results = replay_transactions.send(base, KEY, self.records, batch=5, pause=0,
                                               progress=lambda _: None, insecure=True)
        self.assertEqual(len(results), 5)

    def test_a_rejected_batch_stops_the_replay(self):
        with LiveServer(self.directory.name) as base:
            with self.assertRaises(RuntimeError) as raised:
                replay_transactions.send(base, "w" * 40, self.records, batch=2, pause=0, progress=lambda _: None)
        self.assertIn("403", str(raised.exception))

    def test_summary_reports_counts_but_no_transaction_data(self):
        with LiveServer(self.directory.name) as base:
            results = replay_transactions.send(base, KEY, self.records, batch=5, pause=0, progress=lambda _: None)
        text = replay_transactions.summarise(self.records, results, "a local server")
        self.assertIn("Transactions sent: 5; created 5, already present 0", text)
        self.assertIn("0.05 days", text)
        for item in self.records:
            self.assertNotIn(item["TransactionID"], text)


if __name__ == "__main__":
    unittest.main()
