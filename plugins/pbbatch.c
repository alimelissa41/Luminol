/* Native multi-delete range selection for the first-generation DC-S5 V2.90. */
#include "pbbatch_inc/pb_batch_grid.h"
#include "pbbatch_inc/pb_batch_nav.h"
#define NATIVE_RANGE_IO_TIMEOUT_MS 3000u
#include "pbbatch_inc/native_range.h"
#include "pbbatch_inc/pb_image_proof.h"
#include "pbbatch_inc/pb_batch_index.h"

#define BATCH_FOURCC 0x54414250u /* PBAT */
#define BATCH_WORK_MS 180000u
#define BATCH_GRACE_MS 500u
#define BATCH_POLL_MS 20u
#define BATCH_KEY_LEFT 3u
#define BATCH_KEY_RIGHT 4u
#define BATCH_THUMBNAIL 0x10a3u

#ifndef PB_BATCH_SEND
typedef void (*StockKey)(uint32_t key, uint32_t modifier);
#define PB_BATCH_SEND(key) (((StockKey)(uintptr_t)(BATCH_STOCK_KEY | 1u))((key), 0u))
#endif
#ifndef PB_BATCH_MARK
/* Both physical SET and touch call this routine after selecting a grid tile.
 * Enter there so the generic SET dispatch cannot reach a confirmation dialog. */
#define PB_BATCH_MARK() (((void (*)(void))(uintptr_t)(BATCH_STOCK_GRID_SET | 1u))())
#endif
#ifndef PB_BATCH_UI_BUSY
#define PB_BATCH_UI_BUSY() (((uint32_t (*)(void))(uintptr_t)(BATCH_STOCK_UI_BUSY | 1u))() != 0u)
#endif

enum BatchStage { OFF, ARMED, FIRST, INSPECTING, APPLYING, COMPLETE, STOPPED, UNSUPPORTED };

static const S5KeySvc *keys;
static const S5UiSvc *ui;
static const S5SysSvc *sys;
static const S5FsSvc *fs;
static const S5HeapSvc *heap;
static void (*next_page_commit)(const void *response);
static void (*next_touch_message)(uint32_t kind, const void *record);
static uint32_t (*next_grid_set)(void);

static NativeRange plan;
static BatchNav navigator;
static uint8_t direct_focus;
static BatchTile first_tile, last_tile;
static uint32_t lock_state, stage, generation, page_epoch, stock_request;
static uint32_t enabled, mode_changed;
static uint32_t first_at, work_at, stopped_at, last_tile_at, chosen_end;
static uint32_t elapsed_ms;
static uint8_t grid_seen, ack_samples;
static const char *notice;

static int enter(void) {
    uint32_t zero = 0;
    return __atomic_compare_exchange_n(&lock_state,&zero,1u,0,__ATOMIC_ACQUIRE,__ATOMIC_RELAXED);
}
static void leave(void) { __atomic_store_n(&lock_state,0u,__ATOMIC_RELEASE); }
static uint32_t get_stage(void) { return __atomic_load_n(&stage,__ATOMIC_ACQUIRE); }
static void set_stage(uint32_t value) { __atomic_store_n(&stage,value,__ATOMIC_RELEASE); }

static int32_t get_enabled(void *unused) {
    (void)unused;
    return __atomic_load_n(&enabled,__ATOMIC_ACQUIRE) != 0;
}

static void set_enabled(void *unused, int32_t value) {
    (void)unused;
    uint32_t next = value == 1;
    if (__atomic_exchange_n(&enabled,next,__ATOMIC_ACQ_REL) != next)
        __atomic_store_n(&mode_changed,1u,__ATOMIC_RELEASE);
}

