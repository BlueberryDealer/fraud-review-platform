"""Exercise the real inspector CLI using tiny, synthetic CSVs in temporary folders."""

import csv
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "analytics/inspect_data.py"
HEADERS = ["TransactionID", "isFraud", "TransactionAmt", "TransactionDT"]


class InspectDataTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.raw = self.root / "raw"
        self.raw.mkdir()
        self.output = self.root / "evidence/report.txt"
        self.transactions = [
            [101, 0, 25.50, 100],
            [102, 1, 250.00, 200],
            [103, 0, 10.00, 300],
        ]
        # Transaction 103 deliberately has no identity record; this is valid.
        self.identity = [[101], [102]]
        self.write_inputs()

    def write_csv(self, filename, headers, rows):
        with (self.raw / filename).open("w", newline="", encoding="utf-8") as stream:
            writer = csv.writer(stream)
            writer.writerow(headers)
            writer.writerows(rows)

    def write_inputs(self):
        self.write_csv("train_transaction.csv", HEADERS, self.transactions)
        self.write_csv("train_identity.csv", ["TransactionID"], self.identity)

    def run_inspector(self):
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--data-dir", str(self.raw), "--output", str(self.output)],
            capture_output=True, text=True, timeout=30,
        )

    def assert_failure(self, expected_error):
        result = self.run_inspector()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        report = self.output.read_text(encoding="utf-8")
        self.assertIn("Validation status: FAIL", report)
        self.assertIn(expected_error, report)

    def test_valid_data_allows_missing_identity_matches(self):
        result = self.run_inspector()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = self.output.read_text(encoding="utf-8")
        self.assertIn("Validation status: PASS", report)
        self.assertIn("Transaction rows: 3", report)
        self.assertIn("Transactions with an identity match: 2", report)

    def test_invalid_or_missing_fraud_labels_fail(self):
        for value in [2, ""]:
            with self.subTest(value=value):
                self.transactions[0][1] = value
                self.write_inputs()
                self.assert_failure("isFraud:")

    def test_duplicate_ids_fail_in_either_file(self):
        for table in ["transactions", "identity"]:
            with self.subTest(table=table):
                rows = self.transactions if table == "transactions" else self.identity
                original = rows[1][0]
                rows[1][0] = rows[0][0]
                self.write_inputs()
                self.assert_failure(f"{table}: 1 repeated TransactionID")
                rows[1][0] = original

    def test_missing_ids_fail_in_either_file(self):
        for table in ["transactions", "identity"]:
            with self.subTest(table=table):
                rows = self.transactions if table == "transactions" else self.identity
                original = rows[0][0]
                rows[0][0] = ""
                self.write_inputs()
                self.assert_failure(f"{table}: 1 missing or blank TransactionID")
                rows[0][0] = original

    def test_missing_required_column_fails(self):
        self.write_csv("train_transaction.csv", HEADERS[:-1], [row[:-1] for row in self.transactions])
        self.assert_failure("missing required columns: TransactionDT")

    def test_bad_numeric_inputs_fail(self):
        for index, value in [(2, "not-a-number"), (2, "inf"), (3, ""), (3, "-inf")]:
            with self.subTest(column=HEADERS[index], value=value):
                original = self.transactions[0][index]
                self.transactions[0][index] = value
                self.write_inputs()
                self.assert_failure(f"{HEADERS[index]}: 1 values")
                self.transactions[0][index] = original

    def test_orphan_identity_reference_fails(self):
        self.identity.append([999])
        self.write_inputs()
        self.assert_failure("IDs absent from the transaction file")

    def test_empty_transactions_fail(self):
        self.transactions = []
        self.identity = []
        self.write_inputs()
        self.assert_failure("no transaction rows")

    def test_missing_file_replaces_old_pass_report_with_fail(self):
        self.output.parent.mkdir(parents=True)
        self.output.write_text("Validation status: PASS\nOLD REPORT", encoding="utf-8")
        (self.raw / "train_transaction.csv").unlink()
        self.assert_failure("Required input file is missing")
        self.assertNotIn("OLD REPORT", self.output.read_text(encoding="utf-8"))

    def test_report_cannot_overwrite_input(self):
        transaction_path = self.raw / "train_transaction.csv"
        original = transaction_path.read_bytes()
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--data-dir", str(self.raw), "--output", str(transaction_path)],
            capture_output=True, text=True, timeout=30,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must not overwrite an input CSV", result.stderr)
        self.assertEqual(transaction_path.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()