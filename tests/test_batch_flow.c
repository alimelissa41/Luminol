#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static uint16_t read16(uintptr_t address);
static uint32_t read32(uintptr_t address);
static void send_key(uint32_t key);
static void submit_mark(void);
#define PB_READ16(address) read16(address)
#define PB_READ32(address) read32(address)
#define PB_BATCH_SEND(key) send_key(key)
#define PB_BATCH_MARK() submit_mark()
#define PB_BATCH_UI_BUSY() 0u
#include "../plugins/pbbatch.c"

enum { TOTAL = 108, FILE_FIRST = 6400 };
static uint32_t capacity = 4u;
typedef struct {
    uint32_t flags;
    unsigned int format, stars, rated_file, readonly;
} Photo;

static Photo photos[TOTAL];
static uint32_t clock_ms, ordinal, destination, scene, substate, card, panel;
static uint32_t count, requests[TOTAL], request_count, pending_mark, pending_ticks, pending_page;
static uint32_t nav_commands, list_calls, header_reads, header_bytes;
static uint32_t file_offset, focus_calls;
static int reject_focus, wrong_focus;
static unsigned int split_at, extra_file, duplicate_directory;
static unsigned int alternate_position, alternate_number, read_delay_ms;
static uint8_t jpg[HEADER_LIMIT], raw[HEADER_LIMIT], rated_raw[HEADER_LIMIT];
static uint32_t jpg_size, raw_size;
static const uint16_t small_forward[] = {3,6,8};
static const uint16_t small_reverse[] = {8,6,3};
static const uint16_t capped[] = {1,2,3,6,8};

static uint32_t page_start(uint32_t pos) { return ((pos - 1u) / capacity) * capacity + 1u; }
static unsigned int photo_folder(unsigned int pos) { return split_at && pos >= split_at ? 105u : 104u; }
static unsigned int photo_number(unsigned int pos) {
    return pos == alternate_position ? alternate_number : FILE_FIRST+pos;
}

static uint16_t read16(uintptr_t address) {
    switch (address) {
    case GUI_SCREEN_ID: return (uint16_t)scene;
    case GUI_SCREEN_MODE: return DELETE_MULTI_STATE;
    case BATCH_GRID_SUBSTATE: return (uint16_t)substate;
    case PAGE_CAPACITY: return (uint16_t)capacity;
    case SELECTED_COUNT: return (uint16_t)count;
    case 0x06870fda: return 0xf243;
    case 0x06870fdc: return 0x000e;
    case 0x0686db5e: return 0x31f0;
    case 0x0686db60: return 0x8809;
    case 0x0686dac8: return 0xf040;
    case 0x0686daca: return 0x0002;
    case 0x068bbf6e: return 0xf641;
    case 0x068bbf70: return 0x021c;
    default:
        break;
    }
    uint32_t slot = (uint32_t)(address - FIRST_TILE_FLAGS) / TILE_STRIDE;
    uint32_t pos = page_start(ordinal) + slot;
    assert(slot < capacity && pos <= TOTAL);
    uint32_t offset = slot * TILE_STRIDE;
    if (address == BATCH_RATING + offset) return (uint16_t)photos[pos-1].stars;
    if (address == BATCH_DCF_DIR + offset) return (uint16_t)photo_folder(pos);
    assert(address == BATCH_DCF_FILE + offset);
    return (uint16_t)photo_number(pos);
}

static uint32_t read32(uintptr_t address) {
    switch (address) {
    case BATCH_GUI_APP_MODE: return 9;
    case PAGE_FIRST: return page_start(ordinal);
    case PAGE_CURSOR: return ordinal - page_start(ordinal);
    case PLAYBACK_TOTAL: return TOTAL;
    case ACTIVE_CARD_INDEX: return card;
    case BATCH_MEDIA_VIEW_WORD: return pending_page ? 0x8000u : 0u;
    case BATCH_MEDIA_BUSY_WORD: return pending_mark ? 0x10000u : 0u;
    default:
        break;
    }
    uint32_t slot = (uint32_t)(address - FIRST_TILE_FLAGS) / TILE_STRIDE;
    uint32_t pos = page_start(ordinal) + slot;
    assert(slot < capacity && pos <= TOTAL);
    uint32_t offset = slot * TILE_STRIDE;
    if (address == FIRST_TILE_FLAGS + offset) return photos[pos-1].flags;
    if (address == BATCH_DCF_MOUNT + offset) return 17u;
    assert(address == BATCH_GROUP + offset);
    return 0;
}

