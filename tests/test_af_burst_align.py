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
DEPTH_TRIAL_COLUMNS = ("lens", "aperture", "motion", "af_config", "depth_trace")
DEPTH_PHOTO_COLUMNS = ("motion_phase", "miss_reason")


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


def depth_trial(trial_id, motion, count, *, lens="Meike 85", drive="H", aperture=1.8,
                trace="", depth_trace="", t0="", tol=""):
    return (*trial(trial_id, drive, "preselect", 2000, count, trace, t0, tol),
            lens, aperture, motion, "FOCUS/default", depth_trace)


def depth_photo(trial_id, frame_idx, label, *, phase="", reason="", offset=""):
    return (*photo(trial_id, frame_idx, label, offset), phase, reason)


class BurstAlignmentTests(unittest.TestCase):
    @staticmethod
    def write_csv(path, columns, rows):
        with path.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(columns)
            writer.writerows(rows)

    def run_cli(self, trials, photos, trace=None, *, depth=False, samples=None, options=()):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            inputs = root / "inputs"
            inputs.mkdir()
            trials_path = inputs / "trials.csv"
            photos_path = inputs / "photos.csv"
            self.write_csv(trials_path, TRIAL_COLUMNS + (DEPTH_TRIAL_COLUMNS if depth else ()), trials)
            self.write_csv(photos_path, PHOTO_COLUMNS + (DEPTH_PHOTO_COLUMNS if depth else ()), photos)
            if trace is not None:
                capture = inputs / "captures"
                capture.mkdir()
                (capture / "af.jsonl").write_text(
                    "".join(json.dumps(row) + "\n" for row in trace),
                    encoding="utf-8-sig",
                )
            if samples is not None:
                (inputs / "depth.jsonl").write_text(
                    "".join(json.dumps(row) + "\n" for row in samples), encoding="utf-8",
                )
            return subprocess.run(
                [sys.executable, "-X", "utf8", str(ALIGN), str(trials_path), str(photos_path), *options],
                cwd=root, capture_output=True, text=True, encoding="utf-8", timeout=10,
            )

    def report(self, trials, photos, trace=None, **kwargs):
        result = self.run_cli(trials, photos, trace, **kwargs)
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
        self.assertNotIn("depth", report)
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


    def test_depth_groups_keep_configurations_and_signed_evidence_separate(self):
        report = self.report(
            [depth_trial("near", "approach", 4), depth_trial("far", "recede", 2),
             depth_trial("none", "approach", 0), depth_trial("mid", "approach", 0, drive="M"),
             depth_trial("wide", "approach", 0, lens="35"),
             depth_trial("stopped_down", "approach", 0, aperture=2.8)],
            [depth_photo("near", 1, "miss", reason="back"),
             depth_photo("near", 2, "miss", reason="motion_blur"),
             depth_photo("near", 3, "miss", reason="back"),
             depth_photo("near", 4, "sharp"),
             depth_photo("far", 1, "miss", reason="front"),
             depth_photo("far", 2, "miss", reason="back")],
            depth=True,
        )
        near, far, mid, wide, stopped_down = report["depth"]["groups"]
        self.assertEqual(near["metrics"]["zero_frame_trials"], 1)
        self.assertEqual(near["metrics"]["sharp_per_second"], 0.25)
        self.assertEqual(near["longest_focus_miss_run"], 1)
        near_phase = near["phases"]["approach"]
        self.assertEqual(near_phase["lag_consistent_frames"], 2)
        self.assertEqual(near_phase["lag_consistent_trials"], 1)
        self.assertEqual(near_phase["lag_consistent_target_selected_frames"], 0)
        self.assertEqual(near_phase["miss_reasons"]["motion_blur"], 1)
        self.assertEqual(far["phases"]["recede"]["lag_consistent_frames"], 1)
        self.assertEqual(far["phases"]["recede"]["lag_opposite_frames"], 1)
        self.assertEqual((mid["drive_mode"], wide["lens"], stopped_down["aperture"]), ("M", "35", 2.8))

    def test_recovery_uses_separate_stop_and_eye_return_phases(self):
        report = self.report(
            [depth_trial("stop", "stop", 4), depth_trial("turn", "turn", 3)],
            [depth_photo("stop", 1, "miss", phase="approach", reason="back"),
             depth_photo("stop", 2, "miss", phase="post_stop", reason="back"),
             depth_photo("stop", 3, "unknown", phase="post_stop"),
             depth_photo("stop", 4, "sharp", phase="post_stop"),
             depth_photo("turn", 1, "unknown", phase="eye_hidden"),
             depth_photo("turn", 2, "miss", phase="eye_returned"),
             depth_photo("turn", 3, "sharp", phase="eye_returned")],
            depth=True,
        )
        stop, turn = report["trials"]
        recovery = stop["depth"]["metrics"]["recovery"]["post_stop"]
        self.assertEqual(recovery["first_sharp_frame"], 4)
        self.assertEqual(recovery["misses_before_first_sharp"], 1)
        self.assertEqual(recovery["unknown_before_first_sharp"], 1)
        self.assertIsNone(stop["photos"][1]["depth"]["lag_direction"])
        self.assertEqual(turn["depth"]["metrics"]["recovery"]["eye_returned"]["first_sharp_frame"], 3)

    def test_wide_sparse_box_window_does_not_confirm_selected_subject(self):
        report = self.report(
            [depth_trial("a", "approach", 1, trace="captures/af.jsonl", t0=455, tol=445)],
            [depth_photo("a", 1, "miss", reason="back")],
            [observation(0, 2),
             observation(50, 52, person(0), target_slot=0, selected_slot=0),
             observation(1000, 1002)],
            depth=True,
        )
        frame = report["trials"][0]["photos"][0]
        self.assertEqual(frame["alignment_status"], "uncertain")
        self.assertEqual(frame["depth"]["camera_selection"], "unknown")
        self.assertEqual(frame["depth"]["lag_direction"], "consistent")

    def test_causal_replay_keeps_good_approach_and_bad_stop_outcomes(self):
        samples = [{"t_ms": t, "target_pos": min(t, 100), "lens_pos": min(t, 100) - 5,
                    "track_id": "subject"} for t in range(0, 151, 10)]
        report = self.report(
            [depth_trial("a", "stop", 2, depth_trace="depth.jsonl", t0=80, tol=5)],
            [depth_photo("a", 1, "sharp", phase="approach"),
             depth_photo("a", 2, "miss", phase="post_stop", reason="front", offset=60)],
            depth=True, samples=samples, options=("--depth-lead-ms", "55"),
        )
        first, second = [f["depth"]["telemetry"] for f in report["trials"][0]["photos"]]
        self.assertEqual(first["observed_lens_minus_target_range"], [-5, -5])
        self.assertEqual(first["prediction"]["input_times_ms"], [0, 10, 20])
        self.assertEqual(first["prediction"]["score"], "better")
        self.assertEqual(second["prediction"]["predicted_target"], 140)
        self.assertEqual(second["prediction"]["score"], "worse")

    def test_depth_replay_does_not_score_through_gaps_or_changes_of_track(self):
        for samples, status in (
            ([{"t_ms": t, "target_pos": t, "lens_pos": t, "track_id": "a"} for t in (10, 190)],
             "missing_or_discontinuous_reference"),
            ([{"t_ms": t, "target_pos": t, "lens_pos": t, "track_id": "a" if t < 100 else "b"}
              for t in range(0, 141, 10)], "missing_or_discontinuous_reference"),
            ([{"t_ms": t, "target_pos": t, "lens_pos": t, "track_id": "a"}
              for t in range(0, 96, 5)], "unbracketed"),
        ):
            with self.subTest(status=status):
                report = self.report(
                    [depth_trial("a", "approach", 1, depth_trace="depth.jsonl", t0=100, tol=5)],
                    [depth_photo("a", 1, "unknown")], depth=True, samples=samples,
                    options=("--depth-lead-ms", "25"),
                )
                telemetry = report["trials"][0]["photos"][0]["depth"]["telemetry"]
                self.assertEqual(telemetry, {"status": status})

    def test_depth_rejects_inconsistent_labels_and_corrupt_telemetry(self):
        result = self.run_cli(
            [depth_trial("t", "turn", 1)], [depth_photo("t", 1, "miss", phase="eye_hidden")],
            depth=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("eye_hidden requires", result.stderr)
        result = self.run_cli(
            [depth_trial("a", "approach", 1, depth_trace="depth.jsonl", t0=1, tol=0)],
            [depth_photo("a", 1, "sharp")], depth=True,
            samples=[{"t_ms": 1, "lens_pos": 10, "target_pos": 10}],
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertRegex(result.stderr, r"depth\.jsonl: line 1:.*track_id")


if __name__ == "__main__":
    unittest.main()
