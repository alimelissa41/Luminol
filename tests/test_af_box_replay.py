"""Exercise the offline AF rectangle replay CLI with synthetic observations."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


REPLAY = Path(__file__).resolve().parents[1] / "tools" / "af_box_replay.py"


def box(slot=0, x=0, flag=1):
    return {"slot": slot, "flag": flag, "rect": [x, 20, x + 40, 60]}


def sample(t_ms, *boxes, **annotations):
    return {"t_ms": t_ms, "end_ms": t_ms + 1, "boxes": list(boxes), **annotations}


def single_target(phase="half", start=0):
    return [sample(start + 50 * step, box(x=step), phase=phase) for step in range(3)]


class AfBoxReplayTests(unittest.TestCase):
    def run_cli(self, text, *options):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "session.jsonl"
            source.write_text(text, encoding="utf-8")
            return subprocess.run(
                [sys.executable, str(REPLAY), str(source), *options],
                capture_output=True, text=True, timeout=10,
            )

    def slots(self, rows, *options):
        result = self.run_cli("".join(json.dumps(row) + "\n" for row in rows), *options)
        self.assertEqual(result.returncode, 0, result.stderr)
        output = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(len(output), len(rows))
        for decision in output:
            self.assertIsInstance(decision["reason"], str)
            self.assertTrue(decision["reason"])
        return [decision["slot"] for decision in output]

    def test_confirm_by_time_with_untagged_capture(self):
        rows = [sample(t, box(x=step)) for step, t in enumerate((0, 4, 8, 81, 131))]
        self.assertEqual(self.slots(rows), [None, None, None, 0, 0])
        self.assertEqual(self.slots(rows, "--confirm-ms", "130"), [None] * 4 + [0])

    def test_follow_geometry_across_slots_and_flags(self):
        rows = single_target()
        rows += [
            sample(150, box(0, 250), box(2, 3, flag=2), phase="half"),
            sample(200, box(2, 255), box(1, 6), phase="half"),
        ]
        self.assertEqual(self.slots(rows), [None, None, 0, 2, 1])

    def test_min_iou_changes_fast_motion_match_without_relaxing_ambiguity(self):
        rows = single_target()
        # A 20 px shift between 40 px wide boxes produces an IoU of 1/3.
        rows += [
            sample(150, box(2, 22), phase="half"),
            sample(200, box(2, 24), box(1, 59), phase="half"),
        ]
        self.assertEqual(self.slots(rows), [None, None, 0, None, None])
        self.assertEqual(self.slots(rows, "--min-iou", "0.3"), [None, None, 0, 2, None])

    def test_min_iou_rejects_out_of_range_and_nonfinite_values(self):
        for threshold in ("0", "-0.1", "1.01", "nan", "inf"):
            with self.subTest(threshold=threshold):
                result = self.run_cli("", "--min-iou", threshold)
                self.assertEqual(result.returncode, 2)
                self.assertIn("--min-iou", result.stderr)

    def test_ambiguous_acquisition_and_crossing(self):
        initial_pair = [sample(t, box(), box(1, 250, flag=2)) for t in (0, 50, 100)]
        self.assertEqual(self.slots(initial_pair), [None] * 3)
        rows = single_target()
        rows.append(sample(150, box(1, 2), box(2, 2, flag=2), phase="half"))
        rows.extend(single_target(start=200))
        self.assertEqual(self.slots(rows), [None, None, 0] + [None] * 4)

    def test_do_not_jump_to_new_subject_after_loss(self):
        rows = single_target()
        rows.extend(sample(t, box(x=250), phase="half") for t in (150, 200, 250))
        self.assertEqual(self.slots(rows), [None, None, 0, None, None, None])

    def test_manual_override_until_next_cycle(self):
        rows = single_target() + [sample(150, box(), phase="half", manual=True)]
        rows.extend(single_target(start=200))
        rows.append(sample(350, box(), phase="idle"))
        rows.extend(single_target(start=400))
        self.assertEqual(self.slots(rows), [None, None, 0] + [None] * 7 + [0])

    def test_never_recommend_during_burst_or_idle(self):
        rows = single_target() + single_target("burst", 150) + single_target("idle", 300)
        self.assertEqual(self.slots(rows), [None, None, 0] + [None] * 6)

    def test_tap_during_idle_is_respected_at_next_half_press(self):
        rows = [sample(0, box(), phase="idle", manual=True)]
        rows.extend(single_target(start=50))
        self.assertEqual(self.slots(rows), [None] * 4)

    def test_unreliable_observation_cancels_established_track(self):
        anomalies = {
            "empty": sample(150),
            "lost_read": sample(150, boxes=None, error="USB read timed out"),
            "invalid_geometry": sample(150, {**box(), "rect": [10, 20, 0, 60]}),
            "long_read": sample(150, box(), end_ms=500),
            "long_gap": sample(500, box()),
        }
        for name, unreliable in anomalies.items():
            with self.subTest(name=name):
                unreliable["phase"] = "half"
                after = single_target(start=unreliable["end_ms"] + 50)
                rows = single_target() + [unreliable] + after
                self.assertEqual(self.slots(rows), [None, None, 0] + [None] * 4)

    def test_inactive_slot_can_have_stale_coordinates(self):
        inactive = {"slot": 1, "flag": 0, "rect": [-5, -5, -10, -10]}
        rows = [sample(50 * step, inactive, box(x=step)) for step in range(3)]
        self.assertEqual(self.slots(rows), [None, None, 0])

    def test_slot_shuffle_and_flag_changes_alone_do_not_confirm(self):
        rows = [sample(50 * i, box(slot=i % 3, flag=1 + i % 2)) for i in range(8)]
        self.assertEqual(self.slots(rows), [None] * len(rows))

    def test_stale_confirmed_geometry_is_abandoned_until_reset(self):
        rows = single_target()
        rows += [sample(t, box(x=2), phase="half") for t in (150, 200, 250, 310)]
        rows += single_target(start=360)
        self.assertEqual(self.slots(rows), [None, None, 0, 0, 0, 0] + [None] * 4)

    def test_only_reads_fully_inside_half_press_window_can_be_used(self):
        rows = [sample(50 * i, box(x=i)) for i in range(8)]
        slots = self.slots(rows, "--half-press", "49", "200.5")
        self.assertEqual(slots, [None, None, None, 0, None, None, None, None])

    def test_half_press_includes_exact_left_boundary_and_excludes_exact_right_boundary(self):
        rows = [sample(t, box(x=i)) for i, t in enumerate((49, 50, 100, 150, 200, 201))]
        result = self.run_cli(
            "".join(json.dumps(row) + "\n" for row in rows),
            "--half-press", "50", "201",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        decisions = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual([row["phase"] for row in decisions],
                         ["idle", "half", "half", "half", "idle", "idle"])
        self.assertEqual([row["slot"] for row in decisions],
                         [None, None, None, 0, None, None])

    def score_cli(self, rows, *options):
        data = "".join(json.dumps(row) + "\n" for row in rows)
        return self.run_cli(data, "--score", *options)

    def test_score_against_single_candidate_baseline(self):
        rows = [
            sample(0, box(), phase="half", target_slot=0),
            sample(50, box(x=1)),  # Unlabelled observations can still establish a track.
            sample(100, box(x=2), target_slot=0),
            sample(150, box(2, 3), box(0, 200), target_slot=2),
            sample(200, box(1, 4), box(2, 220), target_slot=2),
            sample(250, box(1, 5), target_slot=None),
            sample(300, box(0, 6), box(1, 8), target_slot=None),
            sample(350, box(0, 7), target_slot=0),
        ]
        result = self.score_cli(rows)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["labelled"], 7)
        self.assertEqual(report["tracker"], {
            "correct_pick": 2, "wrong_pick": 2, "missed_target": 2, "correct_abstain": 1,
        })
        self.assertEqual(report["single_candidate"], {
            "correct_pick": 3, "wrong_pick": 1, "missed_target": 2, "correct_abstain": 1,
        })

    def test_score_skips_unusable_samples_and_manual_hold(self):
        rows = [
            sample(0, box(), target_slot=0),  # No shutter phase supplied yet.
            sample(50, box(), phase="idle", target_slot=0),
            sample(100, box(), phase="half", target_slot=0),
            sample(150, box(), manual=True, target_slot=0),
            sample(200, box(), target_slot=0),
            sample(250, box(), phase="burst", target_slot=0),
            sample(300, box(flag=7), phase="half", target_slot=None),
            sample(350, {**box(), "rect": [10, 20, 0, 60]}, target_slot=None),
            sample(400, boxes=None, error="short read", target_slot=None),
            sample(450, box(), end_ms=701, target_slot=0),
            sample(750, box(), phase="idle"),
            sample(800, phase="half", target_slot=None),  # Verified no eligible target.
        ]
        result = self.score_cli(rows)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["labelled"], 2)
        self.assertEqual(report["tracker"], {
            "correct_pick": 0, "wrong_pick": 0, "missed_target": 1, "correct_abstain": 1,
        })
        self.assertEqual(report["single_candidate"], {
            "correct_pick": 1, "wrong_pick": 0, "missed_target": 0, "correct_abstain": 1,
        })

    def test_score_requires_an_eligible_label_and_known_shutter_window(self):
        rows = [sample(50 * i, box(x=i), target_slot=0) for i in range(6)]
        result = self.score_cli(rows, "--half-press", "49", "200.5")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["labelled"], 3)
        for trace in (rows, [sample(0, box(), phase="half")]):
            with self.subTest(trace=trace):
                result = self.score_cli(trace)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")
                self.assertIn("target_slot", result.stderr)

    def test_score_rejects_labels_for_missing_or_unusable_slots(self):
        for bad in (
            sample(50, box(), target_slot=2),
            sample(50, box(flag=0), target_slot=0),
            sample(50, {**box(), "rect": [10, 20, 0, 60]}, target_slot=0),
            sample(50, box(), target_slot=False),  # False must not alias integer slot zero.
        ):
            with self.subTest(bad=bad):
                result = self.score_cli([sample(0, box(), phase="half", target_slot=0), bad])
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")
                self.assertRegex(result.stderr, r"line\s+2\b")

    def test_bad_input_identifies_line(self):
        good = json.dumps(sample(50, box())) + "\n"
        invalid_rows = {
            "invalid_json": "{",
            "rect_shape": json.dumps(sample(100, {**box(), "rect": [1, 2, 3]})),
            "out_of_order": json.dumps(sample(49, box())),
        }
        for name, bad in invalid_rows.items():
            with self.subTest(name=name):
                result = self.run_cli(good + bad + "\n")
                self.assertNotEqual(result.returncode, 0)
                self.assertRegex(result.stderr.lower(), r"line\s+2\b")
        self.assertNotEqual(self.run_cli("").returncode, 0)


if __name__ == "__main__":
    unittest.main()
