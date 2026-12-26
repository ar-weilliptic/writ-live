"""Run a single-user local merchant, gateway and operator console for Writ."""
from __future__ import annotations
import argparse
import json
import secrets
import threading
import traceback
import urllib.request
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from authority import Authority
from evidence import Journal, verify_bundle
from processor import Processor

ROOT = Path(__file__).resolve().parent
SETTINGS = {"refund": True, "online": True, "originator": True, "writ": True, "decline": False}
PEOPLE = {"jordan": "Jordan Lee", "alice": "Alice Chen"}
CAPTURE = 12000
LIMIT = 7500

def money(cents):
    return f"${cents / 100:,.2f}"

class Conflict(Exception):
    pass

class Demo:
    """Each run owns fresh local keys and two distinct histories. Serialize all actions,
    except the intentional prepare/finish split where the merchant can change policy."""
    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.authority = Authority()
        self.processor = self.journal = None
        self.new_run()

    def new_run(self):
        if self.processor:
            self.processor.close()
            self.journal.close()
        self.run = uuid.uuid4().hex[:12]
        self.folder = self.root / self.run
        self.folder.mkdir(mode=0o700)
        self.processor = Processor(self.folder)
        self.journal = Journal(self.folder)
        self.authority.set_online(True)
        self.opts = SETTINGS.copy()
        self.order_id = "ORD-1042"
        self.revision = 1
        self.pending = None
        self.journal.append({"kind":"session", "run":self.run, "order_id":self.order_id,
                             "settings":self.opts.copy(), "revision":1, "limit":LIMIT,
                             "permissions": self.grants(), "processor_key":self.processor.public_key})

    def grants(self):
        return {"agent":["lookup"] + (["refund"] if self.opts["refund"] else []),
                "alice":["lookup"], "jordan":["lookup","refund"]}

    def change(self, name, value):
        if name not in SETTINGS or type(value) is not bool:
            raise ValueError("Unknown setting.")
        if self.pending and name in ("writ", "originator"):
            raise Conflict("Finish the held request before switching enforcement.")
        if self.opts[name] == value:
            return
        if name == "online":
            self.authority.set_online(value)
        self.opts[name] = value
        self.revision += 1
        self.journal.append({"kind":"control","name":name,"value":value,"revision":self.revision,
                             "settings":self.opts.copy(), "permissions":self.grants()})

    def order(self):
        if self.pending:
            raise Conflict("Finish the held request before opening a new order.")
        self.order_id = f"ORD-{int(self.order_id[4:])+1}"
        self.journal.append({"kind":"order","order_id":self.order_id,"revision":self.revision})

    def prepare(self, route, data):
        if self.pending:
            raise Conflict("A refund is already on hold.")
        action, actor, cents = data.get("action"), data.get("actor"), data.get("cents")
        hold = data.get("hold",False)
        if action not in ("refund","lookup") or actor not in PEOPLE or type(hold) is not bool:
            raise ValueError("Choose a valid action and operator.")
        if action == "lookup":
            cents,hold=0,False
        if type(cents) is not int or (action == "refund" and not 1 <= cents <= CAPTURE):
            raise ValueError("Enter a refund from $0.01 to $120.00.")
        if data.get("order_id") != self.order_id:
            raise Conflict("The active order changed.")
        req = {"request_id":uuid.uuid4().hex,"order_id":self.order_id, "route":route,
               "action":action, "actor":actor, "agent":"agent", "cents":cents,
               "start_revision":self.revision, "held":hold, "run":self.run}
        # A local gateway policy has its own check at entry. Direct calls do not run it.
        gate = "skipped"
        why = ""
        if route == "gateway":
            gate = "allowed"
            if action not in self.grants()["agent"]:
                why = "Refund permission was revoked at the gateway."
            elif self.opts["originator"] and action not in self.grants()[actor]:
                why = PEOPLE[actor] + " has lookup access only."
            elif cents > LIMIT:
                why = "The gateway limits refunds to $75.00."
            if why:
                gate = "blocked"
        req["gateway"] = gate
        self.journal.append({"kind":"request",**req,"settings":self.opts.copy()})
        if why:
            self.finish(req,"blocked",why,[],"gateway")
        elif hold:
            self.pending = req
        else:
            self.execute(req)

    def execute(self, req):
        """Invoke the merchant operation at the current revision. No cached allow
        from an earlier gateway decision can substitute for the SDK check."""
        checks = []
        action = req["action"]
        proof = {}
        status = {}
        payload = dict(req,revision=self.revision)
        def call_tool():
            if action == "lookup":
                paid = sum(row["cents"] for row in self.processor.records()
                           if row["status"]=="posted" and row["order_id"]==req["order_id"])
                status.update(outcome="read",reason=f"Order found. {money(CAPTURE-paid)} available to refund.")
            else:
                # This is the only payment call in the application.
                record = self.processor.submit(req["request_id"],req["order_id"],req["cents"],
                                               decline=self.opts["decline"])
                proof.update(record)
                msg = {"posted":"The processor recorded the refund.",
                       "processor_declined":"The processor declined the authorized request.",
                       "exceeds_capture":"This refund exceeds the order’s remaining balance."}
                status.update(outcome=record["status"],reason=msg.get(record["reason"],record["reason"]))

        def checked(who, fn):
            result = self.authority.check(who,action,self.grants(),fn,payload=payload)
            checks.insert(0,dict(result,actor=who))
            if not result["allowed"]:
                if result["reason"] == "offline":
                    status.update(outcome="unavailable",reason="Authority is offline. The protected function did not run.")
                elif who=="agent":
                    status.update(outcome="blocked",reason="The agent no longer has refund permission.")
                else:
                    status.update(outcome="blocked",reason=PEOPLE[who]+" has lookup access only.")

        def authorize_operator():
            if self.opts["originator"]:
                checked(req["actor"],call_tool)
            else:
                call_tool()

        if not self.opts["writ"]:
            call_tool()
        elif req["cents"] > LIMIT:
            status.update(outcome="blocked",reason="The merchant’s per-refund limit is $75.00.")
        else:
            checked("agent",authorize_operator)
        if "outcome" not in status:
            raise RuntimeError("No decision returned from the protected function.")
        self.finish(req,status["outcome"],status["reason"],checks,
                    "processor" if proof else "merchant")

    def finish(self,req,outcome,reason,checks,stage):
        self.journal.append({"kind":"result",**req,"outcome":outcome,"reason":reason,
                             "stage":stage,"checks":checks,"revision":self.revision,
                             "settings":self.opts.copy()})
        self.pending = None

    def bundle(self):
        return self.journal.bundle(self.processor.records(),self.processor.public_key)

    def state(self):
        bundle = self.bundle()
        return {"run":self.run, "settings":self.opts.copy(), "order_id":self.order_id,
                "revision":self.revision, "pending":self.pending, "limit":LIMIT,"captured":CAPTURE,
                "events":bundle["events"],"records":bundle["records"],
                "journal_key":self.journal.public_key, "processor_key":self.processor.public_key,
                "verification":verify_bundle(bundle,self.journal.public_key,self.processor.public_key)}

    def command(self,path,data):
        with self.lock:
            if path == "verify":
                return verify_bundle(data.get("bundle"),self.journal.public_key,self.processor.public_key)
            if data.get("run") != self.run:
                raise Conflict("Another tab started a new session. Refresh to continue.")
            if data.get("version")!=len(self.journal.events()):
                raise Conflict("This session changed. Refresh to see the latest decision.")
            if path=="reset":
                self.new_run()
            elif path=="order":
                self.order()
            elif path=="control":
                self.change(data.get("name"),data.get("value"))
            elif path in ("gateway","direct"):
                self.prepare(path,data)
            elif path=="resume":
                if not self.pending or self.pending["request_id"]!=data.get("request_id"):
                    raise Conflict("No matching request is on hold.")
                self.execute(self.pending)
            else:
                raise ValueError("Unknown action.")
            return self.state()

    def close(self):
        self.authority.close()
        self.processor.close()
        self.journal.close()

