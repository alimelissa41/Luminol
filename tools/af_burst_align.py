#!/usr/bin/env python3
"""Align blind-reviewed stills with host AF read windows and summarize a 2x2 trial."""

from __future__ import annotations

import argparse
import csv
import json
import math
from dataclasses import dataclass
from pathlib import Path

if __package__:
    from .af_burst_depth import (MISS_REASONS, MOTION_PHASES, depth_groups, photo_depth_report,
                                 trial_depth_report)
    from .af_burst_observations import load_trace
    from .af_depth_replay import load_depth_trace
else:
    from af_burst_depth import (MISS_REASONS, MOTION_PHASES, depth_groups, photo_depth_report,
                                trial_depth_report)
    from af_burst_observations import load_trace
    from af_depth_replay import load_depth_trace


DRIVE_MODES = ("H", "M")
SELECTION_MODES = ("auto", "preselect")
LABELS = {
    "sharp": "sharp", "miss": "miss", "unknown": "unknown",
    "\u6e05": "sharp", "\u5931": "miss", "\uff1f": "unknown", "?": "unknown",
}


@dataclass
class Trial:
    trial_id: str
    drive_mode: str
    selection_mode: str
    hold_ms: float
    frame_count: int
    trace: str
    t0_ms: float | None
    sync_tol_ms: float | None
    lens: str = ""
    aperture: float | None = None
    motion: str = ""
    af_config: str = ""
    depth_trace: str = ""


@dataclass
class Photo:
    frame_idx: int
    sharp_label: str
    offset_ms: float | None
    offset_tol_ms: float
    filename: str
    motion_phase: str = ""
    miss_reason: str | None = None


def number(row, key, optional=False):
    value = row.get(key, "")
    if optional and not value:
        return None
    try:
        result = float(value)
    except ValueError:
        raise ValueError(f"{key} must be a finite nonnegative number") from None
    if not math.isfinite(result) or result < 0:
        raise ValueError(f"{key} must be a finite nonnegative number")
    return result


def integer(row, key, minimum):
    value = row[key]
    if not value.isascii() or not value.isdecimal():
        raise ValueError(f"{key} must be an integer >= {minimum}")
    result = int(value)
    if result < minimum:
        raise ValueError(f"{key} must be an integer >= {minimum}")
    return result


def csv_rows(path, required):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        try:
            header = reader.fieldnames or []
            if "" in header or len(header) != len(set(header)):
                raise ValueError("blank or duplicate CSV header")
            missing = required - set(header)
            if missing:
                raise ValueError(f"missing columns: {', '.join(sorted(missing))}")
            for row in reader:
                if None in row or None in row.values():
                    raise ValueError("wrong number of columns")
                yield reader.line_num, {key: value.strip() for key, value in row.items()}
        except (csv.Error, ValueError) as exc:
            raise ValueError(f"{path}:{reader.line_num or 1}: {exc}") from exc


def read_trials(path):
    trials = {}
    required = {"trial_id", "drive_mode", "selection_mode", "hold_ms", "frame_count"}
    for line, row in csv_rows(path, required):
        try:
            trial_id = row["trial_id"]
            if not trial_id or trial_id in trials:
                raise ValueError("trial_id must be nonempty and unique")
            if row["drive_mode"] not in DRIVE_MODES:
                raise ValueError("drive_mode must be H or M")
            if row["selection_mode"] not in SELECTION_MODES:
                raise ValueError("selection_mode must be auto or preselect")
            hold_ms = number(row, "hold_ms")
            if not hold_ms:
                raise ValueError("hold_ms must be positive")
            frame_count = integer(row, "frame_count", 0)
            trace = row.get("trace", "")
            lens, motion = row.get("lens", ""), row.get("motion", "")
            aperture = number(row, "aperture", optional=True)
            af_config, depth_trace = row.get("af_config", ""), row.get("depth_trace", "")
            if lens or motion or aperture is not None or af_config or depth_trace:
                if not lens or not aperture or motion not in MOTION_PHASES:
                    raise ValueError("depth trials require lens, positive aperture, and motion "
                                     "(static, approach, recede, stop, or turn)")
            t0 = number(row, "t0_ms", optional=True)
            tol = number(row, "sync_tol_ms", optional=True)
            if (t0 is None) != (tol is None):
                raise ValueError("t0_ms and sync_tol_ms must be supplied together")
            if t0 is not None and not (trace or depth_trace):
                raise ValueError("a synchronization anchor requires a trace or depth_trace")
            if t0 is not None and not math.isfinite(t0 + tol):
                raise ValueError("exposure window must be finite")
            trials[trial_id] = Trial(trial_id, row["drive_mode"], row["selection_mode"],
                                     hold_ms, frame_count, trace, t0, tol, lens, aperture,
                                     motion, af_config, depth_trace)
        except ValueError as exc:
            raise ValueError(f"{path}:{line}: {exc}") from exc
    if not trials:
        raise ValueError(f"{path}:1: no trials")
    return trials


