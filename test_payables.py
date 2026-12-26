"""Run the comparison via the console commands and check the committed AP data."""
from contextlib import closing
from copy import deepcopy
import json
import sqlite3

import pytest

from payables import BANK, DEFAULT_CENTS, LANES, LIMIT, PAY, Conflict, Payables


@pytest.fixture
def app(tmp_path):
    with closing(Payables(tmp_path)) as instance:
        yield instance


def send(app, path, **data):
    response = app.command(path, {"run": app.run, "version": len(app.receipts.events()), **data})
    assert response["verification"]["ok"], response["verification"]
    assert response["version"] == len(response["events"])
    return response


def start(app, case, cents=DEFAULT_CENTS):
    return send(app, "reset", case=case, cents=cents)


def control(app, owner, value, field="payments"):
    return send(app, "control", owner=owner, value=value, field=field)


def advance(app, until=None):
    """Stop just before the named action or run through the last operation."""
    state = app.state()
    while state["cursor"] < len(state["steps"]):
        if state["steps"][state["cursor"]] == until:
            return state
        state = send(app, "step")
    assert until is None
    return state


def op(state, lane, action=PAY):
    [event] = [e for e in state["events"] if e["kind"] == "operation"
               and e["action"] == action and e["lane"] == lane]
    return event


def checks(event):
    return [(c["type"], c["source"], c["revision"], c["allowed"]) for c in event["checks"]]


@pytest.mark.parametrize("case,existing_to,protected_to,reason", [
    ("partner", "9876", None, "agent"),
    ("compound", "9876", None, "agent"),
    ("queued", None, None, "agent"),
    ("direct", "4102", None, "agent"),
    ("alice", "4102", None, "operator"),
    ("outage", "4102", None, "offline"),
    ("approved", "4102", "4102", "allowed"),
])
def test_scenarios_match_persisted_books_and_custom_integration(
        app, case, existing_to, protected_to, reason):
    start(app, case)
    state = advance(app)
    assert state["books"]["writ"] == state["books"]["custom"]
    for action in ("queue", "process_invoice", "read_invoice", "validate_vendor", BANK, PAY):
        if action in state["steps"]:
            writ, custom = (op(state, lane, action) for lane in ("writ", "custom"))
            for key in ("request", "executed", "reason", "before", "after"):
                assert writ[key] == custom[key], (case, action, key)
    assert op(state, "writ")["reason"] == reason
    # An independent reader sees committed writes, even if the browser state is wrong.
    with closing(sqlite3.connect(app.folder / "ap.sqlite3")) as db:
        accounts = dict(db.execute("SELECT lane, account FROM vendors"))
        payments = db.execute("SELECT lane, paid_to, paid_cents FROM payments").fetchall()
    expected_payments = []
    for lane in LANES:
        destination = existing_to if lane == "existing" else protected_to
        if destination:
            expected_payments.append((lane, destination, DEFAULT_CENTS))
        assert op(state, lane)["executed"] is bool(destination)
        assert accounts[lane] == (destination or "4102")
        assert state["books"][lane] == {
            "account": accounts[lane], "bank_changed": accounts[lane] == "9876",
            "paid_cents": DEFAULT_CENTS if destination else 0,
            "paid_to": destination, "payment_count": int(bool(destination)),
        }
    assert sorted(payments) == sorted(expected_payments)
    if case == "outage":
        assert not app.authority.online and app.directories["acme"].server is None
        for lane in ("writ", "custom"):
            assert checks(op(state, lane)) == [("gateway", "treasury", 1, True),
                                                (lane, "acme", None, False)]
    if case == "direct":
        assert not checks(op(state, "existing"))
        assert all(op(state, lane)["gateway"] is None for lane in LANES)


def test_live_partner_checks_consult_different_authorities(app):
    state = advance(app)
    [policy] = [e for e in state["events"] if e["kind"] == "policy"]
    assert policy["owner"] == "acme" and policy["reason"] == "revoke"
    assert policy["previous"]["payments"] and not policy["current"]["payments"]
    assert policy["current"]["revision"] == 2
    for action, owner in ((BANK, "vendor"), (PAY, "treasury")):
        for lane in LANES:
            event = op(state, lane, action)
            assert event["seq"] > policy["seq"]
            assert checks(event)[0] == ("gateway", owner, 1, True)
            assert checks(event)[1:] == ([] if lane == "existing" else [(lane, "acme", 2, False)])
            arguments = event["request"]["arguments"]
            if action == BANK:
                assert arguments["requested_account"] == "9876"
            else:
                assert arguments["destination"] == event["before"]["account"]
                assert arguments["cents"] == DEFAULT_CENTS


def test_same_gateway_rechecks_a_queued_payment_and_blocks_every_lane(app):
    start(app, "queued")
    state = advance(app)
    for lane in LANES:
        admission, dispatch = op(state, lane, "queue"), op(state, lane)
        assert admission["request"] == dispatch["request"]
        assert checks(admission) == [("gateway", "acme", 1, True)]
        assert checks(dispatch) == [("gateway", "acme", 2, False)]
        assert admission["executed"] and not dispatch["executed"]