static const char *status_text(void) {
    switch (get_stage()) {
    case ARMED: return "选择起点缩略图";
    case FIRST: return "已记录起点，选择终点";
    case INSPECTING: return "正在检查范围内的照片";
    case APPLYING: return "正在勾选，请稍候";
    case COMPLETE: return plan.range.requested > RANGE_LIMIT ? "超过100张，已处理前100张" : "勾选完成，请核对";
    case STOPPED:
        switch (plan.error) {
        case NATIVE_RANGE_MANUAL_SELECTION: return "发现已有勾选，已停止";
        case NATIVE_RANGE_CONTEXT_CHANGED: return "回放状态变化，已停止";
        case NATIVE_RANGE_ITEM_CHANGED: return "目标变化，请检查已有勾选";
        case NATIVE_RANGE_NO_ACK: return "相机回报超时，请检查";
        default: return "连选停止，请检查";
        }
    case UNSUPPORTED: return "原厂版本或插件冲突";
    default: return get_enabled(0) ? "进入原厂多张删除" : "首尾连选已关闭";
    }
}

static void stop(NativeRangeError cause, uint32_t now) {
    if (get_stage() == INSPECTING || get_stage() == APPLYING) elapsed_ms = now - work_at;
    native_range_stop(&plan,cause);
    stopped_at = now;
    set_stage(STOPPED);
    notice = status_text();
}

static int picking_endpoints(void) {
    uint32_t value = get_stage();
    return get_enabled(0) && (value == ARMED || value == FIRST);
}

static int stock_input_locked(void) {
    if (PB_READ16(GUI_SCREEN_ID) != DELETE_MULTI_SCREEN || ui->is_open()) return 0;
    uint32_t value = get_stage();
    if (value == INSPECTING || value == APPLYING) return 1;
    return value == STOPPED && __atomic_load_n(&stock_request,__ATOMIC_ACQUIRE) &&
        (batch_mark_pending() || (uint32_t)(sys->tick_ms() - stopped_at) < BATCH_GRACE_MS);
}

static void discard_endpoints(uint32_t value) {
    if (value == ARMED || value == FIRST) {
        if (value == FIRST) plan.base.cursor = 0;
        set_stage(OFF);
    }
}

/* The preference is persistent. Each real visit to the native grid can
 * start one range, then hands the checkboxes back to the original UI. */
static void refresh_mode(uint32_t now) {
    uint32_t value = get_stage();
    if (value == UNSUPPORTED) return;
    int on = get_enabled(0);
    int changed = __atomic_exchange_n(&mode_changed,0u,__ATOMIC_ACQ_REL) != 0;
    if (changed || !on) {
        grid_seen = 0;
        if (value == INSPECTING || value == APPLYING) stop(NATIVE_RANGE_CONTEXT_CHANGED,now);
        else discard_endpoints(value);
        if (!on) return;
    }
    if (ui->is_open()) return;
    if (!batch_grid_screen()) {
        grid_seen = 0;
        discard_endpoints(get_stage());
        return;
    }
    if (grid_seen || !batch_in_grid(keys,ui) || stock_input_locked() || batch_media_busy()) return;
    grid_seen = 1;
    if (!PB_READ16(SELECTED_COUNT)) set_stage(ARMED);
}

static NativeRangeView make_view(const BatchTile *tile) {
    return (NativeRangeView){
        .session=generation, .total=tile->total, .cursor=tile->ordinal,
        .checked=tile->selected, .card=tile->card, .valid=1
    };
}

static int record_endpoint(void) {
    if (!get_enabled(0) || !batch_grid_screen() || ui->is_open()) return 0;
    if (!enter()) return picking_endpoints();
    uint32_t now = sys->tick_ms();
    refresh_mode(now);
    BatchTile tile;
    int consumed = picking_endpoints();
    if (consumed) {
        if (!batch_in_grid(keys,ui) || batch_media_busy() || !batch_read_tile(&tile)) {
            notice = "照片加载中，请稍后再选";
        } else if (tile.selected || tile.marked) {
            stop(NATIVE_RANGE_MANUAL_SELECTION,now);
            consumed = 0;
        } else if (get_stage() == ARMED) {
            if (++generation == 0) ++generation;
            elapsed_ms = chosen_end = 0;
            navigator.waiting = navigator.failed = 0;
            direct_focus = 1;
            batch_index_reset();
            __atomic_store_n(&stock_request,0u,__ATOMIC_RELEASE);
            native_range_first(&plan,make_view(&tile));
            first_tile = tile;
            first_at = now;
            set_stage(FIRST);
            notice = status_text();
        } else if (tile.ordinal != plan.base.cursor || (uint32_t)(now - first_at) >= 300u) {
            native_range_end(&plan,make_view(&tile));
            if (plan.phase == NATIVE_RANGE_STOPPED) {
                stop(plan.error,now);
            } else {
                last_tile = tile;
                chosen_end = tile.ordinal;
                last_tile_at = work_at = now;
                set_stage(INSPECTING);
                notice = plan.range.requested > RANGE_LIMIT ?
                    "超过100张，只检查起点起前100张" : status_text();
            }
        }
    }
    leave();
    return consumed;
}