def read_photos(path, trials):
    required = {"trial_id", "frame_idx", "sharp_label"}
    photos = {trial_id: {} for trial_id in trials}
    for line, row in csv_rows(path, required):
        try:
            trial_id = row["trial_id"]
            if trial_id not in trials:
                raise ValueError(f"unknown trial_id {trial_id!r}")
            frame = integer(row, "frame_idx", 1)
            if frame > trials[trial_id].frame_count:
                raise ValueError("frame_idx exceeds the trial's frame_count")
            if frame in photos[trial_id]:
                raise ValueError(f"duplicate frame_idx {frame} for trial {trial_id!r}")
            label = LABELS.get(row["sharp_label"])
            if label is None:
                raise ValueError("sharp_label must be sharp, miss, unknown, or its Chinese label")
            phase, reason = row.get("motion_phase", ""), row.get("miss_reason", "")
            motion = trials[trial_id].motion
            if phase or reason:
                if not motion:
                    raise ValueError("motion_phase and miss_reason require depth trial metadata")
                if phase and phase not in (*MOTION_PHASES[motion], "unknown"):
                    raise ValueError(f"invalid motion_phase {phase!r} for motion {motion!r}")
                if phase == "eye_hidden" and label != "unknown":
                    raise ValueError("eye_hidden requires an unknown sharp_label")
                if reason and (label != "miss" or reason not in MISS_REASONS):
                    raise ValueError("miss_reason requires a miss label and a supported reason")
            if motion and not phase:
                phases = MOTION_PHASES[motion]
                phase = phases[0] if motion != "stop" else "unknown"
            offset = number(row, "offset_ms", optional=True)
            offset_tol = number(row, "offset_tol_ms", optional=True)
            if frame == 1:
                if offset not in (None, 0):
                    raise ValueError("frame 1 must have offset_ms 0 or blank")
                offset = 0.0
            if offset is None and offset_tol is not None:
                raise ValueError("offset_tol_ms requires offset_ms")
            photos[trial_id][frame] = Photo(frame, label, offset, offset_tol or 0.0,
                                            row.get("filename", ""), phase,
                                            (reason or "unknown") if label == "miss" else None)
        except ValueError as exc:
            raise ValueError(f"{path}:{line}: {exc}") from exc

    ordered = {}
    for trial_id, trial in trials.items():
        frames = photos[trial_id]
        if len(frames) != trial.frame_count:
            raise ValueError(f"{path}: trial {trial_id!r} expects {trial.frame_count} photos, "
                             f"found {len(frames)}")
        ordered[trial_id] = sorted(frames.values(), key=lambda photo: photo.frame_idx)
        previous = None
        for photo in ordered[trial_id]:
            offset = photo.offset_ms
            if offset is not None:
                if previous is not None and offset < previous:
                    raise ValueError(f"{path}: trial {trial_id!r} frame {photo.frame_idx}: "
                                     "known offsets must be nondecreasing")
                if trial.t0_ms is not None and not math.isfinite(
                    trial.t0_ms + offset + trial.sync_tol_ms + photo.offset_tol_ms
                ):
                    raise ValueError(f"{path}: trial {trial_id!r} frame {photo.frame_idx}: "
                                     "exposure window must be finite")
                previous = offset
    return ordered


def metrics(trials):
    first = [trial["photos"][0]["sharp_label"] for trial in trials if trial["photos"]]
    followup = [photo["sharp_label"] for trial in trials for photo in trial["photos"][1:]]
    first_sharp = first.count("sharp")
    followup_sharp = followup.count("sharp")
    followup_judged = followup_sharp + followup.count("miss")
    held_ms = math.fsum(trial["hold_ms"] for trial in trials)
    return {
        "trial_count": len(trials),
        "hold_ms": held_ms,
        "frame_count": len(first) + len(followup),
        "zero_frame_trials": len(trials) - len(first),
        "first_sharp_trials": first_sharp,
        "first_unknown_trials": first.count("unknown"),
        "followup_sharp_frames": followup_sharp,
        "followup_judged_frames": followup_judged,
        "followup_unknown_frames": followup.count("unknown"),
        "first_sharp_rate": first_sharp / len(trials) if trials else None,
        "followup_sharp_rate": followup_sharp / followup_judged if followup_judged else None,
        "sharp_per_second": 1000 * (first_sharp + followup_sharp) / held_ms if held_ms else None,
    }


def align_photo(trial, photo, trace, max_gap_ms=None):
    result = {
        "frame_idx": photo.frame_idx,
        "filename": photo.filename or None,
        "sharp_label": photo.sharp_label,
        "offset_ms": photo.offset_ms,
        "offset_tol_ms": photo.offset_tol_ms,
        "exposure_window_ms": None,
        "observations": None,
        "finding": None,
    }
    if not (trial.trace or trial.depth_trace):
        result["alignment_status"] = "no_trace"
    elif trial.t0_ms is None:
        result["alignment_status"] = "no_anchor"
    elif photo.offset_ms is None:
        result["alignment_status"] = "no_photo_time"
    else:
        center = trial.t0_ms + photo.offset_ms
        tolerance = trial.sync_tol_ms + photo.offset_tol_ms
        lo, hi = center - tolerance, center + tolerance
        result["exposure_window_ms"] = [lo, hi]
        if trace is None:
            result["alignment_status"] = "no_trace"
        else:
            observation = trace.window(lo, hi, max_gap_ms)
            result.update(observations=observation, alignment_status=observation["status"])
    return result


