#ifndef PB_NATIVE_PROBE_H
#define PB_NATIVE_PROBE_H

#define DELETE_MULTI_SCREEN 0x300eu
#define DELETE_MULTI_STATE  0x0035u
#define GUI_SCREEN_MODE     0x08cc49e0u
#define GUI_SCREEN_ID       0x08a9288cu
#define ACTIVE_CARD_INDEX   0x08aa44a4u
#define PAGE_CAPACITY      0x08a93660u
#define PLAYBACK_TOTAL     0x08cc2514u
#define PAGE_FIRST         0x08cc25bcu
#define PAGE_CURSOR        0x08cc25c4u
#define SELECTED_COUNT     0x08cc26b4u
#define FIRST_TILE_FLAGS   0x08cc28f0u
#define TILE_STRIDE        128u
#define TILE_MARKED        2u

#ifndef PB_READ16
#define PB_READ16(addr) (*(const volatile uint16_t *)(uintptr_t)(addr))
#define PB_READ32(addr) (*(const volatile uint32_t *)(uintptr_t)(addr))
#endif

typedef struct {
    uint32_t ordinal; /* 1-based position in the camera's list, not a file ID */
    uint16_t selected;
    uint8_t card; /* 0/1 = first/second SD slot */
    uint8_t marked;
} NativeObservation;

static int native_layout_matches(void) {
    /* Compare stock V2.90 instructions at four independent points. In order:
     * enter 300E, check output count, set checkmark, get page base/cursor. */
    return PB_READ16(0x06870fdau) == 0xf243u && PB_READ16(0x06870fdcu) == 0x000eu &&
           PB_READ16(0x0686db5eu) == 0x31f0u && PB_READ16(0x0686db60u) == 0x8809u &&
           PB_READ16(0x0686dac8u) == 0xf040u && PB_READ16(0x0686dacau) == 0x0002u &&
           PB_READ16(0x068bbf6eu) == 0xf641u && PB_READ16(0x068bbf70u) == 0x021cu;
}

static NativeObservation native_read_page(uint16_t screen, uint8_t mode) {
    NativeObservation empty = {0};
    if (screen != DELETE_MULTI_SCREEN || mode != 2u ||
        !native_layout_matches() || PB_READ16(GUI_SCREEN_ID) != DELETE_MULTI_SCREEN ||
        PB_READ16(GUI_SCREEN_MODE) != DELETE_MULTI_STATE)
        return empty;

    uint32_t card = PB_READ32(ACTIVE_CARD_INDEX);
    uint32_t total = PB_READ32(PLAYBACK_TOTAL);
    uint32_t first = PB_READ32(PAGE_FIRST);
    uint32_t cursor = PB_READ32(PAGE_CURSOR);
    uint32_t capacity = PB_READ16(PAGE_CAPACITY);
    uint16_t selected = PB_READ16(SELECTED_COUNT);
    if (card > 1u || capacity > 64u || cursor >= capacity ||
        first == 0u || first > total || cursor > total - first || selected > 100u)
        return empty;

    uint32_t flags = PB_READ32(FIRST_TILE_FLAGS + cursor * TILE_STRIDE);
    if (PB_READ32(ACTIVE_CARD_INDEX) != card || PB_READ32(PAGE_FIRST) != first ||
        PB_READ32(PAGE_CURSOR) != cursor || PB_READ16(SELECTED_COUNT) != selected ||
        PB_READ16(GUI_SCREEN_ID) != DELETE_MULTI_SCREEN ||
        PB_READ16(GUI_SCREEN_MODE) != DELETE_MULTI_STATE)
        return empty;
    return (NativeObservation){
        .ordinal = first + cursor, .selected = selected, .card = (uint8_t)card,
        .marked = (flags & TILE_MARKED) != 0u
    };
}
#endif
