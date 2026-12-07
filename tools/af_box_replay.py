#!/usr/bin/env python3
"""Replay Luminol issue #72 AF rectangle observations on the host."""

import argparse
import json
import math
import sys
from pathlib import Path


def valid_time(value):
    return type(value) in (int, float) and 0 <= value <= sys.float_info.max


def validate_sample(row):
    if not isinstance(row, dict) or "boxes" not in row:
        raise ValueError("expected an object with t_ms, end_ms and boxes")
    start, end = row.get("t_ms"), row.get("end_ms")
    if not valid_time(start) or not valid_time(end) or end < start:
        raise ValueError("expected finite 0 <= t_ms <= end_ms")
    if "phase" in row and row["phase"] not in ("idle", "half", "burst"):
        raise ValueError("phase must be idle, half or burst")
    if type(row.get("manual", False)) is not bool:
        raise ValueError("manual must be a boolean")
    boxes = row["boxes"]
    if boxes is None and isinstance(row.get("error"), str) and row["error"]:
        return
    if not isinstance(boxes, list) or len(boxes) > 3 or "error" in row:
        raise ValueError("expected at most three boxes, or null with an error")
    seen = set()
    for box in boxes:
        if not isinstance(box, dict):
            raise ValueError("each box must be an object")
        slot, flag, rect = box.get("slot"), box.get("flag"), box.get("rect")
        if type(slot) is not int or not 0 <= slot < 3 or slot in seen:
            raise ValueError("slot must be unique and in 0..2")
        seen.add(slot)
        if type(flag) is not int or not 0 <= flag <= 255:
            raise ValueError("flag must be an unsigned byte")
        if not isinstance(rect, list) or len(rect) != 4 or any(
            type(v) is not int or not -(2**31) <= v < 2**31 for v in rect
        ):
            raise ValueError("rect must contain four signed 32-bit integers")


def overlap(a, b):
    width = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    height = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    intersection = width * height
    area_a = (a[2] - a[0]) * (a[3] - a[1])
    area_b = (b[2] - b[0]) * (b[3] - b[1])
    return intersection / (area_a + area_b - intersection)


def usable_boxes(raw_boxes):
    if raw_boxes is None:
        return [], "read_error"
    candidates = []
    for box in raw_boxes:
        if box["flag"] == 0:
            continue
        if box["flag"] not in (1, 2):
            return [], "unknown_flag"
        x1, y1, x2, y2 = box["rect"]
        if x1 >= x2 or y1 >= y2:
            return [], "invalid_geometry"
        candidates.append(box)
    return candidates, None


class BoxTracker:
    """Follow one unambiguous rectangle within a single acquisition attempt."""

    def __init__(self, confirm_ms, max_gap_ms, min_iou=0.4):
        self.confirm_ms = confirm_ms
        self.max_gap_ms = max_gap_ms
        self.min_iou = min_iou
        self.reset()

    def reset(self):
        self.previous_rect = None
        self.first_end = None
        self.last_change_start = None
        self.saw_motion = False
        self.previous_start = None
        self.confirmed = False
        self.hold_reason = None

    def abstain(self, reason):
        # Once a target was established, a later singleton could be another person.
        if self.confirmed:
            self.hold_reason = reason
        self.previous_rect = None
        self.first_end = None
        self.saw_motion = False
        return None, reason

    def observe(self, row, phase, manual, candidates, fault):
        start, end = row["t_ms"], row["end_ms"]
        if phase in ("idle", "burst"):
            return None, phase
        if manual:
            self.hold_reason = "manual"
        if self.hold_reason:
            return None, self.hold_reason

        previous_start = self.previous_start
        self.previous_start = start
        if end - start > self.max_gap_ms:
            return self.abstain("slow_read")
        if previous_start is not None and end - previous_start > self.max_gap_ms:
            return self.abstain("sample_gap")
        if fault:
            return self.abstain(fault)
        if not candidates:
            return self.abstain("empty")
        if self.previous_rect is None:
            if len(candidates) != 1:
                return self.abstain("ambiguous")
            chosen = candidates[0]
            self.first_end = end
            self.last_change_start = start
        else:
            nearby = [box for box in candidates if overlap(self.previous_rect, box["rect"]) > 0]
            if len(nearby) > 1:
                return self.abstain("ambiguous")
            if not nearby or overlap(self.previous_rect, nearby[0]["rect"]) < self.min_iou:
                return self.abstain("discontinuous")
            chosen = nearby[0]
            # A second box can enter the new footprint without touching the old one.
            if any(box is not chosen and overlap(chosen["rect"], box["rect"]) > 0
                   for box in candidates):
                return self.abstain("ambiguous")
            if chosen["rect"] != self.previous_rect:
                self.last_change_start = start
                self.saw_motion = True
            elif end - self.last_change_start > self.max_gap_ms:
                return self.abstain("unchanged_unverified")

        self.previous_rect = chosen["rect"]
        if start - self.first_end < self.confirm_ms:
            return None, "confirming"
        if not self.saw_motion:
            return None, "unchanged_unverified"
        self.confirmed = True
        return chosen["slot"], "matched"