static void send_key(uint32_t key) {
    assert(scene == DELETE_MULTI_SCREEN && !substate && !pending_page && !pending_mark);
    assert(key == BATCH_KEY_LEFT || key == BATCH_KEY_RIGHT);
    ++nav_commands;
    destination = key == BATCH_KEY_LEFT ? ordinal-1 : ordinal+1;
    assert(destination && destination <= TOTAL);
    if (page_start(destination) == page_start(ordinal)) ordinal = destination;
    else pending_page = 2;
}

static void submit_mark(void) {
    assert(scene == DELETE_MULTI_SCREEN && !substate && !pending_page && !pending_mark);
    assert(!photos[ordinal-1].stars && !(photos[ordinal-1].flags & (0x800u | TILE_MARKED)));
    assert(request_count < TOTAL);
    requests[request_count++] = ordinal;
    photos[ordinal-1].flags |= TILE_MARKED;
    pending_mark = 1;
    pending_ticks = 3;
}

static void focus_grid(uint32_t kind, const void *context) {
    const uint32_t *record = context;
    assert(kind == 0u && record[4] == 0x10a3u);
    assert(!pending_mark && !pending_page && !substate && scene == DELETE_MULTI_SCREEN);
    assert(record[5] && record[5] <= capacity);
    ++focus_calls;
    if (reject_focus) return;
    uint32_t selected = page_start(ordinal) + record[5] - 1u;
    assert(selected <= TOTAL && selected != ordinal);
    ordinal = wrong_focus ? selected + 1u : selected;
}

static uint32_t screen_state(S5ScreenState *state) {
    *state = (S5ScreenState){S5_KEY_SCOPE_PLAYBACK,(uint16_t)scene,2,0};
    return state->scope_mask;
}
static int panel_open(void) { return panel != 0; }
static uint32_t tick_ms(void) { return clock_ms; }
static void refresh(void) {}
static void show_toast(const char *message, uint16_t time) { assert(time && *message); }
static void *allocate(uint32_t size, uint32_t alignment) { assert(alignment == 64u); return malloc(size); }

static int scan(const char *path, s5_dir_cb callback, void *context) {
    ++list_calls;
    S5DirEntry entry = {0};
    if (!strcmp(path,"A:\\DCIM")) {
        strcpy(entry.name,"104_PANA");
        entry.attr = S5_DIR_ATTR_DIR;
        callback(&entry,context);
        if (duplicate_directory) {
            strcpy(entry.name,"104_TEST");
            callback(&entry,context);
        }
        if (split_at) {
            strcpy(entry.name,"105_PANA");
            callback(&entry,context);
        }
        return 1 + !!duplicate_directory + !!split_at;
    }
    unsigned int folder = !strcmp(path,"A:\\DCIM\\104_PANA") ? 104u : 105u;
    assert(folder==104u || !strcmp(path,"A:\\DCIM\\105_PANA"));
    int entries = 0;
    for (unsigned int i = 1; i <= TOTAL; ++i) {
        const Photo *photo = &photos[i-1];
        if (photo_folder(i) != folder) continue;
        entry.attr = photo->readonly ? S5_DIR_ATTR_RDONLY : S5_DIR_ATTR_ARCHIVE;
        if (photo->format & STILL_JPG) {
            snprintf(entry.name,sizeof(entry.name),"P%03u%04u.JPG",folder,photo_number(i));
            entry.size = jpg_size;
            ++entries;
            if (!callback(&entry,context)) break;
        }
        if (photo->format & STILL_RAW) {
            snprintf(entry.name,sizeof(entry.name),"P%03u%04u.RW2",folder,photo_number(i));
            entry.size = raw_size;
            ++entries;
            if (!callback(&entry,context)) break;
        }
        if (i == extra_file) {
            snprintf(entry.name,sizeof(entry.name),"P%03u%04u.MOV",folder,photo_number(i));
            ++entries;
            if (!callback(&entry,context)) break;
        }
    }
    return entries;
}
static int open_file(const char *path, uint32_t mode, uint32_t *fd) {
    unsigned int number, folder, prefix;
    char extension[4];
    assert(mode == S5_FOPEN_READ && sscanf(path,"A:\\DCIM\\%3u_PANA\\P%3u%4u.%3s",
           &folder,&prefix,&number,extension)==4);
    unsigned int position = 1u;
    while (position <= TOTAL &&
           (photo_number(position) != number || photo_folder(position) != folder))
        ++position;
    assert(position <= TOTAL && prefix == folder);
    *fd = position * 2u + (unsigned int)!strcmp(extension,"RW2");
    file_offset = 0;
    return 0;
}
static int file_size(uint32_t fd, uint64_t *size) {
    *size = fd & 1u ? raw_size : jpg_size;
    return 0;
}
static uint32_t read_file(uint32_t fd, void *out, uint32_t size) {
    clock_ms += read_delay_ms;
    ++header_reads;
    header_bytes += size;
    const uint8_t *data = fd & 1u ? (photos[fd/2u-1].rated_file ? rated_raw : raw) : jpg;
    assert(size <= HEADER_LIMIT - file_offset);
    memcpy(out,data+file_offset,size);
    file_offset += size;
    return size;
}
static void close_file(uint32_t fd) { assert(fd >= 2u && fd <= TOTAL*2u+1u); }
static int validate_path(const char *path) { assert(strlen(path) == 29u); return 0; }

