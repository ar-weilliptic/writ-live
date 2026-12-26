"""One client and two service providers. Run each request on three isolated books.

All actors, policies, routes and effects are local. The gateway implementation is
an executable reference monitor, not an emulation of a particular cloud product.
"""
from __future__ import annotations

from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import threading
import uuid

from ap_store import Books
from ap_evidence import Receipts
from authority import Authority
from demo import Conflict

LANES = ["existing", "writ", "custom"]
OWNERS = ["acme", "vendor", "treasury"]
LIMIT = 5_000_000
DEFAULT_CENTS = 4_825_000
START = ("queue", "process_invoice", "read_invoice", "validate_vendor")
BANK, PAY = "update_bank_details", "transfer_funds"
STEPS = {
    "partner": START + ("revoke", BANK, PAY),
    "compound": START + (BANK, PAY),
    "queued": ("queue", "revoke", PAY),
    "direct": (PAY,),
    "alice": START + (PAY,),
    "outage": START + ("offline", PAY),
    "approved": START + (PAY,),
}


class PolicyEndpoint(BaseHTTPRequestHandler):
    """Each organization exposes its own loopback decision endpoint."""
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.connection.settimeout(2)
        source = self.server.directory
        if self.path != "/check" or not secrets.compare_digest(
                self.headers.get("X-Local-Key", ""), source.key):
            self.send_error(403)
            return
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size < 8192:
                raise ValueError
            job = json.loads(self.rfile.read(size))
            result = source.evaluate(job)
        except (ValueError, TypeError, KeyError):
            self.send_error(400)
            return
        answer = json.dumps(result).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)


class Directory:
    def __init__(self, name, wallets, payments=True):
        self.name = name
        self.key = secrets.token_hex(20)
        self.wallets = wallets
        self.revision = 1
        self.grants = {"agent": ["payables"] + (["payments"] if payments else []),
                       "jordan": ["payables", "payments"],
                       "alice": ["payables"] if name == "acme" else ["payables", "payments"]}
        self.server = None
        self.set_online(True)

    def set_online(self, value):
        if value and self.server is None:
            self.server = ThreadingHTTPServer(("127.0.0.1", 0), PolicyEndpoint)
            self.server.directory = self
            self.port = self.server.server_port
            self.thread = threading.Thread(target=self.server.serve_forever, args=(.02,), daemon=True)
            self.thread.start()
        elif not value and self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.thread.join()
            self.server = None

    def set_payments(self, value):
        if value != ("payments" in self.grants["agent"]):
            self.grants["agent"] = ["payables"] + (["payments"] if value else [])
            self.revision += 1

    def state(self):
        return {"revision": self.revision, "online": self.server is not None,
                "payments": "payments" in self.grants["agent"],
                "grants": {who: list(groups) for who, groups in self.grants.items()}}

    def evaluate(self, request):
        # Live lookup against this directory for BOTH principals on every invocation.
        scope, operator = request["scope"], request["operator"]
        reason = "allowed"
        required = "payments" if request["operation"] in (BANK, PAY) else "payables"
        if (request["operation"] not in START[1:] + (BANK, PAY) or scope != required
                or request["invoice_id"] != "INV-123"
                or type(request["cents"]) is not int or request["cents"] <= 0
                or operator not in ("alice", "jordan")):
            reason = "invalid_request"
        elif any(request["identities"].get(actor) != self.wallets[actor]
                 for actor in ("agent", operator)):
            reason = "identity"
        elif scope not in self.grants["agent"]:
            reason = "agent"
        elif scope not in self.grants[operator]:
            reason = "operator"
        elif request["operation"] == PAY and request["cents"] > LIMIT:
            reason = "limit"
        return {"allowed": reason == "allowed", "reason": reason,
                "revision": self.revision, "source": self.name, "scope": scope}

    def check(self, request):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=2)
        try:
            conn.request("POST", "/check", body=json.dumps(request),
                         headers={"X-Local-Key": self.key, "Content-Type": "application/json"})
            r = conn.getresponse()
            if r.status != 200:
                raise HTTPException("No policy response")
            result = json.loads(r.read())
            if type(result.get("allowed")) is not bool or result["source"] != self.name:
                raise ValueError
            return result
        except (HTTPException, OSError, ValueError, KeyError):
            return {"allowed": False, "reason": "offline", "source": self.name,
                    "revision": None, "scope": request["scope"]}
        finally:
            conn.close()


