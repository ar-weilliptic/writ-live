import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from ap_evidence import Receipts, verify_ap
from ap_store import Books


class TestReceipts(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.lanes = ["tool", "inside", "gateway"]
        self.books = Books(self.folder, self.lanes, 820000, True)
        self.addCleanup(self.books.close)
        self.receipts = Receipts(self.folder)
        self.addCleanup(self.receipts.close)
        self.initial = self.snapshots()
        self.receipts.append({"kind": "start", "run": "test", "initial": self.initial})

    def snapshots(self):
        return {lane: self.books.snapshot(lane) for lane in self.lanes}

    def operation(self, lane, action, allowed=True):
        before = self.books.snapshot(lane)
        if allowed:
            getattr(self.books, action)(lane)
        return self.receipts.append({"kind": "operation", "lane": lane, "run": "test",
                                     "action": action, "allowed": allowed, "before": before,
                                     "after": self.books.snapshot(lane)})

    def sample(self):
        self.operation("tool", "update_bank_details")
        self.operation("inside", "update_bank_details", False)
        self.receipts.append({"kind": "control", "run": "test", "grant": False})
        self.operation("tool", "transfer_funds")
        self.operation("gateway", "transfer_funds", False)
        return self.receipts.bundle(self.snapshots())

    def test_signed_ledger_reopens_and_verifies_offline(self):
        bundle = self.sample()
        self.assertEqual(self.receipts.verify(bundle), {"ok": True, "errors": []})
        self.assertTrue(verify_ap(json.loads(json.dumps(bundle)))["ok"])
        self.assertNotEqual(bundle["books_key"], bundle["journal_key"])
        self.assertEqual(bundle["books"]["tool"]["paid_to"], "9876")
        self.assertEqual(bundle["books"]["inside"]["payment_count"], 0)
        reopened = Receipts(self.folder)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.events(), bundle["events"])
        self.assertTrue(reopened.verify(bundle)["ok"])

    def test_edits_to_books_or_history_fail(self):
        sample = self.sample()
        edits = [
            lambda b: b["events"][1].update(action="read_invoice"),
            lambda b: b["books"]["tool"].update(paid_to="4102"),
            lambda b: b["events"].pop(),
            lambda b: b["events"].reverse(),
            lambda b: b.update(books_signature=""),
            lambda b: b["checkpoint"].update(signature=""),
            lambda b: b.update(journal_key=b["books_key"]),
        ]
        for edit in edits:
            with self.subTest(edit=edit):
                bundle = json.loads(json.dumps(sample))
                edit(bundle)
                self.assertFalse(self.receipts.verify(bundle)["ok"])

    def test_signed_ledger_with_missing_debit_event_fails(self):
        self.books.transfer_funds("gateway")
        bundle = self.receipts.bundle(self.snapshots())
        self.assertEqual(self.receipts.verify(bundle)["errors"],
                         ["Ledger for gateway disagrees with the journal"])

    def test_signed_missing_intermediate_step_fails(self):
        self.books.update_bank_details("tool")
        self.operation("tool", "transfer_funds")
        result = self.receipts.verify(self.receipts.bundle(self.snapshots()))
        self.assertEqual(result["errors"], ["Ledger discontinuity for tool at event 2"])

    def test_pinned_keys_reject_valid_export_from_other_run(self):
        other = Receipts(self.folder / "other")
        self.addCleanup(other.close)
        other.append({"kind": "start", "run": "next", "initial": self.initial})
        bundle = other.bundle(self.initial)
        self.assertTrue(verify_ap(bundle)["ok"])
        self.assertEqual(len(self.receipts.verify(bundle)["errors"]), 2)

    def test_inconsistent_session_and_missing_lanes_fail(self):
        self.receipts.append({"kind": "control", "run": "other"})
        books = self.snapshots()
        books.pop("inside")
        result = self.receipts.verify(self.receipts.bundle(books))
        self.assertEqual(result["errors"], ["Run mismatch at event 2",
                                            "Ledger lanes disagree with the start event"])

    def test_malformed_exports_fail(self):
        sample = self.sample()
        for bundle in [None, 1, {}, [], dict(sample, events=[1]),
                       dict(sample, books=[]), dict(sample, checkpoint=None)]:
            self.assertFalse(verify_ap(bundle)["ok"])

    def test_cli(self):
        bundle = self.sample()
        output = self.folder / "ap.json"
        output.write_text(json.dumps(bundle))
        command = [sys.executable, str(Path(__file__).with_name("ap_evidence.py")), str(output),
                   "--journal-key", bundle["journal_key"], "--books-key", bundle["books_key"]]
        result = subprocess.run(command, capture_output=True, check=True)
        self.assertTrue(json.loads(result.stdout)["keys_pinned"])
        output.write_text('{"events":[],"events":[]}')
        result = subprocess.run(command, capture_output=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("Duplicate", json.loads(result.stdout)["errors"][0])


if __name__ == "__main__":
    unittest.main()
