"""Verify an AP demo export with python ap_evidence.py export.json.

The demo signs the journal and the books snapshot with separate keys on this
host. The signatures and reconciliation check the integrity of one export.
They do not show independent consensus, prove a transfer to an outside bank,
or establish that this is the latest export. Pin both trusted public keys to
authenticate the signers independently of the file.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from evidence import (GENESIS, Journal, _b64, _chain_errors, _decode, _digest,
                      _encode, _read_key, _sign, _unique_object, _valid)

FORMAT = "writ-ap-demo/v1"
FIELDS = {"format", "events", "books", "journal_key", "books_key", "checkpoint",
          "books_signature"}


def _summary(bundle: dict) -> dict:
    events = bundle["events"]
    return {"format": bundle["format"], "journal_key": bundle["journal_key"],
            "books_key": bundle["books_key"], "event_count": len(events),
            "head": _digest(events[-1]) if events else GENESIS,
            "books_digest": _digest(bundle["books"])}


class Receipts(Journal):
    """One append-only journal per run, plus a second signer for local AP data."""

    def __init__(self, folder: Path):
        super().__init__(folder)
        try:
            self._books = _read_key(Path(folder) / "books.key", bool(self.events()))
            self.books_key = _b64(self._books.public_key().public_bytes_raw())
            self.journal_key = self.public_key
        except Exception:
            self.close()
            raise

    def bundle(self, books: dict) -> dict:
        bundle = {"format": FORMAT, "events": self.events(), "books": json.loads(_encode(books)),
                  "journal_key": self.journal_key, "books_key": self.books_key}
        checkpoint = _sign(self._key, "ap-checkpoint", _summary(bundle))
        bundle["checkpoint"] = checkpoint
        bundle["books_signature"] = _sign(
            self._books, "ap-books", {"checkpoint": checkpoint})["signature"]
        return bundle

    def verify(self, bundle: dict) -> dict:
        return verify_ap(bundle, self.journal_key, self.books_key)


def _reconcile(events: list[dict], books: dict) -> list[str]:
    if not events or events[0].get("kind") != "start":
        return ["Missing start event"]
    start = events[0]
    run = start.get("run")
    if not isinstance(run, str) or not run:
        return ["Missing run ID"]
    initial = start.get("initial")
    if (not isinstance(initial, dict) or not initial
            or not all(isinstance(s, dict) for s in initial.values())):
        return ["Missing initial ledger snapshots"]
    expected = initial.copy()
    errors = []
    for seq, event in enumerate(events[1:], 2):
        if event.get("run") != run:
            errors.append(f"Run mismatch at event {seq}")
        kind = event.get("kind")
        if not isinstance(kind, str) or not kind or kind == "start":
            errors.append(f"Invalid event kind at event {seq}")
        if kind != "operation":
            continue
        lane = event.get("lane")
        if not isinstance(lane, str) or lane not in expected:
            errors.append(f"Unknown ledger at event {seq}")
            continue
        # Compare canonical JSON, since Python considers True and 1 equal.
        if _encode(event.get("before")) != _encode(expected[lane]):
            errors.append(f"Ledger discontinuity for {lane} at event {seq}")
        if not isinstance(event.get("after"), dict):
            errors.append(f"Missing final snapshot at event {seq}")
            continue
        expected[lane] = event["after"]
    if expected.keys() != books.keys():
        errors.append("Ledger lanes disagree with the start event")
    for lane in expected.keys() & books.keys():
        if _encode(expected[lane]) != _encode(books[lane]):
            errors.append(f"Ledger for {lane} disagrees with the journal")
    return errors


def verify_ap(bundle: dict, journal_key=None, books_key=None) -> dict:
    """Check signatures and replay each lane's state transitions offline."""
    errors = []
    try:
        if not isinstance(bundle, dict) or set(bundle) != FIELDS or bundle["format"] != FORMAT:
            raise ValueError("Expected a complete AP evidence export")
        events, books = bundle["events"], bundle["books"]
        if (not isinstance(events, list) or not all(isinstance(e, dict) for e in events)
                or not isinstance(books, dict)):
            raise ValueError("Invalid journal or books")
        if journal_key is not None and bundle["journal_key"] != journal_key:
            errors.append("Journal key does not match the pinned key")
        if books_key is not None and bundle["books_key"] != books_key:
            errors.append("Books key does not match the pinned key")
        journal_raw, books_raw = _decode(bundle["journal_key"]), _decode(bundle["books_key"])
        if journal_raw == books_raw:
            errors.append("Books and journal require distinct keys")
        journal = Ed25519PublicKey.from_public_bytes(journal_raw)
        signer = Ed25519PublicKey.from_public_bytes(books_raw)
        checkpoint = bundle["checkpoint"]
        if not isinstance(checkpoint, dict) or not _valid(journal, "ap-checkpoint", checkpoint):
            errors.append("Invalid checkpoint signature")
        else:
            summary = {k: v for k, v in checkpoint.items() if k != "signature"}
            if _encode(summary) != _encode(_summary(bundle)):
                errors.append("Checkpoint does not match the journal and books")
        if not _valid(signer, "ap-books", {"checkpoint": checkpoint,
                                          "signature": bundle["books_signature"]}):
            errors.append("Invalid books signature")
        errors.extend(_chain_errors(events, journal))
        errors.extend(_reconcile(events, books))
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError, OverflowError) as exc:
        errors.append(f"Invalid AP export ({exc})")
    return {"ok": not errors, "errors": errors}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument("--journal-key", help="Trusted base64 journal public key")
    parser.add_argument("--books-key", help="Trusted base64 books public key")
    args = parser.parse_args()
    try:
        bundle = json.loads(args.file.read_bytes(), object_pairs_hook=_unique_object)
        report = verify_ap(bundle, args.journal_key, args.books_key)
        if report["ok"]:
            report.update(events=len(bundle["events"]), ledgers=len(bundle["books"]))
    except (OSError, ValueError, RecursionError) as exc:
        report = {"ok": False, "errors": [f"Could not read export ({exc})"]}
    report["keys_pinned"] = bool(args.journal_key and args.books_key)
    report["note"] = "The local demo signs both records on the same host."
    if not report["keys_pinned"]:
        report["note"] += " Supply both trusted public keys to authenticate the signers."
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
