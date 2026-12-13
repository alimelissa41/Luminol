#ifndef PB_BATCH_NAV_H
#define PB_BATCH_NAV_H

#include <stdint.h>

#define BATCH_NAV_TIMEOUT_MS 3000u

typedef struct {
    uint32_t ordinal, total, page_first, page_cursor, capacity, page_epoch;
} BatchPosition;

typedef enum {
    BATCH_NAV_ARRIVED, BATCH_NAV_PENDING, BATCH_NAV_LEFT,
    BATCH_NAV_RIGHT, BATCH_NAV_FOCUS, BATCH_NAV_FAILED
} BatchNavResult;

/* Zero initialization starts a fresh navigator. Card and session checks
 * belong to the caller. An epoch change denotes a committed page change. */
typedef struct {
    BatchPosition before;
    BatchPosition first_match;
    uint32_t target, expected, sent_at;
    uint8_t waiting, matched_once, crossing, failed;
} BatchNav;

static inline int batch_nav_has_position(BatchPosition p) {
    return p.total && p.ordinal && p.ordinal <= p.total &&
           p.page_first && p.ordinal >= p.page_first &&
           p.capacity && p.page_cursor < p.capacity &&
           p.ordinal - p.page_first == p.page_cursor;
}

static inline int batch_nav_same_position(BatchPosition a, BatchPosition b) {
    return a.ordinal == b.ordinal && a.total == b.total &&
           a.page_first == b.page_first && a.page_cursor == b.page_cursor &&
           a.capacity == b.capacity && a.page_epoch == b.page_epoch;
}

static inline BatchNavResult batch_nav_fail(BatchNav *nav) {
    nav->failed = 1u;
    return BATCH_NAV_FAILED;
}

static inline BatchNavResult batch_nav_step(BatchNav *nav, BatchPosition p,
                                              uint32_t target, uint32_t now) {
    if (!nav) return BATCH_NAV_FAILED;
    if (nav->failed || !target) return batch_nav_fail(nav);

    if (nav->waiting) {
        if (target != nav->target || (uint32_t)(now - nav->sent_at) >= BATCH_NAV_TIMEOUT_MS) {
            return batch_nav_fail(nav);
        }
        if (!batch_nav_has_position(p)) {
            nav->matched_once = 0u;
            return BATCH_NAV_PENDING;
        }
        if (p.total != nav->before.total || p.capacity != nav->before.capacity) {
            return batch_nav_fail(nav);
        }

        int same_page = p.page_first == nav->before.page_first;
        int same_epoch = p.page_epoch == nav->before.page_epoch;
        if (nav->crossing) {
            /* Page fields and epoch can arrive in separate observations.
             * Neither a stale page nor an uncommitted update counts as an ACK. */
            if (same_page || same_epoch || p.ordinal == nav->before.ordinal) {
                nav->matched_once = 0u;
                return BATCH_NAV_PENDING;
            }
        } else {
            if (!same_page || !same_epoch) return batch_nav_fail(nav);
            if (p.ordinal == nav->before.ordinal) {
                nav->matched_once = 0u;
                return BATCH_NAV_PENDING;
            }
        }
        if (p.ordinal != nav->expected) return batch_nav_fail(nav);
        if (!nav->matched_once || !batch_nav_same_position(p, nav->first_match)) {
            nav->first_match = p;
            nav->matched_once = 1u;
            return BATCH_NAV_PENDING;
        }
        nav->waiting = 0u;
    }

    if (!batch_nav_has_position(p) || target > p.total) return batch_nav_fail(nav);
    if (p.ordinal == target) return BATCH_NAV_ARRIVED;

    int go_right = target > p.ordinal;
    nav->before = p;
    nav->target = target;
    nav->crossing = go_right ? p.page_cursor == p.capacity - 1u : p.page_cursor == 0u;
    nav->sent_at = now;
    nav->matched_once = 0u;
    nav->waiting = 1u;
    if (nav->crossing) {
        nav->expected = go_right ? p.ordinal + 1u : p.ordinal - 1u;
        return go_right ? BATCH_NAV_RIGHT : BATCH_NAV_LEFT;
    }
    /* Jump straight to the target, or the last visible tile toward the next
     * page. Only an original one-step move may cross the page boundary. */
    if (target < p.page_first) nav->expected = p.page_first;
    else if (target - p.page_first >= p.capacity) nav->expected = p.page_first + (p.capacity - 1u);
    else nav->expected = target;
    return BATCH_NAV_FOCUS;
}

#endif