static int endpoint_key(void *unused, const S5KeyEvent *event) {
    (void)unused;
    if (!event || event->screen_id != DELETE_MULTI_SCREEN || event->disp_mode != 2u)
        return S5_KEY_PASS;
    if (!(event->ev_flags & S5_KEY_EV_PRESS))
        return picking_endpoints() && batch_in_grid(keys,ui) ? S5_KEY_CONSUME : S5_KEY_PASS;
    return record_endpoint() ? S5_KEY_CONSUME : S5_KEY_PASS;
}

static int locked_key(void *unused, const S5KeyEvent *event) {
    (void)unused;
    return event && event->screen_id == DELETE_MULTI_SCREEN && stock_input_locked()
        ? S5_KEY_CONSUME_ALL : S5_KEY_PASS;
}

static uint32_t grid_set(void) {
    return record_endpoint() ? 0 : next_grid_set();
}

static void touch_message(uint32_t kind, const void *record) {
    if (!stock_input_locked()) next_touch_message(kind,record);
}

static void page_commit(const void *response) {
    next_page_commit(response);
    __atomic_add_fetch(&page_epoch,1u,__ATOMIC_RELEASE);
}

/* The stock kind-0 handler resolves a thumbnail and redraws the cursor.
 * Only the separate, verified mark path can request a checkbox change. */
static void focus_thumbnail(uint32_t slot) {
    uint32_t record[6] = {0u,0u,0u,0u,BATCH_THUMBNAIL,slot + 1u};
    next_touch_message(0u,record);
}

static uint32_t current_epoch(void) {
    return __atomic_load_n(&page_epoch,__ATOMIC_ACQUIRE);
}

static int same_position(const BatchTile *a, const BatchTile *b) {
    return a->ordinal == b->ordinal && a->total == b->total && a->card == b->card &&
        a->mount == b->mount && a->directory == b->directory && a->file == b->file &&
        a->rating == b->rating && a->group == b->group &&
        (a->flags & ~TILE_MARKED) == (b->flags & ~TILE_MARKED);
}

static int may_mark(const BatchTile *tile) {
    return tile->rating == 0u && !(tile->flags & (0x800u | 0x4u)) && tile->group == 0u &&
           tile->directory >= 100u && tile->directory <= 999u && tile->file && tile->file <= 9999u;
}

static NativeRangeItem make_item(const BatchTile *tile) {
    return (NativeRangeItem){
        .object_hi=tile->mount, .object_lo=((uint32_t)tile->directory << 16) | tile->file,
        .checked=tile->marked,
        .eligibility=may_mark(tile) ? NATIVE_ITEM_CANDIDATE :
            (tile->rating >= 1u && tile->rating <= 5u) || (tile->flags & 0x800u) ?
                NATIVE_ITEM_KEEP : NATIVE_ITEM_UNKNOWN
    };
}

typedef struct {
    const BatchTile *tile;
    uint32_t now, epoch;
} BatchFrame;

static NativeRangeReadResult read_visible_item(BatchFrame *frame, uint32_t ordinal, NativeRangeItem *item) {
    const BatchTile *tile = frame->tile;
    BatchTile after;
    if (!batch_in_grid(keys,ui) || !batch_read_at(&after,ordinal) ||
        current_epoch() != frame->epoch || after.card != tile->card || after.total != tile->total ||
        after.page_first != tile->page_first || after.capacity != tile->capacity ||
        after.selected != tile->selected || PB_READ32(PAGE_CURSOR) != tile->page_cursor ||
        (ordinal == tile->ordinal && (!same_position(tile,&after) || after.marked != tile->marked)) ||
        (after.ordinal == first_tile.ordinal && !same_position(&after,&first_tile)) ||
        (after.ordinal == last_tile.ordinal && !same_position(&after,&last_tile)))
        return NATIVE_READ_CHANGED;
    *item = make_item(&after);
    return NATIVE_READ_OK;
}

