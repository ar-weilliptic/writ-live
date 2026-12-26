"""Tests exercise the actual loopback server and temporary SQLite files."""
import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path

from processor import Processor, verify_record


class ProcessorTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "session"
        self.processor = Processor(self.path)
        self.addCleanup(self.processor.close)

    def test_signed_partial_refunds_and_declines(self):
        p = self.processor
        first = p.submit("A", "order", 2125)
        denied = p.submit("B", "order", 50, decline=True)
        exceeds = p.submit("C", "order", 9876)
        remaining = p.submit("D", "order", 9875)
        another = p.submit("E", "another order", 12000)
        self.assertEqual(p.records(), [first, denied, exceeds, remaining, another])
        self.assertEqual([row["status"] for row in p.records()],
                         ["posted", "declined", "declined", "posted", "posted"])
        self.assertEqual(denied["reason"], "processor_declined")
        self.assertEqual(exceeds["reason"], "exceeds_capture")
        for index, row in enumerate(p.records(), 1):
            self.assertTrue(row["simulated"])
            self.assertEqual(row["sequence"], index)
            self.assertTrue(verify_record(row, p.public_key))
            self.assertFalse(verify_record({**row, "cents": 111}, p.public_key))
            self.assertFalse(verify_record({**row, "signature": "bad"}, p.public_key))
            self.assertFalse(verify_record(row, "bad key"))

    def test_repeat_requests_and_restart(self):
        p = self.processor
        first = p.submit("A", "order", 12000)
        second = p.submit("B", "order", 200)
        for args in (("order", 12000, True), ("order", 12001), ("other order", 12000)):
            with self.assertRaises(ValueError):
                p.submit("A", *args)
        p.close()
        with self.assertRaises(RuntimeError):
            p.submit("C", "order", 5)
        with closing(Processor(self.path)) as reopened:
            self.assertEqual(reopened.public_key, p.public_key)
            self.assertEqual(reopened.submit("A", "order", 12000), first)
            self.assertEqual(reopened.submit("B", "order", 200), second)
            self.assertEqual(reopened.records(), [first, second])

    def test_parallel_refunds_never_overdraw(self):
        p = self.processor
        with ThreadPoolExecutor(max_workers=4) as pool:
            duplicate = list(pool.map(lambda _: p.submit("A", "order", 2000), range(4)))
            self.assertTrue(all(receipt == duplicate[0] for receipt in duplicate))
            list(pool.map(lambda i: p.submit(str(i), "order", 1000), range(15)))
        rows = p.records()
        self.assertEqual(len(rows), 16)
        self.assertEqual(sum(row["cents"] for row in rows if row["status"] == "posted"), 12000)

    def test_loopback_rejects_unauthorized_writes_and_malformed_requests(self):
        p = self.processor
        self.assertEqual(p._server.server_address[0], "127.0.0.1")
        with closing(HTTPConnection(*p._server.server_address, timeout=2)) as client:
            client.request("POST", "/refund", json.dumps(dict(request_id="A", order_id="order",
                                                              cents=1, decline=False)))
            self.assertEqual(client.getresponse().status, 401)
        for value in (-1, 0, "100", True, 7.25, 2**54):
            with self.assertRaises(ValueError):
                p.submit("A", "order", value)
        with self.assertRaises(ValueError):
            p.submit("A", "   ", 5)
        with self.assertRaises(ValueError):
            p.submit("A", "order", 5, decline="true")
        self.assertEqual(p.records(), [])

    def test_corrupted_receipt_stops_further_submissions(self):
        p = self.processor
        record = p.submit("A", "order", 3000)
        with closing(sqlite3.connect(self.path / "processor.sqlite3")) as db, db:
            db.execute("UPDATE refunds SET response=?", (json.dumps({**record, "cents": 0}),))
        with self.assertRaises(RuntimeError):
            p.records()
        with self.assertRaises(RuntimeError):
            p.submit("B", "order", 1)
        with closing(sqlite3.connect(self.path / "processor.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM refunds").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
