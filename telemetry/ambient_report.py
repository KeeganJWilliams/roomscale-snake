"""Summarize ambient logs against the O3 targets.

    python -m telemetry.ambient_report telemetry/logs/ambient_*.csv

For each output class (sound, display): triggers, success rate, and
event-to-output latency (median, p95). Targets: >= 100 triggers,
>= 95% successful, p95 <= 750 ms.
"""

import argparse
import statistics
import sys

from telemetry.latency_report import load, percentile

MIN_TRIGGERS = 100
MIN_SUCCESS = 0.95
TARGET_P95_MS = 750.0


def summarize(rows):
    """{output: dict(n, ok, success, median, p95, by_cue, failures)}."""
    out = {}
    for output in sorted({r["output"] for r in rows}):
        mine = [r for r in rows if r["output"] == output and r["outcome"] != "unfinished"]
        ok = [r for r in mine if r["outcome"] == "ok"]
        lat = [float(r["latency_ms"]) for r in ok if r.get("latency_ms")]
        by_cue = {}
        for r in mine:
            by_cue[r["cue"]] = by_cue.get(r["cue"], 0) + 1
        failures = {}
        for r in mine:
            if r["outcome"] == "failed":
                failures[r["detail"]] = failures.get(r["detail"], 0) + 1
        out[output] = dict(
            n=len(mine), ok=len(ok),
            success=len(ok) / len(mine) if mine else 0.0,
            median=statistics.median(lat) if lat else None,
            p95=percentile(lat, 95) if lat else None,
            by_cue=by_cue, failures=failures)
    return out


def passes(s):
    return (s["n"] >= MIN_TRIGGERS and s["success"] >= MIN_SUCCESS
            and s["p95"] is not None and s["p95"] <= TARGET_P95_MS)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("files", nargs="+", help="ambient CSV files (wildcards OK)")
    args = parser.parse_args(argv)

    rows = load(args.files)
    if not rows:
        print("No rows found.")
        return 1
    all_ok = True
    for output, s in summarize(rows).items():
        print(f"\n{output}")
        print(f"  triggers        {s['n']}  (target >= {MIN_TRIGGERS})")
        print(f"  successful      {s['ok']}  ({s['success']:.1%}, target >= {MIN_SUCCESS:.0%})")
        if s["median"] is not None:
            print(f"  latency median  {s['median']:.1f} ms")
            print(f"  latency p95     {s['p95']:.1f} ms  (target <= {TARGET_P95_MS:.0f})")
        print("  by cue          " + ", ".join(f"{k} {v}" for k, v in sorted(s["by_cue"].items())))
        for reason, n in sorted(s["failures"].items()):
            print(f"  failed: {reason} x{n}")
        ok = passes(s)
        all_ok &= ok
        print(f"  O3: {'PASS' if ok else 'FAIL'}")
    print("\nLatency is to play()/flip(); speaker and screen lag are on top "
          "(check once with phone video).")
    return 0 if all_ok else 2


if __name__ == "__main__":
    sys.exit(main())
