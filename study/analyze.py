"""Analyze the user study: goal checks, full vs. baseline comparison, and a
qualitative export for the affinity diagram.

    python -m study.analyze --form responses.csv
    python -m study.analyze --form responses.csv --logs telemetry/logs \\
        --observations observations.csv --out study_results

Inputs
  --form          The Google Form responses exported as CSV (Responses tab ->
                  Google Sheets -> File -> Download -> CSV). Every question
                  title must start with its item number from the protocol,
                  e.g. "4.1 Steering the snake with my body was easy." That's
                  how Version 1 and Version 2 answers are told apart.
  --logs          Folder with the game's rounds_<ID>_*.csv and
                  tutorial_<ID>_*.csv files (default telemetry/logs).
  --observations  Optional facilitator tallies, one row per participant and
                  version: participant,version,sensor_misreads,rescans,questions
                  (version is 1 or 2).

Only participant IDs matching --ids (default P01, P02, ...) are analyzed, so
test runs (TEST1, SMOKE...) are ignored.

Outputs (in --out, default study_results/)
  report.md           goal table, comparison tables, preference, keyword counts
  per_participant.csv every measure per participant and condition
  qualitative.csv     every open-ended answer, one per row, labeled with
                      participant and condition: the input for the affinity diagram
  per_participant.png full vs. baseline for the main ratings (needs matplotlib)

Statistics: with 4-8 participants, results are reported as medians, the
median full-minus-baseline difference, and how many people went up/down. A
paired permutation (sign-flip) test is included as supporting evidence; it
makes no distribution assumptions and is exact for small n.
"""

import argparse
import csv
import glob
import itertools
import os
import re
import statistics
import sys
from collections import Counter, defaultdict

FULL, BASELINE = "full", "baseline"

# Item numbers from docs/user_study_form.txt.
ITEM_ID, ITEM_FIRST = "0.1", "0.3"
TUTORIAL_CLARITY = "3.1"
VERSION_SECTIONS = {1: "4", 2: "5"}     # section number per version played
LIKERT = {                              # item within a version section -> label
    "1": "Ease of control",
    "2": "Responsiveness",
    "3": "Knew what to do (instruction clarity)",
    "4": "Boundaries recognizable",
    "5": "Environmental integration",
    "6": "Physical presence",
    "7": "Enjoyment",
}
TLX = {"9": "Mental", "10": "Physical", "11": "Temporal", "12": "Performance",
       "13": "Effort", "14": "Frustration"}
FRUSTRATION_TEXT = "8"
PREFERENCE, PREFERENCE_WHY = "6.1", "6.2"
OPEN_ENDED = {"3.4": "tutorial confusing", "6.2": "preference why",
              "6.7": "anything else"}

# Crude keyword tally for open-ended answers (slide 12: "number of times terms
# like 'broken', 'confusing', 'excellent' are used"). Matches word starts.
NEGATIVE = ("confus", "lag", "slow", "delay", "late", "broke", "frustrat", "hard",
            "difficult", "annoy", "unclear", "miss", "wrong", "tired")
POSITIVE = ("fun", "cool", "easy", "enjoy", "love", "great", "intuitive",
            "immers", "nice", "clear", "smooth", "like")

TARGET_TUTORIAL_S = 120
TARGET_RATE = 0.80
TARGET_MEDIAN = 5


# --- reading the form --------------------------------------------------------

def item_code(header):
    """'4.1 Steering...' -> '4.1'; None for columns without a number."""
    m = re.match(r"\s*Q?(\d+)\.(\d+)\b", header)
    return f"{m.group(1)}.{m.group(2)}" if m else None


def read_form(path):
    """[{item code: answer}] per response, ignoring unnumbered columns."""
    with open(path, newline="", encoding="utf-8-sig") as handle:
        rows = list(csv.reader(handle))
    if not rows:
        return []
    codes = [item_code(h) for h in rows[0]]
    if not any(codes):
        raise SystemExit(f"{path}: no question titles start with an item number "
                         "(e.g. '4.1 ...'). See the runbook for how to title them.")
    out = []
    for row in rows[1:]:
        answers = {c: v.strip() for c, v in zip(codes, row) if c}
        if any(answers.values()):
            out.append(answers)
    return out


def number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def version_conditions(first_answer):
    """{1: condition, 2: condition} from item 0.3 ('Full ...' or 'Baseline ...')."""
    first = FULL if "full" in first_answer.lower() else BASELINE
    second = BASELINE if first == FULL else FULL
    return {1: first, 2: second}


# --- reading the game logs ---------------------------------------------------