class HTTP(BaseHTTPRequestHandler):
    server_version = "RefundLab/1.0"
    def log_message(self, *args):
        pass

    def respond(self, status, content, mime="application/json", name=None):
        if not isinstance(content,bytes):
            content=json.dumps(content,ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type",mime+"; charset=utf-8")
        self.send_header("Cache-Control","no-store")
        self.send_header("Content-Length",str(len(content)))
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Content-Security-Policy","default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
        if name:
            self.send_header("Content-Disposition",f'attachment; filename="{name}"')
        self.end_headers()
        self.wfile.write(content)

    def permitted(self):
        host=f"127.0.0.1:{self.server.server_port}"
        return self.headers.get("Host")==host and self.headers.get("Origin","http://"+host)=="http://"+host

    def do_GET(self):
        if not self.permitted():
            return self.respond(403,{"error":"Loopback requests only."})
        path=urlsplit(self.path).path
        if path in ("/","/app.js","/style.css","/icons.svg","/mark.svg"):
            asset=ROOT/"web"/("index.html" if path=="/" else path[1:])
            return self.respond(200,asset.read_bytes(),{".html":"text/html",".css":"text/css",
                 ".js":"text/javascript",".svg":"image/svg+xml"}[asset.suffix])
        demo=self.server.demo
        with demo.lock:
            if path=="/api/state":
                return self.respond(200,dict(demo.state(),token=self.server.token))
            if path=="/api/export":
                return self.respond(200,demo.bundle(),name=f"writ-{demo.run}.json")
            if path=="/api/health":
                return self.respond(200,{"application":"Writ refund sandbox v1"})
        return self.respond(404,{"error":"Not found."})

    def do_POST(self):
        if not self.permitted() or not secrets.compare_digest(self.headers.get('X-Run-Key',''),self.server.token):
            return self.respond(403,{"error":"The session changed. Reload this page."})
        try:
            n=int(self.headers.get("Content-Length","0"))
            if not 1<=n<=8_000_000 or self.headers.get_content_type()!="application/json":
                raise ValueError("Expected a JSON request under 8 MB.")
            data=json.loads(self.rfile.read(n))
            if type(data)!=dict or not self.path.startswith("/api/"):
                raise ValueError("Expected a JSON object.")
            self.respond(200,self.server.demo.command(self.path[5:],data))
        except Conflict as e:
            self.respond(409,{"error":str(e)})
        except (ValueError,TypeError) as e:
            self.respond(400,{"error":str(e)})
        except Exception:
            traceback.print_exc()
            self.respond(500,{"error":"Service error. Check the ledger before trying again."})

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--port",type=int,default=8814)
    parser.add_argument("--open",action="store_true")
    parser.add_argument("--data",type=Path,default=ROOT/".runs")
    args=parser.parse_args()
    try:
        server=ThreadingHTTPServer(("127.0.0.1",args.port),HTTP)
    except OSError:
        if args.open:
            url=f"http://127.0.0.1:{args.port}/"
            try:
                with urllib.request.urlopen(url+"api/health",timeout=1) as r:
                    if json.load(r).get("application")=="Writ refund sandbox v1":
                        webbrowser.open(url)
                        return
            except Exception:
                pass
        server=ThreadingHTTPServer(("127.0.0.1",0),HTTP)
    server.demo=Demo(args.data)
    server.token=secrets.token_urlsafe(24)
    url=f"http://127.0.0.1:{server.server_port}/"
    print(f"Writ refund sandbox running at {url}",flush=True)
    if args.open: webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        server.demo.close()

if __name__=="__main__":
    main()
