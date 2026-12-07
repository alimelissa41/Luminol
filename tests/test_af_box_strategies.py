"""Exercise motion association and identity scoring through the public replay CLI."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


REPLAY = Path(__file__).resolve().parents[1] / "tools" / "af_box_replay.py"


def person(slot, x):
    return {"slot": slot, "flag": 1, "rect": [x, 0, x + 40, 40]}


def observation(t, *boxes, **labels):
    return {"t_ms": t, "end_ms": t + 1, "boxes": list(boxes), **labels}


def moving_target():
    # Establish velocity and identity; the camera reuses different slot numbers.
    return [
        observation(25 * i, person(i % 3, 5 * i), phase="half", target_slot=i % 3)
        for i in range(5)
    ]


class ReplayStrategyTests(unittest.TestCase):
    def run_replay(self, rows, *args):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "trace.jsonl"
            path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(REPLAY), str(path), *args],
                capture_output=True, text=True, timeout=10,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        return [json.loads(line) for line in result.stdout.splitlines()]

    def report(self, rows):
        report, = self.run_replay(rows, "--score")
        return report

    def test_same_observations_compare_all_strategies_and_preserve_flat_output(self):
        rows = moving_target() + [
            observation(125, target_slot=None),
            observation(200, person(1, -80), person(0, 40), target_slot=0),
        ]
        multi = self.run_replay(rows, "--strategy", "all")
        self.assertEqual(len(multi), len(rows))
        self.assertEqual(set(multi[-1]["decisions"]), {"single_candidate", "iou", "direction"})
        for name in ("direction", "iou"):
            flat = self.run_replay(rows, "--strategy", name)
            for source, group, single in zip(rows, multi, flat):
                self.assertEqual(group["t_ms"], source["t_ms"])
                self.assertEqual(group["end_ms"], source["end_ms"])
                self.assertEqual(group["phase"], "half")
                self.assertEqual(group["decisions"][name]["slot"], single["slot"])
                self.assertEqual(group["decisions"][name]["reason"], single["reason"])
        self.assertIsNone(multi[-2]["decisions"]["direction"]["slot"])
        self.assertEqual(multi[-1]["decisions"]["direction"]["slot"], 0)
        self.assertIsNone(multi[-1]["decisions"]["iou"]["slot"])
        self.assertIsNone(multi[-1]["decisions"]["single_candidate"]["slot"])

        report = self.report(rows)
        self.assertEqual(report["labelled"], len(rows))
        direction = report["strategies"]["direction"]
        self.assertEqual(direction["recovery_ms"], [75])
        self.assertEqual(direction["recovery_bounds_ms"], [[74, 76]])
        self.assertEqual(direction["recovery_censored"], 0)
        self.assertEqual(direction["id_switches"], 0)
        self.assertEqual(report["strategies"]["iou"]["recovery_ms"], [])
        self.assertEqual(report["strategies"]["iou"]["recovery_censored"], 1)

    def test_indistinguishable_intersection_abstains_until_separation(self):
        rows = moving_target() + [
            observation(125, person(0, 25), person(1, 25), target_slot=1),
            observation(195, person(1, -70), person(2, 39), target_slot=2),
        ]
        flat = self.run_replay(rows, "--strategy", "direction")
        self.assertIsNone(flat[-2]["slot"])
        self.assertEqual(flat[-1]["slot"], 2)

    def test_unrelated_singleton_after_occlusion_is_never_selected(self):
        rows = moving_target() + [
            observation(125, target_slot=None),
            observation(150, person(2, -90), target_slot=None),
            observation(175, person(0, -95), target_slot=None),
        ]
        flat = self.run_replay(rows, "--strategy", "direction")
        self.assertEqual([item["slot"] for item in flat[-3:]], [None] * 3)

    def test_crossing_fixture_distractor_is_not_a_recovery(self):
        path = Path(__file__).parent / "fixtures" / "af_box_crossing.jsonl"
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        flat = self.run_replay(rows, "--strategy", "direction")
        picks = {item["t_ms"]: item["slot"] for item in flat}
        self.assertEqual(picks[200], 1)
        self.assertIsNone(picks[250])  # Both candidates overlap.
        self.assertIsNone(picks[300])  # The remaining candidate is the other person.

    def test_unique_iou_match_survives_turn_with_distant_distractor(self):
        # The target reverses its screen motion while still overlapping its last box.
        rows = moving_target() + [
            observation(125, person(2, 19), person(0, 100), target_slot=2),
        ]
        decisions = self.run_replay(rows, "--strategy", "all")[-1]["decisions"]
        self.assertEqual(decisions["iou"], {"slot": 2, "reason": "matched"})
        self.assertEqual(decisions["direction"], decisions["iou"])

    def test_motion_can_link_a_low_iou_observation_after_uneven_sampling(self):
        # 20 px displacement over 100 ms follows the measured 5 px / 25 ms.
        # The 40 px wide rectangles have IoU 1/3, below the default 0.4.
        rows = moving_target() + [
            observation(200, person(2, 40), person(0, -80), target_slot=2),
        ]
        decisions = self.run_replay(rows, "--strategy", "all")[-1]["decisions"]
        self.assertIsNone(decisions["iou"]["slot"])
        self.assertEqual(decisions["direction"]["slot"], 2)

    def test_frequent_empty_reads_do_not_extend_motion_memory(self):
        rows = moving_target() + [observation(t, target_slot=None) for t in range(125, 326, 25)]
        rows.append(observation(350, person(2, 70), target_slot=2))
        flat = self.run_replay(rows, "--strategy", "direction")
        self.assertTrue(all(item["slot"] is None for item in flat[5:]))

    def test_expired_or_faulted_motion_history_cannot_restart_inside_half_press(self):
        for barrier in (
            observation(350, person(2, 70)),
            observation(125, boxes=None, error="read timed out"),
            observation(125, {**person(0, 25), "flag": 99}),
        ):
            with self.subTest(barrier=barrier):
                t = barrier["t_ms"] + 25
                rows = moving_target() + [barrier] + [
                    observation(t + 25 * i, person(1, t // 5 + 5 * i)) for i in range(5)
                ]
                flat = self.run_replay(rows, "--strategy", "direction")
                self.assertEqual([item["slot"] for item in flat[5:]], [None] * 6)

    def test_id_switch_counts_wrong_episodes_and_ignores_slot_numbers(self):
        rows = moving_target() + [
            observation(125, person(1, 25), person(0, -90), target_slot=0),
            observation(150, person(0, 30), person(1, -90), target_slot=1),
            observation(175, person(2, 35), target_slot=2),
            observation(200, person(1, 40), person(2, -90), target_slot=2),
        ]
        report = self.report(rows)
        for name in ("iou", "direction"):
            stats = report["strategies"][name]
            self.assertEqual(stats["wrong_pick"], 3)
            self.assertEqual(stats["id_switches"], 2)

    def test_missing_labels_and_phase_changes_censor_recovery(self):
        for barrier in (
            observation(150, person(2, 30)),
            observation(150, person(2, 30), phase="burst", target_slot=2),
            observation(150, person(2, 30), manual=True, target_slot=2),
        ):
            with self.subTest(barrier=barrier):
                rows = moving_target() + [observation(125, target_slot=None), barrier]
                rows.append(observation(175, person(2, 35), target_slot=2))
                stats = self.report(rows)["strategies"]["direction"]
                self.assertEqual(stats["recovery_ms"], [])
                self.assertEqual(stats["recovery_censored"], 1)

    def test_all_strategies_yield_to_manual_and_never_recommend_during_burst(self):
        rows = moving_target() + [
            observation(125, person(1, 25), manual=True, target_slot=1),
            observation(150, person(2, 30), manual=False, target_slot=2),
            observation(175, person(0, 35), phase="burst", target_slot=0),
            observation(200, person(1, 40), phase="idle", target_slot=1),
        ]
        multi = self.run_replay(rows, "--strategy", "all")
        for group in multi[5:]:
            for decision in group["decisions"].values():
                self.assertIsNone(decision["slot"])
        self.assertEqual(self.report(rows)["labelled"], 5)


if __name__ == "__main__":
    unittest.main()
