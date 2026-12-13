#ifndef PB_BATCH_GRID_H
#define PB_BATCH_GRID_H

#include "s5_plugin_abi.h"
#include "pb_native_probe.h"

#define BATCH_STOCK_KEY           0x066bddc8u
#define BATCH_STOCK_UI_BUSY       0x066be270u
#define BATCH_TOUCH_MESSAGE_CALL  0x0687041eu
#define BATCH_GRID_FOCUS          0x0686ec54u
#define BATCH_STOCK_GRID_SET      0x06870fccu
#define BATCH_TOUCH_SET_CALL      0x06870fceu
#define BATCH_PAGE_COMMIT_CALL    0x067f3082u

#define BATCH_GUI_APP_MODE      0x08a928b4u
#define BATCH_GRID_SUBSTATE     0x08cc4872u
#define BATCH_RATING            0x08cc291au
#define BATCH_GROUP             0x08cc2920u
#define BATCH_DCF_MOUNT         0x08cc294cu
#define BATCH_DCF_DIR           0x08cc2950u
#define BATCH_DCF_FILE          0x08cc2954u
#define BATCH_MEDIA_BUSY_WORD   0x08cd9520u
#define BATCH_MEDIA_MARK_MASK   0x000f0000u
#define BATCH_MEDIA_VIEW_WORD   0x08cd9524u
#define BATCH_MEDIA_LOAD_MASK   0x0003c000u

typedef struct {
    uint32_t ordinal, total, page_first, page_cursor, capacity, mount, flags, group;
    uint16_t directory, file, selected, rating;
    uint8_t card, marked;
} BatchTile;

/* Check stock callsites before installing hooks that replace their BL instructions. */
static int batch_firmware(void) {
    return native_layout_matches() &&
           PB_READ16(BATCH_STOCK_KEY) == 0x2200u &&
           PB_READ16(BATCH_STOCK_KEY + 2u) == 0xea40u &&
           PB_READ16(BATCH_STOCK_KEY + 4u) == 0x4101u &&
           PB_READ16(BATCH_STOCK_KEY + 6u) == 0x48f6u &&
           PB_READ16(BATCH_STOCK_KEY + 8u) == 0xf001u &&
           PB_READ16(BATCH_STOCK_KEY + 10u) == 0xb869u &&
           PB_READ16(BATCH_STOCK_UI_BUSY) == 0xb510u &&
           PB_READ16(BATCH_STOCK_UI_BUSY + 2u) == 0xf7efu &&
           PB_READ16(BATCH_STOCK_UI_BUSY + 4u) == 0xfd43u &&
           PB_READ16(0x0686d544u) == 0x2009u &&
           PB_READ16(0x0686fcfau) == 0xf001u &&
           PB_READ16(0x0686fcfcu) == 0xb967u &&
           PB_READ16(0x068bbbeau) == 0xb5f8u &&
           PB_READ16(0x068bbbecu) == 0x2601u &&
           PB_READ16(BATCH_TOUCH_MESSAGE_CALL) == 0xf7feu &&
           PB_READ16(BATCH_TOUCH_MESSAGE_CALL + 2u) == 0xfc19u &&
           PB_READ16(BATCH_GRID_FOCUS) == 0xe92du &&
           PB_READ16(BATCH_GRID_FOCUS + 2u) == 0x41f0u &&
           PB_READ16(0x0686ec6eu) == 0xb1d8u &&
           PB_READ16(0x0686ecd8u) == 0x2901u &&
           PB_READ16(0x0686ecdau) == 0xd00fu &&
           PB_READ16(0x0686ed0cu) == 0x6960u &&
           PB_READ16(0x0686ed0eu) == 0x1e40u &&
           PB_READ16(0x0686ed10u) == 0x6030u &&
           PB_READ16(0x0686ed12u) == 0x802fu &&
           PB_READ16(BATCH_STOCK_GRID_SET) == 0xb510u &&
           PB_READ16(BATCH_TOUCH_SET_CALL) == 0xf04au &&
           PB_READ16(BATCH_TOUCH_SET_CALL + 2u) == 0xfe43u &&
           PB_READ16(BATCH_PAGE_COMMIT_CALL) == 0xf6abu &&
           PB_READ16(BATCH_PAGE_COMMIT_CALL + 2u) == 0xfab3u;
}

