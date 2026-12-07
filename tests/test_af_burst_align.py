"""Exercise the burst alignment CLI using synthetic reads and blind-review CSVs."""

import csv
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ALIGN = Path(__file__).resolve().parents[1] / "tools" / "af_burst_align.py"
TRIAL_COLUMNS = (
    "trial_id", "drive_mode", "selection_mode", "hold_ms", "frame_count",
    "trace", "t0_ms", "sync_tol_ms",
)
PHOTO_COLUMNS = (
    "trial_id", "frame_idx", "sharp_label", "offset_ms", "offset_tol_ms", "filename",
)


def person(slot):
    x = 70 * slot
    return {"slot": slot, "flag": 1, "rect": [x, 0, x + 40, 40]}


def observation(start, end, *boxes, **annotations):
    return {"t_ms": start, "end_ms": end, "boxes": list(boxes), **annotations}


def trial(trial_id, drive_mode, selection_mode, hold_ms, frame_count,
          trace="", t0_ms="", sync_tol_ms=""):
    return (trial_id, drive_mode, selection_mode, hold_ms, frame_count,
            trace, t0_ms, sync_tol_ms)


def photo(trial_id, frame_idx, label, offset="", tolerance="", filename=""):
    return (trial_id, frame_idx, label, offset, tolerance, filename)


