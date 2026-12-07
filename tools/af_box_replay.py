#!/usr/bin/env python3
"""Replay Luminol issue #72 AF rectangle observations on the host."""

import argparse
import json
import math
from pathlib import Path

if __package__:
    from .af_replay_metrics import SequenceMetrics
    from .af_box_trace import usable_boxes, valid_time, validate_sample, validate_target
    from .af_replay_strategies import DirectionAwareStrategy, IoUStrategy, SingletonStrategy
else:
    from af_replay_metrics import SequenceMetrics
    from af_box_trace import usable_boxes, valid_time, validate_sample, validate_target
    from af_replay_strategies import DirectionAwareStrategy, IoUStrategy, SingletonStrategy


STRATEGIES = {
    "single_candidate": SingletonStrategy,
    "iou": IoUStrategy,
    "direction": DirectionAwareStrategy,
}
SCORE_CATEGORIES = ("correct_pick", "wrong_pick", "missed_target", "correct_abstain")


class ReplaySession:
    """Apply the same phase, manual override and sampling guards to every strategy."""

    def __init__(self, strategies, max_gap_ms):
        self.strategies = strategies
        self.max_gap_ms = max_gap_ms
        self.phase = "observe"
        self.manual = False
        self.manual_hold = False
        self.previous_start = None

    def observe(self, row, phase, candidates, fault):
        if phase != self.phase:
            if self.phase in ("observe", "half") and phase in ("idle", "burst"):
                self.manual = False
            self.phase = phase
            self.manual_hold = False
            self.previous_start = None
            for strategy in self.strategies.values():
                strategy.reset()

        self.manual = row.get("manual", self.manual)
        if phase in ("idle", "burst"):
            return dict.fromkeys(self.strategies, (None, phase)), False
        self.manual_hold = self.manual_hold or self.manual
        if self.manual_hold:
            return dict.fromkeys(self.strategies, (None, "manual")), False

        start, end = row["t_ms"], row["end_ms"]
        previous_start = self.previous_start
        self.previous_start = start
        if end - start > self.max_gap_ms:
            fault = "slow_read"
        elif previous_start is not None and end - previous_start > self.max_gap_ms:
            fault = "sample_gap"

        if fault:
            return {name: strategy.invalidate(fault)
                    for name, strategy in self.strategies.items()}, False
        return {name: strategy.observe(row, candidates)
                for name, strategy in self.strategies.items()}, True


def score_pick(counts, pick, target):
    if pick is None:
        key = "correct_abstain" if target is None else "missed_target"
    else:
        key = "correct_pick" if pick == target else "wrong_pick"
    counts[key] += 1


class ScoreReport:
    def __init__(self, strategy_names):
        self.labelled = 0
        self.counts = {name: dict.fromkeys(SCORE_CATEGORIES, 0) for name in strategy_names}
        self.sequence = {name: SequenceMetrics() for name in strategy_names}

    def observe(self, row, decisions, eligible):
        if not eligible or "target_slot" not in row:
            for metrics in self.sequence.values():
                metrics.reset_segment()
            return
        target = row["target_slot"]
        self.labelled += 1
        for name, (pick, reason) in decisions.items():
            score_pick(self.counts[name], pick, target)
            self.sequence[name].observe(row["t_ms"], row["end_ms"], pick, target, reason)

    def report(self):
        if not self.labelled:
            raise ValueError("no scoreable half-press samples with target_slot labels")
        return {
            "labelled": self.labelled,
            "tracker": self.counts["iou"],
            "single_candidate": self.counts["single_candidate"],
            "strategies": {
                name: {**counts, **self.sequence[name].report()}
                for name, counts in self.counts.items()
            },
        }


def replay(stream, session, window, scores=None):
    last_start = last_end = None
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
                phase = "half" if window[0] <= start and end < window[1] else "idle"
            else:
                phase = row.get("phase", session.phase)
            candidates, fault = usable_boxes(row["boxes"])
            validate_target(row)
            decisions, reliable = session.observe(row, phase, candidates, fault)
            if scores is not None:
                scores.observe(row, decisions, reliable and phase == "half")
        except (ValueError, RecursionError) as exc:
            raise ValueError(f"line {line_number}: {exc}") from exc

        result = {"t_ms": start, "end_ms": end, "phase": phase}
        if len(decisions) == 1:
            slot, reason = next(iter(decisions.values()))
            result.update(slot=slot, reason=reason)
        else:
            result["decisions"] = {
                name: {"slot": slot, "reason": reason}
                for name, (slot, reason) in decisions.items()
            }
        yield result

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
    parser.add_argument("--strategy", choices=(*STRATEGIES, "all"),
                        help="select strategy for per-sample decisions (default: iou)")
    parser.add_argument("--score", action="store_true",
                        help="compare all strategies on the same labelled half-press samples")
    args = parser.parse_args()
    if not all(math.isfinite(x) and x > 0 for x in (args.confirm_ms, args.max_gap_ms)):
        parser.error("timing thresholds must be finite and positive")
    if not 0 < args.min_iou <= 1:
        parser.error("--min-iou must be in (0, 1]")
    if args.half_press and not (all(valid_time(x) for x in args.half_press)
                                and args.half_press[0] < args.half_press[1]):
        parser.error("expected finite 0 <= START_MS < END_MS")
    try:
        if args.score or args.strategy == "all":
            names = STRATEGIES
        else:
            names = (args.strategy or "iou",)
        strategies = {
            name: STRATEGIES[name](args.confirm_ms, args.max_gap_ms, args.min_iou)
            for name in names
        }
        scores = ScoreReport(strategies) if args.score else None
        session = ReplaySession(strategies, args.max_gap_ms)
        with args.input.open(encoding="utf-8-sig") as stream:
            for result in replay(stream, session, args.half_press, scores):
                if scores is None:
                    print(json.dumps(result, allow_nan=False))
        if scores is not None:
            print(json.dumps(scores.report(), allow_nan=False))
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{args.input}: {exc}\n")


if __name__ == "__main__":
    main()