static BatchPosition position_of(const BatchTile *tile, uint32_t epoch) {
    return (BatchPosition){
        .ordinal=tile->ordinal, .total=tile->total, .page_first=tile->page_first,
        .page_cursor=tile->page_cursor, .capacity=tile->capacity, .page_epoch=epoch
    };
}

static NativeRangeReadResult move_focus(BatchFrame *frame) {
    const BatchTile *tile = frame->tile;
    uint32_t target = navigator.expected;
    if (target < tile->page_first || target > tile->total || target - tile->page_first >= tile->capacity ||
        !batch_in_grid(keys,ui) || batch_media_busy() || current_epoch() != frame->epoch ||
        PB_READ32(PAGE_FIRST) != tile->page_first || PB_READ32(PAGE_CURSOR) != tile->page_cursor ||
        PB_READ32(ACTIVE_CARD_INDEX) != tile->card || PB_READ16(SELECTED_COUNT) != tile->selected)
        return NATIVE_READ_CHANGED;

    focus_thumbnail(target - tile->page_first);
    BatchTile focused;
    if (!batch_read_tile(&focused) || current_epoch() != frame->epoch ||
        focused.page_first != tile->page_first || focused.total != tile->total ||
        focused.capacity != tile->capacity || focused.card != tile->card ||
        focused.selected != tile->selected || batch_media_busy())
        return NATIVE_READ_CHANGED;
    if (focused.ordinal == tile->ordinal) {
        /* A stock busy gate can decline this synchronous call. Fall back to
         * original directions for the rest of the batch, without retrying it. */
        direct_focus = 0;
        navigator.waiting = 0;
        return NATIVE_READ_PENDING;
    }
    if (focused.ordinal != target) return NATIVE_READ_CHANGED;
    /* Take the first focus sample here, the second on the next heartbeat. */
    navigator.first_match = position_of(&focused,frame->epoch);
    navigator.matched_once = 1;
    return NATIVE_READ_PENDING;
}

static NativeRangeReadResult read_ack(const BatchTile *tile, uint32_t ordinal, NativeRangeItem *item) {
    if (tile->ordinal != ordinal || !may_mark(tile)) return NATIVE_READ_CHANGED;
    NativeRangeItem observed = make_item(tile);
    if (!native_range_same_item(observed, plan.review[plan.next])) return NATIVE_READ_CHANGED;
    if (batch_media_busy() || !tile->marked || tile->selected != plan.marked + 1u) {
        ack_samples = 0;
        return NATIVE_READ_PENDING;
    }
    if (++ack_samples < 2u) return NATIVE_READ_PENDING;
    *item = observed;
    return NATIVE_READ_OK;
}

static NativeRangeReadResult read_item(void *context, uint32_t ordinal, NativeRangeItem *item) {
    BatchFrame *frame = context;
    const BatchTile *tile = frame->tile;
    if (plan.phase == NATIVE_RANGE_WAIT_MARK) return read_ack(tile,ordinal,item);
    if (batch_media_busy() || (plan.phase == NATIVE_RANGE_SET_MARK && PB_BATCH_UI_BUSY()))
        return NATIVE_READ_PENDING;
    if (plan.phase == NATIVE_RANGE_INSPECT && !navigator.waiting &&
        ordinal >= tile->page_first && ordinal - tile->page_first < tile->capacity)
        return read_visible_item(frame,ordinal,item);
    BatchPosition position = position_of(tile,frame->epoch);
    switch (batch_nav_step(&navigator,position,ordinal,frame->now)) {
    case BATCH_NAV_ARRIVED: return read_visible_item(frame,ordinal,item);
    case BATCH_NAV_PENDING: return NATIVE_READ_PENDING;
    case BATCH_NAV_FAILED: return NATIVE_READ_CHANGED;
    case BATCH_NAV_FOCUS:
        if (direct_focus) {
            plan.waiting = 0;
            return move_focus(frame);
        }
        if (ordinal > tile->ordinal) {
            navigator.expected = tile->ordinal + 1u;
            PB_BATCH_SEND(BATCH_KEY_RIGHT);
        } else {
            navigator.expected = tile->ordinal - 1u;
            PB_BATCH_SEND(BATCH_KEY_LEFT);
        }
        break;
    case BATCH_NAV_LEFT:
        PB_BATCH_SEND(BATCH_KEY_LEFT);
        break;
    case BATCH_NAV_RIGHT:
        PB_BATCH_SEND(BATCH_KEY_RIGHT);
        break;
    }
    plan.waiting = 0; /* Progress restarts the deadline for the next native move. */
    return NATIVE_READ_PENDING;
}

