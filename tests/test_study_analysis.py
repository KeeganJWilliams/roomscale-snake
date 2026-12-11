"""study.analyze: form parsing, version-to-condition mapping, goals, stats."""

import csv
import os
import tempfile
import unittest

from study import analyze as A
from telemetry.round_log import HEADER as ROUND_HEADER


def form_csv(path, responses):
    """responses: list of {item code: answer}; headers look like Google's."""
    titles = {"0.1": "Participant ID", "0.3": "Which version was played FIRST?",
              "3.1": "The tutorial instructions were easy to understand.",
              "3.4": "Was anything in the tutorial confusing?",
              "6.1": "Which version did you prefer?", "6.2": "Why?"}
    for s in ("4", "5"):
        for i in list(A.LIKERT) + list(A.TLX) + ["8"]:
            titles[f"{s}.{i}"] = "question"
    codes = list(titles)
    with open(path, "w", newline="", encoding="utf-8") as handle:
        w = csv.writer(handle)
        w.writerow(["Timestamp"] + [f"{c} {titles[c]}" for c in codes])
        for r in responses:
            w.writerow(["2026/12/12"] + [r.get(c, "") for c in codes])


def response(pid, first, v1, v2, tutorial=6, pref="Version 2", frustr1="", frustr2=""):
    """v1/v2: rating given to every Likert item in that version."""
    r = {"0.1": pid, "0.3": first, "3.1": str(tutorial), "6.1": pref, "6.2": "it was fun",
         "4.8": frustr1, "5.8": frustr2}
    for s, v in (("4", v1), ("5", v2)):
        for i in A.LIKERT:
            r[f"{s}.{i}"] = str(v)
        for i in A.TLX:
            r[f"{s}.{i}"] = "4"
    return r


def rounds_csv(folder, pid, rows):
    path = os.path.join(folder, f"rounds_{pid}_20261212_100000.csv")
    with open(path, "w", newline="") as handle:
        w = csv.DictWriter(handle, fieldnames=ROUND_HEADER)
        w.writeheader()
        for cond, end, active, assists in rows:
            row = {h: "0" for h in ROUND_HEADER}
            row.update(participant=pid, condition=cond, end=end, active_s=str(active),
                       assists=str(assists), score="3")
            w.writerow(row)


def tutorial_csv(folder, pid, seconds, skipped=0, stamp="20261212_095000", total="TOTAL"):
    path = os.path.join(folder, f"tutorial_{pid}_{stamp}.csv")
    with open(path, "w", newline="") as handle:
        w = csv.writer(handle)
        w.writerow(["step", "seconds", "wrong_turns", "retries", "skipped"])
        w.writerow(["turn_up", "5.0", 0, 0, skipped])
        w.writerow([total, f"{seconds:.2f}", 0, 0, skipped])


