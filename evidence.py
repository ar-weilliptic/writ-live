"""Local demo evidence. Run `python evidence.py export.json` without a server.

The client and test processor sign with separate keys on the same host. The
checkpoint detects changes to a given export. It cannot establish that this is
the latest export or that an operator recorded every event. Pin the keys from a
trusted source to check the signers in addition to the bundle's consistency.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from processor import verify_record

VERSION = "writ-local-demo/v1"
GENESIS = "0" * 64


def _utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _encode(value) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def _digest(value) -> str:
    return hashlib.sha256(_encode(value)).hexdigest()


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _decode(key: str) -> bytes:
    if not isinstance(key, str):
        raise ValueError("Expected a base64 string")
    return base64.b64decode(key, validate=True)


def _sign(key: Ed25519PrivateKey, domain: str, value: dict) -> dict:
    message = domain.encode() + b"\0" + _encode(value)
    return {**value, "signature": _b64(key.sign(message))}


def _valid(key: Ed25519PublicKey, domain: str, signed: dict) -> bool:
    try:
        value = signed.copy()
        signature = _decode(value.pop("signature"))
        key.verify(signature, domain.encode() + b"\0" + _encode(value))
        return True
    except (KeyError, InvalidSignature, ValueError, TypeError):
        return False


def _read_key(path: Path, has_events: bool) -> Ed25519PrivateKey:
    if path.exists():
        return Ed25519PrivateKey.from_private_bytes(path.read_bytes())
    if has_events:
        raise ValueError("Journal signing key is missing")
    key = Ed25519PrivateKey.generate()
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_EXCL | os.O_CREAT, 0o600), "wb") as f:
        f.write(key.private_bytes_raw())
    return key


class Journal:
    """Append and export signed events. Keep the private key out of the export."""

    def __init__(self, directory: Path):
        directory = Path(directory)
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(directory / "journal.sqlite3", check_same_thread=False)
        try:
            self._db.executescript("""
                CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY, body TEXT NOT NULL);
                CREATE TRIGGER IF NOT EXISTS no_edit BEFORE UPDATE ON events
                  BEGIN SELECT RAISE(ABORT,'append-only journal'); END;
                CREATE TRIGGER IF NOT EXISTS no_delete BEFORE DELETE ON events
                  BEGIN SELECT RAISE(ABORT,'append-only journal'); END;
            """)
            existing = self.events()
            self._key = _read_key(directory / "journal.key", bool(existing))
            self.public_key = _b64(self._key.public_key().public_bytes_raw())
            errors = _chain_errors(existing, self._key.public_key())
            if errors:
                raise ValueError(errors[0])
        except Exception:
            self._db.close()
            raise

    def append(self, data: dict) -> dict:
        if not isinstance(data, dict) or {"at", "prev", "seq", "signature"}.intersection(data):
            raise ValueError("Journal metadata must be assigned by the journal")
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            last = self._db.execute("SELECT seq,body FROM events ORDER BY seq DESC LIMIT 1").fetchone()
            seq = last[0] + 1 if last else 1
            prev = _digest(json.loads(last[1])) if last else GENESIS
            signed = _sign(self._key, "event", {**data, "seq": seq, "prev": prev, "at": _utc()})
            encoded = _encode(signed).decode()
            self._db.execute("INSERT INTO events VALUES (?,?)", (seq, encoded))
        return json.loads(encoded)

    def events(self) -> list[dict]:
        with self._lock:
            return [json.loads(row[0]) for row in self._db.execute("SELECT body FROM events ORDER BY seq")]

    def bundle(self, records: list[dict], processor_key: str) -> dict:
        with self._lock:
            events = self.events()
            bundle = {
                "format": VERSION,
                "events": events,
                "records": json.loads(_encode(records)),
                "journal_key": self.public_key,
                "processor_key": processor_key,
            }
            bundle["checkpoint"] = _sign(self._key, "checkpoint", _summary(bundle))
            return bundle

    def close(self) -> None:
        with self._lock:
            self._db.close()


def _summary(bundle: dict) -> dict:
    events = bundle["events"]
    return {
        "format": VERSION,
        "journal_key": bundle["journal_key"],
        "processor_key": bundle["processor_key"],
        "event_count": len(events),
        "head": _digest(events[-1]) if events else GENESIS,
        "record_count": len(bundle["records"]),
        "record_digest": _digest(bundle["records"]),
    }


def _chain_errors(events: list[dict], key: Ed25519PublicKey) -> list[str]:
    errors = []
    prev = GENESIS
    for seq, event in enumerate(events, 1):
        if type(event.get("seq")) is not int or event["seq"] != seq or event.get("prev") != prev:
            errors.append(f"Broken journal chain at event {seq}")
        if not _valid(key, "event", event):
            errors.append(f"Invalid journal signature at event {seq}")
        prev = _digest(event)
    return errors


def _reconcile(events: list[dict], records: list[dict], processor_key: str) -> list[str]:
    errors = []
    results = {}
    for event in events:
        if event.get("kind") != "result":
            continue
        req = event.get("request_id")
        if not isinstance(req, str) or not req:
            errors.append("Result has no valid request ID")
            continue
        if req in results:
            errors.append(f"Duplicate result for {req}")
        results[req] = event
        allowed = {"blocked", "unavailable"}
        if event.get("action") == "refund":
            allowed.update(("posted", "declined"))
        elif event.get("action") == "lookup":
            allowed.add("read")
        else:
            errors.append(f"Unknown action for {req}")
        if event.get("outcome") not in allowed:
            errors.append(f"Unexpected outcome for {req}")

    seen = set()
    for seq, record in enumerate(records, 1):
        if not verify_record(record, processor_key):
            errors.append(f"Invalid payment signature at record {seq}")
        if "sequence" in record and record["sequence"] != seq:
            errors.append(f"Payment sequence mismatch at record {seq}")
        req = record.get("request_id")
        if not isinstance(req, str) or not req:
            errors.append(f"Missing payment request ID at record {seq}")
            continue
        if req in seen:
            errors.append(f"Duplicate payment for {req}")
        seen.add(req)
        result = results.get(req)
        if not result or result.get("outcome") not in ("posted", "declined"):
            errors.append(f"Unexpected payment record for {req}")
            continue
        if (record.get("status") != result["outcome"]
                or not record.get("order_id") or record["order_id"] != result.get("order_id")
                or type(record.get("cents")) is not int or type(result.get("cents")) is not int
                or record["cents"] != result["cents"]):
            errors.append(f"Payment details disagree for {req}")

    for req, result in results.items():
        if result.get("outcome") in ("posted", "declined") and req not in seen:
            errors.append(f"Missing payment record for {req}")
    return errors


def verify_bundle(bundle: dict, journal_key=None, processor_key=None) -> dict:
    """Verify a snapshot without opening databases or loading private keys."""
    errors = []
    try:
        if not isinstance(bundle, dict) or bundle.get("format") != VERSION:
            raise ValueError("Unsupported evidence format")
        if set(bundle) != {"format", "journal_key", "processor_key", "events", "records", "checkpoint"}:
            raise ValueError("Missing or unexpected evidence fields")
        for name in ("events", "records"):
            if not isinstance(bundle.get(name), list) or not all(isinstance(e, dict) for e in bundle[name]):
                raise ValueError(f"Invalid {name} array")
        if journal_key is not None and bundle["journal_key"] != journal_key:
            errors.append("Journal key does not match pinned key")
        if processor_key is not None and bundle["processor_key"] != processor_key:
            errors.append("Processor key does not match pinned key")
        journal = Ed25519PublicKey.from_public_bytes(_decode(bundle["journal_key"]))
        Ed25519PublicKey.from_public_bytes(_decode(bundle["processor_key"]))
        if bundle["journal_key"] == bundle["processor_key"]:
            errors.append("Processor and journal must have different signing keys")
        checkpoint = bundle.get("checkpoint")
        if not isinstance(checkpoint, dict) or not _valid(journal, "checkpoint", checkpoint):
            errors.append("Invalid checkpoint signature")
        else:
            stated = {k: v for k, v in checkpoint.items() if k != "signature"}
            if _encode(stated) != _encode(_summary(bundle)):
                errors.append("Checkpoint does not match this journal and payment ledger")
        errors.extend(_chain_errors(bundle["events"], journal))
        errors.extend(_reconcile(bundle["events"], bundle["records"], bundle["processor_key"]))
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError, OverflowError) as exc:
        errors.append(f"Invalid evidence bundle ({exc})")
    return {"ok": not errors, "errors": errors}


def _unique_object(entries: list[tuple]) -> dict:
    value = dict(entries)
    if len(value) != len(entries):
        raise ValueError("Duplicate fields in JSON")
    return value


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument("--journal-key", help="Trusted base64 journal public key")
    parser.add_argument("--processor-key", help="Trusted base64 processor public key")
    args = parser.parse_args()
    try:
        data = json.loads(args.file.read_bytes(), object_pairs_hook=_unique_object)
        report = verify_bundle(data, args.journal_key, args.processor_key)
        if report["ok"]:
            report.update(events=len(data["events"]), records=len(data["records"]))
    except (OSError, ValueError, RecursionError) as exc:
        report = {"ok": False, "errors": [f"Could not read export ({exc})"]}
    report["keys_pinned"] = bool(args.journal_key and args.processor_key)
    if not report["keys_pinned"]:
        report["note"] = "Using embedded keys. Supply both trusted public keys to authenticate the signers."
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