static NativeRangeMarkResult mark_item(void *context, const NativeRangeView *view,
                                      uint32_t ordinal, const NativeRangeItem *expected) {
    BatchFrame *frame = context;
    BatchTile tile;
    if (!batch_in_grid(keys,ui)) return NATIVE_MARK_FAILED;
    if (batch_media_busy() || PB_BATCH_UI_BUSY()) return NATIVE_MARK_BUSY;
    if (!batch_read_tile(&tile) || !same_position(frame->tile,&tile) || !may_mark(&tile) ||
        tile.ordinal != ordinal || tile.marked || tile.selected != view->checked ||
        !native_range_same_item(make_item(&tile),*expected))
        return NATIVE_MARK_FAILED;
    /* A catalog candidate is never sufficient. Check its files at submission. */
    StillFormat format = batch_proof(fs,heap,&plan,plan.next,tile.card,tile.directory,tile.file);
    BatchTile fresh;
    if (!batch_in_grid(keys,ui) || !batch_read_tile(&fresh) || current_epoch() != frame->epoch ||
        !same_position(&tile,&fresh) ||
        fresh.marked || fresh.selected != view->checked) return NATIVE_MARK_FAILED;
    if (format == STILL_UNVERIFIED) return NATIVE_MARK_SKIPPED;
    if (batch_media_busy() || PB_BATCH_UI_BUSY()) return NATIVE_MARK_BUSY;
    ack_samples = 0;
    __atomic_store_n(&stock_request,1u,__ATOMIC_RELEASE);
    PB_BATCH_MARK();
    return NATIVE_MARK_SUBMITTED;
}

static void process(uint32_t now) {
    refresh_mode(now);
    uint32_t value = get_stage();
    if (value == FIRST) {
        if (batch_in_grid(keys,ui) && !batch_media_busy()) {
            if (PB_READ32(ACTIVE_CARD_INDEX) != plan.base.card || PB_READ32(PLAYBACK_TOTAL) != plan.base.total)
                stop(NATIVE_RANGE_CONTEXT_CHANGED,now);
            else if (PB_READ16(SELECTED_COUNT)) stop(NATIVE_RANGE_MANUAL_SELECTION,now);
        }
        return;
    }
    if (value != INSPECTING && value != APPLYING) return;
    if (!batch_in_grid(keys,ui) || PB_READ32(ACTIVE_CARD_INDEX) != plan.base.card) {
        stop(NATIVE_RANGE_CONTEXT_CHANGED,now);
        return;
    }
    if ((uint32_t)(now - work_at) >= BATCH_WORK_MS) {
        stop(NATIVE_RANGE_NO_ACK,now);
        return;
    }
    BatchTile tile;
    uint32_t epoch = current_epoch();
    if (!batch_read_tile(&tile) || current_epoch() != epoch) {
        if ((uint32_t)(now - last_tile_at) >= NATIVE_RANGE_IO_TIMEOUT_MS)
            stop(NATIVE_RANGE_NO_ACK,now);
        ack_samples = 0;
        return;
    }
    last_tile_at = now;
    NativeRangeView view = make_view(&tile);
    BatchFrame frame = {.tile=&tile,.now=now,.epoch=epoch};
    NativeRangeIo io = {.context=&frame,.read_item=read_item,.set_mark=mark_item};
    uint32_t prior = plan.marked;
    NativeRangePhase prior_phase = plan.phase;
    /* Consume only visible read-only observations in this heartbeat. A move,
     * page load or mark must yield to the stock worker before the next step. */
    for (;;) {
        uint32_t next = plan.next;
        native_range_step(&plan,view,&io,now);
        if (plan.phase != NATIVE_RANGE_INSPECT || plan.next == next) break;
    }
    if (plan.marked != prior) {
        __atomic_store_n(&stock_request,0u,__ATOMIC_RELEASE);
        /* The previous mark has two stable readbacks. Begin the next item on
         * this heartbeat if the same selection and page are still current. */
        BatchTile fresh;
        if (plan.phase == NATIVE_RANGE_SET_MARK && plan.next < plan.range.count &&
            batch_in_grid(keys,ui) && !batch_media_busy() && batch_read_tile(&fresh) &&
            batch_nav_same_position(position_of(&tile,epoch),position_of(&fresh,current_epoch())) &&
            same_position(&tile,&fresh) && fresh.marked && fresh.selected == plan.marked) {
            tile = fresh;
            view = make_view(&tile);
            frame.now = sys->tick_ms();
            if ((uint32_t)(frame.now - work_at) < BATCH_WORK_MS)
                native_range_step(&plan,view,&io,frame.now);
        }
    }
    if (plan.phase == NATIVE_RANGE_WAIT_MARK &&
        (prior_phase != NATIVE_RANGE_WAIT_MARK || plan.marked != prior)) {
        /* The media worker gets the full ACK interval after file validation. */
        plan.awaiting_since = sys->tick_ms();
    }
    if (plan.phase == NATIVE_RANGE_READY) {
        native_range_apply(&plan,view);
        if (plan.phase == NATIVE_RANGE_SET_MARK) {
            set_stage(APPLYING);
            notice = status_text();
        }
    }
    if (plan.phase == NATIVE_RANGE_DONE) {
        elapsed_ms = now - work_at;
        set_stage(COMPLETE);
        notice = status_text();
    } else if (plan.phase == NATIVE_RANGE_STOPPED) {
        stop(plan.error,now);
    }
}