class TestAnalysis(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.logs = os.path.join(self.tmp.name, "logs")
        os.makedirs(self.logs)
        self.form = os.path.join(self.tmp.name, "form.csv")

    def run_analysis(self, responses, **kwargs):
        form_csv(self.form, responses)
        participants, qual, frs = A.analyze(A.read_form(self.form), self.logs, **kwargs)
        return participants, qual, frs

    def test_versions_map_to_conditions(self):
        # P01 played full first and rated it 6; baseline (version 2) got 3.
        # P02 played baseline first (3) and full second (6).
        p, _, _ = self.run_analysis([
            response("P01", "Full (physical objects on the wall)", 6, 3),
            response("P02", "Baseline (movement only)", 3, 6)])
        for pid in ("P01", "P02"):
            self.assertEqual(p[pid][A.FULL]["Ease of control"], 6)
            self.assertEqual(p[pid][A.BASELINE]["Ease of control"], 3)
        self.assertEqual(p["P01"]["_meta"]["preferred"], A.BASELINE)   # "Version 2"
        self.assertEqual(p["P02"]["_meta"]["preferred"], A.FULL)

    def test_test_ids_are_ignored(self):
        p, _, _ = self.run_analysis([response("TEST1", "Full", 5, 5),
                                     response("p03", "Full", 5, 5)])
        self.assertEqual(list(p), ["P03"])

    def test_goals(self):
        for pid, secs, skipped in (("P01", 90, 0), ("P02", 100, 0), ("P03", 150, 0),
                                   ("P04", 80, 1), ("P05", 70, 0)):
            tutorial_csv(self.logs, pid, secs, skipped)
            rounds_csv(self.logs, pid, [("full", "collision:wall", 200, 0),
                                        ("baseline", "quit", 50, 1)])
        responses = [response(f"P0{i}", "Full", 6, 4, tutorial=5) for i in range(1, 6)]
        p, _, frs = self.run_analysis(responses)
        n, goals = A.goal_table(p, frs)
        by_name = {g[0].split(" (")[0]: g for g in goals}
        tutorial = by_name["Tutorial finished unassisted in <= 2 min"]
        self.assertEqual(tutorial[2], "3/5 (60%)")      # P03 too slow, P04 skipped
        self.assertFalse(tutorial[3])
        self.assertTrue(by_name["Completed a full round"][3])
        self.assertTrue(by_name["Ease of control"][3])

    def test_full_round_threshold(self):
        tutorial_csv(self.logs, "P01", 60)
        rounds_csv(self.logs, "P01", [("full", "collision:wall", 200, 0)])
        p, _, _ = self.run_analysis([response("P01", "Full", 6, 4)])
        _, goals = A.goal_table(p, 300)
        self.assertIn(">= 300 s", goals[1][0])
        self.assertFalse(goals[1][3])

    def test_only_the_first_tutorial_run_counts(self):
        tutorial_csv(self.logs, "P01", 30, total="ABORTED", stamp="20261212_090000")
        tutorial_csv(self.logs, "P01", 60, stamp="20261212_091000")
        p, _, _ = self.run_analysis([response("P01", "Full", 5, 5)])
        self.assertEqual(p["P01"]["_meta"]["tutorial"], (30.0, True, False))

    def test_round_stats_per_condition(self):
        rounds_csv(self.logs, "P01", [("full", "collision:self", 120, 1),
                                      ("full", "collision:wall", 60, 0),
                                      ("baseline", "quit", 30, 2)])
        p, _, _ = self.run_analysis([response("P01", "Full", 5, 5)])
        self.assertEqual(p["P01"][A.FULL]["collisions"], 2)
        self.assertEqual(p["P01"][A.FULL]["median_round_s"], 90)
        self.assertEqual(p["P01"][A.BASELINE]["assists"], 2)
        self.assertEqual(p["P01"][A.BASELINE]["rounds_completed"], 0)

    def test_observations_follow_the_version_order(self):
        obs = [{"participant": "P02", "version": "1", "sensor_misreads": "4",
                "rescans": "1", "questions": "0"}]
        p, _, _ = self.run_analysis([response("P02", "Baseline", 3, 6)], observations=obs)
        self.assertEqual(p["P02"][A.BASELINE]["sensor_misreads"], 4)

    def test_qualitative_is_labeled_by_condition(self):
        _, qual, _ = self.run_analysis([response("P01", "Full", 6, 4,
                                                 frustr1="the lag was annoying",
                                                 frustr2="nothing")])
        self.assertIn(("P01", A.FULL, "frustrating in this version", "the lag was annoying"),
                      qual)
        self.assertIn(("P01", A.BASELINE, "frustrating in this version", "nothing"), qual)

    def test_outputs(self):
        tutorial_csv(self.logs, "P01", 60)
        rounds_csv(self.logs, "P01", [("full", "collision:wall", 100, 0)])
        p, qual, frs = self.run_analysis([response("P01", "Full", 6, 4)])
        out = os.path.join(self.tmp.name, "out")
        report, _ = A.write_outputs(p, qual, frs, out)
        with open(report, encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("| Ease of control | 1 | 6.0 | 4.0 | 2.0 | 1 / 0 / 0 |", text)
        for name in ("per_participant.csv", "qualitative.csv"):
            self.assertTrue(os.path.exists(os.path.join(out, name)))

    def test_unnumbered_form_is_a_clear_error(self):
        with open(self.form, "w", newline="") as handle:
            csv.writer(handle).writerows([["Timestamp", "Participant ID"], ["x", "P01"]])
        with self.assertRaises(SystemExit) as ctx:
            A.read_form(self.form)
        self.assertIn("item number", str(ctx.exception))


class TestStats(unittest.TestCase):
    def test_permutation_p(self):
        # 8 people all better by the same amount: only the all-+ and all--
        # patterns are as extreme -> p = 2/256.
        self.assertAlmostEqual(A.paired_permutation_p([1] * 8), 2 / 256)
        self.assertEqual(A.paired_permutation_p([0, 0]), 1.0)
        self.assertAlmostEqual(A.paired_permutation_p([1, 1, 1, 1]), 2 / 16)   # n=4 floor

    def test_compare(self):
        c = A.compare([(6, 4), (5, 5), (7, 3), (None, 2)])
        self.assertEqual(c["n"], 3)
        self.assertEqual((c["higher_full"], c["higher_baseline"], c["same"]), (2, 0, 1))
        self.assertEqual(c["median_diff"], 2)

    def test_keywords(self):
        texts = ["The LAG was bad", "so much fun", "confusing at first but fun", ""]
        self.assertEqual(A.keywords(texts, A.NEGATIVE), 2)
        self.assertEqual(A.keywords(texts, A.POSITIVE), 2)


if __name__ == "__main__":
    unittest.main()
