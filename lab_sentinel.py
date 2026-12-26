"""Loopback Sentinel fixture for one verified wallet and one policy exercise.

Only identity memberships and publisher availability are simulated. The SDK
parses the rule, chooses the probes, decides access and constructs publications.
"""
from __future__ import annotations

import base64
import gzip
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
import os
import threading
import zlib


_ORGS = {"acme", "treasury", "compliance", "risk"}
_ADDRESSES = {
    name: base64.b32encode(bytes(4) + hashlib.sha256(name.encode()).digest())
    .decode().rstrip("=").lower()
    for org in _ORGS for name in ("identity::" + org, "publisher::" + org)
}
_SERVICES = {address: name for name, address in _ADDRESSES.items()}


class _Handler(BaseHTTPRequestHandler):
    server: LabSentinel

    def log_message(self, *args):
        pass

    def do_POST(self):
        self.connection.settimeout(2)
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size <= 16_384:
                raise ValueError
            body = self.rfile.read(size)
            if self.path == "/get_applet_address":
                result = self.server.lookup(json.loads(body))
            elif self.path in ("/membership", "/notice"):
                # Simple directory API for the custom path. Both transports
                # read the same group data and use the same fault settings.
                result = self.server.rest(self.path, json.loads(body))
            elif self.path == "/contracts/execute_smartcontract":
                # The pinned Python WADK sends one gzipped multipart attachment.
                payload = body.split(b"\r\n\r\n", 1)[1].rsplit(b"\r\n--", 1)[0]
                with gzip.GzipFile(fileobj=io.BytesIO(payload)) as f:
                    tx = json.loads(f.read(16_384))["transaction"]
                result = self.server.execute(tx)
            else:
                raise ValueError
        except (ValueError, KeyError, IndexError, TypeError, EOFError, OSError, zlib.error):
            self.send_error(400, "Invalid local Sentinel request")
            return
        data = json.dumps(result).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class LabSentinel(HTTPServer):
    """Serve requests serially so each recorded trace follows the wire order."""

    def __init__(self, wallet: str, memberships: set[str], unavailable: set[str], silent: set[str]):
        if not wallet or not _ORGS.issuperset(set(unavailable) | set(silent)):
            raise ValueError("Unknown wallet or organization")
        self.wallet = wallet
        self.unavailable = frozenset(unavailable)
        self.silent = frozenset(silent)
        self.keys = set()
        for scope in memberships:
            group, _, org = scope.rpartition(".")
            if not group or org not in _ORGS:
                raise ValueError("Expected a named group in a test organization")
            self.keys.add((org, group.replace(".", "_") + "_" + wallet))
        self.probes: list[dict] = []
        self.publications: dict[str, str] = {}
        self.lookups: list[str] = []
        # The WADK constructs its own httpx client. Never forward a local
        # identity query through a configured proxy.
        for name in ("NO_PROXY", "no_proxy"):
            value = os.environ.get(name)
            if value and value != "*" and "127.0.0.1" not in value.split(","):
                os.environ[name] = value + ",127.0.0.1"
        if not os.getenv("NO_PROXY") and not os.getenv("no_proxy"):
            os.environ["no_proxy"] = "127.0.0.1"
        super().__init__(("127.0.0.1", 0), _Handler)
        self.host = f"http://127.0.0.1:{self.server_port}"
        self._thread = threading.Thread(target=self.serve_forever, args=(.01,),
                                        daemon=True, name="policy-lab-sentinel")
        self._thread.start()

    def lookup(self, data):
        name = data["svc_name"]
        if data["wallet_address"] != self.wallet or name not in _ADDRESSES:
            raise ValueError
        self.lookups.append(name)
        role, org = name.split("::")
        if org in (self.unavailable if role == "identity" else self.silent):
            # A failed resolution is unknown to the SDK. Returning a successful
            # negative membership probe here would improperly satisfy "!hold".
            return {"Err": f"{name} unavailable"}
        return {"Ok": _ADDRESSES[name]}

    def rest(self, path, data):
        org = data["org"]
        if org not in _ORGS or data["wallet"] != self.wallet:
            raise ValueError
        if path == "/membership":
            self.lookups.append("identity::" + org)
            if org in self.unavailable:
                return {"Err": "unavailable"}
            key = data["group"] + "_" + self.wallet
            matched = (org, key) in self.keys
            self.probes.append(dict(org=org, key=key, purpose="Execution", matched=matched))
            return {"Ok": matched}
        self.lookups.append("publisher::" + org)
        if org in self.silent:
            return {"Err": "unavailable"}
        self.publications[org] = data["payload"]
        return {"Ok": True}

    def execute(self, transaction):
        if transaction["txn_header"]["from_addr"] != self.wallet:
            raise ValueError
        call = transaction["user_txn"]
        role, org = _SERVICES[call["contract_address"]].split("::")
        args = json.loads(call["contract_input_bytes"])
        if role == "identity" and call["contract_method"] == "key_has_purpose" and org not in self.unavailable:
            key, purpose = args["key"], args["purpose"]
            value = purpose == "Execution" and (org, key) in self.keys
            self.probes.append(dict(org=org, key=key, purpose=purpose, matched=value))
        elif role == "publisher" and call["contract_method"] == "publish" and org not in self.silent:
            self.publications[org] = args["payload"]
            value = True
        else:
            raise ValueError
        return {"status": "Finalized", "txn_result": json.dumps({"Ok": value})}

    def close(self):
        if self._thread.is_alive():
            self.shutdown()
            self._thread.join()
        self.server_close()

    def __exit__(self, *args):
        self.close()
