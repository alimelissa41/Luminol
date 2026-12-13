#include "../plugins/pbbatch_inc/pb_batch_nav.h"

#include <assert.h>
#include <stdio.h>

static BatchPosition position(uint32_t total, uint32_t first, uint32_t cursor,
                              uint32_t capacity, uint32_t epoch) {
    return (BatchPosition){first + cursor, total, first, cursor, capacity, epoch};
}

static void same_page(void) {
    BatchNav nav = {0};
    BatchPosition a = position(30u, 1u, 3u, 12u, 1u);
    BatchPosition b = position(30u, 1u, 4u, 12u, 1u);
    BatchPosition c = position(30u, 1u, 5u, 12u, 1u);
    assert(batch_nav_step(&nav, a, 6u, 0u) == BATCH_NAV_FOCUS && nav.expected == 6u);
    assert(batch_nav_step(&nav, a, 6u, 5u) == BATCH_NAV_PENDING);
    assert(batch_nav_step(&nav, c, 6u, 10u) == BATCH_NAV_PENDING);
    assert(batch_nav_step(&nav, a, 6u, 15u) == BATCH_NAV_PENDING);
    assert(batch_nav_step(&nav, c, 6u, 30u) == BATCH_NAV_PENDING);
    assert(batch_nav_step(&nav, (BatchPosition){0}, 6u, 35u) == BATCH_NAV_PENDING);
    assert(batch_nav_step(&nav, c, 6u, 40u) == BATCH_NAV_PENDING);
    assert(batch_nav_step(&nav, c, 6u, 45u) == BATCH_NAV_ARRIVED);
    assert(batch_nav_step(&nav, c, 5u, 50u) == BATCH_NAV_FOCUS && nav.expected == 5u);
    assert(batch_nav_step(&nav, b, 5u, 55u) == BATCH_NAV_PENDING);
    assert(batch_nav_step(&nav, b, 5u, 60u) == BATCH_NAV_ARRIVED);
    assert(batch_nav_step(&nav,b,25u,65u) == BATCH_NAV_FOCUS && nav.expected == 12u);
    BatchPosition edge = position(30u,1u,11u,12u,1u);
    assert(batch_nav_step(&nav,edge,25u,70u) == BATCH_NAV_PENDING);
    assert(batch_nav_step(&nav,edge,25u,75u) == BATCH_NAV_RIGHT && nav.expected == 13u);
    nav = (BatchNav){0};
    BatchPosition partial = position(30u,25u,5u,12u,2u);
    assert(batch_nav_step(&nav,partial,1u,80u) == BATCH_NAV_FOCUS && nav.expected == 25u);
}

static void across_pages(void) {
    BatchNav nav = {0};
    BatchPosition last = position(30u, 1u, 11u, 12u, UINT32_MAX);
    BatchPosition first = position(30u, 13u, 0u, 12u, 0u);
    BatchPosition stale = position(30u, 1u, 0u, 12u, UINT32_MAX);
    BatchPosition uncommitted = first;
    uncommitted.page_epoch = UINT32_MAX;
    assert(batch_nav_step(&nav, last, 13u, 0u) == BATCH_NAV_RIGHT);
    assert(batch_nav_step(&nav, last, 13u, 1u) == BATCH_NAV_PENDING);
    assert(batch_nav_step(&nav, stale, 13u, 2u) == BATCH_NAV_PENDING);
    assert(batch_nav_step(&nav, uncommitted, 13u, 3u) == BATCH_NAV_PENDING);
    assert(batch_nav_step(&nav, first, 13u, 4u) == BATCH_NAV_PENDING);
    assert(batch_nav_step(&nav, stale, 13u, 5u) == BATCH_NAV_PENDING);
    assert(batch_nav_step(&nav, first, 13u, 6u) == BATCH_NAV_PENDING);
    assert(batch_nav_step(&nav, first, 13u, 7u) == BATCH_NAV_ARRIVED);

    assert(batch_nav_step(&nav, first, 12u, 8u) == BATCH_NAV_LEFT);
    last.page_epoch = first.page_epoch;
    assert(batch_nav_step(&nav, last, 12u, 9u) == BATCH_NAV_PENDING);
    last.page_epoch = 1u;
    assert(batch_nav_step(&nav, last, 12u, 10u) == BATCH_NAV_PENDING);
    last.page_epoch = 2u;
    assert(batch_nav_step(&nav, last, 12u, 11u) == BATCH_NAV_PENDING);
    assert(batch_nav_step(&nav, last, 12u, 12u) == BATCH_NAV_ARRIVED);
}

