#!/usr/bin/env python3
"""Conformance check for a Hessenbot ingest (API v1) - run it against your bot.

    python tools/check_bot_ingest.py --url http://127.0.0.1:8443 --token <token> --gateway-id <id>
    python tools/check_bot_ingest.py --url https://hessenbot.lan:8443 --ca-file local-ca.pem ...

It behaves like the gateway: it sends the shared fixtures (contracts/fixtures/envelopes)
to ``POST /api/v1/warnings/ingest`` and checks every answer the gateway relies on -
acknowledgement, duplicate, conflict, authentication, schema errors, size limit, order,
parallel delivery - plus the receiver status and health endpoints.

Everything it sends carries ``mode = replay`` and is synthetic test data: a correct bot
stores it and never transmits it. Event and alert ids are freshly generated on every run
(use ``--exact`` to send the fixtures unchanged), so the check can be repeated against the
same bot database.

Standard library only; needs nothing from the gateway but the ``contracts`` directory.
Exit code 0: all required checks passed. 1: at least one failed.
"""

from __future__ import annotations

import argparse
import copy
import json
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INGEST = "/api/v1/warnings/ingest"
STATUS = "/api/v1/warnings/receivers/status"
HEALTH = "/api/v1/warnings/health"
ACK_TARGET_S = 2.0  # target of the Hessenbot order
GATEWAY_TIMEOUT_S = 10.0  # after this the gateway gives up on the request and retries

# A result of two radio messages (processor interface 1.1): a receiver that does not know
# "parts" has to accept the event all the same - unknown fields are ignored.
PROCESSOR = {
    "schema_version": "1.1", "job_id": "", "input_revision": 1, "input_sha256": "", "status": "candidate",
    "method": "extractive_rules", "processor_id": "conformance-check", "processor_version": "1",
    "model_id": None, "model_version": None, "ruleset_version": "1", "summary": "Testkandidat.",
    "summary_utf8_bytes": 14, "parts": ["Testkandidat.", "Zweite Nachricht."], "parts_needed": 2,
    "language": "de-DE", "incomplete": False, "critical_omissions": [],
    "evidence_spans": [], "diagnostics": {"runtime_ms": 1, "confidence": None, "notes": []},
}  # fmt: skip


class Client:
    def __init__(self, base: str, token: str, ca_file: str | None, timeout: float) -> None:
        self.base, self.token, self.timeout = base.rstrip("/"), token, timeout
        self.context = ssl.create_default_context(cafile=ca_file) if base.startswith("https") else None

    def call(self, method: str, path: str, body: bytes | None = None, token: str | None | bool = True):
        """-> (status or None, parsed body or text, seconds, headers)"""
        headers = {"Content-Type": "application/json"}
        if token is True:
            headers["Authorization"] = f"Bearer {self.token}"
        elif token:
            headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(self.base + path, data=body, method=method, headers=headers)
        started = time.monotonic()
        try:
            with urllib.request.urlopen(request, timeout=self.timeout, context=self.context) as response:
                raw, status, response_headers = response.read(), response.status, dict(response.headers)
        except urllib.error.HTTPError as error:
            status, response_headers = error.code, dict(error.headers)
            try:
                raw = error.read()
            except OSError:  # answered and hung up without reading our request to the end
                raw = b""
        except (urllib.error.URLError, OSError, TimeoutError) as error:
            return None, f"{type(error).__name__}: {error}", time.monotonic() - started, {}
        try:
            parsed = json.loads(raw.decode("utf-8")) if raw else None
        except ValueError:
            parsed = raw[:200].decode("utf-8", "replace")
        return status, parsed, time.monotonic() - started, response_headers

    def post(self, path: str, obj, token: str | None | bool = True):
        body = obj if isinstance(obj, bytes) else json.dumps(obj, ensure_ascii=False).encode("utf-8")
        return self.call("POST", path, body, token)


class Report:
    def __init__(self) -> None:
        self.failed = 0
        self.passed = 0
        self.slowest = 0.0

    def line(self, level: str, name: str, detail: str = "") -> None:
        print(f"{level:<5} {name}{' - ' + detail if detail else ''}")

    def check(self, name: str, ok: bool, detail: str = "") -> bool:
        if ok:
            self.passed += 1
            self.line("PASS", name)
        else:
            self.failed += 1
            self.line("FAIL", name, detail)
        return ok

    def status(self, name: str, got, expected: tuple[int, ...], body=None) -> bool:
        return self.check(name, got in expected, f"expected HTTP {' or '.join(map(str, expected))}, got {got} {body!r}"[:300])


def ack_problem(body, event_id: str, duplicate: bool) -> str | None:
    if not isinstance(body, dict):
        return "body is not a JSON object"
    if body.get("event_id") != event_id:
        return f"event_id is {body.get('event_id')!r}"
    if body.get("status") != "accepted":
        return f"status is {body.get('status')!r}, the gateway accepts only 'accepted'"
    if body.get("stored") is not True:
        return f"stored is {body.get('stored')!r}, must be true (acknowledge only after the commit)"
    if body.get("duplicate") is not duplicate:
        return f"duplicate is {body.get('duplicate')!r}, expected {duplicate}"
    return None


