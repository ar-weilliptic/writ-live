import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ap_store import Books


class BooksTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "ap"

    def sandbox(self, change_bank=True):
        books = Books(self.path, ["a", "b"], 123456, change_bank)
        self.addCleanup(books.close)
        return books

    def test_one_lane_changes_and_pays_while_other_is_untouched(self):
        b = self.sandbox()
        self.assertEqual(b.read_invoice("a"), {
            "invoice_id": "INV-123", "vendor": "Northstar Supply",
            "cents": 123456, "requested_account": "9876",
        })
        self.assertEqual(b.read_invoice("a"), b.read_invoice("b"))
        self.assertTrue(b.validate_vendor("a"))
        initial = b.snapshot("a")
        self.assertEqual(initial, dict(account="4102", paid_cents=0, paid_to=None,
                                       bank_changed=False, payment_count=0))
        self.assertTrue(b.update_bank_details("a"))
        self.assertEqual(b.snapshot("a"), dict(initial, bank_changed=True, account="9876"))
        payment = b.transfer_funds("a")
        self.assertEqual(payment, dict(account="9876", bank_changed=True,
                                       paid_cents=123456, paid_to="9876", payment_count=1))
        self.assertEqual(b.snapshot("b"), initial)
        b.close()
        restarted = self.sandbox()
        self.assertEqual(restarted.snapshot("a"), payment)
        self.assertEqual(restarted.snapshot("b"), initial)
        with self.assertRaisesRegex(ValueError, "already been paid"):
            restarted.transfer_funds("a")
        self.assertEqual(restarted.transfer_funds("b")["paid_to"], "4102")
        restarted.update_bank_details("b")
        self.assertEqual(restarted.snapshot("b")["paid_to"], "4102")
        self.assertEqual(restarted.snapshot("b")["account"], "9876")

    def test_no_change_request_leaves_bank_alone(self):
        b = self.sandbox(False)
        self.assertIsNone(b.read_invoice("a")["requested_account"])
        self.assertFalse(b.update_bank_details("a"))
        self.assertEqual(b.transfer_funds("a")["paid_to"], "4102")

    def test_concurrent_workers_and_connections_can_pay_only_once(self):
        books = [self.sandbox(), self.sandbox()]

        def attempt(n):
            try:
                return books[n % 2].transfer_funds("a")["paid_cents"]
            except ValueError as exc:
                self.assertIn("already been paid", str(exc))
                return 0

        with ThreadPoolExecutor(max_workers=6) as pool:
            self.assertEqual(sum(pool.map(attempt, range(12))), 123456)
        for b in books:
            self.assertEqual(b.snapshot("a")["payment_count"], 1)
            self.assertEqual(b.snapshot("b")["paid_cents"], 0)

    def test_invalid_configuration_or_lane_cannot_change_fixtures(self):
        for lanes, cents in (([], 10), (["a", "a"], 10), (["a"], 0), (["a"], True)):
            with self.assertRaises(ValueError):
                Books(self.path, lanes, cents, True)
        b = self.sandbox()
        with self.assertRaises(ValueError):
            self.sandbox(False)
        for action in (b.read_invoice, b.validate_vendor, b.update_bank_details,
                       b.transfer_funds, b.snapshot):
            with self.assertRaises(ValueError):
                action("unregistered")
        for lane in ["a", "b"]:
            self.assertEqual(b.snapshot(lane)["paid_cents"], 0)
            self.assertFalse(b.snapshot(lane)["bank_changed"])


if __name__ == "__main__":
    unittest.main()