static void beat(void) {
    clock_ms += BATCH_POLL_MS;
    if (pending_page && !--pending_page) {
        ordinal = destination;
        ++page_epoch;
    }
    if (pending_mark && !--pending_ticks) {
        ++count;
        pending_mark = 0;
    }
    tick(NULL,clock_ms);
}

static const S5KeyEvent select_key = {
    .key_id=S5_KEY_ID_CENTER, .screen_id=DELETE_MULTI_SCREEN, .disp_mode=2u,
    .ev_flags=S5_KEY_EV_PRESS
};
static uint32_t stock_grid_set(void) { return 29u; }

static void start(uint32_t a, uint32_t b) {
    memset(photos,0,sizeof(photos));
    photos[0].format = STILL_PAIR;
    photos[1].format = STILL_JPG;
    photos[2].format = STILL_RAW;
    photos[3] = (Photo){.format=STILL_PAIR,.stars=3};
    photos[4] = (Photo){.format=STILL_PAIR,.rated_file=1};
    photos[5].format = STILL_PAIR;
    photos[6] = (Photo){.format=STILL_JPG,.flags=0x800u};
    photos[7].format = STILL_JPG;
    photos[8] = (Photo){.format=STILL_RAW,.readonly=1};
    ordinal=a; card=0; count=0; request_count=0;
    pending_mark=pending_page=0;
    nav_commands=list_calls=header_reads=header_bytes=focus_calls=0;
    wrong_focus=reject_focus=0;
    scene=0x3001u; substate=0; panel=0;
    beat();
    /* The first tap can arrive before the scheduler sees the new grid. */
    scene=DELETE_MULTI_SCREEN;
    assert(endpoint_key(NULL,&select_key)==S5_KEY_CONSUME);
    assert(get_stage()==FIRST);
    if (a==b) clock_ms += 300u;
    ordinal=b;
    assert(grid_set()==0u);
    assert(get_stage()==INSPECTING);
    assert(locked_key(NULL,&select_key)==S5_KEY_CONSUME_ALL);
}

static void verify_result(const uint16_t *marked, unsigned int n, uint32_t span) {
    for (unsigned i=0; i<2000 && (get_stage()==INSPECTING || get_stage()==APPLYING); ++i) beat();
    assert(get_stage()==COMPLETE && request_count==n && count==n && plan.marked==n &&
           plan.range.count==span && plan.skipped==span-n && plan.error==NATIVE_RANGE_OK);
    for (unsigned int i=0; i<n; ++i) assert(requests[i]==marked[i]);
    assert(locked_key(NULL,&select_key)==S5_KEY_PASS && grid_set()==29u);
}

static uint32_t load_header(const char *name, uint8_t *dst) {
    FILE *file = fopen(name,"rb");
    assert(file);
    size_t size = fread(dst,1,HEADER_LIMIT,file);
    fclose(file);
    return (uint32_t)size;
}

