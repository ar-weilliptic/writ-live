"""Exercise the installed WADK and a real loopback IdentityToken service."""

from concurrent.futures import ThreadPoolExecutor
import json
import socket
import unittest
from unittest.mock import patch

from weil_ai.mcp import current_wallet_addr
from weil_wallet.errors import WalletNotPermittedError

from authority import Authority


class TestAuthority(unittest.TestCase):
    def setUp(self):
        self.auth = Authority()
        self.addCleanup(self.auth.close)
        self.grants = {
            "agent": ["lookup", "refund"],
            "alice": ["lookup"],
            "jordan": ["lookup", "refund"],
        }
        self.calls = []

    def record(self):
        self.calls.append(current_wallet_addr())

    def check(self, actor="agent", action="refund"):
        return self.auth.check(actor, action, self.grants, self.record,
                               payload={"order": "SAMPLE-1", "cents": 975})

    def test_merchant_withdraws_only_refund(self):
        result = self.check()
        self.assertTrue(result["allowed"] and result["verified"] and result["published"])
        self.assertEqual(result["scope"], "refund.merchant")
        self.assertGreater(result["probes"], 0)
        self.assertEqual(self.calls, [result["wallet"]])
        self.assertEqual(json.loads(json.dumps(result)), result)

        self.grants["agent"].remove("refund")
        denied = self.check()
        self.assertFalse(denied["allowed"])
        self.assertEqual(denied["reason"], "no_grant")
        self.assertTrue(denied["published"])
        self.assertEqual(len(self.calls), 1)
        lookup = self.check(action="lookup")
        self.assertTrue(lookup["allowed"])
        self.assertEqual(lookup["scope"], "lookup.merchant")
        self.assertEqual(self.calls, [result["wallet"]] * 2)

    def test_listener_goes_away_and_returns(self):
        self.assertTrue(self.auth.online)
        address = self.auth._server.server_address
        self.auth.set_online(False)
        self.assertFalse(self.auth.online)
        with self.assertRaises(OSError):
            socket.create_connection(address, timeout=0.25)
        with self.assertLogs("weil_ai.mcp", level="WARNING") as logs:
            blocked = self.check()
        self.assertTrue(any("did not resolve" in line for line in logs.output))
        self.assertEqual(blocked["reason"], "offline")
        self.assertFalse(blocked["allowed"] or blocked["published"])
        self.assertEqual(blocked["probes"], 0)
        self.assertFalse(self.calls)
        self.auth.set_online(True)
        self.assertEqual(self.check()["reason"], "allowed")
        self.assertEqual(self.calls, [blocked["wallet"]])

    def test_human_gate_is_explicit_and_context_is_restored(self):
        human = "alice"
        results = []
        def next_call():
            before = current_wallet_addr()
            results.append(self.check(human))
            self.assertEqual(current_wallet_addr(), before)

        agent = self.auth.check("agent", "refund", self.grants, next_call)
        self.assertTrue(agent["allowed"])
        self.assertFalse(results[0]["allowed"])
        self.assertFalse(self.calls)
        human = "jordan"
        self.auth.check("agent", "refund", self.grants, next_call)
        self.assertEqual(self.calls, [results[1]["wallet"]])
        self.assertEqual(len({r["wallet"] for r in [agent, *results]}), 3)
        self.assertEqual(current_wallet_addr(), "")

    def test_bad_signature_and_invalid_scope_cannot_invoke(self):
        with patch("authority.verify_weil_request", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "verify"):
                self.check()
        with self.assertRaises(ValueError):
            self.check(action="refund | lookup")
        with self.assertRaises(ValueError):
            self.check(actor="owner")
        self.assertFalse(self.calls)

    def test_tool_exceptions_are_not_reclassified_as_authority_failures(self):
        for error in [ValueError("processor offline"), WalletNotPermittedError("other", "other.test")]:
            def fail():
                self.record()
                raise error
            with self.assertRaises(type(error)) as seen:
                self.auth.check("agent", "refund", self.grants, fail)
            self.assertIs(seen.exception, error)
            self.assertEqual(current_wallet_addr(), "")
        self.assertEqual(len(self.calls), 2)

    def test_concurrent_grants_are_isolated(self):
        def run(index):
            grants = {"agent": ["refund"]} if index % 2 else {}
            return self.auth.check("agent", "refund", grants, self.record)["allowed"]
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(list(pool.map(run, range(12))), [False, True] * 6)
        self.assertEqual(len(self.calls), 6)

    def test_close_is_final(self):
        self.auth.close()
        self.auth.close()
        self.assertFalse(self.auth.online)
        with self.assertRaises(RuntimeError):
            self.check()
        with self.assertRaises(RuntimeError):
            self.auth.set_online(True)


if __name__ == "__main__":
    unittest.main()
