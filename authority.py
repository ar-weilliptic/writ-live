"""WADK-backed demo gate. Only the IdentityToken and event sink are local substitutes.

All identities are ephemeral. The signed request is generated and verified here to
exercise the SDK, not to authenticate a browser user. Never loads a wallet file.
"""

from __future__ import annotations

import base64
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
import gzip
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import logging
import os
import secrets
import threading

import coincurve
import httpx
from weil_ai.auth import build_auth_headers, full_address_from_headers, verify_weil_request
from weil_ai.mcp import reset_current_wallet_addr, secured_user, set_current_wallet_addr
from weil_wallet.errors import WalletNotPermittedError
from weil_wallet.utils import get_address_from_public_key
from weil_wallet.wallet import PrivateKey, Wallet


_SCOPES = {"refund": "refund.merchant", "lookup": "lookup.merchant",
           "payables": "payables.acme", "payments": "payments.acme"}
_APPLETS = {
    name: base64.b32encode(bytes(4) + hashlib.sha256(name.encode()).digest())
    .decode().rstrip("=").lower()
    for name in ("identity::merchant", "publisher::merchant", "identity::acme", "publisher::acme")
}

# During an intentional outage the SDK logs the failed identity lookup and then
# a traceback for the same offline event sink. Keep the first warning intact.
_outage = ContextVar("demo_authority_outage", default=False)


def _keep_sdk_log(record):
    return not (_outage.get() and record.msg == "Failed to publish secured-check event"
                and record.exc_info and isinstance(record.exc_info[1], httpx.ConnectError))


logging.getLogger("weil_ai.mcp").addFilter(_keep_sdk_log)


def _wallet() -> Wallet:
    key = coincurve.PrivateKey()
    # Zero is a synthetic pod prefix. No registration on a real network.
    address = "00000000" + get_address_from_public_key(key.public_key)
    return Wallet.from_private_key_and_address(PrivateKey.from_bytes(key.secret), address)


@dataclass
class _Attempt:
    address: str
    scope: str
    keys: frozenset[str]
    probes: int = 0
    checked: bool = False
    event: str | None = None


class _LocalSentinel(ThreadingHTTPServer):
    attempt: _Attempt | None = None


class _Handler(BaseHTTPRequestHandler):
    """Only the two WADK endpoints used by secured_user, bound on loopback."""
    server: _LocalSentinel

    def log_message(self, *args):
        pass

    def _send(self, body, status=200):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        self.connection.settimeout(2)
        attempt = self.server.attempt
        if attempt is None:
            self._send({"Err": "no active request"}, 404)
            return
        try:
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size < 16_384:
                raise ValueError
            raw = self.rfile.read(size)
            if self.path == "/get_applet_address":
                data = json.loads(raw)
                if data["wallet_address"] != attempt.address:
                    raise ValueError
                self._send({"Ok": _APPLETS[data["svc_name"]]})
                return

            if self.path != "/contracts/execute_smartcontract":
                raise ValueError
            # WADK submits the transaction in a single gzipped multipart file.
            packed = raw.split(b"\r\n\r\n", 1)[1].rsplit(b"\r\n--", 1)[0]
            with gzip.GzipFile(fileobj=io.BytesIO(packed)) as archive:
                tx = json.loads(archive.read(16_384))["transaction"]
            if tx["txn_header"]["from_addr"] != attempt.address:
                raise ValueError
            call = tx["user_txn"]
            method = call["contract_method"]
            applet = call["contract_address"]
            args = json.loads(call["contract_input_bytes"])
            org = attempt.scope.split(".")[1]
            if method == "key_has_purpose" and applet == _APPLETS["identity::" + org]:
                result = args["purpose"] == "Execution" and args["key"] in attempt.keys
                attempt.probes += 1
                target = attempt.scope.split(".")[0] + "_" + attempt.address
                if args == {"key": target, "purpose": "Execution"}:
                    attempt.checked = True
            elif method == "publish" and applet == _APPLETS["publisher::" + org]:
                attempt.event = args["payload"]
                result = True
            else:
                raise ValueError
            self._send({"status": "Finalized", "txn_result": json.dumps({"Ok": result})})
        except (ValueError, OSError, TypeError, KeyError, IndexError, EOFError):
            self._send({"Err": "invalid local transaction"}, 400)


