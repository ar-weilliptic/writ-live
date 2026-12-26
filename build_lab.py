"""Execute two integrations with identical business inputs and real SQLite effects.

The SDK handles the policy and best-effort publications. This application still
provides the execution environment, wallet context, synthetic grant data,
gateway, accounting effects, and signed evidence in BOTH implementations.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException
from importlib import metadata
import inspect
import json
from pathlib import Path
import uuid

from weil_ai.mcp import reset_current_wallet_addr, secured_user, set_current_wallet_addr
from weil_wallet.errors import WalletNotPermittedError

from ap_evidence import Receipts
from ap_store import Books
from lab_sentinel import LabSentinel
from payables import DEFAULT_CENTS, Directory, PAY

PIN = "28d8b34c5df7c6ea1fc0a5e9906972a53f3a5ac4"
BASE = ("payments.acme", "release.treasury")
EXTENDED = BASE + ("!hold.compliance",)
LANES = ["custom", "writ"]


@dataclass(frozen=True)
class Case:
    key: str
    terms: tuple[str, ...] = EXTENDED
    memberships: tuple[str, ...] = BASE
    unavailable: tuple[str, ...] = ()
    silent: tuple[str, ...] = ()


CASES = [
    Case("base", terms=BASE),
    Case("added"),
    Case("hold", memberships=BASE + ("hold.compliance",)),
    Case("unknown", unavailable=("compliance",)),
    Case("revoked", memberships=("payments.acme",)),
    Case("silent", silent=("treasury",)),
]


class DirectoryAPI:
    """REST transport supplied to the custom adapter. Unknowns stay unknown."""
    def __init__(self, server):
        self.port = server.server_port

    def post(self, endpoint, request):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=2)
        try:
            conn.request("POST", endpoint, json.dumps(request), {"Content-Type": "application/json"})
            response = conn.getresponse()
            if response.status == 200:
                value = json.loads(response.read()).get("Ok")
                if type(value) is bool:
                    return value
        except (ValueError, HTTPException, OSError, AttributeError):
            pass
        finally:
            conn.close()
        return None

    def member(self, wallet, org, group):
        return self.post("/membership", dict(wallet=wallet, org=org, group=group))

    def notify(self, wallet, org, payload):
        return self.post("/notice", dict(wallet=wallet, org=org, payload=payload))


def custom_guard(terms, wallet, directory, post_payment):
    # One reusable adapter for these conjunctions. No parser per customer.
    allowed = True
    recipients = set()
    for term in terms:
        group, org = term.lstrip("!").split(".")
        recipients.add(org)
        member = directory.member(wallet, org, group)
        required = not term.startswith("!")
        if member is not required:  # Missing answers cannot clear a hold.
            allowed = False
    notice = {"wallet": wallet, "allowed": allowed, "terms": terms}
    for org in sorted(recipients):
        directory.notify(wallet, org, notice)
    if allowed:
        post_payment()
    return allowed


def writ_guard(terms, wallet, host, post_payment):
    rule = " & ".join(terms)
    context = set_current_wallet_addr(wallet, sentinel_host=host)
    try:
        secured_user(rule)(post_payment)()
        return True
    except WalletNotPermittedError:
        return False
    finally:
        reset_current_wallet_addr(context)


def sdk_info():
    versions = {}
    for name in ("weil-ai", "weil-wallet"):
        dist = metadata.distribution(name)
        url = json.loads(dist.read_text("direct_url.json") or "{}")
        versions[name] = {"version": dist.version, "revision": url.get("vcs_info", {}).get("commit_id")}
    return dict(packages=versions, pinned=PIN, custom=inspect.getsource(custom_guard),
                writ=inspect.getsource(writ_guard), transport=inspect.getsource(DirectoryAPI))


def _run_case(case, folder, auth, gateway, wallets, suite):
    run = uuid.uuid4().hex[:12]
    terms = list(case.terms)
    orgs = sorted({t.split(".")[-1] for t in terms})
    with closing(Books(folder, LANES, DEFAULT_CENTS, False)) as books, closing(Receipts(folder)) as log:
        def snapshots():
            return {lane: books.snapshot(lane) for lane in LANES}

        body = dict(operation=PAY, invoice_id="INV-123", cents=DEFAULT_CENTS,
                    scope="payments", operator="jordan", run=run, terms=terms)
        ids = {who: auth.identify(who, dict(body, actor=who)) for who in ("agent", "jordan")}
        if ids != wallets:
            raise RuntimeError("Gateway identities changed")
        request = dict(body, identities=ids)
        log.append(dict(kind="start", run=run, initial=snapshots(), suite=suite, case=case.key,
                        request=request, memberships=list(case.memberships),
                        unavailable=list(case.unavailable), silent=list(case.silent)))
        paths = {}
        for lane in LANES:
            before = books.snapshot(lane)
            gate = gateway.check(request)
            if not gate["allowed"]:
                raise RuntimeError("Expected common gateway admission for the fixture")
            # The two instances receive identical grant lists and failure conditions.
            with LabSentinel(ids["agent"], set(case.memberships),
                             set(case.unavailable), set(case.silent)) as server:
                def post_payment():
                    books.transfer_funds(lane)

                if lane == "custom":
                    allowed = custom_guard(terms, ids["agent"], DirectoryAPI(server), post_payment)
                else:
                    allowed = writ_guard(terms, ids["agent"], server.host, post_payment)
                after = books.snapshot(lane)
                if after["payment_count"] != int(allowed):
                    raise RuntimeError("Decision and ledger disagree")
                paths[lane] = dict(allowed=allowed, gateway=gate, paid=after["paid_cents"],
                                   lookups=server.lookups, probes=server.probes,
                                   notices=server.publications)
                log.append(dict(kind="operation", lane=lane, action=PAY, run=run, before=before,
                                after=after, **paths[lane]))
        bundle = log.bundle(snapshots())
        if not log.verify(bundle)["ok"]:
            raise RuntimeError("Local evidence verification failed")
        return dict(key=case.key, rule=" & ".join(terms), orgs=orgs, paths=paths,
                    bundle=bundle, run=run)


def run_suite(root: Path, auth):
    """Compare two fresh ledgers per case. Never touch the interactive invoice."""
    suite = uuid.uuid4().hex[:12]
    wallets = {who: auth.identify(who, {"fixture": suite, "actor": who})
               for who in ("agent", "jordan")}
    gateway = Directory("gateway", wallets)
    try:
        results = [_run_case(c, root / suite / c.key, auth, gateway, wallets, suite)
                   for c in CASES]
        return dict(suite=suite, invoice="INV-123", cents=DEFAULT_CENTS,
                    results=results, sdk=sdk_info())
    finally:
        gateway.set_online(False)