def logs_by_participant(folder, kind, id_pattern):
    """{participant: [paths, oldest first]} for files like rounds_P03_<time>.csv."""
    found = defaultdict(list)
    for path in sorted(glob.glob(os.path.join(folder, f"{kind}_*.csv"))):
        m = re.match(rf"{kind}_(.+)_\d{{8}}_\d{{6}}\.csv$", os.path.basename(path))
        if m and re.fullmatch(id_pattern, m.group(1)):
            found[m.group(1)].append(path)
    return found


def read_csv(path):
    with open(path, newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def tutorial_result(paths):
    """The participant's FIRST tutorial run: (seconds, unassisted, completed).
    Later runs are practice and don't count toward the goal."""
    if not paths:
        return None
    rows = read_csv(paths[0])
    total = rows[-1] if rows else {}
    completed = total.get("step") == "TOTAL"
    seconds = number(total.get("seconds"))
    return seconds, total.get("skipped") == "0", completed


def round_stats(rows):
    """Summary of one participant's rounds in one condition."""
    ended = [r for r in rows if r["end"] not in ("quit", "restarted")]
    return {
        "rounds": len(rows),
        "rounds_completed": len(ended),
        "median_round_s": statistics.median(float(r["active_s"]) for r in rows) if rows else None,
        "collisions": sum(r["end"].startswith("collision") for r in rows),
        "assists": sum(int(r["assists"] or 0) for r in rows),
        "left_pad": sum(int(r["player_lost"] or 0) for r in rows),
        "best_score": max((int(r["score"]) for r in rows), default=None),
    }


# --- statistics --------------------------------------------------------------

def paired_permutation_p(diffs):
    """Exact two-sided sign-flip permutation test on paired differences.
    Under 'no difference', each participant's difference is equally likely to
    be + or -; p is the share of the 2^n sign patterns whose mean is at least
    as far from zero as the observed one."""
    d = [x for x in diffs if x != 0]
    if not d:
        return 1.0
    observed = abs(sum(d))
    hits = sum(abs(sum(s * x for s, x in zip(signs, d))) >= observed - 1e-12
               for signs in itertools.product((1, -1), repeat=len(d)))
    return hits / 2 ** len(d)


def compare(pairs):
    """pairs: [(full, baseline)] per participant with both values."""
    pairs = [(f, b) for f, b in pairs if f is not None and b is not None]
    if not pairs:
        return None
    diffs = [f - b for f, b in pairs]
    return {
        "n": len(pairs),
        "median_full": statistics.median(f for f, _ in pairs),
        "median_baseline": statistics.median(b for _, b in pairs),
        "median_diff": statistics.median(diffs),
        "higher_full": sum(x > 0 for x in diffs),
        "higher_baseline": sum(x < 0 for x in diffs),
        "same": sum(x == 0 for x in diffs),
        "p": paired_permutation_p(diffs),
    }


def keywords(texts, words):
    """How many answers mention at least one of the words (by word start)."""
    pattern = re.compile(r"\b(" + "|".join(words) + r")", re.IGNORECASE)
    return sum(bool(pattern.search(t)) for t in texts if t)


def fmt(v, digits=1):
    if v is None:
        return "n/a"
    if isinstance(v, float):
        return f"{v:.{digits}f}"
    return str(v)


# --- the analysis ------------------------------------------------------------

def analyze(form_rows, logs_dir, observations=None, id_pattern=r"P\d+",
            full_round_s=None):
    participants = {}   # id -> {condition: {measure: value}, "_meta": {...}}
    qualitative = []

    for answers in form_rows:
        pid = answers.get(ITEM_ID, "").strip().upper()
        if not re.fullmatch(id_pattern, pid):
            continue
        versions = version_conditions(answers.get(ITEM_FIRST, ""))
        p = participants.setdefault(pid, {FULL: {}, BASELINE: {}, "_meta": {}})
        p["_meta"]["first"] = versions[1]
        p["_meta"]["tutorial_clarity"] = number(answers.get(TUTORIAL_CLARITY))
        for version, section in VERSION_SECTIONS.items():
            cond = versions[version]
            for item, label in LIKERT.items():
                p[cond][label] = number(answers.get(f"{section}.{item}"))
            tlx = [number(answers.get(f"{section}.{i}")) for i in TLX]
            tlx = [v for v in tlx if v is not None]
            p[cond]["NASA-TLX (raw, 0-10)"] = statistics.mean(tlx) if tlx else None
            text = answers.get(f"{section}.{FRUSTRATION_TEXT}", "")
            if text:
                qualitative.append((pid, cond, "frustrating in this version", text))
        pref = answers.get(PREFERENCE, "").lower()
        p["_meta"]["preferred"] = (versions[1] if "1" in pref else
                                   versions[2] if "2" in pref else "none")
        for item, label in OPEN_ENDED.items():
            text = answers.get(item, "")
            if text:
                qualitative.append((pid, "", label, text))

    # Game logs: tutorial (goal 1) and rounds (goal 2 + per-condition measures).
    tutorials = logs_by_participant(logs_dir, "tutorial", id_pattern)
    rounds = logs_by_participant(logs_dir, "rounds", id_pattern)
    for pid in set(tutorials) | set(rounds):
        participants.setdefault(pid, {FULL: {}, BASELINE: {}, "_meta": {}})
    for pid, p in participants.items():
        p["_meta"]["tutorial"] = tutorial_result(tutorials.get(pid, []))
        rows = [r for path in rounds.get(pid, []) for r in read_csv(path)]
        p["_meta"]["rounds"] = rows
        for cond in (FULL, BASELINE):
            for k, v in round_stats([r for r in rows if r["condition"] == cond]).items():
                p[cond][k] = v

    for obs in observations or []:
        pid = obs["participant"].strip().upper()
        if pid not in participants:
            continue
        first = participants[pid]["_meta"].get("first", FULL)
        cond = first if obs["version"].strip() == "1" else (
            BASELINE if first == FULL else FULL)
        for k in ("sensor_misreads", "rescans", "questions"):
            participants[pid][cond][k] = number(obs.get(k))

    return participants, qualitative, full_round_s


def goal_table(participants, full_round_s):
    n = len(participants)
    rows = []

    tut = [p["_meta"]["tutorial"] for p in participants.values() if p["_meta"]["tutorial"]]
    passed = sum(1 for s, unassisted, done in tut
                 if done and unassisted and s is not None and s <= TARGET_TUTORIAL_S)
    rows.append(("Tutorial finished unassisted in <= 2 min",
                 f">= {TARGET_RATE:.0%} of participants",
                 f"{passed}/{len(tut)} ({passed / len(tut):.0%})" if tut else "no tutorial logs",
                 bool(tut) and passed / len(tut) >= TARGET_RATE))

    def completed_full_round(p):
        rows_ = p["_meta"]["rounds"]
        if full_round_s:
            return any(float(r["active_s"]) >= full_round_s for r in rows_)
        return any(r["end"] not in ("quit", "restarted") for r in rows_)

    with_rounds = [p for p in participants.values() if p["_meta"]["rounds"]]
    done = sum(completed_full_round(p) for p in with_rounds)
    definition = (f"a round of >= {full_round_s:.0f} s" if full_round_s
                  else "a round played to its end")
    rows.append((f"Completed a full round ({definition})", f">= {TARGET_RATE:.0%} of participants",
                 f"{done}/{len(with_rounds)} ({done / len(with_rounds):.0%})" if with_rounds
                 else "no round logs",
                 bool(with_rounds) and done / len(with_rounds) >= TARGET_RATE))

    for label, values in (
            ("Ease of control (full condition)",
             [p[FULL].get("Ease of control") for p in participants.values()]),
            ("Instruction understanding (tutorial, item 3.1)",
             [p["_meta"].get("tutorial_clarity") for p in participants.values()])):
        values = [v for v in values if v is not None]
        med = statistics.median(values) if values else None
        rows.append((label, f"median >= {TARGET_MEDIAN}/7",
                     f"median {fmt(med)} (n={len(values)})" if values else "no answers",
                     med is not None and med >= TARGET_MEDIAN))
    return n, rows


COMPARED = (list(LIKERT.values()) + ["NASA-TLX (raw, 0-10)", "median_round_s",
            "collisions", "assists", "left_pad", "best_score", "sensor_misreads",
            "rescans", "questions"])
# How log and observation measures are named in report.md.
DISPLAY = {"median_round_s": "Median round length (s, logged)",
           "collisions": "Rounds ended by a collision (logged)",
           "assists": "Facilitator assists (logged, H key)",
           "left_pad": "Times stepped off the pad (logged)",
           "best_score": "Best score (logged)",
           "sensor_misreads": "Sensor misreads (observed)",
           "rescans": "Rescans / recalibrations (observed)",
           "questions": "Questions asked (observed)"}


def write_outputs(participants, qualitative, full_round_s, out):
    os.makedirs(out, exist_ok=True)
    n, goals = goal_table(participants, full_round_s)

    lines = [f"# User study results ({n} participants)", "",
             "## Goals from the proposal", "",
             "| Goal | Target | Result | Met |", "|---|---|---|---|"]
    lines += [f"| {g} | {t} | {r} | {'yes' if ok else 'no'} |" for g, t, r, ok in goals]

    lines += ["", "## Full vs. baseline (within-subjects)", "",
              "Medians per condition; diff = full minus baseline, per participant. "
              "p = exact paired permutation test (two-sided); with this many "
              "participants treat it as supporting evidence only.", "",
              "| Measure | n | Full | Baseline | Median diff | Higher in full / baseline / same | p |",
              "|---|---|---|---|---|---|---|"]
    for measure in COMPARED:
        c = compare([(p[FULL].get(measure), p[BASELINE].get(measure))
                     for p in participants.values()])
        if c:
            lines.append(f"| {DISPLAY.get(measure, measure)} | {c['n']} | {fmt(c['median_full'])} | "
                         f"{fmt(c['median_baseline'])} | {fmt(c['median_diff'])} | "
                         f"{c['higher_full']} / {c['higher_baseline']} / {c['same']} | "
                         f"{c['p']:.3f} |")

    prefs = Counter(p["_meta"].get("preferred") for p in participants.values()
                    if p["_meta"].get("preferred"))
    lines += ["", "## Preference", "",
              f"Preferred full: {prefs[FULL]}, baseline: {prefs[BASELINE]}, "
              f"no preference: {prefs['none']}"]

    first = Counter(p["_meta"].get("first") for p in participants.values())
    lines += ["", f"Counterbalancing: {first[FULL]} started with full, "
              f"{first[BASELINE]} with baseline."]

    lines += ["", "## Keyword counts in open-ended answers", "",
              "Answers mentioning at least one negative / positive keyword (crude; "
              "use alongside the affinity diagram, not instead of it).", "",
              "| Source | Answers | Negative | Positive |", "|---|---|---|---|"]
    for cond in (FULL, BASELINE, ""):
        texts = [t for _, c, _, t in qualitative if c == cond]
        name = cond or "not condition-specific"
        lines.append(f"| {name} | {len(texts)} | {keywords(texts, NEGATIVE)} | "
                     f"{keywords(texts, POSITIVE)} |")

    report = os.path.join(out, "report.md")
    with open(report, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")

    with open(os.path.join(out, "per_participant.csv"), "w", newline="",
              encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["participant", "condition"] + COMPARED)
        for pid in sorted(participants):
            for cond in (FULL, BASELINE):
                writer.writerow([pid, cond] + [fmt(participants[pid][cond].get(m), 2)
                                               for m in COMPARED])

    # utf-8-sig so Excel opens participants' answers with accents intact.
    with open(os.path.join(out, "qualitative.csv"), "w", newline="",
              encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(["participant", "condition", "question", "answer", "theme"])
        for row in sorted(qualitative):
            writer.writerow(list(row) + [""])

    chart = plot(participants, os.path.join(out, "per_participant.png"))
    return report, chart


def plot(participants, path):
    """Full vs. baseline per participant for the main ratings (slide 36 style)."""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return None
    measures = ["Ease of control", "Environmental integration", "Physical presence",
                "Enjoyment"]
    fig, axes = plt.subplots(1, len(measures), figsize=(3 * len(measures), 3.2), sharey=True)
    for ax, m in zip(axes, measures):
        for pid in sorted(participants):
            b, f = participants[pid][BASELINE].get(m), participants[pid][FULL].get(m)
            if b is not None and f is not None:
                ax.plot([0, 1], [b, f], marker="o", color="0.55", linewidth=1)
                ax.annotate(pid, (1.04, f), fontsize=6, va="center")
        ax.set_xticks([0, 1], ["Baseline", "Full"])
        ax.set_xlim(-0.3, 1.4)
        ax.set_ylim(0.5, 7.5)
        ax.set_title(m, fontsize=9)
    axes[0].set_ylabel("Rating (1-7)")
    fig.tight_layout()
    fig.savefig(path, dpi=200)
    plt.close(fig)
    return path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--form", help="Google Form responses exported as CSV")
    parser.add_argument("--logs", default=os.path.join("telemetry", "logs"),
                        help="folder with rounds_*.csv and tutorial_*.csv")
    parser.add_argument("--observations", help="facilitator tallies CSV (optional)")
    parser.add_argument("--out", default="study_results", help="output folder")
    parser.add_argument("--ids", default=r"P\d+",
                        help="regex for participant IDs to include (default P01, P02...)")
    parser.add_argument("--full-round-s", type=float, default=None,
                        help="count a 'full round' only if it lasted this many seconds "
                             "of play (default: any round played to its end)")
    args = parser.parse_args(argv)

    form_rows = read_form(args.form) if args.form else []
    observations = read_csv(args.observations) if args.observations else None
    participants, qualitative, full_round_s = analyze(
        form_rows, args.logs, observations, args.ids, args.full_round_s)
    if not participants:
        print("No participants found. Check --form, --logs and --ids.")
        return 1
    report, chart = write_outputs(participants, qualitative, full_round_s, args.out)
    with open(report, encoding="utf-8") as handle:
        print(handle.read())
    print(f"Wrote {args.out}/: report.md, per_participant.csv, qualitative.csv"
          + (", per_participant.png" if chart else
             " (no chart: pip install matplotlib for per_participant.png)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