static void rejects_unexpected_changes(void) {
    BatchNav nav = {0};
    BatchPosition b = position(30u, 1u, 4u, 12u, 1u);
    BatchPosition d = position(30u, 1u, 6u, 12u, 1u);
    assert(batch_nav_step(&nav, b, 6u, 0u) == BATCH_NAV_FOCUS);
    assert(batch_nav_step(&nav, d, 6u, 1u) == BATCH_NAV_FAILED);
    assert(batch_nav_step(&nav, b, 6u, 2u) == BATCH_NAV_FAILED);

    nav = (BatchNav){0};
    BatchPosition last = position(30u, 1u, 11u, 12u, 1u);
    BatchPosition wrong = position(30u, 13u, 1u, 12u, 2u);
    assert(batch_nav_step(&nav, last, 13u, 3u) == BATCH_NAV_RIGHT);
    assert(batch_nav_step(&nav, wrong, 13u, 4u) == BATCH_NAV_FAILED);
    nav = (BatchNav){0};
    assert(batch_nav_step(&nav, last, 13u, 5u) == BATCH_NAV_RIGHT);
    assert(batch_nav_step(&nav, last, 14u, 6u) == BATCH_NAV_FAILED);

    nav = (BatchNav){0};
    assert(batch_nav_step(&nav, b, 6u, 7u) == BATCH_NAV_FOCUS);
    BatchPosition resized = b;
    ++resized.total;
    assert(batch_nav_step(&nav, resized, 6u, 8u) == BATCH_NAV_FAILED);

    nav = (BatchNav){0};
    BatchPosition second_page_end = position(30u, 13u, 11u, 12u, 2u);
    BatchPosition wrapped = position(30u, 1u, 0u, 12u, 3u);
    assert(batch_nav_step(&nav, second_page_end, 25u, 9u) == BATCH_NAV_RIGHT);
    assert(batch_nav_step(&nav, wrapped, 25u, 10u) == BATCH_NAV_FAILED);
}

static void bounds_and_rollover(void) {
    BatchNav nav = {0};
    BatchPosition a = position(30u, 1u, 0u, 12u, 2u);
    BatchPosition b = position(30u, 1u, 1u, 12u, 2u);
    assert(batch_nav_step(&nav, (BatchPosition){0}, 1u, 0u) == BATCH_NAV_FAILED);
    nav = (BatchNav){0};
    assert(batch_nav_step(&nav, a, 0u, 0u) == BATCH_NAV_FAILED);
    nav = (BatchNav){0};
    assert(batch_nav_step(&nav, a, 31u, 0u) == BATCH_NAV_FAILED);
    nav = (BatchNav){0};
    assert(batch_nav_step(&nav, a, 1u, 0u) == BATCH_NAV_ARRIVED);
    nav = (BatchNav){0};
    BatchPosition limit = position(UINT32_MAX, UINT32_MAX - 1u, 0u, 2u, 2u);
    BatchPosition max = position(UINT32_MAX, UINT32_MAX - 1u, 1u, 2u, 2u);
    assert(batch_nav_step(&nav, limit, UINT32_MAX, 8u) == BATCH_NAV_FOCUS);
    assert(batch_nav_step(&nav, max, UINT32_MAX, 9u) == BATCH_NAV_PENDING);
    assert(batch_nav_step(&nav, max, UINT32_MAX, 10u) == BATCH_NAV_ARRIVED);

    nav = (BatchNav){0};
    uint32_t start = UINT32_MAX - 10u;
    assert(batch_nav_step(&nav, a, 2u, start) == BATCH_NAV_FOCUS);
    assert(batch_nav_step(&nav, b, 2u, 5u) == BATCH_NAV_PENDING);
    assert(batch_nav_step(&nav, b, 2u, 15u) == BATCH_NAV_ARRIVED);
    nav = (BatchNav){0};
    assert(batch_nav_step(&nav, a, 2u, start) == BATCH_NAV_FOCUS);
    assert(batch_nav_step(&nav, (BatchPosition){0}, 2u,
                          start + BATCH_NAV_TIMEOUT_MS - 1u) == BATCH_NAV_PENDING);
    assert(batch_nav_step(&nav, b, 2u, start + BATCH_NAV_TIMEOUT_MS) == BATCH_NAV_FAILED);
}

int main(void) {
    same_page();
    across_pages();
    rejects_unexpected_changes();
    bounds_and_rollover();
    puts("PASS: stock navigation commands, page acknowledgments, stale samples, bounds and rollover.");
    return 0;
}
