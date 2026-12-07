"""Validate raw host AF rectangle observations and optional slot labels."""

import sys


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


def validate_slot(row, key):
    target = row.get(key)
    if target is None:
        return
    if type(target) is not int or not 0 <= target < 3:
        raise ValueError(f"{key} must be 0..2 or null")
    # Even when a different slot is bad, check the labelled slot itself.
    target_box = [b for b in row["boxes"] or [] if b["slot"] == target]
    matched, _ = usable_boxes(target_box)
    if not matched:
        raise ValueError(f"{key} does not reference an eligible rectangle")


def validate_target(row):
    validate_slot(row, "target_slot")