static int batch_grid_screen(void) {
    return PB_READ16(GUI_SCREEN_ID) == DELETE_MULTI_SCREEN &&
           PB_READ16(GUI_SCREEN_MODE) == DELETE_MULTI_STATE &&
           PB_READ32(BATCH_GUI_APP_MODE) == 9u;
}

static int batch_stock_grid(void) {
    return batch_grid_screen() && PB_READ16(BATCH_GRID_SUBSTATE) == 0u;
}

static int batch_in_grid(const S5KeySvc *keys, const S5UiSvc *ui) {
    S5ScreenState state = {0};
    keys->get_screen_state(&state);
    return !ui->is_open() && state.screen_id == DELETE_MULTI_SCREEN &&
           state.scope_mask == S5_KEY_SCOPE_PLAYBACK && state.disp_mode == 2u &&
           batch_stock_grid();
}

static int batch_mark_pending(void) {
    return (PB_READ32(BATCH_MEDIA_BUSY_WORD) & BATCH_MEDIA_MARK_MASK) != 0u;
}

static int batch_page_loading(void) {
    return (PB_READ32(BATCH_MEDIA_VIEW_WORD) & BATCH_MEDIA_LOAD_MASK) != 0u;
}

static int batch_media_busy(void) {
    return batch_mark_pending() || batch_page_loading();
}

/* Zero requests the live cursor. Nonzero ordinals are read-only previews of
 * another loaded tile, bounded by both the page and the card's last photo. */
static int batch_read_at(BatchTile *out, uint32_t ordinal) {
    if (!out || !batch_stock_grid() || batch_page_loading()) return 0;
    uint32_t first = PB_READ32(PAGE_FIRST);
    uint32_t cursor = PB_READ32(PAGE_CURSOR);
    uint32_t total = PB_READ32(PLAYBACK_TOTAL);
    uint32_t capacity = PB_READ16(PAGE_CAPACITY);
    NativeObservation focus = native_read_page(DELETE_MULTI_SCREEN, 2u);
    if (!focus.ordinal || cursor >= capacity || capacity > 64u ||
        focus.ordinal <= cursor || focus.ordinal - cursor != first || focus.ordinal > total)
        return 0;

    if (!ordinal) ordinal = focus.ordinal;
    if (ordinal < first || ordinal > total || ordinal - first >= capacity) return 0;
    uint32_t slot = ordinal - first;
    uint32_t offset = slot * TILE_STRIDE;
    uint32_t flags = PB_READ32(FIRST_TILE_FLAGS + offset);
    BatchTile tile = {
        .ordinal = ordinal,
        .total = total,
        .page_first = first,
        .page_cursor = slot,
        .capacity = capacity,
        .mount = PB_READ32(BATCH_DCF_MOUNT + offset),
        .flags = flags,
        .group = PB_READ32(BATCH_GROUP + offset),
        .directory = PB_READ16(BATCH_DCF_DIR + offset),
        .file = PB_READ16(BATCH_DCF_FILE + offset),
        .selected = focus.selected,
        .rating = PB_READ16(BATCH_RATING + offset),
        .card = focus.card,
        .marked = (flags & TILE_MARKED) != 0u
    };

    if ((slot == cursor && tile.marked != focus.marked) ||
        PB_READ32(BATCH_DCF_MOUNT + offset) != tile.mount ||
        PB_READ32(FIRST_TILE_FLAGS + offset) != tile.flags ||
        PB_READ32(BATCH_GROUP + offset) != tile.group ||
        PB_READ16(BATCH_DCF_DIR + offset) != tile.directory ||
        PB_READ16(BATCH_DCF_FILE + offset) != tile.file ||
        PB_READ16(BATCH_RATING + offset) != tile.rating ||
        PB_READ32(ACTIVE_CARD_INDEX) != tile.card || PB_READ16(SELECTED_COUNT) != tile.selected ||
        PB_READ32(PAGE_FIRST) != first || PB_READ32(PAGE_CURSOR) != cursor ||
        PB_READ32(PLAYBACK_TOTAL) != total || PB_READ16(PAGE_CAPACITY) != capacity ||
        batch_page_loading() || !batch_stock_grid())
        return 0;

    *out = tile;
    return 1;
}

static int batch_read_tile(BatchTile *out) {
    return batch_read_at(out,0u);
}

#endif
