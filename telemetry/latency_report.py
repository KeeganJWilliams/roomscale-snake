"""Summarize latency logs against the O3 targets.

    python -m telemetry.latency_report telemetry/logs/latency_*.csv
    python -m telemetry.latency_report telemetry/logs/latency_P03_*.csv --source fp2

Prints count, median and 95th percentile for each stage, per input source,
and checks sensor-to-frame against the target (median <= 150 ms, p95 <= 250 ms).
"""

import argparse
import csv
import glob
import math
import statistics
import sys

TARGET_MEDIAN_MS = 150.0
TARGET_P95_MS = 250.0
STAGES = (
    ("sensor_to_command_ms", "sensor -> command (incl. debounce)"),
    ("sensor_to_frame_ms", "sensor -> frame with the input  [O3]"),
    ("tick_wait_ms", "waiting for the snake's next step"),
    ("sensor_to_turn_ms", "sensor -> snake visibly turns"),
)


def percentile(values, p):
    """Nearest-rank percentile (p in 0-100): an actual measured value, which
    is what you want to quote for a small sample."""
    ordered = sorted(values)
    rank = max(1, math.ceil(p / 100 * len(ordered)))
    return ordered[rank - 1]


def load(paths):
    rows = []
    for pattern in paths:
        # Expand * ourselves: Windows shells pass it through unexpanded.
        matches = sorted(glob.glob(pattern))
        if not matches:
            print(f"No files match {pattern}", file=sys.stderr)
        for path in matches:
            with open(path, newline="") as handle:
                rows.extend(csv.DictReader(handle))
    return rows


def summarize(rows, source=None):
    """{source: {column: (n, median, p95)}} over rows with a value."""
    out = {}
    sources = sorted({r["source"] for r in rows}) if source is None else [source]
    for src in sources:
        mine = [r for r in rows if r["source"] == src]
        stats = {}
        for column, _ in STAGES:
            values = [float(r[column]) for r in mine if r.get(column)]
            if values:
                stats[column] = (len(values), statistics.median(values),
                                 percentile(values, 95))
        out[src] = stats
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("files", nargs="+", help="latency CSV files (wildcards OK)")
    parser.add_argument("--source", choices=("fp2", "keyboard", "autopilot"),
                        help="only this input source")
    args = parser.parse_args(argv)

    rows = load(args.files)
    if not rows:
        print("No rows found.")
        return 1
    outcomes = {}
    for r in rows:
        outcomes[r["outcome"]] = outcomes.get(r["outcome"], 0) + 1
    print(f"{len(rows)} turn inputs: " +
          ", ".join(f"{k} {v}" for k, v in sorted(outcomes.items())))

    passed = True
    for src, stats in summarize(rows, args.source).items():
        print(f"\n{src}")
        print(f"  {'stage':<40} {'n':>5} {'median':>9} {'p95':>9}")
        for column, label in STAGES:
            if column in stats:
                n, med, p95 = stats[column]
                print(f"  {label:<40} {n:>5} {med:>7.1f}ms {p95:>7.1f}ms")
        if "sensor_to_frame_ms" in stats:
            _, med, p95 = stats["sensor_to_frame_ms"]
            ok = med <= TARGET_MEDIAN_MS and p95 <= TARGET_P95_MS
            passed &= ok
            print(f"  O3 target (median <= {TARGET_MEDIAN_MS:.0f}, p95 <= {TARGET_P95_MS:.0f}): "
                  f"{'PASS' if ok else 'FAIL'}")
    print("\nProjector display lag isn't included; add it from the 240 fps video test.")
    return 0 if passed else 2


if __name__ == "__main__":
    sys.exit(main())
