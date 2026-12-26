"""Exercise real @secured_user checks against the four loopback fixtures."""
import json
import socket

import pytest
from weil_ai.auth import build_auth_headers, full_address_from_headers, verify_weil_request
from weil_ai.mcp import reset_current_wallet_addr, secured_user, set_current_wallet_addr
from weil_wallet.errors import WalletNotPermittedError

from authority import _wallet
from lab_sentinel import LabSentinel


RULE = "payments.acme & release.treasury & !hold.compliance"
ENABLED = {"payments.acme", "release.treasury"}


@pytest.fixture
def wallet():
    body = {"action": "release", "invoice": "INV-123"}
    headers = build_auth_headers(_wallet(), body=body)
    assert verify_weil_request(headers, body)
    return full_address_from_headers(headers)


def invoke(server, rule=RULE):
    calls = []

    @secured_user(rule)
    def release():
        calls.append("released")

    context = set_current_wallet_addr(server.wallet, sentinel_host=server.host)
    try:
        release()
    except WalletNotPermittedError:
        assert not calls
        return False
    finally:
        reset_current_wallet_addr(context)
    assert calls == ["released"]
    return True


def test_single_org_uses_execution_key_and_closes_listener(wallet):
    with LabSentinel(wallet, {"payments.acme"}, set(), set()) as s:
        assert invoke(s, "payments.acme")
        assert s.lookups == ["identity::acme", "publisher::acme"]
        assert [p for p in s.probes if p["matched"]] == [
            dict(org="acme", key="payments_" + wallet, purpose="Execution", matched=True)
        ]
        assert s.publications == {"acme": f"{wallet} passed @secured check for payments.acme"}
        json.dumps([s.probes, s.lookups, s.publications])
    with pytest.raises(OSError):
        socket.create_connection(s.server_address, timeout=.25)
    s.close()


@pytest.mark.parametrize("memberships,allowed", [
    (ENABLED, True), (ENABLED | {"hold.compliance"}, False),
    ({"payments.acme"}, False), ({"release.acme", "payments.treasury"}, False),
])
def test_cross_org_checks_and_publications(wallet, memberships, allowed):
    with LabSentinel(wallet, memberships, set(), set()) as s:
        assert invoke(s) is allowed
        verdict = "passed" if allowed else "failed"
        assert s.publications == {org: f"{wallet} {verdict} @secured check for {RULE}"
                                  for org in ("acme", "treasury", "compliance")}
        assert all(not p["matched"] for p in s.probes
                   if p["purpose"] == "Management" or p["key"] == wallet)


def test_unreachable_exclusion_is_unknown_not_absent(wallet):
    with LabSentinel(wallet, ENABLED, {"compliance"}, set()) as s:
        assert not invoke(s)
        assert "identity::compliance" in s.lookups
        assert not any(p["org"] == "compliance" for p in s.probes)
        assert " failed " in s.publications["compliance"]


def test_missing_publication_does_not_change_access(wallet):
    with LabSentinel(wallet, ENABLED, set(), {"treasury"}) as s:
        assert invoke(s)
        assert "publisher::treasury" in s.lookups
        assert set(s.publications) == {"acme", "compliance"}


def test_available_alternative_to_an_unreachable_group(wallet):
    with LabSentinel(wallet, {"review.risk"}, {"acme"}, set()) as s:
        assert invoke(s, "payments.acme | review.risk")
        assert set(s.publications) == {"acme", "risk"}