static void tick(void *unused, uint32_t scheduler_ms) {
    (void)unused;
    (void)scheduler_ms;
    if (!enter()) return;
    process(sys->tick_ms());
    const char *message = notice;
    notice = 0;
    leave();
    if (message && !ui->is_open()) ui->toast(message,2500u);
}

static void write_status(void *context, char *text, uint32_t capacity) {
    if (!capacity) return;
    text[0] = 0;
    if (!enter()) return;
    uintptr_t field = (uintptr_t)context;
    if (!field) {
        const char *status = status_text();
        uint32_t size = 0;
        while (status[size]) ++size;
        if (size < capacity) path_add(text,status);
    } else {
        uint32_t value;
        switch (field) {
        case 1u: value = plan.base.cursor; break;
        case 2u: value = chosen_end; break;
        case 3u: value = plan.range.count; break;
        case 4u: value = plan.skipped; break;
        case 5u: value = plan.marked; break;
        default: value = elapsed_ms; break;
        }
        char digits[10];
        uint32_t size = 0;
        do {
            digits[size++] = (char)('0' + value % 10u);
            value /= 10u;
        } while (value);
        if (size < capacity) {
            uint32_t i = 0;
            while (size) text[i++] = digits[--size];
            text[i] = 0;
        }
    }
    leave();
}

#define ROW(id,type,caption,field) .plugin_fourcc=BATCH_FOURCC,.item_id=(id),.kind=(type), \
    .label=(caption),.ctx=(void *)(uintptr_t)(field),.format_val=write_status
#define BUTTON(which) {.plugin_fourcc=BATCH_FOURCC,.key_id=(which),.scope_mask=S5_KEY_SCOPE_PLAYBACK, \
    .ev_mask=S5_KEY_EV_PRESS | S5_KEY_EV_REPEAT,.priority=35,.on_key=endpoint_key}