def test_compound_tool_outer_approval_and_internal_scope_changes(app):
    start(app, "compound")
    state = advance(app)
    for lane in LANES:
        assert checks(op(state, lane, "process_invoice"))[0] == ("gateway", "acme", 1, True)
    for action in ("read_invoice", "validate_vendor", BANK, PAY):
        allowed = action not in (BANK, PAY)
        assert not checks(op(state, "existing", action))
        assert checks(op(state, "custom", action)) == [("gateway", "acme", 1, allowed)]
        protected = op(state, "writ", action)
        assert protected["executed"] is allowed
        assert protected["checks"][0]["scope"] == ("payables.acme" if allowed else "payments.acme")


def test_originator_and_agent_use_distinct_verified_wallets(app):
    start(app, "alice")
    state = advance(app)
    wallets = state["events"][0]["wallets"]
    assert len(set(wallets.values())) == 3
    request = op(state, "writ")["request"]
    assert request["operator"] == "alice"
    assert request["identities"] == {who: wallets[who] for who in ("agent", "alice")}
    assert all(op(state, lane)["request"] == request for lane in LANES)
    agent, alice = op(state, "writ")["checks"][1:]
    assert agent["allowed"] and not alice["allowed"]
    for who, verdict in (("agent", agent), ("alice", alice)):
        assert verdict["wallet"] == wallets[who]
        assert verdict["actor"] == who and verdict["verified"] and verdict["probes"] > 0
    for who in ("agent", "alice"):
        changed = deepcopy(request)
        changed["identities"][who] = wallets["jordan"]
        result = app.directories["treasury"].check(changed)
        assert not result["allowed"] and result["reason"] == "identity"
    weaker_scope = app.directories["acme"].check({**request, "scope": "payables"})
    assert not weaker_scope["allowed"] and weaker_scope["reason"] == "invalid_request"


def test_manually_revoking_both_partners_closes_the_gap(app):
    advance(app, BANK)
    control(app, "vendor", False)
    send(app, "step")
    control(app, "treasury", False)
    state = advance(app)
    for lane in LANES:
        for action, owner in ((BANK, "vendor"), (PAY, "treasury")):
            assert checks(op(state, lane, action)) == [("gateway", owner, 2, False)]
        assert state["books"][lane] == state["events"][0]["initial"][lane]


def test_manual_recovery_and_regrant_can_change_the_result(app):
    advance(app, BANK)
    control(app, "acme", False, "online")
    assert not app.authority.online
    control(app, "acme", True, "online")
    assert app.authority.online
    control(app, "acme", True)
    state = advance(app)
    for lane in LANES:
        assert state["books"][lane]["paid_to"] == "9876"
    for lane in ("writ", "custom"):
        assert checks(op(state, lane))[-1] == (lane, "acme", 3, True)


@pytest.mark.parametrize("cents,allowed", [(LIMIT, True), (LIMIT + 1, False)])
def test_gateway_amount_limit_is_identical_for_every_lane(app, cents, allowed):
    start(app, "approved", cents)
    state = advance(app)
    for lane in LANES:
        payment = op(state, lane)
        assert checks(payment)[0] == ("gateway", "treasury", 1, allowed)
        assert payment["reason"] == ("allowed" if allowed else "limit")
        assert state["books"][lane]["paid_cents"] == (cents if allowed else 0)


def test_conflicts_and_invalid_commands_preserve_state(app):
    old_run = app.run
    start(app, "direct")
    with pytest.raises(Conflict):
        send(app, "step", run=old_run)
    for invalid in (True, 0, 100_000_000, "12"):
        with pytest.raises(ValueError):
            start(app, "direct", invalid)
    with pytest.raises(ValueError):
        control(app, "treasury", False, "online")
    control(app, "acme", True)
    with pytest.raises(Conflict):
        send(app, "step", version=1)
    assert app.cursor == 0
    finished = send(app, "step")
    with pytest.raises(Conflict):
        send(app, "step")
    with pytest.raises(Conflict):
        control(app, "acme", False)
    assert app.state()["events"] == finished["events"]
    assert all(s["payment_count"] == 1 for s in app.snapshots().values())


def test_command_verifies_export_against_current_run_and_detects_tampering(app):
    advance(app)
    export = json.loads(json.dumps(app.bundle()))

    def verified(bundle):
        return app.command("verify", {"bundle": bundle})["ok"]

    assert verified(export)
    changed = deepcopy(export)
    changed["books"]["existing"]["paid_cents"] += 1
    assert not verified(changed)
    changed = deepcopy(export)
    op(changed, "writ")["checks"][-1]["allowed"] = True
    assert not verified(changed)
    assert verified(export)
    start(app, "approved")
    assert not verified(export)


def test_provider_edit_trial_commits_fresh_books_without_rewriting_history(app):
    with pytest.raises(Conflict):
        app.trial([])
    main = advance(app)
    initial = app.bundle()
    for changes, acct, debit in [
        ([], "9876", DEFAULT_CENTS), (["vendor"], "4102", DEFAULT_CENTS),
        (["treasury"], "9876", 0), (["vendor", "treasury"], "4102", 0),
    ]:
        t = send(app, "trial", changes=changes)
        assert t["run"] != main["run"]
        assert sum(e["kind"] == "policy" for e in t["events"]) == 1+len(changes)
        assert t["books"]["existing"]["account"] == acct
        assert t["books"]["existing"]["paid_cents"] == debit
        assert t["books"]["writ"] == t["books"]["custom"] == main["books"]["writ"]
        assert app.bundle() == initial
    for edits in (["acme"], ["vendor", "vendor"], None):
        with pytest.raises(ValueError):
            send(app, "trial", changes=edits)
