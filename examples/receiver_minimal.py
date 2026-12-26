#!/usr/bin/env python3
"""A complete, small receiver for the events of the DAB+ Warning Gateway (API v1).

The gateway hands every received warning to *one* HTTP service. That service does not have
to be the Hessenbot: anything that offers the three endpoints below can take its place.
This file is such a service in about 150 lines - a starting point for your own, and a
reference for what "correct" means. It stores what it receives in SQLite and prints one
line per event; what to do with a warning is yours to add at the marked place.

    pip install jsonschema
    python examples/receiver_minimal.py --token <secret> --gateway-id mh-dab-01 --port 8443

Then point the gateway at it (interface -> Einstellungen -> "Hessenbot-Basis-URL", e.g.
http://host.docker.internal:8443, and the same secret as bot token), or check it first:

    python tools/check_bot_ingest.py --url http://127.0.0.1:8443 --token <secret> --gateway-id mh-dab-01

The contract is in contracts/ (OpenAPI and JSON Schema), the guide in docs/schnittstelle.md.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

SCHEMAS = Path(__file__).resolve().parents[1] / "contracts" / "schema"
ENVELOPE = "urn:meshhessen:dab-warning:v1:warning-envelope"
STATUS = "urn:meshhessen:dab-warning:v1:receiver-status"
MAX_BYTES = 262144  # the gateway never sends more (bot.max_request_bytes)
STAGES = ["Level 1 Start", "Level 1 Update", "Level 1 Repeat", "Level 1 Critical",
          "Level 2 Start", "Level 2 Update", "Level 2 Repeat", "Test"]  # fmt: skip


def load_validators() -> dict[str, Draft202012Validator]:
    schemas = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(SCHEMAS.glob("*.schema.json"))]
    registry = Registry().with_resources([(s["$id"], Resource.from_contents(s)) for s in schemas])
    return {s["$id"]: Draft202012Validator(s, registry=registry) for s in schemas}


class Store:
    """What was received, kept on disk: an acknowledgement promises exactly that."""

    def __init__(self, path: str) -> None:
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("CREATE TABLE IF NOT EXISTS events (event_id TEXT PRIMARY KEY, alert_id TEXT, revision INTEGER,"
                        " event_type TEXT, digest TEXT, payload TEXT)")  # fmt: skip

    def take(self, envelope: dict) -> tuple[int, dict]:
        """-> HTTP status and body. 201 new, 200 the same again, 409 something else under a known id."""
        event_id = envelope["event_id"]
        payload = json.dumps(envelope, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        ack = {"event_id": event_id, "status": "accepted", "stored": True}
        with self.lock:
            known = self.db.execute("SELECT digest FROM events WHERE event_id = ?", (event_id,)).fetchone()
            if known:
                if known[0] == digest:
                    return 200, {**ack, "duplicate": True}  # a retry after a lost answer: fine
                return 409, {"error": "event_id already stored with different content"}
            if envelope["event_type"] != "warning.enriched":
                # One revision of a warning has one event. A second, different one is a conflict.
                other = self.db.execute(
                    "SELECT 1 FROM events WHERE alert_id = ? AND revision = ? AND event_type != 'warning.enriched'",
                    (envelope["alert_id"], envelope["revision"]),
                ).fetchone()
                if other:
                    return 409, {"error": "revision already stored under another event_id"}
            self.db.execute("INSERT INTO events VALUES (?, ?, ?, ?, ?, ?)", (
                event_id, envelope["alert_id"], envelope["revision"], envelope["event_type"], digest, payload))  # fmt: skip
        return 201, {**ack, "duplicate": False}


def describe(envelope: dict) -> str:
    source, warning = envelope["source"], envelope["warning"]
    stage = STAGES[source["stage_raw"]] if source.get("stage_raw") is not None else "Stufe unbekannt"
    area = warning["area"]
    where = "gesamtes Sendegebiet" if area["scope"] == "ensemble" else f"{len(area['location_codes'])} Standortcodes"
    text = (warning["original_text"] or "kein Text").replace("\n", " ")[:80]
    if envelope["event_type"] == "warning.enriched":
        # A suggestion for the radio: one message (summary) or several (parts, in sending order).
        result = envelope["processor"]
        messages = result.get("parts") or ([result["summary"]] if result.get("summary") else [])
        state = "unvollständig" if result.get("incomplete") else "vollständig"
        text = f"Kurztext, {len(messages)} Nachricht(en), {state}: " + " || ".join(messages)[:160]
    return (f"{envelope['observed_at']} [{envelope['mode']}] {envelope['event_type']} rev {envelope['revision']}"
            f" | {stage}, {warning['test_status']} | {where} | {text}")  # fmt: skip


class Handler(BaseHTTPRequestHandler):
    token = gateway_id = ""
    store: Store
    validators: dict[str, Draft202012Validator]

    def reply(self, status: int, body: dict | None = None) -> None:
        raw = json.dumps(body or {}).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def authorised(self) -> bool:
        header = self.headers.get("Authorization", "")
        given = header[7:].strip() if header.lower().startswith("bearer ") else ""
        return bool(given) and hmac.compare_digest(given.encode(), self.token.encode())

    def body(self, schema_id: str) -> dict | None:
        """The request body, checked. Answers the request itself when something is wrong."""
        length = int(self.headers.get("Content-Length") or 0)
        if length > 16 * MAX_BYTES:
            self.close_connection = True  # absurd: answer and hang up without reading it
            self.reply(413, {"error": "request too large"})
            return None
        raw = self.rfile.read(length) if length > 0 else b""  # read it all, so the answer arrives cleanly
        if not self.authorised():
            self.reply(401, {"error": "unauthorized"})
        elif length > MAX_BYTES:
            self.reply(413, {"error": "request too large"})
        else:
            try:
                data = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                self.reply(400, {"error": "body is not UTF-8 JSON"})
                return None
            errors = [f"{'/'.join(map(str, e.absolute_path))}: {e.message[:200]}" for e in self.validators[schema_id].iter_errors(data)]
            if errors:
                self.reply(422, {"error": "schema violation", "details": errors[:10]})
            elif data["gateway_id"] != self.gateway_id:
                self.reply(403, {"error": "gateway_id does not match the token"})
            else:
                return data
        return None

    def do_POST(self) -> None:  # noqa: N802 - name given by http.server
        if self.path == "/api/v1/warnings/ingest":
            envelope = self.body(ENVELOPE)
            if envelope is None:
                return
            status, answer = self.store.take(envelope)
            if status == 201:
                print(describe(envelope), flush=True)
                # ---------------------------------------------------------------------------
                # Your own handling goes here - after the event is stored, never instead of it.
                # Three rules the contract insists on:
                #   * mode "replay" or "simulation" is test data. Never act on it as if it were real.
                #   * "warning.transmission_ended" means the broadcast stopped. It is not an all-clear.
                #   * null means "not received", "unknown" means exactly that. Neither means "no".
                # ---------------------------------------------------------------------------
            self.reply(status, answer)
        elif self.path == "/api/v1/warnings/receivers/status":
            if self.body(STATUS) is not None:  # state of the receiver, once a minute; nothing to store
                self.reply(200, {"status": "ok"})
        else:
            self.reply(404, {"error": "unknown path"})

    def do_GET(self) -> None:  # noqa: N802
        if self.path != "/api/v1/warnings/health":
            self.reply(404, {"error": "unknown path"})
        elif not self.authorised():
            self.reply(401, {"error": "unauthorized"})
        else:
            self.reply(200, {"status": "ok", "api": "v1"})

    def log_message(self, *_args) -> None:  # one line per event is printed above; no access log
        pass


def main() -> None:
    parser = argparse.ArgumentParser(description="Minimal receiver for the DAB+ Warning Gateway (API v1)")
    parser.add_argument("--token", required=True, help="shared secret; the gateway sends it as bearer token")
    parser.add_argument("--gateway-id", required=True, help="the gateway this token belongs to")
    parser.add_argument("--port", type=int, default=8443)
    parser.add_argument("--bind", default="0.0.0.0", help="0.0.0.0 so that a gateway in a container can reach it")
    parser.add_argument("--db", default="received.sqlite")
    args = parser.parse_args()
    Handler.token, Handler.gateway_id = args.token, args.gateway_id
    Handler.store, Handler.validators = Store(args.db), load_validators()
    print(f"receiver for gateway {args.gateway_id} on {args.bind}:{args.port}, storing in {args.db}", flush=True)
    ThreadingHTTPServer((args.bind, args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
