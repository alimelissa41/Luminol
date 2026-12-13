#ifndef LUMINOL_NATIVE_RANGE_H
#define LUMINOL_NATIVE_RANGE_H

#include <stdint.h>
#include "selection.h"

typedef enum {
    NATIVE_RANGE_IDLE,
    NATIVE_RANGE_WAIT_END,
    NATIVE_RANGE_INSPECT,
    NATIVE_RANGE_READY,
    NATIVE_RANGE_SET_MARK,
    NATIVE_RANGE_WAIT_MARK,
    NATIVE_RANGE_DONE,
    NATIVE_RANGE_STOPPED
} NativeRangePhase;

typedef enum {
    NATIVE_RANGE_OK,
    NATIVE_RANGE_INVALID_VIEW,
    NATIVE_RANGE_CONTEXT_CHANGED,
    NATIVE_RANGE_MANUAL_SELECTION,
    NATIVE_RANGE_ITEM_CHANGED,
    NATIVE_RANGE_QUEUE_FAILED,
    NATIVE_RANGE_NO_ACK
} NativeRangeError;

typedef struct {
    uint32_t session;    /* Changes on exit/re-entry, catalog edits, or card changes. */
    uint32_t total;
    uint32_t cursor;     /* One-based position in the stock playback order. */
    uint16_t checked;
    uint8_t card;
    uint8_t valid;
} NativeRangeView;

typedef enum {
    NATIVE_ITEM_UNKNOWN, /* No independently verified type, protection, or rating. */
    NATIVE_ITEM_KEEP,    /* Positive identification of a protected or rated item. */
    NATIVE_ITEM_UNRATED, /* A verified still object with zero stars on all its files. */
    NATIVE_ITEM_CANDIDATE /* Eligible in the native catalog, pending proof inside set_mark. */
} NativeRangeEligibility;

typedef struct {
    uint32_t object_hi;  /* Opaque identity from the native catalog, comparison only. */
    uint32_t object_lo;
    uint32_t revision;   /* Covers the file, protection, and rating observations. */
    uint8_t eligibility;
    uint8_t checked;
} NativeRangeItem;

typedef enum {
    NATIVE_READ_OK, NATIVE_READ_PENDING, NATIVE_READ_CHANGED
} NativeRangeReadResult;

typedef enum {
    NATIVE_MARK_SUBMITTED, NATIVE_MARK_BUSY, NATIVE_MARK_FAILED, NATIVE_MARK_SKIPPED
} NativeRangeMarkResult;

typedef struct {
    void *context;
    NativeRangeReadResult (*read_item)(void *, uint32_t ordinal, NativeRangeItem *);
    NativeRangeMarkResult (*set_mark)(void *, const NativeRangeView *, uint32_t ordinal,
                                     const NativeRangeItem *expected);
} NativeRangeIo;

typedef struct {
    NativeRangePhase phase;
    NativeRangeError error;
    NativeRangeView base;
    Range range;
    NativeRangeItem review[RANGE_LIMIT];
    uint32_t next;
    uint32_t eligible;
    uint32_t skipped;
    uint32_t marked;
    uint32_t waiting_since;
    uint32_t awaiting_since;
    uint8_t waiting;
} NativeRange;

#ifndef NATIVE_RANGE_IO_TIMEOUT_MS
#define NATIVE_RANGE_IO_TIMEOUT_MS 2000u
#endif

static inline int native_view_valid(NativeRangeView view) {
    return view.valid && view.session && view.card < 2u && view.cursor &&
           view.cursor <= view.total && view.checked <= RANGE_LIMIT;
}

static inline void native_range_stop(NativeRange *plan, NativeRangeError error) {
    plan->phase = NATIVE_RANGE_STOPPED;
    plan->error = error;
}

static inline void native_range_first(NativeRange *plan, NativeRangeView view) {
    plan->error = NATIVE_RANGE_OK;
    plan->eligible = 0;
    plan->skipped = 0;
    plan->marked = 0;
    plan->next = 0;
    plan->waiting = 0;
    plan->range.count = 0;
    plan->range.requested = 0;
    if (!native_view_valid(view)) {
        native_range_stop(plan, NATIVE_RANGE_INVALID_VIEW);
        return;
    }
    if (view.checked) {
        native_range_stop(plan, NATIVE_RANGE_MANUAL_SELECTION);
        return;
    }
    plan->base = view;
    plan->phase = NATIVE_RANGE_WAIT_END;
}

static inline int native_range_same_session(NativeRange *plan, NativeRangeView view) {
    if (!native_view_valid(view) || plan->base.session != view.session ||
        plan->base.card != view.card || plan->base.total != view.total) {
        native_range_stop(plan, NATIVE_RANGE_CONTEXT_CHANGED);
        return 0;
    }
    return 1;
}

static inline void native_range_end(NativeRange *plan, NativeRangeView view) {
    if (plan->phase != NATIVE_RANGE_WAIT_END || !native_range_same_session(plan, view)) return;
    if (view.checked) {
        native_range_stop(plan, NATIVE_RANGE_MANUAL_SELECTION);
        return;
    }
    plan->range = range_between(plan->base.cursor, view.cursor);
    plan->phase = NATIVE_RANGE_INSPECT;
}

static inline int native_range_same_item(NativeRangeItem a, NativeRangeItem b) {
    return a.object_hi == b.object_hi && a.object_lo == b.object_lo &&
           a.revision == b.revision && a.eligibility == b.eligibility;
}

