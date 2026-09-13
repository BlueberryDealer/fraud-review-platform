"""Check the real split CLI with synthetic CSVs; no Kaggle download is required."""

import csv
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "analytics/split_data.py"
HEADERS = ["TransactionID", "isFraud", "TransactionAmt", "TransactionDT"]


class SplitDataTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.raw = self.root / "raw"
        self.raw.mkdir()
        self.output = self.root / "processed/split_assignments.csv"
        self.report = self.root / "evidence/data-split.json"
        # Leading zeros must survive: these are identifiers, not quantities.
        self.transactions = [
            [f"{1000 + i:06d}", i % 2, 10 + i, 10 * (i + 1)] for i in range(20)
        ]
        # Half the transactions deliberately have no identity record.
        self.identity = [[row[0]] for row in self.transactions[::2]]
        self.write_inputs()

    def write_inputs(self):
        for filename, headers, rows in [
            ("train_transaction.csv", HEADERS, self.transactions),
            ("train_identity.csv", ["TransactionID"], self.identity),
        ]:
            with (self.raw / filename).open("w", newline="", encoding="utf-8") as stream:
                writer = csv.writer(stream)
                writer.writerow(headers)
                writer.writerows(rows)

    def run_splitter(self, *extra):
        return subprocess.run(
            [
                sys.executable, str(SCRIPT), "--data-dir", str(self.raw),
                "--output", str(self.output), "--report", str(self.report), *extra,
            ],
            capture_output=True, text=True, timeout=30,
        )

    def read_success(self, *extra):
        result = self.run_splitter(*extra)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        document = json.loads(self.report.read_text(encoding="utf-8"))
        self.assertEqual(document["status"], "PASS")
        with self.output.open(newline="", encoding="utf-8") as stream:
            assignments = list(csv.DictReader(stream))
        return document, assignments

    def assert_failure(self, expected_error):
        result = self.run_splitter()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        document = json.loads(self.report.read_text(encoding="utf-8"))
        self.assertEqual(document["status"], "FAIL")
        self.assertIsNone(document["assignment_file"])
        self.assertIn(expected_error, document["error"])
        return document

    def test_default_split_preserves_every_id_and_records_correct_evidence(self):
        document, assignments = self.read_success()
        self.assertEqual(document["total_transactions"], 20)
        self.assertEqual(document["distinct_timestamps"], 20)
        self.assertEqual(list(assignments[0]), ["TransactionID", "split"])
        self.assertEqual([row["TransactionID"] for row in assignments],
                         [row[0] for row in self.transactions])
        self.assertEqual([row["split"] for row in assignments],
                         ["train"] * 14 + ["validation"] * 3 + ["test"] * 3)
        for name, count, fraud, start, end in [
            ("train", 14, 7, 10, 140),
            ("validation", 3, 1, 150, 170),
            ("test", 3, 2, 180, 200),
        ]:
            summary = document["partitions"][name]
            self.assertEqual(summary["rows"], count)
            self.assertEqual(summary["fraud_rows"], fraud)
            self.assertEqual(summary["non_fraud_rows"], count - fraud)
            self.assertAlmostEqual(summary["fraud_rate"], fraud / count)
            self.assertAlmostEqual(summary["row_fraction"], count / 20)
            self.assertEqual(summary["TransactionDT_min"], start)
            self.assertEqual(summary["TransactionDT_max"], end)
        self.assertTrue(all(document["integrity_checks"].values()))
        self.assertEqual(document["assignment_file"]["sha256"],
                         hashlib.sha256(self.output.read_bytes()).hexdigest())
        for entry in document["inputs"]:
            contents = (self.raw / entry["filename"]).read_bytes()
            self.assertEqual(entry["size_bytes"], len(contents))
            self.assertEqual(entry["sha256"], hashlib.sha256(contents).hexdigest())

    def test_timestamp_groups_stay_together_and_equal_distance_chooses_earlier(self):
        times = [10] * 5 + [20] * 8 + [30] * 3 + [40] * 2 + [50] * 2
        for row, time in zip(self.transactions, times):
            row[3] = time
        self.write_inputs()
        document, assignments = self.read_success()
        # Targets are 14 and 17 cumulative rows. Eligible nearest ends are
        # 13 and 16; the validation boundary at 16 wins its tie with 18.
        self.assertEqual([row["split"] for row in assignments],
                         ["train"] * 13 + ["validation"] * 3 + ["test"] * 4)
        for time in set(times):
            groups = {row["split"] for row, value in zip(assignments, times) if value == time}
            self.assertEqual(len(groups), 1)
        periods = document["partitions"]
        self.assertLess(periods["train"]["TransactionDT_max"],
                        periods["validation"]["TransactionDT_min"])
        self.assertLess(periods["validation"]["TransactionDT_max"],
                        periods["test"]["TransactionDT_min"])

    def test_assignment_bytes_are_repeatable_even_if_input_rows_are_reordered(self):
        first, _ = self.read_success()
        original = self.output.read_bytes()
        self.transactions.reverse()
        self.identity.reverse()
        self.write_inputs()
        second, _ = self.read_success()
        self.assertEqual(self.output.read_bytes(), original)
        self.assertEqual(first["assignment_file"]["sha256"],
                         second["assignment_file"]["sha256"])
        self.assertNotEqual(first["inputs"][0]["sha256"], second["inputs"][0]["sha256"])

    def test_changing_fraud_labels_does_not_change_assignments(self):
        self.read_success()
        original = self.output.read_bytes()
        for row in self.transactions:
            row[1] = 1
        self.write_inputs()
        document, _ = self.read_success()
        self.assertEqual(self.output.read_bytes(), original)
        self.assertTrue(all(row["fraud_rate"] == 1 for row in document["partitions"].values()))

    def test_custom_fractions_are_honoured(self):
        document, assignments = self.read_success("--train-fraction", "0.6",
                                                 "--validation-fraction", "0.2")
        self.assertEqual([row["split"] for row in assignments],
                         ["train"] * 12 + ["validation"] * 4 + ["test"] * 4)
        self.assertAlmostEqual(document["policy"]["test_target_fraction"], 0.2)

    def test_large_timestamp_group_still_leaves_three_nonempty_periods(self):
        for row, time in zip(self.transactions, [10, 20] + [30] * 18):
            row[3] = time
        self.write_inputs()
        document, assignments = self.read_success()
        self.assertEqual([row["split"] for row in assignments],
                         ["train", "validation"] + ["test"] * 18)
        self.assertAlmostEqual(document["partitions"]["test"]["row_fraction"], 0.9)

    def test_fewer_than_three_timestamps_fails_without_creating_assignments(self):
        for i, row in enumerate(self.transactions):
            row[3] = i % 2
        self.write_inputs()
        self.assert_failure("At least three distinct timestamps")
        self.assertFalse(self.output.exists())

    def test_invalid_source_data_stops_the_split(self):
        for column, invalid_value, message in [
            (1, 2, "isFraud:"),
            (3, "not-a-time", "TransactionDT:"),
        ]:
            with self.subTest(column=HEADERS[column]):
                original = self.transactions[0][column]
                self.transactions[0][column] = invalid_value
                self.write_inputs()
                self.assert_failure(message)
                self.assertFalse(self.output.exists())
                self.transactions[0][column] = original

    def test_failed_rerun_replaces_old_pass_report(self):
        self.read_success()
        original = self.output.read_bytes()
        (self.raw / "train_identity.csv").unlink()
        document = self.assert_failure("train_identity.csv")
        self.assertIn("must not be used", document["failure_note"])
        self.assertEqual(self.output.read_bytes(), original)

    def test_output_paths_cannot_overwrite_inputs_or_each_other(self):
        transaction_path = self.raw / "train_transaction.csv"
        identity_path = self.raw / "train_identity.csv"
        originals = {path: path.read_bytes() for path in (transaction_path, identity_path)}
        for option, target in [
            ("--output", transaction_path),
            ("--report", identity_path),
            ("--report", self.output),
        ]:
            with self.subTest(option=option, target=target.name):
                result = self.run_splitter(option, str(target))
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                if target == self.output:
                    self.assertIn("output paths", result.stderr.lower())
                else:
                    self.assertIn("must not overwrite an input CSV", result.stderr)
                for path, contents in originals.items():
                    self.assertEqual(path.read_bytes(), contents)
                self.assertFalse(self.output.exists())

    def test_invalid_fractions_are_rejected_before_writing(self):
        for train, validation in [("0", "0.15"), ("0.9", "0.2"), ("nan", "0.15")]:
            with self.subTest(train=train, validation=validation):
                result = self.run_splitter("--train-fraction", train,
                                           "--validation-fraction", validation)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("Fractions must be", result.stderr)
                self.assertFalse(self.output.exists())
                self.assertFalse(self.report.exists())


if __name__ == "__main__":
    unittest.main()