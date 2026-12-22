#!/usr/bin/env python3
"""Decoder trace for FIC data: what the gateway reads from a recording.

    python tools/fic_inspect.py recording.fic            # 32 byte FIBs (welle-cli /fic, gateway FIC excerpt)
    python tools/fic_inspect.py fixture.jsonl            # replay timeline
    python tools/fic_inspect.py --hex 0f8f...            # one FIB as hex
    python tools/fic_inspect.py recording.fic --all      # every FIG 0/15, heartbeats included
    python tools/fic_inspect.py recording.fic --json     # machine readable

Prints the ensemble as derived from the FIC, every non-heartbeat FIG 0/15 with
its decoded fields (ETSI TS 104 089, annex E), the confirmed observations the
state machine would receive, and counters. This is the "decoder trace with
documented field mapping" asked for in the feasibility phase: run it on a
recording that contains an ASA test event and keep the output with the
recording.

Read-only; needs no SDR, no network and no database.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gateway"))

from dabgw.artifacts import FIB_RATE  # noqa: E402
from dabgw.ews_tracker import EwsTracker  # noqa: E402
from dabgw.fic.crc import FIB_LEN  # noqa: E402
from dabgw.fic.ews import STAGE_NAMES  # noqa: E402
from dabgw.fic.fib import FicDecoder  # noqa: E402


def load(path: str | None, hex_fib: str | None) -> list[tuple[float, bytes]]:
    if hex_fib:
        return [(0.0, bytes.fromhex(hex_fib))]
    data = Path(path).read_bytes()
    if path.endswith(".jsonl"):
        out = []
        for line in data.decode("utf-8").splitlines():
            if not line.strip():
                continue
            event = json.loads(line)
            if event.get("type") == "fib":
                out.append((float(event["t"]), bytes.fromhex(event["hex"])))
        return out
    if len(data) % FIB_LEN:
        print(f"warning: {len(data) % FIB_LEN} trailing bytes ignored", file=sys.stderr)
    return [(i / FIB_RATE, data[i * FIB_LEN : (i + 1) * FIB_LEN]) for i in range(len(data) // FIB_LEN)]


def describe(fig: dict) -> str:
    parts = [f"form={fig['form']}", f"C/N={fig['cn']}", f"OE={fig['oe']}", f"P/D={fig['pd']}"]
    if fig["subchid"] is not None:
        parts.append(f"SubChId={fig['subchid']}")
    if fig["eid"] is not None:
        parts.append(f"EId={fig['eid']}")
    if fig["sec"] is not None:
        parts.append(f"Sec={fig['sec']}")
    if fig["stage"] is not None:
        parts.append(f"Last={fig['last']} Stage={fig['stage']}({STAGE_NAMES[fig['stage']]}) IId={fig['iid']}")
    for lc in fig["location_codes"]:
        sub = f" sub-codes={lc['subcodes']}" if lc["subcodes"] else ""
        parts.append(f"LC[NFF={lc['nff']} Z{lc['zone']}:{lc['digits']}{sub} -> {' '.join(lc['codes'])}]")
    if fig["anomalies"]:
        parts.append(f"ANOMALIES={fig['anomalies']}")
    return "  ".join(parts)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("path", nargs="?")
    parser.add_argument("--hex", dest="hex_fib")
    parser.add_argument("--all", action="store_true", help="also list heartbeats")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--confirmations", type=int, default=2)
    args = parser.parse_args()
    if not args.path and not args.hex_fib:
        parser.error("give a file or --hex")

    fibs = load(args.path, args.hex_fib)
    decoder = FicDecoder()
    tracker = EwsTracker(args.confirmations)
    figs, observations, anomalies = [], [], []
    last_tick = 0.0
    for at, fib in fibs:
        result = decoder.feed(fib)
        anomalies.extend((at, a) for a in result.anomalies)
        for fig in result.ews:
            if args.all or fig.form != "heartbeat":
                figs.append((at, fig.to_json()))
            for obs in tracker.feed(fig, at):
                if obs.kind != "heartbeat":
                    observations.append((at, obs))
        if at - last_tick >= 0.5:
            last_tick = at
            for obs in tracker.tick(at):
                observations.append((at, obs))

    summary = {
        "fibs": len(fibs),
        "fib_crc_ok": decoder.fib_ok,
        "fib_crc_failed": decoder.fib_crc_failed,
        "fig0_15_rejected": decoder.fig015_rejected,
        "tracker": vars(tracker.stats),
        "ensemble": decoder.ensemble.to_json(),
        "journaline_services": [f"{s:04X}" for s in decoder.ensemble.journaline_services()],
    }
    if args.json:
        json.dump(
            {
                "summary": summary,
                "fig0_15": [{"t": t, **f} for t, f in figs],
                "observations": [
                    {"t": t, "kind": o.kind, "subchid": o.subchid, "other_eid": o.other_eid, "stage": o.stage,
                     "iid": o.iid, "area_complete": o.area_complete, "location_codes": list(o.location_codes)}
                    for t, o in observations
                ],
                "anomalies": [{"t": t, "text": a} for t, a in anomalies],
            },
            sys.stdout, ensure_ascii=False, indent=2,
        )  # fmt: skip
        print()
        return 0

    ens = summary["ensemble"]
    print(f"FIBs: {summary['fibs']}  CRC ok: {summary['fib_crc_ok']}  CRC failed: {summary['fib_crc_failed']}  "
          f"FIG 0/15 rejected: {summary['fig0_15_rejected']}")  # fmt: skip
    print(f"Ensemble: EId={ens['eid']} ECC={ens['ecc']} label={ens['label']!r} time={ens['time_utc']}")
    for service in ens["services"]:
        comps = ", ".join(
            f"audio SubCh {c['subchid']}" if c["tmid"] == 0 else f"packet SCId {c['scid']}" if c["tmid"] == 3
            else f"data SubCh {c['subchid']}" for c in service["components"]
        )  # fmt: skip
        print(f"  service {service['sid']} {service['label']!r}: {comps}{'  [Journaline]' if service['journaline'] else ''}")
    print(f"\nFIG 0/15 instances ({'all' if args.all else 'without heartbeats'}): {len(figs)}  "
          f"heartbeats: {tracker.stats.heartbeats}")  # fmt: skip
    previous = None
    for at, fig in figs:
        line = describe(fig)
        if line != previous:
            print(f"  {at:9.3f}s  {fig['raw']}  {line}")
            previous = line
    print(f"\nConfirmed observations (confirmations={args.confirmations}): {len(observations)}")
    previous = None
    for at, obs in observations:
        key = (obs.kind, obs.subchid, obs.other_eid, obs.stage, obs.iid, obs.location_codes, obs.area_complete)
        if key != previous:
            area = "whole ensemble" if not obs.location_codes else f"{len(obs.location_codes)} cells" + (
                "" if obs.area_complete else " (incomplete alert set)")
            where = f"EId {obs.other_eid:04X}" if obs.other_eid is not None else f"SubChId {obs.subchid}"
            stage = "" if obs.stage is None else f" stage={obs.stage}({STAGE_NAMES[obs.stage]}) IId={obs.iid} area={area}"
            print(f"  {at:9.3f}s  {obs.kind:<11} {where}{stage}")
            previous = key
    if anomalies:
        print(f"\nAnomalies: {len(anomalies)}")
        for at, text in anomalies[:50]:
            print(f"  {at:9.3f}s  {text}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
