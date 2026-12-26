"""End-to-end checks of the same Demo commands the browser uses.

All tests use the real WADK gate with the local authority, local HTTP processor,
and disk-backed journal. Temporary test folders isolate the two signing keys.
"""
from contextlib import closing
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
import secrets
import threading

import pytest

from demo import CAPTURE, LIMIT, Conflict, Demo, HTTP
from evidence import verify_bundle


@pytest.fixture
def app(tmp_path):
    with closing(Demo(tmp_path)) as instance:
        yield instance


def send(app, path, **values):
    state = app.command(path, {
        "run": app.run, "version": len(app.journal.events()), **values
    })
    assert state["verification"]["ok"], state["verification"]["errors"]
    assert state["records"] == app.processor.records()
    return state


def control(app, name, value):
    return send(app, "control", name=name, value=value)


def request(app, path="gateway", **options):
    return send(app, path, **{
        "action": "refund", "actor": "jordan", "order_id": app.order_id,
        "cents": 2500, **options,
    })


def last(state, outcome):
    result = state["events"][-1]
    assert result["kind"] == "result"
    assert result["outcome"] == outcome
    assert state["pending"] is None
    return result


@pytest.mark.parametrize("protected", [False, True], ids=["gateway-only", "merchant-writ"])
def test_revocation_between_admission_and_execution(app, protected):
    control(app, "writ", protected)
    held = request(app, hold=True)
    pending = held["pending"]
    assert pending["gateway"] == "allowed"
    assert not held["records"]
    changed = control(app, "refund", False)
    assert changed["revision"] == pending["start_revision"] + 1
    assert changed["pending"] == pending
    state = send(app, "resume", request_id=pending["request_id"])
    result = last(state, "blocked" if protected else "posted")
    assert result["request_id"] == pending["request_id"]
    assert result["revision"] == changed["revision"]
    assert result["gateway"] == "allowed"
    if protected:
        assert result["stage"] == "merchant"
        assert [c["reason"] for c in result["checks"]] == ["no_grant"]
        assert not state["records"]
    else:
        assert result["stage"] == "processor"
        assert not result["checks"]
        assert [r["request_id"] for r in state["records"]] == [pending["request_id"]]


def test_direct_path_and_permission_specific_lookup(app):
    control(app, "refund", False)
    blocked = last(request(app), "blocked")
    assert (blocked["gateway"], blocked["stage"], blocked["checks"]) == ("blocked", "gateway", [])
    direct = last(request(app, "direct"), "blocked")
    assert (direct["gateway"], direct["stage"]) == ("skipped", "merchant")
    assert direct["checks"][0]["actor"] == "agent"
    assert not direct["checks"][0]["allowed"]
    lookup = last(request(app, "direct", action="lookup"), "read")
    assert all(c["verified"] and c["allowed"] and c["probes"] for c in lookup["checks"])
    assert not app.processor.records()

    control(app, "writ", False)
    assert last(request(app), "blocked")["stage"] == "gateway"
    bypass = last(request(app, "direct"), "posted")
    assert bypass["gateway"] == "skipped" and bypass["checks"] == []
    assert len(app.processor.records()) == 1
    assert "$95.00" in last(request(app, action="lookup"), "read")["reason"]


def test_operator_independent_of_agent(app):
    assert last(request(app, actor="alice"), "blocked")["gateway"] == "blocked"
    alice = last(request(app, "direct", actor="alice"), "blocked")
    assert [(c["actor"], c["allowed"]) for c in alice["checks"]] == [
        ("agent", True), ("alice", False)]
    assert not app.processor.records()
    jordan = last(request(app, "direct"), "posted")
    assert alice["checks"][0]["wallet"] == jordan["checks"][0]["wallet"]
    assert alice["checks"][1]["wallet"] != jordan["checks"][1]["wallet"]
    control(app, "originator", False)
    unchecked = last(request(app, "direct", actor="alice"), "posted")
    assert [c["actor"] for c in unchecked["checks"]] == ["agent"]
    assert len(app.processor.records()) == 2