static int setup(const S5PluginCtx *ctx) {
    if (!ctx || !ctx->query_service || ctx->abi_major != S5_PLUGIN_ABI_MAJOR) return -1;
    keys = ctx->query_service(S5_SVC_KEY,1u);
    ui = ctx->query_service(S5_SVC_UI,1u);
    sys = ctx->query_service(S5_SVC_SYS,1u);
    fs = ctx->query_service(S5_SVC_FS,2u);
    heap = ctx->query_service(S5_SVC_HEAP,1u);
    const S5SchedSvc *sched = ctx->query_service(S5_SVC_SCHED,1u);
    const S5HookSvc *hooks = ctx->query_service(S5_SVC_HOOK,1u);
    if (!keys || keys->struct_size < sizeof(*keys) || !keys->register_hook || !keys->get_screen_state ||
        !ui || ui->struct_size < sizeof(*ui) || !ui->add_l1_tab || !ui->register_item || !ui->is_open ||
        !ui->invalidate || !ui->toast || !sys || sys->struct_size < sizeof(*sys) || !sys->tick_ms ||
        !fs || fs->struct_size < sizeof(*fs) || !fs->dir_list || !fs->validate_83 || !fs->open ||
        !fs->size64 || !fs->read || !fs->close || !heap || heap->struct_size < sizeof(*heap) ||
        !heap->alloc || !heap->free || !sched || sched->struct_size < sizeof(*sched) || !sched->add_timer ||
        !hooks || hooks->struct_size < sizeof(*hooks) || !hooks->hook_bl) return -2;
    S5UiHandle tab = ui->add_l1_tab("原厂首尾连选",BATCH_FOURCC);
    if (tab < 0) return -3;
    static const S5UiItemSpec rows[] = {
        {.plugin_fourcc=BATCH_FOURCC,.item_id=1u,.kind=S5_UI_TOGGLE,.label="首尾连选",
         .flags=S5_UI_FLAG_PERSIST | S5_UI_FLAG_HIGHLIGHT_ON,.get_val=get_enabled,.set_val=set_enabled},
        {ROW(8u,S5_UI_INFO,"状态",0),.flags=S5_UI_FLAG_LIVE},
        {ROW(2u,S5_UI_INFO,"起点",1)}, {ROW(3u,S5_UI_INFO,"终点",2)},
        {ROW(4u,S5_UI_INFO,"检查范围",3)}, {ROW(5u,S5_UI_INFO,"保留张数",4)},
        {ROW(6u,S5_UI_INFO,"已确认勾选",5)},
        {ROW(7u,S5_UI_INFO,"勾选耗时（毫秒）",6)}
    };
    for (unsigned i=0;i<sizeof(rows)/sizeof(rows[0]);++i)
        if (ui->register_item(tab,&rows[i]) < 0) return -4;
    if (!batch_firmware()) {
        set_stage(UNSUPPORTED);
        return 0;
    }
    static const S5KeyHookSpec buttons[] = {
        BUTTON(S5_KEY_ID_CENTER), BUTTON(S5_KEY_ID_SET_ALT),
        {.plugin_fourcc=BATCH_FOURCC,.key_id=S5_KEY_ID_ANY,.scope_mask=S5_KEY_SCOPE_PLAYBACK,
         .ev_mask=S5_KEY_EV_PRESS | S5_KEY_EV_REPEAT | S5_KEY_EV_RELEASE,.priority=36,.on_key=locked_key}
    };
    for (unsigned i=0;i<sizeof(buttons)/sizeof(buttons[0]);++i)
        if (keys->register_hook(&buttons[i]) < 0) return -5;
    S5HookId hook;
    if (hooks->hook_bl(BATCH_TOUCH_SET_CALL,(void *)grid_set,&hook,(void **)&next_grid_set) != S5_HOOK_OK ||
        hooks->hook_bl(BATCH_TOUCH_MESSAGE_CALL,(void *)touch_message,&hook,(void **)&next_touch_message) != S5_HOOK_OK ||
        hooks->hook_bl(BATCH_PAGE_COMMIT_CALL,(void *)page_commit,&hook,(void **)&next_page_commit) != S5_HOOK_OK)
        return -6;
    return sched->add_timer(BATCH_POLL_MS,tick,0) < 0 ? -7 : 0;
}

static const S5PluginDesc desc = {
    .magic=S5_PLUGIN_DESC_MAGIC,.abi_major=S5_PLUGIN_ABI_MAJOR,.name="pbbatch",.on_register=setup
};
__attribute__((section(".text.s5_plugin_entry"),used))
const S5PluginDesc *s5_plugin_entry(void) { return &desc; }
