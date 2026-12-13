#ifndef PB_IMAGE_PROOF_H
#define PB_IMAGE_PROOF_H

#include "rating.h"

#define HEADER_LIMIT (128u * 1024u)
#define BLOCKED_ATTR (S5_DIR_ATTR_RDONLY | S5_DIR_ATTR_HIDDEN | S5_DIR_ATTR_SYSTEM | \
                      S5_DIR_ATTR_VOLUME | S5_DIR_ATTR_DIR)

typedef struct {
    uint32_t number;
    uint32_t matches;
    char name[9];
} DcfDirectory;

typedef struct {
    uint64_t size;
    char name[13];
} DcfFile;

typedef struct {
    uint32_t number;
    DcfFile jpg;
    DcfFile raw;
    int ambiguous;
} DcfStill;

typedef enum {
    STILL_UNVERIFIED = 0,
    STILL_JPG = 1,
    STILL_RAW = 2,
    STILL_PAIR = STILL_JPG | STILL_RAW
} StillFormat;

static int dcf_name_char(char c) {
    return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ||
           (c >= '0' && c <= '9') || c == '_';
}
static int dcf_number(const char *s, unsigned length, uint32_t *number) {
    uint32_t value = 0;
    for (unsigned i = 0; i < length; ++i) {
        if (s[i] < '0' || s[i] > '9') return 0;
        value = value * 10u + (uint32_t)(s[i] - '0');
    }
    *number = value;
    return 1;
}
static char upper(char c) {
    return c >= 'a' && c <= 'z' ? (char)(c - ('a' - 'A')) : c;
}
static int dcf_directory_number(const S5DirEntry *entry, uint32_t *number) {
    if (!(entry->attr & S5_DIR_ATTR_DIR) || !dcf_number(entry->name,3u,number)) return 0;
    for (unsigned i = 3; i < 8; ++i)
        if (!dcf_name_char(entry->name[i])) return 0;
    return entry->name[8] == 0;
}
static int find_dcf_dir(const S5DirEntry *entry, void *context) {
    DcfDirectory *match = context;
    uint32_t number;
    if ((entry->attr & (S5_DIR_ATTR_VOLUME | S5_DIR_ATTR_SYSTEM)) ||
        !dcf_directory_number(entry,&number) || number != match->number) return 1;
    if (++match->matches != 1u) return 0;
    for (unsigned i = 0; i < 9; ++i) match->name[i] = entry->name[i];
    return 1;
}
static int dcf_file_number(const S5DirEntry *entry, uint32_t *number) {
    for (unsigned i = 0; i < 4; ++i)
        if (!dcf_name_char(entry->name[i])) return 0;
    return dcf_number(entry->name + 4,4u,number) && entry->name[8] == '.';
}
static int find_dcf_file(const S5DirEntry *entry, void *context) {
    DcfStill *match = context;
    uint32_t number;
    if (!dcf_file_number(entry,&number) || number != match->number) return 1;
    DcfFile *file = 0;
    const char *ext = entry->name + 9;
    if (upper(ext[0]) == 'J' && upper(ext[1]) == 'P' && upper(ext[2]) == 'G' && !ext[3])
        file = &match->jpg;
    else if (upper(ext[0]) == 'R' && upper(ext[1]) == 'W' && ext[2] == '2' && !ext[3])
        file = &match->raw;
    if (!file || file->size || (entry->attr & BLOCKED_ATTR) || entry->size < 4u ||
        entry->size > 0xffffffffu) {
        /* A third member, a duplicate type, or an unreadable member blocks the object. */
        match->ambiguous = 1;
        return 0;
    }
    for (unsigned i = 0; i < sizeof(file->name); ++i) file->name[i] = entry->name[i];
    file->size = entry->size;
    return 1;
}

static int same_dcf_stem(const DcfFile *a, const DcfFile *b) {
    for (unsigned i = 0; i < 8u; ++i)
        if (upper(a->name[i]) != upper(b->name[i])) return 0;
    return 1;
}

static char *path_add(char *out, const char *s) {
    while (*s) *out++ = *s++;
    *out = 0;
    return out;
}
static int file_has_zero_rating(const S5FsSvc *fs, const S5HeapSvc *heap, char *path,
                               char *end, const DcfFile *file, int is_raw) {
    path_add(end, file->name);
    if (fs->validate_83(path) != 0) return 0;

    uint32_t length = file->size < HEADER_LIMIT ? (uint32_t)file->size : HEADER_LIMIT;
    uint8_t *data = heap->alloc(length, 64u);
    if (!data) return 0;
    uint32_t fd;
    int ok = 0;
    if (fs->open(path, S5_FOPEN_READ, &fd) == 0) {
        uint64_t size = 0;
        /* An RW2 needs its complete IFD and XMP packet, a JPEG the marker
         * stream through SOS. Extend the prefix when either is inconclusive. */
        uint32_t prefix = is_raw ? 8192u : 65536u;
        if (prefix > length) prefix = length;
        if (fs->size64(fd, &size) == 0 && size == file->size && fs->read(fd,data,prefix) == prefix) {
            ok = is_raw ? rw2_is_unrated(data,prefix) : jpeg_is_unrated(data,prefix);
            uint32_t rest = length - prefix;
            if (!ok && rest && fs->read(fd,data + prefix,rest) == rest)
                ok = is_raw ? rw2_is_unrated(data,length) : jpeg_is_unrated(data,length);
        }
        fs->close(fd);
    }
    heap->free(data);
    return ok;
}

static StillFormat prove_dcf_still(const S5FsSvc *fs, const S5HeapSvc *heap,
                                   char *path, char *end, const DcfStill *pic) {
    if (pic->ambiguous || (pic->jpg.size && pic->raw.size && !same_dcf_stem(&pic->jpg,&pic->raw)))
        return STILL_UNVERIFIED;
    end = path_add(end, "\\");
    StillFormat format = STILL_UNVERIFIED;
    if (pic->jpg.size) {
        if (!file_has_zero_rating(fs, heap, path, end, &pic->jpg, 0)) return STILL_UNVERIFIED;
        format |= STILL_JPG;
    }
    if (pic->raw.size) {
        if (!file_has_zero_rating(fs, heap, path, end, &pic->raw, 1)) return STILL_UNVERIFIED;
        format |= STILL_RAW;
    }
    return format;
}

static inline StillFormat check_unrated_still(const S5FsSvc *fs, const S5HeapSvc *heap,
                                       uint8_t card, uint16_t directory, uint16_t file) {
    if (card > 1u || directory < 100u || directory > 999u || !file || file > 9999u)
        return STILL_UNVERIFIED;
    char path[40];
    DcfDirectory dir;
    dir.number = directory;
    dir.matches = 0;
    DcfStill pic;
    pic.number = file;
    pic.jpg.size = 0;
    pic.raw.size = 0;
    pic.ambiguous = 0;
    char *end = path_add(path, card ? "B:\\DCIM" : "A:\\DCIM");
    if (fs->dir_list(path, find_dcf_dir, &dir) < 0 || dir.matches != 1u) return STILL_UNVERIFIED;
    end = path_add(path_add(end, "\\"), dir.name);
    if (fs->dir_list(path, find_dcf_file, &pic) < 0) return STILL_UNVERIFIED;
    return prove_dcf_still(fs,heap,path,end,&pic);
}
#endif
