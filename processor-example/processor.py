#!/usr/bin/env python3
"""AUX reference processor without any AI (contract section 6).

Two methods, selected with ``PROCESSOR_METHOD``:

``extractive_rules`` (default)
    Splits the original text into sentences and keeps whole sentences only, in
    their original order and wording. Sentences that carry a hazard, an area,
    an instruction, a prohibition, a condition, an exception, a time or a test
    marking are *critical* and are never dropped. If the critical sentences do
    not fit the byte budget the result is ``over_budget`` and says what is
    missing - nothing is cut silently and nothing is rephrased.

``passthrough``
    Returns ``no_summary``. Exercises the whole data path without producing a
    candidate.

The service is a plain data processor: standard library only, no outgoing
connections, no credentials, no state. The warning text is untrusted input; it
is only ever matched against fixed patterns, never executed or interpreted.

This is a reference for the interface, not an approved method. Whether a rule
set may be used automatically is decided by the operator of the bot after
their own tests.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

PROCESSOR_ID = "meshhessen-extractor"
PROCESSOR_VERSION = "0.1.0"
RULESET_VERSION = "0.1.0"
SCHEMA_VERSION = "1.0"
MAX_BODY_BYTES = 512 * 1024
MAX_TEXT_CHARS = 20000

RULE_JOIN = "R001_join_sentences_with_single_space"
RULE_DROP_UNLABELLED = "R002_drop_sentence_without_critical_label"
RULE_DROP_BOILERPLATE = "R003_drop_generic_reference_to_further_information"

_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_FLAGS = re.IGNORECASE | re.UNICODE

# Order matters: the first matching label names the evidence span.
LABEL_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("TEST", re.compile(r"\b(probewarnung|probealarm|testwarnung|testalarm|testmeldung|warntag|übung|uebung)\b", _FLAGS)),
    ("PROHIBITION", re.compile(
        r"\b(nicht|kein|keine|keinen|keinem|keiner|keines|niemals|nie|verboten|untersagt|unterlassen|vermeiden)\b",
        _FLAGS)),
    ("EXCEPTION", re.compile(r"\b(außer|ausser|ausgenommen|es sei denn|mit ausnahme)\b", _FLAGS)),
    ("CONDITION", re.compile(r"\b(wenn|falls|sofern|solange|sobald|nur bei|im falle)\b", _FLAGS)),
    ("HAZARD", re.compile(
        r"(brand|feuer|rauch|explosion|hochwasser|überschwemm|ueberschwemm|sturm|unwetter|orkan|gewitter|starkregen"
        r"|gefahr|gas|chemi|bombe|kampfmittel|blindgänger|blindgaenger|stromausfall|trinkwasser|verunreinig"
        r"|erdbeben|erdrutsch|amok|anschlag|schadstoff|gift|radioaktiv|evakuier|warnung|lebensgefahr)", _FLAGS)),
    ("ACTION", re.compile(
        r"(\b\w+(en|ern|eln)\s+sie\b|\bmeiden\b|\bschließen\b|\bschliessen\b|geschlossen halten|\bumfahren\b"
        r"|\babkochen\b|\bverlassen\b|\baufsuchen\b)", _FLAGS)),
    ("TIME", re.compile(
        r"(\b\d{1,2}[:.]\d{2}\s*uhr\b|\b\d{1,2}\s*uhr\b|\bbis auf weiteres\b|\bab sofort\b|\bheute\b|\bmorgen\b"
        r"|\b\d{1,2}\.\d{1,2}\.(\d{2,4})?|\bstunden\b|\bminuten\b)", _FLAGS)),
    ("AREA", re.compile(
        r"(\b(?:[Ii]n|[Ii]m|[Bb]ei|[Uu]m|[Ff]ür|[Ff]uer|[Zz]wischen)\s+[A-ZÄÖÜ][\wäöüß.-]+"
        r"|(?i:stadtteil|ortsteil|landkreis|\bkreis\b|gemeinde|stadtgebiet|\bbereich\b|umkreis|straße|strasse"
        r"|\bgebiet\b|\bregion\b))", re.UNICODE)),
    ("UNCERTAINTY", re.compile(
        r"\b(möglicherweise|moeglicherweise|vermutlich|voraussichtlich|eventuell|könnte|koennte|unklar"
        r"|noch nicht bekannt)\b", _FLAGS)),
]  # fmt: skip
CRITICAL = {"TEST", "PROHIBITION", "EXCEPTION", "CONDITION", "HAZARD", "ACTION", "TIME", "AREA", "UNCERTAINTY"}

# Sentences that only point to further information may be dropped although they
# look like an instruction. Deliberately narrow.
BOILERPLATE = re.compile(
    r"^(weitere informationen\b.*|informieren sie sich (in den medien|im rundfunk|über die medien|im internet)\b.*"
    r"|achten sie auf (weitere )?(durchsagen|meldungen|informationen)\b.*"
    r"|wir informieren sie,? (wenn|sobald) die gefahr vorüber ist\.?)$",
    _FLAGS,
)

_ABBREVIATIONS = (
    "z. b.", "z.b.", "bzw.", "ca.", "nr.", "u. a.", "u.a.", "d. h.", "d.h.", "ggf.", "str.", "tel.", "evtl.",
    "inkl.", "usw.", "etc.", "dr.", "st.", "o. ä.", "o.ä.", "s. o.", "s.o.", "i. d. r.", "bspw.", "vgl.",
)  # fmt: skip


def utf8_len(text: str) -> int:
    return len(text.encode("utf-8"))


def split_sentences(text: str) -> list[tuple[int, int]]:
    """Sentence spans as code point indices [start, end), whitespace trimmed."""
    spans: list[tuple[int, int]] = []
    start = 0
    n = len(text)
    i = 0

    def close(end: int) -> None:
        nonlocal start
        s, e = start, end
        while s < e and text[s].isspace():
            s += 1
        while e > s and text[e - 1].isspace():
            e -= 1
        if e > s:
            spans.append((s, e))
        start = end

    while i < n:
        ch = text[i]
        if ch in "\r\n":
            close(i)
            start = i + 1
        elif ch in ".!?":
            j = i + 1
            while j < n and text[j] in ".!?\"'”“)»":
                j += 1
            at_end = j >= n
            boundary = at_end or text[j].isspace()
            if boundary and ch == ".":
                head = text[start:j].lower()
                before = text[start:i]
                last_word = re.search(r"(\S+)$", before)
                token = last_word.group(1) if last_word else ""
                if any(head.endswith(abbr) for abbr in _ABBREVIATIONS):
                    boundary = False  # abbreviation
                elif token.isdigit() and not at_end:
                    # Ordinal or date ("am 22. Dezember", "im 3. Stock"). German nouns are
                    # capitalised, so the next word cannot tell. Not splitting is the safe
                    # direction: two sentences then travel together, nothing is cut apart.
                    boundary = False
                elif len(token) == 1 and token.isalpha() and not at_end:
                    boundary = False  # initial
            if boundary:
                close(j)
                i = j
                continue
        i += 1
    close(n)
    return spans


def labels_for(sentence: str) -> list[str]:
    return [label for label, pattern in LABEL_PATTERNS if pattern.search(sentence)]


def _base(request: dict[str, Any], method: str) -> dict[str, Any]:
    alert = request.get("alert") if isinstance(request.get("alert"), dict) else {}
    return {
        "schema_version": SCHEMA_VERSION,
        "job_id": request.get("job_id"),
        "input_revision": alert.get("revision"),
        "input_sha256": request.get("input_sha256"),
        "status": "error",
        "method": method,
        "processor_id": PROCESSOR_ID,
        "processor_version": PROCESSOR_VERSION,
        "model_id": None,
        "model_version": None,
        "ruleset_version": RULESET_VERSION if method == "extractive_rules" else None,
        "applied_rules": [],
        "summary": None,
        "summary_utf8_bytes": 0,
        "language": None,
        "incomplete": False,
        "critical_omissions": [],
        "evidence_spans": [],
        "diagnostics": {"runtime_ms": 0, "confidence": None, "notes": []},
    }


class BadRequest(ValueError):
    pass


def _check_request(request: Any) -> tuple[str, dict[str, Any]]:
    if not isinstance(request, dict):
        raise BadRequest("request body must be a JSON object")
    if not isinstance(request.get("job_id"), str) or not _UUID.match(request["job_id"]):
        raise BadRequest("job_id must be a UUID")
    alert = request.get("alert")
    if not isinstance(alert, dict) or not isinstance(alert.get("revision"), int):
        raise BadRequest("alert with an integer revision is required")
    warning = alert.get("warning")
    if not isinstance(warning, dict):
        raise BadRequest("alert.warning is required")
    constraints = request.get("constraints")
    if not isinstance(constraints, dict):
        raise BadRequest("constraints are required")
    for key in ("max_utf8_bytes", "reserved_utf8_bytes"):
        if not isinstance(constraints.get(key), int) or isinstance(constraints.get(key), bool) or constraints[key] < 0:
            raise BadRequest(f"constraints.{key} must be a non-negative integer")
    if not isinstance(request.get("input_sha256"), str):
        raise BadRequest("input_sha256 is required")
    text = warning.get("original_text")
    if text is not None and not isinstance(text, str):
        raise BadRequest("original_text must be a string or null")
    return text or "", constraints


def process(request: Any, method: str = "extractive_rules") -> dict[str, Any]:
    """Pure function: request object in, response object out."""
    started = time.perf_counter()
    text, constraints = _check_request(request)
    result = _base(request, method)
    notes: list[str] = result["diagnostics"]["notes"]

    def done(status: str) -> dict[str, Any]:
        result["status"] = status
        summary = result["summary"]
        result["summary_utf8_bytes"] = utf8_len(summary) if summary is not None else 0
        result["diagnostics"]["runtime_ms"] = round((time.perf_counter() - started) * 1000, 2)
        return result

    if hashlib.sha256(text.encode("utf-8")).hexdigest() != request["input_sha256"]:
        notes.append("input_sha256 does not match alert.warning.original_text")
        return done("error")
    if not text.strip():
        notes.append("no original text: signal only")
        return done("unsupported")
    if len(text) > MAX_TEXT_CHARS:
        notes.append("text longer than this processor accepts")
        return done("unsupported")
    if method == "passthrough":
        notes.append("passthrough: no summary is produced")
        return done("no_summary")

    language = constraints.get("language")
    if isinstance(language, str) and not language.lower().startswith("de"):
        notes.append(f"rule set {RULESET_VERSION} only covers German, requested {language}")
        return done("unsupported")
    result["language"] = language if isinstance(language, str) else None

    budget = constraints["max_utf8_bytes"] - constraints["reserved_utf8_bytes"]
    if budget <= 0:
        notes.append("no byte budget left after the reserve")
        return done("over_budget")

    sentences = []
    for start, end in split_sentences(text):
        sentence = text[start:end]
        labels = labels_for(sentence)
        boilerplate = bool(BOILERPLATE.match(sentence))
        sentences.append(
            {
                "start": start, "end": end, "text": sentence, "labels": labels,
                "critical": bool(CRITICAL.intersection(labels)) and not boilerplate,
                "boilerplate": boilerplate,
            }
        )  # fmt: skip
    if not sentences:
        return done("unsupported")

    def assemble(chosen: list[dict[str, Any]]) -> str:
        return " ".join(s["text"] for s in chosen)

    def spans(chosen: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {"start": s["start"], "end": s["end"], "label": (s["labels"][0] if s["labels"] else "CONTEXT")}
            for s in chosen
        ]

    rules = [RULE_JOIN] if len(sentences) > 1 else []
    everything = assemble(sentences)
    if utf8_len(everything) <= budget:
        result.update(summary=everything, evidence_spans=spans(sentences), applied_rules=rules)
        return done("candidate")

    critical = [s for s in sentences if s["critical"]]
    dropped = [s for s in sentences if not s["critical"]]
    if dropped:
        if any(s["boilerplate"] for s in dropped):
            rules.append(RULE_DROP_BOILERPLATE)
        if any(not s["boilerplate"] for s in dropped):
            rules.append(RULE_DROP_UNLABELLED)
        notes.append("dropped non-critical sentences: " + ", ".join(f"[{s['start']},{s['end']})" for s in dropped))
    if critical and utf8_len(assemble(critical)) <= budget:
        result.update(summary=assemble(critical), evidence_spans=spans(critical), applied_rules=rules)
        return done("candidate")

    # The mandatory content does not fit. Say so; offer the leading part that does fit,
    # clearly marked as incomplete. Whether a partial message is acceptable is not decided here.
    kept: list[dict[str, Any]] = []
    for sentence in critical:
        if utf8_len(assemble(kept + [sentence])) > budget:
            break
        kept.append(sentence)
    omitted = [s for s in critical if s not in kept]
    result.update(
        summary=assemble(kept) if kept else None,
        evidence_spans=spans(kept),
        applied_rules=rules,
        incomplete=True,
        critical_omissions=[f"{'+'.join(s['labels'])}@[{s['start']},{s['end']})" for s in omitted],
    )
    notes.append(f"critical content needs {utf8_len(assemble(critical))} bytes, budget is {budget}")
    return done("over_budget")


# --------------------------------------------------------------------------- HTTP


class Handler(BaseHTTPRequestHandler):
    server_version = f"{PROCESSOR_ID}/{PROCESSOR_VERSION}"
    protocol_version = "HTTP/1.1"
    method = "extractive_rules"

    def _send(self, status: int, body: dict[str, Any]) -> None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/healthz":
            self._send(200, {"status": "ok", "processor_id": PROCESSOR_ID, "processor_version": PROCESSOR_VERSION,
                             "method": self.method, "ruleset_version": RULESET_VERSION})  # fmt: skip
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/api/v1/process":
            self._send(404, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self._send(411, {"error": "Content-Length required"})
            return
        if length < 0 or length > MAX_BODY_BYTES:
            self._send(413, {"error": "request too large"})
            return
        try:
            request = json.loads(self.rfile.read(length).decode("utf-8"))
            self._send(200, process(request, self.method))
        except (UnicodeDecodeError, ValueError) as exc:
            self._send(400, {"error": str(exc)[:200]})
        except Exception:  # noqa: BLE001 - never leak details of untrusted input handling
            self._send(500, {"error": "internal error"})

    def log_message(self, fmt: str, *args: Any) -> None:
        # No request bodies and no warning texts in the log.
        sys.stderr.write("%s %s\n" % (self.log_date_time_string(), fmt % args))


def main() -> None:
    port = int(os.environ.get("PROCESSOR_PORT", "8080"))
    Handler.method = os.environ.get("PROCESSOR_METHOD", "extractive_rules")
    if Handler.method not in ("extractive_rules", "passthrough"):
        raise SystemExit(f"unknown PROCESSOR_METHOD {Handler.method!r}")
    Handler.timeout = 15  # seconds per socket operation
    server = ThreadingHTTPServer((os.environ.get("PROCESSOR_BIND", "0.0.0.0"), port), Handler)
    server.daemon_threads = True
    sys.stderr.write(f"{PROCESSOR_ID} {PROCESSOR_VERSION} method={Handler.method} listening on :{port}\n")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
