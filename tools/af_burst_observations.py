"""Match exposure intervals with passive observations from an AF-box trace."""

import json
from bisect import bisect_left, bisect_right

if __package__:
    from .af_box_trace import usable_boxes, validate_sample, validate_slot
else:
    from af_box_trace import usable_boxes, validate_sample, validate_slot


def read_evidence(row, candidates):
    evidence = {
        "window_ms": [row["t_ms"], row["end_ms"]],
        "candidate_slots": [box["slot"] for box in candidates],
    }
    for key in ("target_slot", "selected_slot"):
        if key in row:
            evidence[key] = row[key]
    return evidence


def target_presence(evidence):
    if not evidence["candidate_slots"]:
        return "absent"
    if "target_slot" not in evidence:
        return "unknown"
    return "absent" if evidence["target_slot"] is None else "present"


def camera_selection(evidence):
    if "selected_slot" not in evidence:
        return "unknown"
    selected = evidence["selected_slot"]
    if selected is None:
        return "none"
    if "target_slot" not in evidence:
        return "unknown"
    return "target" if selected == evidence["target_slot"] else "other"


def summarize(values):
    states = set(values)
    known = states - {"unknown"}
    if len(known) > 1:
        return "mixed"
    if "unknown" in states or not known:
        return "unknown"
    return next(iter(known))


class ObservationTrace:
    """Time-indexed reads from one capture clock."""

    def __init__(self, reads):
        self.reads = reads
        self.starts = [row["t_ms"] for row, _ in reads]
        self.ends = [row["end_ms"] for row, _ in reads]

    def coverage(self, lo, hi):
        if not self.reads or hi < self.starts[0] or lo > self.ends[-1]:
            return "outside"
        if lo < self.starts[0] or hi > self.ends[-1]:
            return "partial"
        return "inside"

    def window(self, lo, hi, max_gap_ms=None):
        """Summarize complete usable reads within the closed exposure interval."""
        first = bisect_left(self.ends, lo)
        stop = bisect_right(self.starts, hi)
        counts = dict.fromkeys(("complete_usable", "partial", "inactive", "faulty"), 0)
        evidence = []
        selections = []
        previous_selection = None
        switched = False
        for index in range(first, stop):
            row, phase = self.reads[index]
            candidates, fault = usable_boxes(row["boxes"])
            if row["t_ms"] < lo or row["end_ms"] > hi:
                category = "partial"
            elif phase in ("idle", "half"):
                category = "inactive"
            elif fault:
                category = "faulty"
            else:
                category = "complete_usable"
                sample = read_evidence(row, candidates)
                evidence.append(sample)
                selection = camera_selection(sample)
                selections.append(selection)
                switched |= previous_selection == "target" and selection == "other"
                previous_selection = selection
            counts[category] += 1
            if category != "complete_usable":
                previous_selection = None

        coverage = self.coverage(lo, hi)
        if not evidence:
            status = "no_support"
        elif coverage != "inside" or len(evidence) != stop - first:
            status = "uncertain"
        else:
            status = "matched"
        if status == "matched" and max_gap_ms is not None and hi - lo > max_gap_ms:
            status = "uncertain"
        fully_known = status == "matched" and len(selections) >= 2 and "unknown" not in selections
        return {
            "status": status,
            "trace_coverage": coverage,
            "read_counts": counts,
            "candidate_presence": summarize(
                "present" if sample["candidate_slots"] else "absent" for sample in evidence
            ),
            "target_presence": summarize(target_presence(sample) for sample in evidence),
            "camera_selection": summarize(selections),
            "switch_in_window": switched if switched or fully_known else None,
            "evidence": evidence,
        }


def load_trace(path):
    """Load a USB read trace. Unannotated captures remain usable as passive evidence."""
    reads = []
    phase = None
    prev_start = prev_end = None
    with path.open(encoding="utf-8-sig") as stream:
        for line_number, line in enumerate(stream, 1):
            try:
                row = json.loads(line)
                validate_sample(row)
                validate_slot(row, "target_slot")
                validate_slot(row, "selected_slot")
                start, end = row["t_ms"], row["end_ms"]
                if prev_start is not None and (start <= prev_start or start < prev_end):
                    raise ValueError("read windows must advance without overlapping")
                phase = row.get("phase", phase)
                reads.append((row, phase))
                prev_start, prev_end = start, end
            except (ValueError, RecursionError) as exc:
                raise ValueError(f"{path}: line {line_number}: {exc}") from exc
    return ObservationTrace(reads)