def annotate_findings(photos):
    first_sharp = bool(photos) and photos[0]["sharp_label"] == "sharp"
    known = ("target", "other", "none")
    previous_selection = previous_window = None
    for photo in photos:
        observed = photo["observations"] if photo["alignment_status"] == "matched" else {}
        selected = observed.get("camera_selection")
        window = photo["exposure_window_ms"]
        ordered = (previous_window is not None and window is not None
                   and previous_window[1] < window[0])
        photo["switched_away_since_previous"] = (
            previous_selection == "target" and selected == "other"
            if ordered and previous_selection in known and selected in known else None
        )
        previous_selection, previous_window = selected, window
        if photo["sharp_label"] != "miss":
            continue
        if photo["frame_idx"] == 1 and observed.get("candidate_presence") == "absent":
            photo["finding"] = "first_miss_no_candidates_observed"
        elif selected == "other":
            photo["finding"] = "miss_other_subject_selected"
        elif photo["frame_idx"] > 1 and first_sharp and selected == "target":
            photo["finding"] = "later_miss_target_selected"
        elif observed.get("target_presence") == "absent":
            photo["finding"] = "miss_target_absent"


def build_report(trials_path, photos_path, *, depth_lead_ms=None, max_sample_gap_ms=50.0):
    if not math.isfinite(max_sample_gap_ms) or max_sample_gap_ms <= 0:
        raise ValueError("max_sample_gap_ms must be finite and positive")
    if depth_lead_ms is not None and (not math.isfinite(depth_lead_ms) or depth_lead_ms <= 0):
        raise ValueError("depth_lead_ms must be finite and positive")
    trials = read_trials(trials_path)
    photos = read_photos(photos_path, trials)
    traces, depth_traces = {}, {}
    result = []
    for trial in trials.values():
        trace = None
        if trial.trace and trial.t0_ms is not None and trial.frame_count:
            path = (trials_path.parent / trial.trace).resolve()
            if path not in traces:
                traces[path] = load_trace(path)
            trace = traces[path]
        depth_trace = None
        if trial.depth_trace and trial.frame_count:
            path = (trials_path.parent / trial.depth_trace).resolve()
            if path not in depth_traces:
                depth_traces[path] = load_depth_trace(path)
            depth_trace = depth_traces[path]
        frames = []
        for photo in photos[trial.trial_id]:
            frame = align_photo(trial, photo, trace, max_sample_gap_ms if trial.motion else None)
            if trial.motion:
                frame["depth"] = photo_depth_report(frame, photo.motion_phase, photo.miss_reason,
                                                    depth_trace, max_sample_gap_ms, depth_lead_ms)
            frames.append(frame)
        annotate_findings(frames)
        report = {
            "trial_id": trial.trial_id, "drive_mode": trial.drive_mode,
            "selection_mode": trial.selection_mode, "trace": trial.trace or None,
            "t0_ms": trial.t0_ms, "sync_tol_ms": trial.sync_tol_ms,
            "hold_ms": trial.hold_ms, "frame_count": trial.frame_count, "photos": frames,
        }
        report["metrics"] = metrics([report])
        if trial.motion:
            report["depth"] = {
                "lens": trial.lens, "aperture": trial.aperture, "motion": trial.motion,
                "af_config": trial.af_config or None, "depth_trace": trial.depth_trace or None,
                "metrics": trial_depth_report(frames),
            }
        result.append(report)
    groups = [
        {"drive_mode": drive, "selection_mode": selection,
         "metrics": metrics([trial for trial in result if trial["drive_mode"] == drive
                             and trial["selection_mode"] == selection])}
        for drive in DRIVE_MODES for selection in SELECTION_MODES
    ]
    report = {"overall": metrics(result), "groups": groups, "trials": result}
    if any(trial.motion for trial in trials.values()):
        report["depth"] = {
            "lead_ms": depth_lead_ms, "max_sample_gap_ms": max_sample_gap_ms,
            "groups": depth_groups(result, metrics),
        }
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trials", type=Path, help="trial CSV with one row per shutter hold")
    parser.add_argument("photos", type=Path, help="blind-review CSV with one row per photo")
    parser.add_argument("--depth-lead-ms", type=float,
                        help="positive lead time for scoring offline depth predictions")
    parser.add_argument("--max-sample-gap-ms", type=float, default=50.0,
                        help="largest allowed gap or exposure uncertainty for depth evidence")
    args = parser.parse_args()
    try:
        report = build_report(args.trials, args.photos, depth_lead_ms=args.depth_lead_ms,
                              max_sample_gap_ms=args.max_sample_gap_ms)
        print(json.dumps(report, indent=2, allow_nan=False))
    except (OSError, ValueError, OverflowError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
