"""Summarize reviewed focus errors by motion phase and lens configuration."""

from collections import Counter, defaultdict
from itertools import groupby


MOTION_PHASES = {
    "static": ("static",),
    "approach": ("approach",),
    "recede": ("recede",),
    "stop": ("approach", "recede", "post_stop"),
    "turn": ("turn", "eye_hidden", "eye_returned"),
}
MISS_REASONS = ("front", "back", "motion_blur", "other", "unknown")
LAG_DIRECTION = {"approach": "back", "recede": "front"}


def camera_selection(frame):
    if frame["alignment_status"] == "matched":
        return frame["observations"]["camera_selection"]
    return "unknown"


def photo_depth_report(frame, phase, miss_reason, trace, max_gap_ms, lead_ms):
    selection = camera_selection(frame)
    lag = None
    if phase in LAG_DIRECTION and miss_reason in ("front", "back"):
        if selection in ("other", "none", "mixed"):
            lag = "selection_unresolved"
        else:
            lag = "consistent" if miss_reason == LAG_DIRECTION[phase] else "opposite"
    telemetry = None
    if trace is not None:
        window = frame["exposure_window_ms"]
        if phase == "eye_hidden":
            telemetry = {"status": "no_visible_eye_reference"}
        elif window is None:
            telemetry = {"status": frame["alignment_status"]}
        else:
            telemetry = trace.evaluate(*window, max_gap_ms, lead_ms)
    return {
        "motion_phase": phase,
        "miss_reason": miss_reason,
        "camera_selection": selection,
        "lag_direction": lag,
        "telemetry": telemetry,
    }


def measured_frames(frames):
    counts = Counter(frame["sharp_label"] for frame in frames)
    reasons = Counter(frame["depth"]["miss_reason"] for frame in frames
                      if frame["sharp_label"] == "miss")
    # Keep ambiguities and abstentions visible when counting replay outcomes.
    replay_counts = Counter()
    for frame in frames:
        telemetry = frame["depth"]["telemetry"]
        if telemetry is not None:
            prediction = telemetry.get("prediction")
            key = (prediction.get("score", prediction["status"])
                   if prediction else telemetry["status"])
            replay_counts[key] += 1
    return {
        "frame_count": len(frames),
        "sharp_frames": counts["sharp"],
        "miss_frames": counts["miss"],
        "unknown_frames": counts["unknown"],
        "miss_reasons": {reason: reasons[reason] for reason in MISS_REASONS},
        "lag_consistent_frames": sum(frame["depth"]["lag_direction"] == "consistent"
                                     for frame in frames),
        "lag_opposite_frames": sum(frame["depth"]["lag_direction"] == "opposite"
                                   for frame in frames),
        "lag_consistent_target_selected_frames": sum(
            frame["depth"]["lag_direction"] == "consistent"
            and frame["depth"]["camera_selection"] == "target" for frame in frames
        ),
        "lag_opposite_target_selected_frames": sum(
            frame["depth"]["lag_direction"] == "opposite"
            and frame["depth"]["camera_selection"] == "target" for frame in frames
        ),
        "selection_unresolved_frames": sum(frame["depth"]["lag_direction"] == "selection_unresolved"
                                           for frame in frames),
        "replay_outcomes": dict(replay_counts),
    }


def longest_focus_miss_run(frames):
    misses = (frame["depth"]["miss_reason"] in ("front", "back")
              and frame["depth"]["motion_phase"] != "eye_hidden" for frame in frames)
    return max((sum(1 for _ in run) for miss, run in groupby(misses) if miss), default=0)


def trial_depth_report(frames):
    summary = measured_frames(frames)
    summary["longest_focus_miss_run"] = longest_focus_miss_run(frames)
    recovery = {}
    for phase in ("post_stop", "eye_returned"):
        # Recoveries are measured within the first contiguous labelled phase.
        segment = next((list(run) for key, run in groupby(
            frames, key=lambda frame: frame["depth"]["motion_phase"]
        ) if key == phase), [])
        if segment:
            first_sharp = next((index for index, frame in enumerate(segment)
                                if frame["sharp_label"] == "sharp"), len(segment))
            prefix = segment[:first_sharp]
            recovery[phase] = {
                "first_reviewed_frame": segment[0]["frame_idx"],
                "first_sharp_frame": (
                    segment[first_sharp]["frame_idx"] if first_sharp < len(segment) else None
                ),
                "misses_before_first_sharp": sum(frame["sharp_label"] == "miss" for frame in prefix),
                "focus_misses_before_first_sharp": sum(
                    frame["depth"]["miss_reason"] in ("front", "back") for frame in prefix
                ),
                "unknown_before_first_sharp": sum(frame["sharp_label"] == "unknown" for frame in prefix),
            }
    summary["recovery"] = recovery
    return summary


def depth_groups(trials, metrics):
    groups = defaultdict(list)
    keys = ("lens", "aperture", "drive_mode", "selection_mode", "af_config", "motion")
    for trial in trials:
        if "depth" in trial:
            settings = {**trial["depth"], **trial}
            groups[tuple(settings[key] for key in keys)].append(trial)

    results = []
    for values, runs in groups.items():
        frames = [frame for trial in runs for frame in trial["photos"]]
        by_phase = {}
        for phase in (*MOTION_PHASES[values[-1]], "unknown"):
            members = [frame for frame in frames if frame["depth"]["motion_phase"] == phase]
            if not members:
                continue
            by_phase[phase] = measured_frames(members)
            for direction in ("consistent", "opposite"):
                by_phase[phase][f"lag_{direction}_trials"] = sum(
                    any(frame["depth"]["motion_phase"] == phase
                        and frame["depth"]["lag_direction"] == direction for frame in trial["photos"])
                    for trial in runs
                )
        results.append({**dict(zip(keys, values)), "metrics": metrics(runs),
                        "depth_metrics": measured_frames(frames), "phases": by_phase,
                        "longest_focus_miss_run": max(
                            trial["depth"]["metrics"]["longest_focus_miss_run"] for trial in runs
                        )})
    return results
