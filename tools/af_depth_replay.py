"""Compare a causal linear prediction with holding the last target estimate."""

from __future__ import annotations

import json
import math
from bisect import bisect_left, bisect_right
from dataclasses import dataclass


@dataclass(frozen=True)
class DepthSample:
    t_ms: float
    lens_pos: float
    target_pos: float | None
    track_id: str | None


def finite_number(value):
    return type(value) in (int, float) and math.isfinite(value)


class DepthTrace:
    """Already timestamped and calibrated samples in one lens's position units."""

    def __init__(self, samples):
        self.samples = samples
        self.times = [sample.t_ms for sample in samples]

    def evaluate(self, lo, hi, max_gap_ms, lead_ms):
        # Two bounds matter independently: photo time uncertainty and trace density.
        if hi - lo > max_gap_ms:
            return {"status": "wide_exposure_window"}
        first = bisect_right(self.times, lo) - 1
        last = bisect_left(self.times, hi)
        if first < 0 or last >= len(self.times):
            return {"status": "unbracketed"}
        reference = self.samples[first:last + 1]
        if not continuous(reference, max_gap_ms):
            return {"status": "missing_or_discontinuous_reference"}
        targets = [sample.target_pos for sample in reference]
        errors = [sample.lens_pos - sample.target_pos for sample in reference]
        if not all(math.isfinite(error) for error in errors):
            return {"status": "nonfinite_reference_error"}
        result = {
            "status": "supported",
            "reference_times_ms": [reference[0].t_ms, reference[-1].t_ms],
            "reference_target_range": [min(targets), max(targets)],
            "observed_lens_minus_target_range": [min(errors), max(errors)],
        }
        if lead_ms is not None:
            result["prediction"] = self.predict(lo, hi, first, last, max_gap_ms, lead_ms,
                                                result["reference_target_range"])
        return result

    def predict(self, lo, hi, first, last, max_gap_ms, lead_ms, target_range):
        cutoff = lo - lead_ms
        stop = bisect_right(self.times, cutoff)
        history = self.samples[max(0, stop - 3):stop]
        if len(history) < 3 or cutoff - history[-1].t_ms > max_gap_ms:
            return {"status": "insufficient_history"}
        # Never use an exposure or later sample to fit the predicted position.
        # Continuity up to the reference is an offline scoring condition only.
        if not continuous(history, max_gap_ms):
            return {"status": "invalid_history"}
        a, b, c = history
        first_delta = b.target_pos - a.target_pos
        last_delta = c.target_pos - b.target_pos
        if not (first_delta > 0 and last_delta > 0 or first_delta < 0 and last_delta < 0):
            return {"status": "abstained_nonmonotonic"}
        if not continuous(self.samples[min(stop - 1, first):last + 1], max_gap_ms):
            return {"status": "discontinuous_before_reference"}
        center = lo + (hi - lo) / 2
        speed = (c.target_pos - a.target_pos) / (c.t_ms - a.t_ms)
        held = c.target_pos
        predicted = held + speed * (center - c.t_ms)
        if not finite_number(predicted):
            return {"status": "nonfinite_prediction"}
        reference_min, reference_max = target_range
        # Absolute error is lower for the estimate on the same side of the
        # midpoint as the reference. Require agreement across the range.
        midpoint = predicted / 2 + held / 2
        if predicted == held or reference_min == midpoint == reference_max:
            score = "tie"
        elif reference_min <= midpoint <= reference_max:
            score = "ambiguous"
        else:
            score = "better" if (reference_min > midpoint) == (predicted > held) else "worse"
        return {
            "status": "scored",
            "input_times_ms": [a.t_ms, b.t_ms, c.t_ms],
            "held_target": held,
            "predicted_target": predicted,
            "score": score,
        }


def continuous(samples, max_gap_ms):
    track = samples[0].track_id
    return (track is not None
            and all(sample.target_pos is not None and sample.track_id == track for sample in samples)
            and all(b.t_ms - a.t_ms <= max_gap_ms for a, b in zip(samples, samples[1:])))


def load_depth_trace(path):
    samples = []
    with path.open(encoding="utf-8-sig") as stream:
        for line_number, line in enumerate(stream, 1):
            try:
                row = json.loads(line)
                if not isinstance(row, dict) or not {"t_ms", "lens_pos", "target_pos"} <= row.keys():
                    raise ValueError("expected t_ms, lens_pos, and target_pos")
                t_ms = row["t_ms"]
                lens_pos = row["lens_pos"]
                target = row["target_pos"]
                track = row.get("track_id")
                if not finite_number(t_ms) or t_ms < 0 or not finite_number(lens_pos):
                    raise ValueError("t_ms must be nonnegative and lens_pos must be finite")
                if target is not None and (not finite_number(target)
                                           or not isinstance(track, str) or not track.strip()):
                    raise ValueError("valid target_pos requires a finite value and a track_id")
                t_ms = float(t_ms)
                if samples and t_ms <= samples[-1].t_ms:
                    raise ValueError("sample times must be strictly increasing")
                samples.append(DepthSample(t_ms, float(lens_pos),
                                           float(target) if target is not None else None,
                                           track if target is not None else None))
            except (ValueError, OverflowError, RecursionError) as exc:
                raise ValueError(f"{path}: line {line_number}: {exc}") from exc
    return DepthTrace(samples)
