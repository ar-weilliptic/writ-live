"""Integration checks for independent verification of the local demo export."""
import json
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path

from evidence import Journal, verify_bundle
from processor import Processor


def result(request_id, outcome="posted", cents=1500, action="refund"):
    return dict(kind="result", request_id=request_id, order_id="order-1",
                action=action, outcome=outcome, cents=cents)


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.processor = Processor(self.path)
        self.addCleanup(self.processor.close)
        self.journal = Journal(self.path)
        self.addCleanup(self.journal.close)

    def export(self):
        return self.journal.bundle(self.processor.records(), self.processor.public_key)

    def verify(self, bundle):
        return verify_bundle(bundle, self.journal.public_key, self.processor.public_key)

    def test_valid_run_and_restart(self):
        self.assertTrue(self.verify(self.export())["ok"])
        self.journal.append({"kind": "start", "request_id": "a"})
        for req, status in [("a", "posted"), ("b", "declined")]:
            self.processor.submit(req, "order-1", 1500, decline=status == "declined")
            self.journal.append(result(req, status))
        self.journal.append(result("c", "read", 0, "lookup"))
        self.journal.append(result("d", "blocked"))
        self.journal.append(result("e", "unavailable"))
        bundle = self.export()
        self.assertEqual(self.verify(bundle), {"ok": True, "errors": []})
        self.journal.close()
        reopened = Journal(self.path)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.public_key, self.journal.public_key)
        self.assertEqual(reopened.events(), bundle["events"])
        reopened.append({"kind": "change", "name": "Désirée"})
        self.assertTrue(self.verify(reopened.bundle(self.processor.records(), self.processor.public_key))["ok"])

    def test_changed_or_removed_data(self):
        self.processor.submit("a", "order-1", 1500)
        self.journal.append(result("a"))
        self.journal.append(result("b", "blocked"))
        bundle = self.export()
        for change in (
            lambda b: b["events"][0].update(cents=2000),
            lambda b: b["events"].pop(),
            lambda b: b["events"].reverse(),
            lambda b: b["events"].clear(),
            lambda b: b["records"][0].update(cents=2000),
            lambda b: b["records"].clear(),
            lambda b: b["checkpoint"].update(event_count=1),
            lambda b: b["checkpoint"].pop("signature"),
            lambda b: b["records"].append(b["records"][0]),
            lambda b: b.update(processor_key="invalid"),
            lambda b: b.update(unverified_data="unsigned"),
        ):
            edited = deepcopy(bundle)
            change(edited)
            self.assertFalse(self.verify(edited)["ok"])
        self.assertFalse(verify_bundle(bundle, journal_key="different")["ok"])
        self.assertFalse(verify_bundle(bundle, processor_key="different")["ok"])

    def test_processor_signature_is_checked_even_when_checkpoint_matches(self):
        record = self.processor.submit("a", "order-1", 1500)
        record["reason"] = "incorrect"
        self.journal.append(result("a"))
        bundle = self.journal.bundle([record], self.processor.public_key)
        self.assertIn("Invalid payment signature at record 1", self.verify(bundle)["errors"])

    def test_valid_signatures_still_require_matching_records(self):
        self.journal.append(result("a"))
        self.assertIn("Missing payment record for a", self.verify(self.export())["errors"])
        self.processor.submit("a", "order-1", 1000)
        self.assertIn("Payment details disagree for a", self.verify(self.export())["errors"])
        self.journal.append(result("b", "blocked"))
        self.processor.submit("b", "order-1", 1000)
        self.assertIn("Unexpected payment record for b", self.verify(self.export())["errors"])
        self.processor.submit("c", "order-1", 1000)
        self.assertIn("Unexpected payment record for c", self.verify(self.export())["errors"])
        self.journal.append(result("c", "declined", 1000))
        self.assertIn("Payment details disagree for c", self.verify(self.export())["errors"])
        self.journal.append(result("b", "blocked"))
        self.assertIn("Duplicate result for b", self.verify(self.export())["errors"])

    def test_concurrent_appends_are_ordered(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(self.journal.append, (result(str(i), "blocked") for i in range(20))))
        bundle = self.export()
        self.assertEqual([e["seq"] for e in bundle["events"]], list(range(1, 21)))
        self.assertTrue(self.verify(bundle)["ok"])

    def test_offline_cli(self):
        self.processor.submit("a", "order-1", 1500)
        self.journal.append(result("a"))
        bundle = self.export()
        self.processor.close()
        self.journal.close()
        filename = self.path / "export.json"
        cmd = [sys.executable, str(Path(__file__).with_name("evidence.py")), str(filename),
               "--journal-key", self.journal.public_key, "--processor-key", self.processor.public_key]
        filename.write_text(json.dumps(bundle))
        good = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(good.returncode, 0, good.stderr)
        self.assertTrue(json.loads(good.stdout)["keys_pinned"])
        bundle["records"].clear()
        filename.write_text(json.dumps(bundle))
        bad = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(bad.returncode, 1, bad.stderr)
        self.assertFalse(json.loads(bad.stdout)["ok"])


if __name__ == "__main__":
    unittest.main()