class BurstAlignmentTests(unittest.TestCase):
    @staticmethod
    def write_csv(path, columns, rows):
        with path.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(columns)
            writer.writerows(rows)

    def run_cli(self, trials, photos, trace=None):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            inputs = root / "inputs"
            inputs.mkdir()
            trials_path = inputs / "trials.csv"
            photos_path = inputs / "photos.csv"
            self.write_csv(trials_path, TRIAL_COLUMNS, trials)
            self.write_csv(photos_path, PHOTO_COLUMNS, photos)
            if trace is not None:
                capture = inputs / "captures"
                capture.mkdir()
                (capture / "af.jsonl").write_text(
                    "".join(json.dumps(row) + "\n" for row in trace),
                    encoding="utf-8-sig",
                )
            return subprocess.run(
                [sys.executable, str(ALIGN), str(trials_path), str(photos_path)],
                cwd=root, capture_output=True, text=True, encoding="utf-8", timeout=10,
            )

    def report(self, trials, photos, trace=None):
        result = self.run_cli(trials, photos, trace)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def assert_error(self, trials, photos, pattern, trace=None):
        result = self.run_cli(trials, photos, trace)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertRegex(result.stderr, pattern)
        self.assertNotIn("Traceback", result.stderr)

    def test_trial_metrics_include_zero_frames_unknown_denom_and_all_four_cells(self):
        report = self.report(
            [
                trial("a", "H", "auto", 700, 4),
                trial("b", "H", "auto", 1300, 0),
                trial("c", "M", "preselect", 2000, 2),
            ],
            [
                photo("c", 2, "\u5931"),
                photo("a", 4, "sharp"),
                photo("a", 3, "\uff1f"),
                photo("a", 1, "\u6e05"),
                photo("c", 1, "unknown"),
                photo("a", 2, "miss"),
            ],
        )
        overall = report["overall"]
        self.assertEqual(overall["trial_count"], 3)
        self.assertEqual(overall["frame_count"], 6)
        self.assertEqual(overall["hold_ms"], 4000)
        self.assertEqual(overall["zero_frame_trials"], 1)
        self.assertEqual(overall["first_unknown_trials"], 1)
        self.assertEqual(overall["followup_unknown_frames"], 1)
        self.assertAlmostEqual(overall["first_sharp_rate"], 1 / 3)
        self.assertAlmostEqual(overall["followup_sharp_rate"], 1 / 3)
        self.assertEqual(overall["sharp_per_second"], 0.5)

        groups = {(cell["drive_mode"], cell["selection_mode"]): cell["metrics"]
                  for cell in report["groups"]}
        self.assertEqual(len(groups), 4)
        self.assertEqual(groups["H", "auto"]["first_sharp_rate"], 0.5)
        self.assertEqual(groups["H", "auto"]["followup_sharp_rate"], 0.5)
        self.assertEqual(groups["H", "auto"]["sharp_per_second"], 1)
        self.assertEqual(groups["M", "preselect"]["followup_sharp_rate"], 0)
        for cell in (("H", "preselect"), ("M", "auto")):
            for metric in ("first_sharp_rate", "followup_sharp_rate", "sharp_per_second"):
                self.assertIsNone(groups[cell][metric])
        a, b, c = report["trials"]
        self.assertEqual([row["frame_idx"] for row in a["photos"]], [1, 2, 3, 4])
        self.assertEqual(
            [row["sharp_label"] for row in a["photos"]],
            ["sharp", "miss", "unknown", "sharp"],
        )
        self.assertEqual(a["photos"][0]["alignment_status"], "no_trace")
        self.assertEqual(b["photos"], [])
        self.assertIsNone(b["metrics"]["followup_sharp_rate"])
        self.assertEqual(c["metrics"]["followup_sharp_rate"], 0)
        self.assertEqual(c["metrics"]["first_unknown_trials"], 1)

    def test_zero_frame_trial_accepts_header_only_photo_csv(self):
        report = self.report([trial("none", "M", "auto", 2000, 0)], [])
        self.assertEqual(report["trials"][0]["photos"], [])
        overall = report["overall"]
        self.assertEqual(overall["zero_frame_trials"], 1)
        self.assertEqual(overall["first_sharp_rate"], 0)
        self.assertIsNone(overall["followup_sharp_rate"])
        self.assertEqual(overall["sharp_per_second"], 0)

    def test_alignment_uses_closed_window_and_independent_photo_tolerance(self):
        report = self.report(
            [trial("a", "H", "auto", 1000, 4, "captures/af.jsonl", 100, 10)],
            [
                photo("a", 3, "miss", 200),
                photo("a", 1, "sharp", filename="P1000042.JPG"),
                photo("a", 4, "sharp"),
                photo("a", 2, "miss", 100, 5),
            ],
            [
                observation(80, 85, phase="half"),
                observation(90, 92, person(0), target_slot=0, selected_slot=0, phase="burst"),
                observation(108, 110, person(1), target_slot=1, selected_slot=1),
                observation(186, 212, person(0), person(1), target_slot=0, selected_slot=1),
                observation(298, 303, person(2), target_slot=2, selected_slot=2),
                observation(330, 335, phase="idle"),
            ],
        )
        first, second, third, untimed = report["trials"][0]["photos"]
        self.assertEqual(first["filename"], "P1000042.JPG")
        self.assertEqual(first["exposure_window_ms"], [90, 110])
        self.assertEqual(first["alignment_status"], "matched")
        self.assertEqual(first["observations"]["read_counts"]["complete_usable"], 2)
        self.assertEqual(first["observations"]["camera_selection"], "target")
        self.assertFalse(first["observations"]["switch_in_window"])

        self.assertEqual(second["exposure_window_ms"], [185, 215])
        self.assertEqual(second["observations"]["camera_selection"], "other")
        self.assertEqual(second["finding"], "miss_other_subject_selected")
        self.assertIs(second["switched_away_since_previous"], True)

        self.assertEqual(third["exposure_window_ms"], [290, 310])
        self.assertEqual(third["finding"], "later_miss_target_selected")
        self.assertIs(third["switched_away_since_previous"], False)
        self.assertEqual(untimed["alignment_status"], "no_photo_time")
        self.assertIsNone(untimed["exposure_window_ms"])
        self.assertIsNone(untimed["observations"])
        self.assertIsNone(untimed["switched_away_since_previous"])
        self.assertEqual(report["overall"]["sharp_per_second"], 2)

    def test_valid_empty_first_window_can_explain_miss_but_fault_cannot(self):
        trace = [
            observation(80, 85, phase="idle"),
            observation(99, 101, phase="burst", target_slot=None, selected_slot=None),
            observation(199, 201, boxes=None, error="short read"),
            observation(220, 225, phase="idle"),
        ]
        trials = [
            trial("empty", "H", "auto", 1000, 1, "captures/af.jsonl", 100, 10),
            trial("fault", "M", "auto", 1000, 1, "captures/af.jsonl", 200, 10),
        ]
        report = self.report(trials, [photo("empty", 1, "miss"), photo("fault", 1, "miss")], trace)
        empty, fault = (item["photos"][0] for item in report["trials"])
        self.assertEqual(empty["observations"]["candidate_presence"], "absent")
        self.assertEqual(empty["finding"], "first_miss_no_candidates_observed")
        self.assertEqual(fault["alignment_status"], "no_support")
        self.assertEqual(fault["observations"]["candidate_presence"], "unknown")
        self.assertIsNone(fault["finding"])

    def test_conflicting_camera_selection_preserves_within_window_switch_and_unknown_at_exposure(self):
        trace = [
            observation(80, 85, phase="idle"),
            observation(91, 95, person(0), phase="burst", target_slot=0, selected_slot=0),
            observation(105, 108, person(0), person(1), target_slot=0, selected_slot=1),
            observation(120, 125, phase="idle"),
        ]
        report = self.report(
            [trial("a", "M", "preselect", 500, 1, "captures/af.jsonl", 100, 10)],
            [photo("a", 1, "miss")],
            trace,
        )
        item = report["trials"][0]["photos"][0]
        self.assertEqual(item["observations"]["target_presence"], "present")
        self.assertEqual(item["observations"]["camera_selection"], "mixed")
        self.assertIs(item["observations"]["switch_in_window"], True)
        self.assertIsNone(item["finding"])

    def test_partial_or_unlabelled_samples_do_not_invent_subject_evidence(self):
        trace = [
            observation(80, 85, phase="idle"),
            observation(87, 92, person(0), phase="burst", target_slot=0, selected_slot=0),
            observation(97, 103, person(1)),
            observation(120, 125, phase="idle"),
        ]
        report = self.report(
            [
                trial("a", "M", "auto", 1000, 1, "captures/af.jsonl", 90, 1),
                trial("b", "H", "auto", 1000, 1, "captures/af.jsonl", 100, 10),
            ],
            [photo("a", 1, "miss"), photo("b", 1, "miss")],
            trace,
        )
        partial, unlabelled = (item["photos"][0] for item in report["trials"])
        self.assertEqual(partial["alignment_status"], "no_support")
        self.assertEqual(partial["observations"]["read_counts"]["partial"], 1)
        self.assertEqual(partial["observations"]["target_presence"], "unknown")
        self.assertEqual(unlabelled["alignment_status"], "uncertain")
        self.assertEqual(unlabelled["observations"]["target_presence"], "unknown")
        self.assertEqual(unlabelled["observations"]["camera_selection"], "unknown")
        for item in (partial, unlabelled):
            self.assertIsNone(item["finding"])

    def test_overlapping_photo_windows_cannot_report_ordered_selection_switch(self):
        report = self.report(
            [trial("a", "M", "preselect", 500, 2, "captures/af.jsonl", 100, 10)],
            [photo("a", 1, "sharp"), photo("a", 2, "miss", 15)],
            [
                observation(80, 85, phase="idle"),
                observation(98, 100, person(0), phase="burst", target_slot=0, selected_slot=0),
                observation(118, 120, person(0), person(1), target_slot=0, selected_slot=1),
                observation(135, 140, phase="idle"),
            ],
        )
        first, second = report["trials"][0]["photos"]
        self.assertEqual(first["observations"]["camera_selection"], "target")
        self.assertEqual(second["observations"]["camera_selection"], "other")
        self.assertEqual(second["exposure_window_ms"], [105, 125])
        self.assertIsNone(second["switched_away_since_previous"])

    def test_rejects_malformed_or_incomplete_experiment_tables(self):
        valid_trial = trial("a", "H", "auto", 500, 2)
        valid_photos = [photo("a", 1, "sharp"), photo("a", 2, "miss")]
        for invalid, diagnostic in (
            (trial("a", "L", "auto", 500, 2), "drive_mode"),
            (trial("a", "H", "tap", 500, 2), "selection_mode"),
            (trial("a", "H", "auto", "nan", 2), "hold_ms"),
            (trial("a", "H", "auto", 0, 2), "hold_ms"),
            (trial("a", "H", "auto", 500, 2, "captures/af.jsonl", 100), "sync_tol_ms"),
        ):
            with self.subTest(trial=invalid):
                self.assert_error([invalid], valid_photos, rf"trials\.csv:2:.*{diagnostic}")
        self.assert_error([valid_trial, valid_trial], valid_photos,
                          r"trials\.csv:3:.*trial_id")
        for invalid, diagnostic in (
            (photo("unknown", 2, "miss"), "unknown trial_id"),
            (photo("a", 1, "sharp"), "duplicate frame_idx"),
            (photo("a", 3, "miss"), "frame_count"),
            (photo("a", 2, "discarded"), "sharp_label"),
            (photo("a", 2, "miss", -1), "offset_ms"),
            (photo("a", 2, "miss", "", 10), "offset_tol_ms"),
        ):
            with self.subTest(photo=invalid):
                self.assert_error([valid_trial], [valid_photos[0], invalid],
                                  rf"photos\.csv:3:.*{diagnostic}")
        self.assert_error([valid_trial], valid_photos[:1], r"photos\.csv:.*expects 2 photos")

    def test_invalid_trace_annotation_identifies_file_and_line(self):
        trials = [trial("a", "M", "auto", 1000, 1, "captures/af.jsonl", 100, 10)]
        photos = [photo("a", 1, "miss")]
        trace = [
            observation(80, 85, phase="idle"),
            observation(99, 101, person(0), selected_slot=2, phase="burst"),
        ]
        self.assert_error(trials, photos, r"af\.jsonl:\s*(?:line )?2:.*selected_slot", trace)


if __name__ == "__main__":
    unittest.main()
