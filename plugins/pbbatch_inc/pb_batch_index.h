#ifndef PB_BATCH_INDEX_H
#define PB_BATCH_INDEX_H

/* The index owns directory observations for one locked playback session.
 * Rating and file length are read from the open file at each submission. */
typedef struct {
    DcfDirectory match;
    uint8_t scanned;
    uint8_t unsafe;
} BatchDcfFolder;

typedef struct {
    DcfStill match;
    uint32_t mount;
    uint8_t folder;
    uint8_t wanted;
    uint8_t next;
} BatchDcfObject;

enum { BATCH_DCF_BUCKETS = 256 };
_Static_assert(RANGE_LIMIT <= UINT8_MAX, "folder indexes must fit in a byte");

static BatchDcfFolder batch_dcf_folders[RANGE_LIMIT];
static BatchDcfObject batch_dcf_objects[RANGE_LIMIT];
/* Zero ends a chain. Other values are one-based indexes into the review. */
static uint8_t batch_dcf_heads[BATCH_DCF_BUCKETS];
static const NativeRange *batch_dcf_plan;
static uint32_t batch_dcf_session, batch_dcf_count, batch_dcf_folder_count;
static uint8_t batch_dcf_card, batch_dcf_root_ok;

static uint32_t batch_index_bucket(uint8_t folder, uint32_t number) {
    return (folder * 31u + number) % BATCH_DCF_BUCKETS;
}

static void batch_index_reset(void) {
    batch_dcf_plan = 0;
    batch_dcf_count = 0;
    batch_dcf_folder_count = 0;
    batch_dcf_root_ok = 0;
}

static uint8_t batch_index_folder(uint16_t directory) {
    for (uint32_t i = 0; i < batch_dcf_folder_count; ++i) {
        BatchDcfFolder *folder = &batch_dcf_folders[i];
        if (folder->match.number == directory) return (uint8_t)i;
    }

    uint32_t index = batch_dcf_folder_count++;
    BatchDcfFolder *folder = &batch_dcf_folders[index];
    folder->match.number = directory;
    folder->match.matches = 0;
    folder->scanned = 0;
    folder->unsafe = 0;
    return (uint8_t)index;
}

static int batch_index_root_entry(const S5DirEntry *entry, void *unused) {
    (void)unused;
    uint32_t directory;
    if (!dcf_directory_number(entry,&directory)) return 1;

    for (uint32_t i = 0; i < batch_dcf_folder_count; ++i) {
        BatchDcfFolder *folder = &batch_dcf_folders[i];
        if (folder->unsafe || folder->match.number != directory) continue;
        if (entry->attr & (S5_DIR_ATTR_RDONLY | S5_DIR_ATTR_HIDDEN |
                           S5_DIR_ATTR_SYSTEM | S5_DIR_ATTR_VOLUME)) {
            folder->unsafe = 1;
        } else if (!find_dcf_dir(entry, &folder->match)) {
            folder->unsafe = 1;
        }
        break;
    }
    /* Continue walking after a bad folder so other targets can be verified. */
    return 1;
}

static int batch_index_file_entry(const S5DirEntry *entry, void *context) {
    uint32_t number;
    if (!dcf_file_number(entry,&number)) return 1;

    uint8_t folder = (uint8_t)((BatchDcfFolder *)context - batch_dcf_folders);
    uint32_t bucket = batch_index_bucket(folder,number);
    for (uint8_t entry_index = batch_dcf_heads[bucket]; entry_index;) {
        BatchDcfObject *object = &batch_dcf_objects[entry_index - 1u];
        if (object->folder == folder && object->match.number == number) {
            if (!object->match.ambiguous) (void)find_dcf_file(entry,&object->match);
            break;
        }
        entry_index = object->next;
    }
    /* An unsupported or duplicate file invalidates its object, not the folder. */
    return 1;
}

