"""Identity continuity on uninterrupted, labelled AF replay samples."""


class SequenceMetrics:
    """Accumulate episode counts for one strategy and one trace.

    Call reset_segment() at any label gap, unreliable read or phase boundary.
    A null target on a labelled row means the chosen subject is absent from
    the eligible detections. It is distinct from a missing annotation.
    """

    # Only these observable losses start a recovery clock. Initial
    # confirmation and stale or faulty reads do not establish an occlusion.
    LOSS_REASONS = {"empty", "ambiguous", "discontinuous"}

    def __init__(self):
        self.id_switches = 0
        self.recovery_ms = []
        self.recovery_bounds_ms = []
        self.recovery_censored = 0
        self.last_pick_was_correct = False
        self.loss_window = None

    def reset_segment(self):
        if self.loss_window is not None:
            self.recovery_censored += 1
        self.loss_window = None
        self.last_pick_was_correct = False

    def observe(self, start, end, pick, target, reason):
        """Consume one reliable labelled sample, in increasing read order."""
        if pick is None:
            if (self.last_pick_was_correct and self.loss_window is None
                    and reason in self.LOSS_REASONS):
                self.loss_window = (start, end)
            return

        if pick != target:
            # The labels identify one subject, not all other people. Repeated
            # wrong picks therefore count as one episode until a correct pick.
            if self.last_pick_was_correct:
                self.id_switches += 1
            self.last_pick_was_correct = False
            return

        self.last_pick_was_correct = True
        if self.loss_window is not None:
            loss_start, loss_end = self.loss_window
            self.recovery_ms.append(start - loss_start)
            # The two observations can fall anywhere in their read windows.
            self.recovery_bounds_ms.append([start - loss_end, end - loss_start])
            self.loss_window = None

    def report(self):
        """Return a snapshot, counting an open recovery as censored at EOF."""
        return {
            "id_switches": self.id_switches,
            "recovery_ms": list(self.recovery_ms),
            "recovery_bounds_ms": [list(bounds) for bounds in self.recovery_bounds_ms],
            "recovery_censored": self.recovery_censored + int(self.loss_window is not None),
        }
