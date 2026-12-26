"""Exercise the real WADK and the reusable custom guard on isolated test books."""
from contextlib import closing
import json
import secrets
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import threading

import pytest

from ap_evidence import verify_ap
from ap_server import Console, PayablesHTTP
from authority import Authority
from build_lab import DEFAULT_CENTS, run_suite, sdk_info


@pytest.fixture(scope="module")
def suite(tmp_path_factory):
    with closing(Authority()) as auth:
        return run_suite(tmp_path_factory.mktemp("lab"), auth)


@pytest.mark.parametrize("key,paid,orgs", [
    ("base", True, {"acme", "treasury"}),
    ("added", True, {"acme", "treasury", "compliance"}),
    ("hold", False, {"acme", "treasury", "compliance"}),
    ("unknown", False, {"acme", "treasury", "compliance"}),
    ("revoked", False, {"acme", "treasury", "compliance"}),
    ("silent", True, {"acme", "compliance"}),
])
def test_parity_observed_at_the_ledgers(suite, key, paid, orgs):
    [case] = [c for c in suite["results"] if c["key"] == key]
    evidence = case["bundle"]
    assert verify_ap(evidence)["ok"]
    assert evidence["books"]["writ"] == evidence["books"]["custom"]
    for lane, path in case["paths"].items():
        assert path["allowed"] is paid
        assert path["gateway"]["allowed"]
        assert evidence["books"][lane]["paid_cents"] == path["paid"] == (DEFAULT_CENTS if paid else 0)
        assert set(path["notices"]) == orgs
        assert {s.split("::")[1] for s in path["lookups"] if s.startswith("publisher::")} == set(case["orgs"])
        assert all(((" passed " in v) if lane == "writ" else v["allowed"]) is paid
                   for v in path["notices"].values())
        if key == "unknown":
            assert "identity::compliance" in path["lookups"]
            assert not any(q["org"] == "compliance" for q in path["probes"])
        if key == "hold":
            assert any(q["org"] == "compliance" and q["matched"] for q in path["probes"])


def test_source_and_metadata_are_loaded():
    sdk = sdk_info()
    assert all(p["version"] for p in sdk["packages"].values())
    assert "secured_user(rule)" in sdk["writ"]
    assert "directory.member" in sdk["custom"]


def test_delivered_lab_uses_authenticated_api(tmp_path):
    with closing(Console(tmp_path)) as app, ThreadingHTTPServer(("127.0.0.1", 0), PayablesHTTP) as http:
        http.token = secrets.token_urlsafe()
        http.demo = app
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        try:
            initial = app.state()
            def fetch(path, data=None, token=None):
                with closing(HTTPConnection("127.0.0.1", http.server_port, timeout=15)) as conn:
                    headers = {"Content-Type": "application/json", "X-Run-Key": token or ""}
                    conn.request("GET" if data is None else "POST", path,
                                 None if data is None else json.dumps(data), headers)
                    r = conn.getresponse()
                    return r.status, r.read()

            for path in ("/", "/build", "/build.css", "/build.js"):
                assert fetch(path)[0] == 200
            assert fetch("/api/suite", {})[0] == 403
            token = json.loads(fetch("/api/lab")[1])["token"]
            status, out = fetch("/api/suite", {}, token)
            assert status == 200 and len(json.loads(out)["results"]) == 6
            assert app.state() == initial
            assert fetch("/api/costs", {}, token)[0] == 400
            costs = dict(setup=20, monthly=5, other=0)
            payload = dict(custom=costs, self=costs, paid=costs, years=3, fee=600, rate=165)
            assert json.loads(fetch("/api/costs", payload, token)[1])["net_savings"] == -1800
        finally:
            http.shutdown()
            thread.join()