def test_authority_outage_and_recovery(app):
    held = request(app, hold=True)
    control(app, "online", False)
    assert not app.authority.online
    offline = last(send(app, "resume", request_id=held["pending"]["request_id"]), "unavailable")
    assert offline["checks"][0]["reason"] == "offline"
    assert not offline["checks"][0]["allowed"]
    assert not app.processor.records()
    control(app, "online", True)
    assert app.authority.online
    result = last(request(app), "posted")
    assert all(c["published"] for c in result["checks"])
    assert [r["request_id"] for r in app.processor.records()] == [result["request_id"]]


def test_processor_decline_and_cumulative_limit(app):
    control(app, "decline", True)
    declined = last(request(app), "declined")
    assert declined["gateway"] == "allowed"
    assert all(c["allowed"] for c in declined["checks"])
    assert declined["stage"] == "processor"
    assert app.processor.records()[0]["reason"] == "processor_declined"
    control(app, "decline", False)
    for route, stage in (("gateway", "gateway"), ("direct", "merchant")):
        assert last(request(app, route, cents=LIMIT + 1), "blocked")["stage"] == stage
    last(request(app, cents=LIMIT), "posted")
    last(request(app, cents=CAPTURE - LIMIT), "posted")
    last(request(app, cents=1), "declined")
    assert app.processor.records()[-1]["reason"] == "exceeds_capture"
    assert "$0.00" in last(request(app, action="lookup"), "read")["reason"]
    send(app, "order")
    assert "$120.00" in last(request(app, action="lookup"), "read")["reason"]


def test_hold_conflicts_and_duplicate_resume(app):
    state = request(app, hold=True)
    req = state["pending"]["request_id"]
    with pytest.raises(Conflict):
        request(app, "direct")
    with pytest.raises(Conflict):
        send(app, "order")
    with pytest.raises(Conflict):
        send(app, "resume", request_id="wrong")
    with pytest.raises(Conflict):
        control(app, "writ", False)
    version = len(state["events"])
    last(send(app, "resume", request_id=req), "posted")
    with pytest.raises(Conflict):
        app.command("resume", dict(run=app.run, version=version, request_id=req))
    with pytest.raises(Conflict):
        send(app, "resume", request_id=req)
    assert len(app.processor.records()) == 1


def test_export_verify_and_isolated_reset(app):
    last(request(app), "posted")
    control(app, "refund", False)
    state = request(app, "direct")
    last(state, "blocked")
    export = json.loads(json.dumps(app.bundle()))
    assert app.command("verify", {"bundle": export})["ok"]
    changed = app.bundle()
    changed["records"][0]["cents"] += 1
    assert not app.command("verify", {"bundle": changed})["ok"]
    changed = app.bundle()
    changed["events"][-1]["outcome"] = "posted"
    assert not app.command("verify", {"bundle": changed})["ok"]

    new = send(app, "reset")
    assert new["run"] != state["run"] and not new["records"]
    assert not app.command("verify", {"bundle": export})["ok"]
    assert verify_bundle(export, state["journal_key"], state["processor_key"])["ok"]
    with pytest.raises(Conflict):
        send(app, "order", run=state["run"])


def test_loopback_api_and_export(app):
    """Run the actual console endpoints on a fresh ephemeral port."""
    with ThreadingHTTPServer(("127.0.0.1", 0), HTTP) as server:
        server.demo, server.token = app, secrets.token_urlsafe(24)
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()

        def api(path, status, data=None, **headers):
            with closing(HTTPConnection(*server.server_address, timeout=4)) as client:
                client.request("GET" if data is None else "POST", f"/api/{path}",
                               None if data is None else json.dumps(data),
                               {"Content-Type": "application/json", **headers})
                response = client.getresponse()
                body = json.loads(response.read())
                assert response.status == status, body
                return body

        try:
            state = api("state", 200)
            headers = {"X-Run-Key": state["token"]}
            data = dict(run=state["run"], version=len(state["events"]), order_id=state["order_id"],
                        action="refund", actor="jordan", cents=1200)
            api("gateway", 403, data)
            assert app.processor.records() == []
            last(api("gateway", 200, data, **headers), "posted")
            api("gateway", 409, data, **headers)
            export = api("export", 200)
            assert len(export["records"]) == 1
            assert api("verify", 200, {"bundle": export}, **headers)["ok"]
        finally:
            server.shutdown()
            thread.join()