def load_fixtures(gateway_id: str, exact: bool) -> dict[str, list[dict]]:
    """Fixture name -> envelopes, bound to ``gateway_id`` and (unless exact) with fresh ids."""
    out: dict[str, list[dict]] = {}
    ids: dict[str, str] = {}
    for path in sorted((ROOT / "contracts" / "fixtures" / "envelopes").glob("*.json")):
        envelopes = json.loads(path.read_text(encoding="utf-8"))
        for envelope in envelopes:
            old_gateway = envelope["gateway_id"]
            envelope["gateway_id"] = gateway_id
            for key in ("event_id", "alert_id"):
                if not exact:
                    envelope[key] = ids.setdefault(envelope[key], str(uuid.uuid4()))
            evidence = envelope.get("evidence") or {}
            if evidence.get("raw_ref"):
                evidence["raw_ref"] = f"gw:{gateway_id}:alert:{envelope['alert_id']}"
            assert old_gateway  # fixtures always carry one
        out[path.stem] = envelopes
    if not out:
        raise SystemExit("no fixtures found under contracts/fixtures/envelopes")
    return out


def run(client: Client, gateway_id: str, exact: bool, limit_bytes: int) -> Report:
    report = Report()
    fixtures = load_fixtures(gateway_id, exact)
    sample = next(e for envs in fixtures.values() for e in envs)

    print("== reachability and authentication")
    status, body, _, _ = client.call("GET", HEALTH)
    if status is None:
        report.check("bot reachable", False, str(body))
        return report
    if status == 404:
        report.line("WARN", "GET health", "404: the gateway's 'test connection' button needs this endpoint")
    else:
        report.status("GET health with token -> 200", status, (200,), body)
        report.status("GET health without token -> 401", client.call("GET", HEALTH, token=None)[0], (401,))
    fresh = copy.deepcopy(sample)
    fresh["event_id"], fresh["alert_id"] = str(uuid.uuid4()), str(uuid.uuid4())
    report.status("ingest without token -> 401", client.post(INGEST, fresh, token=None)[0], (401,))
    report.status("ingest with unknown token -> 401", client.post(INGEST, fresh, token="wrong-" + uuid.uuid4().hex)[0], (401,))
    foreign = copy.deepcopy(fresh)
    foreign["gateway_id"] = "not-" + gateway_id[:50]
    status, body, _, _ = client.post(INGEST, foreign)
    report.status("gateway_id that does not belong to the token -> 403", status, (403,), body)

    print("== malformed input (must end in the gateway's dead letter, not in a retry loop)")
    report.status("invalid JSON -> 400", client.post(INGEST, b"{not json")[0], (400,))
    broken = copy.deepcopy(fresh)
    broken["warning"]["test_status"] = "maybe"
    status, body, _, _ = client.post(INGEST, broken)
    report.status("schema violation (unknown enum value) -> 422", status, (422, 400), body)
    missing = copy.deepcopy(fresh)
    del missing["warning"]["area"]
    report.status("missing mandatory field -> 422", client.post(INGEST, missing)[0], (422, 400))
    commanding = copy.deepcopy(fresh)
    commanding["event_type"] = "warning.send_now"
    report.status("unknown event_type -> 422", client.post(INGEST, commanding)[0], (422, 400))
    big = copy.deepcopy(fresh)
    big["evidence"] = {"notes": ["x" * 400] * 40, "padding": "x" * (limit_bytes + 1024)}
    status, body, _, _ = client.post(INGEST, big)
    if status == 413:
        report.check(f"request above {limit_bytes} bytes -> 413", True)
    else:
        report.line("WARN", f"request above {limit_bytes} bytes", f"got HTTP {status}; expected 413 at the agreed limit")
    report.check("nothing of the above was stored", client.post(INGEST, fresh)[0] == 201,
                 "the valid envelope with the same ids was not accepted as new afterwards")  # fmt: skip

    print("== fixtures: new events, in order")
    for name, envelopes in fixtures.items():
        for envelope in envelopes:
            status, body, seconds, _ = client.post(INGEST, envelope)
            report.slowest = max(report.slowest, seconds)
            label = f"{name} rev {envelope['revision']} {envelope['event_type']}"
            if report.status(f"{label} -> 201", status, (201,), body):
                problem = ack_problem(body, envelope["event_id"], False)
                report.check(f"{label}: acknowledgement", problem is None, problem or "")

    print("== idempotency and conflicts")
    for envelope in next(iter(fixtures.values())):
        status, body, _, _ = client.post(INGEST, envelope)
        if report.status(f"repeat of rev {envelope['revision']} (same event_id, same content) -> 200", status, (200,), body):
            problem = ack_problem(body, envelope["event_id"], True)
            report.check(f"repeat of rev {envelope['revision']}: duplicate acknowledgement", problem is None, problem or "")
    changed = copy.deepcopy(sample)
    changed["warning"]["headline"] = "geänderter Inhalt"
    report.status("same event_id, different content -> 409", client.post(INGEST, changed)[0], (409,))
    other_event = copy.deepcopy(changed)
    other_event["event_id"] = str(uuid.uuid4())
    report.status("same revision under another event_id -> 409", client.post(INGEST, other_event)[0], (409,))
    report.status("the stored original is still acknowledged as duplicate", client.post(INGEST, sample)[0], (200,))

    print("== order and parallel delivery")
    late = copy.deepcopy(sample)
    late.update(alert_id=str(uuid.uuid4()), event_id=str(uuid.uuid4()), revision=2, event_type="warning.updated")
    early = copy.deepcopy(late)
    early.update(event_id=str(uuid.uuid4()), revision=1, event_type="warning.observed")
    report.status("revision 2 first -> 201", client.post(INGEST, late)[0], (201,))
    report.status("late revision 1 -> 201 (history, no rollback)", client.post(INGEST, early)[0], (201,))
    results: list = []

    def one(index: int) -> None:
        envelope = copy.deepcopy(sample)
        envelope.update(alert_id=str(uuid.uuid4()), event_id=str(uuid.uuid4()))
        results.append(client.post(INGEST, envelope)[0])

    threads = [threading.Thread(target=one, args=(i,)) for i in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    report.check("four warning instances delivered in parallel -> 4 x 201", results == [201] * 4, f"got {results}")

    print("== enrichment (AUX result for an existing revision)")
    with_text = next((e for envs in fixtures.values() for e in reversed(envs) if e["warning"]["original_text"]), None)
    if with_text is not None:
        import hashlib

        digest = hashlib.sha256(with_text["warning"]["original_text"].encode("utf-8")).hexdigest()
        enriched = {k: with_text[k] for k in ("schema_version", "gateway_id", "mode", "observed_at", "time_quality",
                                              "alert_id", "revision", "source", "warning")}  # fmt: skip
        enriched.update(
            event_id=str(uuid.uuid4()), event_type="warning.enriched", reception=None,
            processor=dict(PROCESSOR, job_id=str(uuid.uuid4()), input_revision=with_text["revision"], input_sha256=digest),
            evidence={"original_text_sha256": digest, "notes": []},
        )  # fmt: skip
        status, body, _, _ = client.post(INGEST, enriched)
        report.status("warning.enriched for a stored revision -> 201", status, (201,), body)
        orphan = copy.deepcopy(enriched)
        orphan.update(event_id=str(uuid.uuid4()), alert_id=str(uuid.uuid4()))
        status, body, _, _ = client.post(INGEST, orphan)
        report.line("PASS" if status == 201 else "INFO", "warning.enriched before its original",
                    f"HTTP {status} (201 = parked; rejecting is allowed, the result must never be sent)")  # fmt: skip

    print("== receiver status (never a warning)")
    report_body = {
        "schema_version": "1.0", "gateway_id": gateway_id, "mode": "replay",
        "observed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "time_quality": "uncertain", "sequence": 1,
        "boot_id": str(uuid.uuid4()), "receiver_state": "receiving", "channel": "5C", "rf_locked": True,
        "snr_db": 18.5, "last_valid_fib_at": None, "last_asa_signal_at": None, "asa_state": "monitoring",
        "outbox_pending": 0, "software_version": "conformance-check",
    }  # fmt: skip
    status, body, _, _ = client.post(STATUS, report_body)
    report.status("receiver status -> 2xx", status, (200, 201, 202, 204), body)
    report.status("receiver status without token -> 401", client.post(STATUS, report_body, token=None)[0], (401,))
    report.status("receiver status with unknown receiver_state -> 422",
                  client.post(STATUS, dict(report_body, receiver_state="fine"))[0], (422, 400))  # fmt: skip

    print("== timing")
    if report.slowest > GATEWAY_TIMEOUT_S:
        report.check("acknowledgement time", False, f"slowest {report.slowest:.1f} s - the gateway times out after {GATEWAY_TIMEOUT_S:.0f} s")
    elif report.slowest > ACK_TARGET_S:
        report.line("WARN", "acknowledgement time", f"slowest {report.slowest:.2f} s, target is {ACK_TARGET_S:.0f} s")
    else:
        report.check(f"slowest acknowledgement {report.slowest * 1000:.0f} ms (target {ACK_TARGET_S:.0f} s)", True)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", required=True, help="base URL of the bot, e.g. http://127.0.0.1:8443")
    parser.add_argument("--token", required=True, help="bearer token provisioned for the gateway")
    parser.add_argument("--gateway-id", required=True, help="gateway_id the token is bound to")
    parser.add_argument("--ca-file", help="CA certificate for https with a local CA")
    parser.add_argument("--exact", action="store_true", help="send the fixtures with their published ids")
    parser.add_argument("--limit-bytes", type=int, default=262144, help="agreed request size limit")
    parser.add_argument("--timeout", type=float, default=15.0)
    args = parser.parse_args()
    report = run(Client(args.url, args.token, args.ca_file, args.timeout), args.gateway_id, args.exact, args.limit_bytes)
    print(f"\n{report.passed} passed, {report.failed} failed")
    return 1 if report.failed else 0


if __name__ == "__main__":
    sys.exit(main())
