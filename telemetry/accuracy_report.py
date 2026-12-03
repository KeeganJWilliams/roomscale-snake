"""Direction accuracy logs (objective O3) and a report that combines them.

Each test run writes telemetry/logs/accuracy_<participant>_<time>.csv, one
row per trial:

    trial, expected, got, result, response_ms, extra_turns, zone_key,
    t_recv_ns, discarded, seed, input

response_ms is prompt to recognized turn, so it includes the tester's
reaction time; it isn't system latency (see latency_report for that).
Discarded rows are tester mistakes (X) and don't count.

Combine one or more runs:

    python -m telemetry.accuracy_report "telemetry/logs/accuracy_*.csv"
"""

import argparse
import csv
import glob
import logging
import pathlib
import sys
import time
from collections import Counter

log = logging.getLogger(__name__)

DEFAULT_DIR = pathlib.Path(__file__).parent / "logs"
HEADER = ("trial", "expected", "got", "result", "response_ms", "extra_turns", "zone_key",
          "t_recv_ns", "discarded", "seed", "input")
TARGET = 0.90
MIN_TRANSITIONS = 120


def write_accuracy_log(test, participant="", input_name="", directory=None):
    """Write a test run. Returns the path, or None on failure (never raises)."""
    directory = pathlib.Path(directory or DEFAULT_DIR)
    who = f"{participant}_" if participant else ""
    path = directory / f"accuracy_{who}{time.strftime('%Y%m%d_%H%M%S')}.csv"
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with path.open("w", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(HEADER)
            for t in test.trials:
                writer.writerow([
                    t.number, t.expected.name, t.got.name if t.got else "", t.result,
                    f"{t.response_s * 1000:.0f}" if t.response_s is not None else "",
                    t.extra_turns, t.zone_key, t.t_recv_ns or "", int(t.discarded),
                    test.seed, input_name])
    except OSError:
        log.exception("could not write accuracy log %s", path)
        return None
    log.info("accuracy log -> %s", path)
    return path


def load(patterns):
    rows = []
    for pattern in patterns:
        matches = sorted(glob.glob(pattern))   # Windows shells don't expand *
        if not matches:
            print(f"No files match {pattern}", file=sys.stderr)
        for path in matches:
            with open(path, newline="") as handle:
                rows.extend(csv.DictReader(handle))
    return rows


def summarize(rows):
    counted = [r for r in rows if r["discarded"] != "1"]
    correct = sum(r["result"] == "correct" for r in counted)
    per_direction = {}
    for d in ("UP", "DOWN", "LEFT", "RIGHT"):
        mine = [r for r in counted if r["expected"] == d]
        if mine:
            per_direction[d] = (sum(r["result"] == "correct" for r in mine), len(mine))
    return {
        "trials": len(counted),
        "correct": correct,
        "accuracy": correct / len(counted) if counted else 0.0,
        "wrong": sum(r["result"] == "wrong" for r in counted),
        "missed": sum(r["result"] == "missed" for r in counted),
        "false_turns": sum(int(r["extra_turns"] or 0) for r in counted),
        "discarded": len(rows) - len(counted),
        "per_direction": per_direction,
        "mistakes": Counter((r["expected"], r["got"] or "none")
                            for r in counted if r["result"] != "correct"),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("files", nargs="+", help="accuracy CSV files (wildcards OK)")
    args = parser.parse_args(argv)

    rows = load(args.files)
    if not rows:
        print("No rows found.")
        return 1
    s = summarize(rows)
    print(f"{s['correct']}/{s['trials']} correct = {s['accuracy']:.1%}   "
          f"(wrong {s['wrong']}, missed {s['missed']}, false turns {s['false_turns']}, "
          f"discarded tester errors {s['discarded']})")
    for d, (ok, n) in s["per_direction"].items():
        print(f"  {d:<6} {ok}/{n} = {ok / n:.0%}")
    if s["mistakes"]:
        print("  mistakes: " + ", ".join(f"{e}->{g} x{n}"
                                         for (e, g), n in s["mistakes"].most_common()))
    enough = s["trials"] >= MIN_TRANSITIONS
    ok = enough and s["accuracy"] >= TARGET
    print(f"O3 target (>= {TARGET:.0%} over >= {MIN_TRANSITIONS} transitions): "
          f"{'PASS' if ok else 'FAIL'}"
          + ("" if enough else f" (only {s['trials']} transitions so far)"))
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
