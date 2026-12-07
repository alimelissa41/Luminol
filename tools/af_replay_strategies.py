"""Host-side associations for already validated AF candidate rectangles."""

import math
from collections import deque


def overlap(a, b):
    width = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    height = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    intersection = width * height
    area_a = (a[2] - a[0]) * (a[3] - a[1])
    area_b = (b[2] - b[0]) * (b[3] - b[1])
    return intersection / (area_a + area_b - intersection)


def touches_other(box, candidates):
    return any(other is not box and overlap(box["rect"], other["rect"]) > 0
               for other in candidates)


class BaseStrategy:
    """One instance per replay. The runner supplies eligible reads and phase resets."""

    def __init__(self, confirm_ms, max_gap_ms, min_iou=0.4):
        self.confirm_ms = confirm_ms
        self.max_gap_ms = max_gap_ms
        self.min_iou = min_iou
        self.reset()

    def reset(self):
        """Start a new acquisition attempt."""

    def invalidate(self, reason):
        """Abstain on a hard sampling fault."""
        return None, reason

    def observe(self, row, candidates):
        raise NotImplementedError


class SingletonStrategy(BaseStrategy):
    def observe(self, row, candidates):
        if len(candidates) == 1:
            return candidates[0]["slot"], "single_candidate"
        return None, "ambiguous" if candidates else "empty"


class IoUStrategy(BaseStrategy):
    """Legacy conservative tracker. Losing an established track latches abstention."""

    def reset(self):
        self.hold_reason = None
        self.confirmed = False
        self.clear_observations()

    def clear_observations(self):
        self.previous_rect = None
        self.first_end = None
        self.last_change_start = None
        self.saw_motion = False

    def invalidate(self, reason):
        if self.confirmed and self.hold_reason is None:
            self.hold_reason = reason
        self.clear_observations()
        return None, self.hold_reason or reason

    def lose(self, row, reason):
        return self.invalidate(reason)

    def associate(self, row, candidates):
        nearby = [box for box in candidates if overlap(self.previous_rect, box["rect"]) > 0]
        if len(nearby) > 1:
            return None, "ambiguous"
        if not nearby or overlap(self.previous_rect, nearby[0]["rect"]) < self.min_iou:
            return None, "discontinuous"
        if touches_other(nearby[0], candidates):
            return None, "ambiguous"
        return nearby[0], "matched"

    def remember(self, row, chosen):
        self.previous_rect = chosen["rect"]

    def observe(self, row, candidates):
        if self.hold_reason:
            return None, self.hold_reason
        if not candidates:
            return self.lose(row, "empty")

        start, end = row["t_ms"], row["end_ms"]
        if self.previous_rect is None:
            if len(candidates) != 1:
                return self.lose(row, "ambiguous")
            chosen, reason = candidates[0], "matched"
            self.first_end = end
            self.last_change_start = start
        else:
            chosen, reason = self.associate(row, candidates)
            if chosen is None:
                return self.lose(row, reason)
            if chosen["rect"] != self.previous_rect:
                self.last_change_start = start
                self.saw_motion = True
            elif end - self.last_change_start > self.max_gap_ms:
                return self.invalidate("unchanged_unverified")

        self.remember(row, chosen)
        if start - self.first_end < self.confirm_ms:
            return None, "confirming"
        if not self.saw_motion:
            return None, "unchanged_unverified"
        self.confirmed = True
        return chosen["slot"], reason


class DirectionAwareStrategy(IoUStrategy):
    """Compare recent observed motion with live candidates, in image coordinates."""

    def clear_observations(self):
        super().clear_observations()
        self.centers = deque(maxlen=3)
        self.recovering = False

    def remember(self, row, chosen):
        super().remember(row, chosen)
        x1, y1, x2, y2 = chosen["rect"]
        self.centers.append((row["t_ms"], (x1 + x2) / 2, (y1 + y2) / 2))
        self.recovering = False

    def predict(self, row):
        if not self.confirmed or len(self.centers) < 2:
            return None
        first_t, first_x, first_y = self.centers[0]
        last_t, last_x, last_y = self.centers[-1]
        span, elapsed = last_t - first_t, row["t_ms"] - last_t
        if row["end_ms"] - last_t > self.max_gap_ms or span <= 0 or elapsed > 4 * span:
            return None
        dx, dy = last_x - first_x, last_y - first_y
        x1, y1, x2, y2 = self.previous_rect
        scale = math.hypot(x2 - x1, y2 - y1)
        distance = math.hypot(dx, dy)
        if distance < 0.05 * scale:
            return None
        # Direction is useful only if the latest step still agrees with the history.
        _, prior_x, prior_y = self.centers[-2]
        step_x, step_y = last_x - prior_x, last_y - prior_y
        step_length = math.hypot(step_x, step_y)
        if not step_length or (dx * step_x + dy * step_y) < 0.8 * distance * step_length:
            return None
        # Scaling displacement by the time ratio avoids dividing by a tiny time step.
        ratio = elapsed / span
        return last_x + dx * ratio, last_y + dy * ratio, dx / distance, dy / distance, scale

    def associate_motion(self, candidates, prediction):
        pred_x, pred_y, unit_x, unit_y, scale = prediction
        _, last_x, last_y = self.centers[-1]
        px1, py1, px2, py2 = self.previous_rect
        error_limit = 0.5
        if self.recovering:
            # A nearby bystander can cover a slowly moving target's old footprint.
            # Scale the recovery tolerance to expected travel as well as box size.
            travel = math.hypot(pred_x - last_x, pred_y - last_y) / scale
            error_limit = min(error_limit, max(0.05, 0.75 * travel))
        ranked = []
        for candidate in candidates:
            x1, y1, x2, y2 = candidate["rect"]
            if not (0.5 <= (x2 - x1) / (px2 - px1) <= 2
                    and 0.5 <= (y2 - y1) / (py2 - py1) <= 2):
                continue
            cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
            vx, vy = cx - last_x, cy - last_y
            length = math.hypot(vx, vy)
            if not length:
                continue
            cosine = (vx * unit_x + vy * unit_y) / length
            error = math.hypot(cx - pred_x, cy - pred_y) / scale
            if cosine >= 0.8 and error <= error_limit:
                ranked.append((error + (1 - cosine), candidate))
        if not ranked:
            return None, "discontinuous"
        ranked.sort(key=lambda entry: entry[0])
        if len(ranked) > 1 and ranked[1][0] - ranked[0][0] < 0.2:
            return None, "ambiguous"
        best = ranked[0][1]
        if touches_other(best, candidates):
            return None, "ambiguous"
        return best, "direction_matched"

    def associate(self, row, candidates):
        if self.recovering:
            prediction = self.predict(row)
            if prediction is None:
                return None, "recovery_expired"
            return self.associate_motion(candidates, prediction)
        chosen, reason = super().associate(row, candidates)
        if chosen is not None:
            return chosen, reason
        prediction = self.predict(row)
        if prediction is None:
            return chosen, reason
        return self.associate_motion(candidates, prediction)

    def lose(self, row, reason):
        if self.confirmed and self.predict(row) is not None:
            self.recovering = True
            return None, reason
        return self.invalidate("recovery_expired" if self.recovering else reason)