int main(int argc, char **argv) {
    assert(argc == 3);
    jpg_size=load_header(argv[1],jpg);
    raw_size=load_header(argv[2],raw);
    memcpy(rated_raw,raw,raw_size);
    static const char rating_0[] = "<xmp:Rating>0</xmp:Rating>";
    unsigned int matches=0;
    for (uint32_t i=0; i+sizeof(rating_0)<raw_size; ++i) {
        if (memcmp(rated_raw+i,rating_0,sizeof(rating_0)-1u)) continue;
        rated_raw[i+12]='3';
        ++matches;
    }
    assert(matches==1 && jpeg_is_unrated(jpg,jpg_size) && rw2_is_unrated(raw,raw_size) &&
           !rw2_is_unrated(rated_raw,raw_size));

    static const S5KeySvc key_api={.get_screen_state=screen_state};
    static const S5UiSvc ui_api={.is_open=panel_open,.invalidate=refresh,.toast=show_toast};
    static const S5SysSvc sys_api={.tick_ms=tick_ms};
    static const S5HeapSvc heap_api={.alloc=allocate,.free=free};
    static const S5FsSvc io_api={.dir_list=scan,.open=open_file,.size64=file_size,
        .read=read_file,.close=close_file,.validate_83=validate_path};
    keys=&key_api; ui=&ui_api; sys=&sys_api; heap=&heap_api; fs=&io_api;
    next_grid_set=stock_grid_set;
    next_touch_message=focus_grid;

    scene=DELETE_MULTI_SCREEN;
    ordinal=1;
    beat();
    assert(!get_enabled(NULL) && get_stage()==OFF && grid_set()==29u);
    set_enabled(NULL,1);
    beat();
    assert(get_enabled(NULL) && get_stage()==ARMED);
    assert(endpoint_key(NULL,&select_key)==S5_KEY_CONSUME);
    assert(get_stage()==FIRST && plan.base.cursor==1);
    panel=1;
    beat();
    panel=0;
    beat();
    assert(get_stage()==FIRST && plan.base.cursor==1);
    clock_ms+=91000u;
    beat();
    assert(get_stage()==FIRST && plan.base.cursor==1);
    scene=0x3001u;
    beat();
    assert(get_stage()==OFF && !plan.base.cursor);
    scene=DELETE_MULTI_SCREEN;
    count=1;
    beat();
    assert(grid_set()==29u);
    count=0;
    beat();
    assert(grid_set()==29u);
    scene=0x3001u;
    beat();
    scene=DELETE_MULTI_SCREEN;
    assert(grid_set()==0u && get_stage()==FIRST);
    set_enabled(NULL,0);
    assert(grid_set()==29u);
    beat();
    assert(get_stage()==OFF && !plan.base.cursor);
    set_enabled(NULL,1);

    start(3,9); verify_result(small_forward,3,7);
    assert(nav_commands + focus_calls < 12u && list_calls == 2u && elapsed_ms > 0u);
    printf("7-photo fixture: %u moves, %u directory listings, %u header reads\n",
           nav_commands+focus_calls,list_calls,header_reads);
    start(9,3); verify_result(small_reverse,3,7);
    /* Two different file numbers in the same folder can share a hash bucket. */
    alternate_position=8;
    alternate_number=FILE_FIRST+3u+BATCH_DCF_BUCKETS;
    start(3,9); verify_result(small_forward,3,7);
    assert(list_calls==2);
    /* A protected review entry must still invalidate a duplicate DCF key. */
    alternate_position=7;
    alternate_number=FILE_FIRST+3u;
    start(3,9); verify_result(small_forward+1,2,7);
    assert(list_calls==2);
    /* An identical file number in the other folder is independent. */
    split_at=6;
    start(3,9); verify_result(small_forward,3,7);
    assert(list_calls==3);
    alternate_position=alternate_number=0;
    start(3,9); verify_result(small_forward,3,7);
    assert(list_calls == 3u);
    duplicate_directory=1;
    start(3,9); verify_result(small_forward+1,2,7);
    assert(list_calls == 2u);
    duplicate_directory=split_at=0;
    extra_file=3;
    start(3,9); verify_result(small_forward+1,2,7);
    assert(list_calls==2u);
    extra_file=0;
    start(3,9);
    while (request_count==0 && (get_stage()==INSPECTING || get_stage()==APPLYING)) beat();
    photos[5].rated_file=1; /* A fresh file rating must override the cached name. */
    const uint16_t changed_rating[] = {3,8};
    verify_result(changed_rating,2,7);
    assert(list_calls==2u);
    start(1,TOTAL); verify_result(capped,5,100);
    assert(plan.range.requested==TOTAL);
    start(TOTAL,1); verify_result(NULL,0,100);
    assert(plan.range.requested==TOTAL && !photos[7].flags);

    uint16_t all_marked[RANGE_LIMIT];
    start(TOTAL,1);
    for (unsigned i=0; i<TOTAL; ++i) photos[i]=(Photo){.format=STILL_JPG};
    for (unsigned i=0; i<RANGE_LIMIT; ++i) all_marked[i]=(uint16_t)(TOTAL-i);
    verify_result(all_marked,RANGE_LIMIT,RANGE_LIMIT);
    assert(list_calls==2 && request_count==100 && !photos[7].flags);

    capacity = 12u;
    start(1,6);
    for (unsigned int i = 0; i < 6u; ++i) photos[i] = (Photo){.format=STILL_PAIR};
    photos[3].stars=3;
    const uint16_t six_marked[] = {1,2,3,5,6};
    verify_result(six_marked,5,6);
    assert(nav_commands == 0 && focus_calls == 5 && list_calls == 2 && header_reads == 10);
    assert(header_bytes == 5u * (8192u + 65536u));
    assert(elapsed_ms == 28u * BATCH_POLL_MS);
    printf("6-photo fixture: %u moves, %u directory listings, %u reads, %u bytes, %u ticks\n",
           nav_commands+focus_calls,list_calls,header_reads,header_bytes,elapsed_ms/BATCH_POLL_MS);
    panel=1;
    beat();
    panel=0;
    beat();
    assert(get_stage()==COMPLETE && grid_set()==29u);
    count=0;
    beat();
    assert(get_stage()==COMPLETE && grid_set()==29u);
    start(1,100);
    unsigned int eligible=0;
    for (unsigned i=0; i<100; ++i) {
        photos[i]=(Photo){.format=STILL_PAIR};
        if (i==3) photos[i].stars=3;
        else all_marked[eligible++]=(uint16_t)(i+1);
    }
    verify_result(all_marked,99,100);
    assert(list_calls==2 && elapsed_ms == 546u * BATCH_POLL_MS);
    printf("100-photo fixture: %u confirmed, %u directory listings, %u ticks\n",
           request_count,list_calls,elapsed_ms/BATCH_POLL_MS);

    start(3,3);
    read_delay_ms=NATIVE_RANGE_IO_TIMEOUT_MS;
    verify_result(small_forward,1,1);
    read_delay_ms=0;
    start(3,9);
    reject_focus=1;
    verify_result(small_forward,3,7);
    assert(focus_calls == 1 && nav_commands > 0 && list_calls == 2);
    start(3,9);
    wrong_focus=1;
    for (unsigned int i=0; i<16 && get_stage()!=STOPPED; ++i) beat();
    assert(get_stage()==STOPPED && plan.error==NATIVE_RANGE_ITEM_CHANGED && request_count==0);
    capacity = 4u;

    start(3,6);
    while (!request_count && (get_stage()==INSPECTING || get_stage()==APPLYING)) beat();
    assert(request_count==1 && pending_mark);
    substate=1;
    beat();
    assert(get_stage()==STOPPED && request_count==1 && locked_key(NULL,&select_key)==S5_KEY_CONSUME_ALL);
    while (pending_mark) beat();
    clock_ms += BATCH_GRACE_MS;
    assert(locked_key(NULL,&select_key)==S5_KEY_PASS);
    start(3,6);
    while (!request_count && (get_stage()==INSPECTING || get_stage()==APPLYING)) beat();
    assert(request_count==1 && pending_mark);
    set_enabled(NULL,0);
    beat();
    assert(get_stage()==STOPPED && locked_key(NULL,&select_key)==S5_KEY_CONSUME_ALL);
    while (pending_mark) beat();
    clock_ms += BATCH_GRACE_MS;
    beat();
    assert(request_count==1 && locked_key(NULL,&select_key)==S5_KEY_PASS && grid_set()==29u);
    puts("PASS: native batch control, same/cross-page in both directions, first 100, mixed media, protection, manual confirmation gate");
    return 0;
}