def score_pick(counts, pick, target):
    if pick is None:
        key = "correct_abstain" if target is None else "missed_target"
    else:
        key = "correct_pick" if pick == target else "wrong_pick"
    counts[key] += 1


def replay(stream, tracker, window, scores=None):
    last_start = last_end = None
    phase = "observe"
    manual = False
    for line_number, line in enumerate(stream, 1):
        try:
            row = json.loads(line)
            validate_sample(row)
            start, end = row["t_ms"], row["end_ms"]
            if last_start is not None and (start <= last_start or start < last_end):
                raise ValueError("read windows must advance without overlapping")
            last_start, last_end = start, end
            if window:
                if "phase" in row:
                    raise ValueError("choose phase annotations or --half-press, not both")
                next_phase = "half" if window[0] <= start and end < window[1] else "idle"
            else:
                next_phase = row.get("phase", phase)
            if next_phase != phase:
                if phase in ("observe", "half") and next_phase in ("idle", "burst"):
                    manual = False
                tracker.reset()
                phase = next_phase
            manual = row.get("manual", manual)
            candidates, fault = usable_boxes(row["boxes"])
            target = row.get("target_slot")
            if target is not None:
                if type(target) is not int or not 0 <= target < 3:
                    raise ValueError("target_slot must be 0..2 or null")
                # Even when a different slot is bad, check the labelled slot itself.
                target_box = [b for b in row["boxes"] or [] if b["slot"] == target]
                matched, _ = usable_boxes(target_box)
                if not matched:
                    raise ValueError("target_slot does not reference an eligible rectangle")
            slot, reason = tracker.observe(row, phase, manual, candidates, fault)
            if (scores is not None and "target_slot" in row and phase == "half"
                    and reason != "manual" and fault is None and end - start <= tracker.max_gap_ms):
                baseline = candidates[0]["slot"] if len(candidates) == 1 else None
                score_pick(scores["single_candidate"], baseline, target)
                score_pick(scores["tracker"], slot, target)
                scores["labelled"] += 1
        except (ValueError, RecursionError) as exc:
            raise ValueError(f"line {line_number}: {exc}") from exc
        yield {"t_ms": start, "end_ms": end, "phase": phase, "slot": slot, "reason": reason}
    if last_end is None:
        raise ValueError("line 1: empty trace")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="JSONL from s5_dev.py af-boxes")
    parser.add_argument("--confirm-ms", type=float, default=80,
                        help="minimum consistent observation span (default: 80)")
    parser.add_argument("--max-gap-ms", type=float, default=200,
                        help="maximum read/continuity window (default: 200)")
    parser.add_argument("--min-iou", type=float, default=0.4,
                        help="minimum overlap for a unique match, in (0, 1] (default: 0.4)")
    parser.add_argument("--half-press", type=float, nargs=2, metavar=("START_MS", "END_MS"),
                        help="include reads with START_MS <= t_ms and end_ms < END_MS")
    parser.add_argument("--score", action="store_true",
                        help="compare labelled half-press samples with the singleton baseline")
    args = parser.parse_args()
    if not all(math.isfinite(x) and x > 0 for x in (args.confirm_ms, args.max_gap_ms)):
        parser.error("timing thresholds must be finite and positive")
    if not 0 < args.min_iou <= 1:
        parser.error("--min-iou must be in (0, 1]")
    if args.half_press and not (all(valid_time(x) for x in args.half_press)
                                and args.half_press[0] < args.half_press[1]):
        parser.error("expected finite 0 <= START_MS < END_MS")
    try:
        categories = ("correct_pick", "wrong_pick", "missed_target", "correct_abstain")
        scores = None
        if args.score:
            scores = {"labelled": 0, "tracker": dict.fromkeys(categories, 0),
                      "single_candidate": dict.fromkeys(categories, 0)}
        with args.input.open(encoding="utf-8-sig") as stream:
            tracker = BoxTracker(args.confirm_ms, args.max_gap_ms, args.min_iou)
            for result in replay(stream, tracker, args.half_press, scores):
                if scores is None:
                    print(json.dumps(result, allow_nan=False))
        if scores is not None:
            if not scores["labelled"]:
                raise ValueError("no scoreable half-press samples with target_slot labels")
            print(json.dumps(scores))
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{args.input}: {exc}\n")


if __name__ == "__main__":
    main()
