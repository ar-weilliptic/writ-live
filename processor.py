"""Loopback-only simulated card processor. Never connects to a payment network."""

import base64
import json
import os
import secrets
import sqlite3
import threading
from contextlib import closing
from datetime import UTC, datetime
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

CAPTURED_CENTS = 12000


def _encode(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def verify_record(record: dict, public_key: str) -> bool:
    """Check the signed processor response using a separately trusted public key."""
    if not isinstance(record, dict) or not isinstance(public_key, str):
        return False
    unsigned = record.copy()
    signature = unsigned.pop("signature", None)
    if not isinstance(signature, str):
        return False
    try:
        key = Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key, validate=True))
        key.verify(base64.b64decode(signature, validate=True), _encode(unsigned))
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


class _Ledger:
    """Each distinct order starts with one simulated $120 capture."""

    def __init__(self, directory: Path):
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = directory / "processor.sqlite3"
        keyfile = directory / "processor.key"
        if keyfile.exists() and not self.path.exists():
            raise RuntimeError("Processor ledger missing")
        if not keyfile.exists():
            if self.path.exists():
                raise RuntimeError("Processor signing key missing")
            private_key = Ed25519PrivateKey.generate()
            fd = os.open(keyfile, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(private_key.private_bytes_raw())
        self._key = Ed25519PrivateKey.from_private_bytes(keyfile.read_bytes())
        self.public_key = base64.b64encode(self._key.public_key().public_bytes_raw()).decode()
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS refunds (
                sequence INTEGER PRIMARY KEY, request_id TEXT UNIQUE NOT NULL,
                response TEXT NOT NULL)""")
            self._read(db)

    def _read(self, db):
        rows = []
        # A small demo ledger can validate the entire history before spending.
        for seq, req, body in db.execute("SELECT * FROM refunds ORDER BY sequence"):
            try:
                row = json.loads(body)
            except (TypeError, ValueError) as exc:
                raise RuntimeError("Malformed processor record") from exc
            if (not verify_record(row, self.public_key) or seq != len(rows) + 1
                    or seq != row["sequence"] or req != row["request_id"]):
                raise RuntimeError("Processor record failed verification")
            rows.append(row)
        return rows

    def records(self):
        with closing(sqlite3.connect(self.path)) as db:
            return self._read(db)

    def refund(self, data):
        if not isinstance(data, dict) or data.keys() != {"request_id", "order_id", "cents", "decline"}:
            raise ValueError("Invalid request fields")
        for field in ("request_id", "order_id"):
            name = data[field]
            if (not isinstance(name, str) or not 1 <= len(name) <= 128
                    or not name.isprintable() or name != name.strip()):
                raise ValueError(f"Invalid {field}")
        cents = data["cents"]
        if type(cents) is not int or not 0 < cents <= 2**53 - 1:
            raise ValueError("Use a positive integer number of cents")
        if type(data["decline"]) is not bool:
            raise ValueError("Invalid decline switch")
        # Serialize idempotency, available balance and insertion, including
        # when several clients submit simultaneous partial refunds.
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            rows = self._read(db)
            refunded = 0
            for previous in rows:
                if previous["request_id"] == data["request_id"]:
                    if (previous["order_id"] != data["order_id"] or previous["cents"] != cents
                            or previous["decline_requested"] != data["decline"]):
                        raise ValueError("Request ID already belongs to another refund")
                    return previous
                if previous["order_id"] == data["order_id"] and previous["status"] == "posted":
                    refunded += previous["cents"]
            reason = "posted"
            if cents + refunded > CAPTURED_CENTS:
                reason = "exceeds_capture"
            elif data["decline"]:
                reason = "processor_declined"
            record = {
                "request_id": data["request_id"], "order_id": data["order_id"], "cents": cents,
                "status": "posted" if reason == "posted" else "declined", "reason": reason,
                "decline_requested": data["decline"], "simulated": True, "currency": "USD",
                "captured_cents": CAPTURED_CENTS, "sequence": len(rows) + 1,
                "at": datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            }
            record["signature"] = base64.b64encode(self._key.sign(_encode(record))).decode()
            db.execute("INSERT INTO refunds VALUES (?, ?, ?)",
                       (record["sequence"], record["request_id"], _encode(record).decode()))
            return record


class _Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(3)
        super().setup()

    def log_message(self, *args):
        pass

    def _reply(self, status, value):
        body = _encode(value)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _handle(self):
        if not secrets.compare_digest(self.headers.get("Authorization", "").encode(),
                                      self.server.bearer.encode()):
            return self._reply(401, {"error": "Processor credentials required"})
        try:
            if (self.command, self.path) == ("GET", "/records"):
                result = self.server.ledger.records()
            elif (self.command, self.path) == ("POST", "/refund"):
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 4096:
                    raise ValueError("Invalid payload length")
                result = self.server.ledger.refund(json.loads(self.rfile.read(size)))
            else:
                return self._reply(404, {"error": "Unknown processor operation"})
        except ValueError as exc:
            return self._reply(400, {"error": str(exc)})
        except Exception:
            return self._reply(503, {"error": "Processor ledger unavailable"})
        self._reply(200, result)

    do_GET = do_POST = _handle


class Processor:
    """Client and lifecycle owner of an isolated local processor service."""

    def __init__(self, directory: Path):
        ledger = _Ledger(Path(directory))
        self.public_key = ledger.public_key
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.bearer = "Bearer " + secrets.token_urlsafe(32)
        self._server.ledger = ledger
        self._thread = threading.Thread(target=self._server.serve_forever, args=(0.05,),
                                        name="simulated-processor", daemon=True)
        self._thread.start()

    def _request(self, path, payload=None):
        if not self._thread.is_alive():
            raise RuntimeError("Processor offline")
        with closing(HTTPConnection(*self._server.server_address, timeout=6)) as client:
            try:
                client.request("GET" if payload is None else "POST", path,
                               None if payload is None else _encode(payload),
                               headers={"Authorization": self._server.bearer,
                                        "Content-Type": "application/json"})
                response = client.getresponse()
                data = json.loads(response.read())
            except (OSError, HTTPException, json.JSONDecodeError) as exc:
                raise RuntimeError("Processor unavailable") from exc
        if response.status == 400:
            raise ValueError(data["error"])
        if response.status != 200:
            raise RuntimeError(f"Processor unavailable ({response.status})")
        return data

    def submit(self, request_id: str, order_id: str, cents: int, decline: bool = False) -> dict:
        record = self._request("/refund", {
            "request_id": request_id, "order_id": order_id, "cents": cents, "decline": decline,
        })
        if not verify_record(record, self.public_key) or (
            record["request_id"], record["order_id"], record["cents"], record["decline_requested"]
        ) != (request_id, order_id, cents, decline):
            raise RuntimeError("Unverified processor response")
        return record

    def records(self) -> list[dict]:
        rows = self._request("/records")
        if not isinstance(rows, list) or any(
            not verify_record(row, self.public_key) or row["sequence"] != index
            for index, row in enumerate(rows, 1)
        ):
            raise RuntimeError("Unverified processor ledger")
        return rows

    def close(self):
        if self._thread.is_alive():
            self._server.shutdown()
            self._thread.join()
        self._server.server_close()