class Authority:
    """Serialize grant snapshots and callbacks, allowing nested operator/agent checks."""

    def __init__(self):
        # WADK constructs its own httpx client. Keep loopback out of proxy discovery.
        for var in ("NO_PROXY", "no_proxy"):
            existing = os.getenv(var)
            if existing and existing != "*" and "127.0.0.1" not in existing.split(","):
                os.environ[var] = existing + ",127.0.0.1"
        if not os.getenv("no_proxy") and not os.getenv("NO_PROXY"):
            os.environ["no_proxy"] = "127.0.0.1"
        self._lock = threading.RLock()
        self._wallets = {name: _wallet() for name in ("agent", "alice", "jordan")}
        self._closed = False
        self._thread = None
        self.set_online(True)

    @property
    def online(self) -> bool:
        with self._lock:
            return self._thread is not None

    def _stop(self):
        if self._thread:
            self._server.shutdown()
            self._thread.join()
            self._thread = None
        self._server.server_close()

    def set_online(self, online: bool):
        with self._lock:
            if self._closed:
                raise RuntimeError("Authority is closed")
            if online == self.online:
                return
            if online:
                self._server = _LocalSentinel(("127.0.0.1", 0), _Handler)
                self._thread = threading.Thread(
                    target=self._server.serve_forever, args=(0.025,), daemon=True,
                    name="local-identity-token"
                )
                self._thread.start()
            else:
                # Keep the closed server object so the SDK still calls the original URL.
                self._stop()

    def close(self):
        with self._lock:
            if not self._closed:
                self._stop()
                self._closed = True

    def identify(self, actor: str, body: dict) -> str:
        """Sign a local sandbox action and verify the same actor in every comparison."""
        with self._lock:
            if self._closed or actor not in self._wallets:
                raise ValueError("unknown actor or closed service")
            wallet = self._wallets[actor]
            headers = build_auth_headers(wallet, body=body)
            address = full_address_from_headers(headers) if verify_weil_request(headers, body) else None
            if not address or not secrets.compare_digest(address, wallet.get_address()):
                raise RuntimeError("WADK could not verify the demo caller")
            return address

    def check(
        self, actor: str, action: str, grants: dict[str, list[str]],
        callback: Callable[[], None], *, payload: dict | None = None
    ) -> dict:
        """Bind one local identity to this action. Callback exceptions propagate."""
        with self._lock:
            if self._closed:
                raise RuntimeError("Authority is closed")
            if actor not in self._wallets or action not in _SCOPES:
                raise ValueError("unknown actor or action")
            if any(isinstance(items, str) or not set(items).issubset(_SCOPES)
                   for items in grants.values()):
                raise ValueError("invalid action grants")
            scope = _SCOPES[action]
            body = {"actor": actor, "action": action, "payload": payload}
            address = self.identify(actor, body)
            keys = frozenset(
                f"{a}_{w.get_address()}"
                for who, w in self._wallets.items() for a in grants.get(who, ())
                if _SCOPES[a].split(".")[1] == scope.split(".")[1]
            )
            attempt = _Attempt(address, scope, keys)
            server, online = self._server, self.online
            host = f"http://127.0.0.1:{server.server_port}"
            entered = False

            @secured_user(scope)
            def protected():
                nonlocal entered
                if not online or not attempt.checked:
                    raise RuntimeError("Missing IdentityToken decision")
                entered = True
                callback()

            previous, server.attempt = server.attempt, attempt
            context = set_current_wallet_addr(address, sentinel_host=host)
            outage_context = _outage.set(not online)
            try:
                protected()
                if not entered:
                    raise RuntimeError("WADK returned without invoking the tool")
                reason = "allowed"
            except WalletNotPermittedError:
                if entered:
                    # A nested check or the tool itself raised this exception.
                    raise
                if online and not attempt.checked:
                    raise RuntimeError("Local IdentityToken service could not evaluate this request")
                reason = "no_grant" if online else "offline"
            finally:
                _outage.reset(outage_context)
                reset_current_wallet_addr(context)
                server.attempt = previous
            return {
                "allowed": entered, "reason": reason, "wallet": address,
                "scope": scope, "verified": True, "probes": attempt.probes,
                "published": bool(attempt.event),
                "publication": attempt.event,
            }