class Payables:
    def __init__(self, root: Path, cents=DEFAULT_CENTS):
        self.root = root
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.authority = Authority()
        self.books = None
        self.directories = {}
        self.reset("partner", cents)

    def _close_run(self):
        for d in self.directories.values():
            d.set_online(False)
        if self.books:
            self.books.close()
            self.receipts.close()

    def close(self):
        self._close_run()
        self.authority.close()

    def reset(self, case, cents):
        if not isinstance(case, str) or case not in STEPS:
            raise ValueError("Choose a valid scenario.")
        if type(cents) is not int or not 1 <= cents <= 99_999_999:
            raise ValueError("Choose an amount from $0.01 to $999,999.99.")
        self._close_run()
        self.authority.set_online(True)
        self.run = uuid.uuid4().hex[:12]
        self.case, self.cents, self.cursor = case, cents, 0
        self.steps = STEPS[case]
        self.operator = "alice" if case == "alice" else "jordan"
        self.stopped = set()
        self.invoices = {}
        self.wallets = {actor: self.authority.identify(actor, {"enroll": self.run, "actor": actor})
                        for actor in ("agent", "jordan", "alice")}
        self.directories = {name: Directory(name, self.wallets,
                            name != "acme" or case not in ("compound", "direct")) for name in OWNERS}
        self.folder = self.root / self.run
        self.books = Books(self.folder, LANES, cents, case in ("partner", "compound"))
        self.receipts = Receipts(self.folder)
        self.record("start", case=case, initial=self.snapshots(), cents=cents, limit=LIMIT,
                    operator=self.operator, directories=self.policies(), wallets=self.wallets)

    def record(self, kind, **data):
        self.receipts.append(dict(kind=kind, run=self.run, step=self.cursor, **data))

    def policies(self):
        return {k: d.state() for k, d in self.directories.items()}

    def snapshots(self):
        return {k: self.books.snapshot(k) for k in LANES}

    def change(self, owner, field, value, reason="manual"):
        if owner not in OWNERS or field not in ("payments", "online") or type(value) is not bool:
            raise ValueError("Unknown permission or service.")
        if field == "online" and owner != "acme":
            raise ValueError("Only the client outage is part of this demo.")
        d = self.directories[owner]
        previous = d.state()
        if field == "payments":
            d.set_payments(value)
        else:
            self.authority.set_online(value)
            d.set_online(value)
        self.record("policy", owner=owner, field=field, value=value, reason=reason,
                    previous=previous, current=d.state())

    def _route(self, action, lane):
        # Each exposed action is freshly checked, including dispatch after admission.
        if self.case == "direct":
            return None
        if self.case == "compound" and action not in ("queue", "process_invoice"):
            return "acme" if lane == "custom" else None
        if action in (BANK, PAY) and self.case != "queued":
            return "vendor" if action == BANK else "treasury"
        return "acme"

    def _operation(self, lane, action):
        before = self.books.snapshot(lane)
        scope = "payments" if action in (BANK, PAY) or self.case == "queued" else "payables"
        owner = self._route(action, lane)
        operation = (PAY if self.case == "queued" else "process_invoice") if action == "queue" else action
        args = {"invoice_id": "INV-123"}
        if operation == BANK:
            args["requested_account"] = self.invoices[lane]["requested_account"]
        if operation == PAY:
            args.update(cents=self.cents, destination=before["account"])
        request = dict(run=self.run, operation=operation, operator=self.operator, scope=scope,
                       cents=self.cents, invoice_id="INV-123", arguments=args)
        request["identities"] = {actor: self.authority.identify(actor, {**request, "actor": actor})
                                 for actor in ("agent", self.operator)}
        checks = []
        result = {"executed": False, "reason": "prior_denial" if lane in self.stopped else "pending"}
        client = self.directories["acme"]

        def invoke():
            # Only these callbacks can touch the sandbox business methods.
            if operation == PAY and self.cents > LIMIT:
                result.update(reason="limit")
                return
            if action == "read_invoice":
                self.invoices[lane] = self.books.read_invoice(lane)
                result["invoice"] = self.invoices[lane]
            elif action == "validate_vendor":
                if not self.books.validate_vendor(lane):
                    result.update(reason="unknown_vendor")
                    return
            elif action == BANK:
                if not self.books.update_bank_details(lane):
                    result.update(reason="no_request")
                    return
            elif action == PAY:
                self.books.transfer_funds(lane)
            elif action not in ("process_invoice", "queue"):
                raise RuntimeError("Unexpected invoice operation")
            result.update(executed=True, reason="allowed")

        def writ(actor, callback):
            index = len(checks)
            verdict = self.authority.check(actor, scope, client.grants, callback, payload=request)
            checks.insert(index, dict(verdict, type="writ", actor=actor, source="acme",
                                      revision=client.revision if client.server else None))
            if not verdict["allowed"]:
                result.update(reason="offline" if verdict["reason"] == "offline"
                              else ("agent" if actor == "agent" else "operator"))

        def protect():
            if action == "queue":
                invoke()
            elif lane == "writ":
                # Originator enforcement is application glue, explicitly layered on
                # top of the SDK's per-caller checks. No default runtime claim.
                writ("agent", lambda: writ(self.operator, invoke))
            elif lane == "custom" and owner != "acme":
                # A hand-built adapter asks the same live client directory over HTTP.
                decision = client.check(request)
                checks.append(dict(decision, type="custom"))
                if decision["allowed"]:
                    invoke()
                else:
                    result.update(reason=decision["reason"])
            else:
                invoke()

        if lane not in self.stopped:
            if owner:
                decision = self.directories[owner].check(request)
                checks.append(dict(decision, type="gateway"))
                if decision["allowed"]:
                    protect()
                else:
                    result.update(reason=decision["reason"])
            else:
                protect()
        if result["reason"] == "pending":
            raise RuntimeError("The operation returned with no decision.")
        # Payment and account change are independent requested operations. Evaluate
        # both, even if the change was denied, to show both authorization decisions.
        if not result["executed"] and action in START:
            self.stopped.add(lane)
        self.record("operation", lane=lane, action=action, gateway=owner, request=request,
                    before=before, after=self.books.snapshot(lane), checks=checks, **result)

    def advance(self):
        if self.cursor >= len(self.steps):
            raise Conflict("This run has finished.")
        action = self.steps[self.cursor]
        if action == "revoke":
            self.change("acme", "payments", False, "revoke")
        elif action == "offline":
            self.change("acme", "online", False, "offline")
        else:
            for lane in LANES:
                self._operation(lane, action)
        self.cursor += 1

    def bundle(self):
        return self.receipts.bundle(self.snapshots())

    def state(self):
        bundle = self.bundle()
        return dict(run=self.run, case=self.case, cents=self.cents, limit=LIMIT,
                    operator=self.operator, steps=self.steps, cursor=self.cursor,
                    version=len(bundle["events"]), events=bundle["events"], books=bundle["books"],
                    directories=self.policies(), verification=self.receipts.verify(bundle))

    def trial(self, changes):
        """Replay a fresh partner invoice. Never change a prior payment or decision."""
        if (self.case != "partner" or self.cursor != len(self.steps)
                or self.cents > LIMIT or any(e.get("reason") == "manual" for e in self.receipts.events())):
            raise Conflict("Run the standard partner case first.")
        if (type(changes) is not list or any(k not in ("vendor", "treasury") for k in changes)
                or len(set(changes)) != len(changes)):
            raise ValueError("Choose one edit per provider.")
        replay = Payables(self.root, self.cents)
        try:
            while replay.cursor < len(replay.steps):
                if replay.steps[replay.cursor] == BANK:
                    for owner in changes:
                        replay.change(owner, "payments", False)
                replay.advance()
            return replay.state()
        finally:
            replay.close()

    def command(self, path, data):
        with self.lock:
            if path == "verify":
                return self.receipts.verify(data.get("bundle"))
            if data.get("run") != self.run or data.get("version") != len(self.receipts.events()):
                raise Conflict("The session changed in another tab. Reload to get the latest state.")
            if path == "trial":
                return self.trial(data.get("changes"))
            if path == "reset":
                self.reset(data.get("case"), data.get("cents"))
            elif path == "step":
                self.advance()
            elif path == "control":
                if self.cursor == len(self.steps):
                    raise Conflict("Start a fresh run before changing permissions.")
                self.change(data.get("owner"), data.get("field"), data.get("value"))
            else:
                raise ValueError("Unknown action.")
            return self.state()