static void batch_index_link_candidates(void) {
    for (uint32_t i = 0; i < BATCH_DCF_BUCKETS; ++i) batch_dcf_heads[i] = 0;
    for (uint32_t i = 0; i < batch_dcf_count; ++i) {
        BatchDcfObject *object = &batch_dcf_objects[i];
        if (!object->wanted || object->match.ambiguous) continue;
        uint32_t bucket = batch_index_bucket(object->folder,object->match.number);
        object->next = batch_dcf_heads[bucket];
        batch_dcf_heads[bucket] = (uint8_t)(i + 1u);
    }
}

static void batch_index_start(const S5FsSvc *fs, const NativeRange *plan, uint8_t card) {
    batch_dcf_plan = plan;
    batch_dcf_session = plan->base.session;
    batch_dcf_card = card;
    batch_dcf_count = plan->range.count;
    for (uint32_t i = 0; i < batch_dcf_count; ++i) {
        NativeRangeItem item = plan->review[i];
        BatchDcfObject *object = &batch_dcf_objects[i];
        uint16_t directory = (uint16_t)(item.object_lo >> 16);
        uint16_t number = (uint16_t)item.object_lo;
        object->folder = RANGE_LIMIT;
        object->wanted = 0;
        if (directory < 100u || directory > 999u || !number || number > 9999u) continue;

        object->folder = batch_index_folder(directory);
        object->mount = item.object_hi;
        object->wanted = native_range_candidate(item);
        object->match.number = number;
        object->match.jpg.size = 0;
        object->match.raw.size = 0;
        object->match.ambiguous = 0;
        for (uint32_t j = 0; j < i; ++j) {
            BatchDcfObject *previous = &batch_dcf_objects[j];
            if (previous->folder == object->folder && previous->match.number == number) {
                previous->match.ambiguous = 1;
                object->match.ambiguous = 1;
            }
        }
    }
    batch_index_link_candidates();
    const char *root = card ? "B:\\DCIM" : "A:\\DCIM";
    batch_dcf_root_ok = fs->dir_list(root, batch_index_root_entry, 0) >= 0;
}

static StillFormat batch_proof(const S5FsSvc *fs, const S5HeapSvc *heap, const NativeRange *plan,
                               uint32_t index, uint8_t card, uint16_t directory, uint16_t file) {
    if (!plan || plan->phase != NATIVE_RANGE_SET_MARK || !plan->base.session ||
        card > 1u || plan->base.card != card || plan->range.count > RANGE_LIMIT ||
        index >= plan->range.count || !native_range_candidate(plan->review[index]) ||
        plan->review[index].object_lo != ((uint32_t)directory << 16 | file))
        return STILL_UNVERIFIED;
    if (!batch_dcf_plan) batch_index_start(fs, plan, card);
    if (batch_dcf_plan != plan || batch_dcf_session != plan->base.session ||
        batch_dcf_count != plan->range.count || batch_dcf_card != card || !batch_dcf_root_ok)
        return STILL_UNVERIFIED;

    BatchDcfObject *object = &batch_dcf_objects[index];
    if (!object->wanted || object->folder >= batch_dcf_folder_count ||
        object->match.number != file || object->match.ambiguous)
        return STILL_UNVERIFIED;
    BatchDcfFolder *folder = &batch_dcf_folders[object->folder];
    if (folder->unsafe || folder->match.matches != 1u || folder->match.number != directory ||
        object->mount != plan->review[index].object_hi)
        return STILL_UNVERIFIED;

    char path[40];
    char *end = path_add(path, card ? "B:\\DCIM\\" : "A:\\DCIM\\");
    end = path_add(end, folder->match.name);
    if (!folder->scanned) {
        folder->scanned = 1;
        if (fs->dir_list(path, batch_index_file_entry, folder) < 0) folder->unsafe = 1;
    }
    if (folder->unsafe) return STILL_UNVERIFIED;
    return prove_dcf_still(fs,heap,path,end,&object->match);
}

#endif