static inline int native_range_candidate(NativeRangeItem item) {
    return item.eligibility == NATIVE_ITEM_UNRATED || item.eligibility == NATIVE_ITEM_CANDIDATE;
}

static inline int native_range_wait(NativeRange *plan, uint32_t now) {
    if (!plan->waiting) {
        plan->waiting = 1;
        plan->waiting_since = now;
    }
    return (uint32_t)(now - plan->waiting_since) < NATIVE_RANGE_IO_TIMEOUT_MS;
}

static inline void native_range_step(NativeRange *plan, NativeRangeView view,
                                     const NativeRangeIo *io, uint32_t now) {
    if (plan->phase < NATIVE_RANGE_WAIT_END || plan->phase >= NATIVE_RANGE_DONE ||
        !native_range_same_session(plan, view)) return;
    if (view.checked < plan->marked ||
        view.checked > plan->marked + (plan->phase == NATIVE_RANGE_WAIT_MARK)) {
        native_range_stop(plan, NATIVE_RANGE_MANUAL_SELECTION);
        return;
    }
    if (plan->phase == NATIVE_RANGE_WAIT_END || plan->phase == NATIVE_RANGE_READY) return;

    if (plan->phase == NATIVE_RANGE_SET_MARK) {
        while (plan->next < plan->range.count &&
               !native_range_candidate(plan->review[plan->next])) {
            ++plan->next;
        }
    }
    if (plan->next == plan->range.count) {
        if (plan->phase == NATIVE_RANGE_INSPECT) {
            plan->phase = NATIVE_RANGE_READY;
            plan->next = 0;
        } else {
            plan->phase = NATIVE_RANGE_DONE;
        }
        return;
    }
    if (!io || !io->read_item) {
        native_range_stop(plan, NATIVE_RANGE_QUEUE_FAILED);
        return;
    }

    /* The user has just picked the final tile. Read back toward the start so
     * the cursor is already in place when the forward marking pass begins. */
    uint32_t index = plan->phase == NATIVE_RANGE_INSPECT ? plan->range.count - 1u - plan->next : plan->next;
    uint32_t ordinal = range_at(plan->range,index);
    NativeRangeItem current = {0};
    NativeRangeReadResult result = io->read_item(io->context, ordinal, &current);
    if (result == NATIVE_READ_PENDING && native_range_wait(plan, now) &&
        (plan->phase != NATIVE_RANGE_WAIT_MARK ||
         (uint32_t)(now - plan->awaiting_since) < NATIVE_RANGE_IO_TIMEOUT_MS)) return;
    if (result != NATIVE_READ_OK) {
        native_range_stop(plan, result == NATIVE_READ_CHANGED ? NATIVE_RANGE_ITEM_CHANGED :
                          NATIVE_RANGE_NO_ACK);
        return;
    }
    if (!(current.object_hi || current.object_lo) || current.eligibility > NATIVE_ITEM_CANDIDATE)
        current.eligibility = NATIVE_ITEM_UNKNOWN;

    if (plan->phase == NATIVE_RANGE_INSPECT) {
        if (current.checked) {
            native_range_stop(plan, NATIVE_RANGE_MANUAL_SELECTION);
            return;
        }
        plan->review[index] = current;
        ++plan->next;
        if (native_range_candidate(current)) ++plan->eligible;
        else ++plan->skipped;
        plan->waiting = 0;
        return;
    }

    if (!native_range_same_item(current, plan->review[plan->next])) {
        native_range_stop(plan, NATIVE_RANGE_ITEM_CHANGED);
        return;
    }
    if (plan->phase == NATIVE_RANGE_WAIT_MARK) {
        if (current.checked && view.checked == plan->marked + 1u) {
            ++plan->marked;
            ++plan->next;
            plan->phase = NATIVE_RANGE_SET_MARK;
            plan->waiting = 0;
        } else if ((uint32_t)(now - plan->awaiting_since) >= NATIVE_RANGE_IO_TIMEOUT_MS) {
            /* Some cameras accept work asynchronously. Never retry a submitted mark. */
            native_range_stop(plan, NATIVE_RANGE_NO_ACK);
        }
        return;
    }
    if (current.checked) {
        native_range_stop(plan, NATIVE_RANGE_MANUAL_SELECTION);
        return;
    }
    if (!io->set_mark) {
        native_range_stop(plan, NATIVE_RANGE_QUEUE_FAILED);
        return;
    }
    /* The backend must check the native catalog and queue together on submission. */
    NativeRangeMarkResult submitted = io->set_mark(io->context, &view, ordinal, &current);
    if (submitted == NATIVE_MARK_SUBMITTED) {
        plan->phase = NATIVE_RANGE_WAIT_MARK;
        plan->awaiting_since = now;
        plan->waiting = 0;
    } else if (submitted == NATIVE_MARK_SKIPPED) {
        ++plan->skipped;
        --plan->eligible;
        ++plan->next;
        plan->waiting = 0;
    } else if (submitted != NATIVE_MARK_BUSY || !native_range_wait(plan, now)) {
        native_range_stop(plan, NATIVE_RANGE_QUEUE_FAILED);
    }
}

static inline void native_range_apply(NativeRange *plan, NativeRangeView view) {
    if (plan->phase != NATIVE_RANGE_READY || !native_range_same_session(plan, view)) return;
    if (view.checked) {
        native_range_stop(plan, NATIVE_RANGE_MANUAL_SELECTION);
        return;
    }
    plan->phase = plan->eligible ? NATIVE_RANGE_SET_MARK : NATIVE_RANGE_DONE;
}
#endif
