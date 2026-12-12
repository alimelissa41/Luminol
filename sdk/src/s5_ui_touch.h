#ifndef S5_UI_TOUCH_H
#define S5_UI_TOUCH_H

#include "s5_ui_abi.h"

/* Shared by drawing and hit-testing, in visible viewport coordinates. */
#define UI_REAR_WIDTH     960
#define UI_REAR_HEIGHT    640
/* Unified 4-sided LIST container padding (12px separating every list from dividers/header/footer/scrollbar)
 * with seamless stacked 70px rows, symmetric 10px|4px|10px left accent bar spacing, and matching 4px scrollbar. */
#define S5_UI_HDR_H            80
#define S5_UI_L1_W             252 /* expanded L1 plugin rail (collapses to 40px when 3 columns exist & L3 focused) */
#define S5_UI_L2_W             230 /* always-expanded L2 secondary menu width */
#define S5_UI_LIST_PAD         12  /* uniform 4-sided list outer padding & symmetric L/R padding around scrollbar */
#define S5_UI_ROW_H            70
#define S5_UI_ROW_STEP         70  /* seamless rows inside each list container */
#define S5_UI_ROW_BAR_INSET    10  /* equal 10px left & 10px right spacing around the 4px vertical accent bar */
#define S5_UI_ROW_BAR_W        4
#define S5_UI_ROW_TEXT_PAD     (S5_UI_ROW_BAR_INSET + S5_UI_ROW_BAR_W + S5_UI_ROW_BAR_INSET) /* 24px */
#define S5_UI_SB_W             S5_UI_ROW_BAR_W /* 4px scrollbar matching selected-row vertical accent bar */
#define S5_UI_L1_COLLAPSED_PAD 18              /* generous symmetric L/R padding around collapsed L1 vertical bars */
#define S5_UI_L1_COLLAPSED_W   (S5_UI_L1_COLLAPSED_PAD + S5_UI_ROW_BAR_W + S5_UI_L1_COLLAPSED_PAD) /* 40px */
#define S5_UI_DOT_RIGHT_OFFSET 32              /* comfortable 21px margin from outer LED ring (r=11) to right screen edge */

enum {
    UI_TOUCH_FRAME_SKIPPED,
    UI_TOUCH_FRAME_INVALID,
    UI_TOUCH_FRAME_LCD,
};

#define UI_ROW_TOP   (S5_UI_HDR_H + S5_UI_LIST_PAD)
#define UI_LIST_END  (UI_REAR_WIDTH - 2 * S5_UI_LIST_PAD - S5_UI_SB_W)
#define UI_SCROLL_H  ((int32_t)S5_UI_ROWS_PER_PAGE * S5_UI_ROW_STEP)

typedef struct {
    int32_t x, y, w, h;
} UiLayoutRect;

static inline UiLayoutRect ui_dialog_bounds(int32_t width, int32_t height) {
    int32_t w = (width >= 760) ? 720 : (width - 48);
    return (UiLayoutRect){ (width - w) / 2, (height - 344) / 2, w, 344 };
}

static inline UiLayoutRect ui_dialog_button(UiLayoutRect card, uint32_t count, uint32_t index) {
    const int32_t w = 236;
    const int32_t gap = 32;
    int32_t row_w = (count == 2u) ? 2 * w + gap : w;
    return (UiLayoutRect){ card.x + (card.w - row_w) / 2 + (int32_t)index * (w + gap),
                           card.y + card.h - 82, w, 58 };
}

/* The rows that actually reached the LCD. Dynamic visibility can change
 * without a key event, so the row ID is verified again before activation. */
typedef struct {
    S5UiHandle page;
    S5UiHandle rows[S5_UI_ROWS_PER_PAGE];
    uint32_t top, count;
    uint8_t buttons;
} UiTouchFrame;

static inline void ui_touch_capture_rows(UiTouchFrame *f, S5UiHandle page, uint32_t top,
                                         uint32_t count, const S5UiHandle *ids) {
    if (!f) return;
    f->page = page;
    f->top = top;
    f->count = count;
    for (uint32_t i = 0; i < S5_UI_ROWS_PER_PAGE; ++i)
        f->rows[i] = top + i < count ? ids[top + i] : S5_UI_INVALID_HANDLE;
}

/* Private Core input and rendering bridge. No S5P3 services or ABI changes. */
enum {
    S5_UI_TOUCH_CANCEL = 0,
    S5_UI_TOUCH_DOWN   = 1,
    S5_UI_TOUCH_MOVE   = 2,
    S5_UI_TOUCH_UP     = 3,
};
uint32_t   s5_ui_touch_epoch(void);
uint32_t   s5_ui_touch_frame_begin(void);
void       s5_ui_touch_frame_presented(uint32_t epoch, const UiTouchFrame *lcd);
uint32_t   s5_ui_touch_ready_epoch(void);
int        s5_ui_render_touch_frame(uint32_t dpy, uint32_t surf, UiTouchFrame *frame);
void       s5_core_drain_touch(void);
int        s5_ui_handle_touch(uint32_t action, int32_t x, int32_t y);
int        s5_ui_touch_heartbeat_ready(void);

#endif
