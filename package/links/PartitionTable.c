// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Formats of the UEFI specification 2.10, sections 5.2.3 and 5.3
#include "links/PartitionTable.h"

enum {
    // Protective record in block 0
    RECORDS = 446, RECORD_BYTES = 16, RECORD_COUNT = 4, RECORD_TYPE = 4, RECORD_FIRST = 8, MARK = 510,
    PROTECTIVE = 0xee,
    // Header
    REVISION = 8, HEADER_BYTES = 12, HEADER_SUM = 16, RESERVED = 20, SELF = 24, OTHER = 32, FIRST = 40, LAST = 48,
    DISK = 56, LIST = 72, COUNT = 80, ENTRY_BYTES = 84, LIST_SUM = 88, LEAST_HEADER = 92,
    // Entry
    ID = 16, BEGIN = 32, END = 40, ATTRIBUTES = 48, NAME = 56, LEAST_ENTRY = 128,
    GUID = 16
};

// What one copy says about itself
struct Copy {
    uint64_t self, other, first, last, list;
    uint32_t count, entry_bytes, sum;
    uint8_t disk[GUID];
};

// Where the blocks come from
struct Source {
    MdrTableRead *read;
    void *context;
};

static uint64_t get_le(const uint8_t *p, unsigned bytes)
{
    uint64_t value = 0;
    while (bytes--) value = value << 8 | p[bytes];
    return value;
}

static bool is_zero(const uint8_t *p, uint32_t bytes)
{
    uint8_t any = 0;
    while (bytes--) any |= *p++;
    return !any;
}

static bool same(const uint8_t *a, const uint8_t *b, uint32_t bytes)
{
    uint8_t other = 0;
    while (bytes--) other |= *a++ ^ *b++;
    return !other;
}

// CRC-32 of IEEE 802.3. Start with ~0 and invert the result.
static uint32_t checksum(uint32_t sum, const uint8_t *p, uint32_t bytes)
{
    while (bytes--) {
        sum ^= *p++;
        for (unsigned i = 0; i < 8; ++i) sum = sum >> 1 ^ (sum & 1 ? 0xedb88320 : 0);
    }
    return sum;
}

static enum MdrTableFault check_protection(const uint8_t *block)
{
    unsigned reserved = 0;
    if (block[MARK] != 0x55 || block[MARK + 1] != 0xaa) return MDR_TABLE_PROTECTION;
    for (unsigned i = 0; i < RECORD_COUNT; ++i) {
        const uint8_t *record = block + RECORDS + i * RECORD_BYTES;
        if (is_zero(record, RECORD_BYTES)) continue;
        // Its length is not compared. It has 32 bits, and nothing here depends on it.
        if (record[RECORD_TYPE] != PROTECTIVE || get_le(record + RECORD_FIRST, 4) != 1) return MDR_TABLE_PROTECTION;
        ++reserved;
    }
    return reserved == 1 ? MDR_TABLE_OK : MDR_TABLE_PROTECTION;
}

// Check the header that was read from the block at. The page changes.
static enum MdrTableFault parse(uint8_t *h, const struct MdrStorageUnit *unit, uint64_t at, struct Copy *copy)
{
    static const uint8_t signature[REVISION] = {'E', 'F', 'I', ' ', 'P', 'A', 'R', 'T'};
    const uint32_t bytes = (uint32_t)get_le(h + HEADER_BYTES, 4), sum = (uint32_t)get_le(h + HEADER_SUM, 4);
    if (!same(h, signature, sizeof(signature)) || get_le(h + REVISION, 4) != 0x10000 || bytes < LEAST_HEADER ||
        bytes > unit->block_bytes) return MDR_TABLE_HEADER;
    for (unsigned i = 0; i < 4; ++i) h[HEADER_SUM + i] = 0;
    if (~checksum(~0u, h, bytes) != sum) return MDR_TABLE_CHECKSUM;
    *copy = (struct Copy){
        .self = get_le(h + SELF, 8), .other = get_le(h + OTHER, 8), .first = get_le(h + FIRST, 8),
        .last = get_le(h + LAST, 8), .list = get_le(h + LIST, 8), .count = (uint32_t)get_le(h + COUNT, 4),
        .entry_bytes = (uint32_t)get_le(h + ENTRY_BYTES, 4), .sum = (uint32_t)get_le(h + LIST_SUM, 4)};
    for (unsigned i = 0; i < GUID; ++i) copy->disk[i] = h[DISK + i];
    return copy->self != at || get_le(h + RESERVED, 4) || is_zero(copy->disk, GUID) || !copy->count ||
           copy->entry_bytes < LEAST_ENTRY || copy->entry_bytes > MDR_STORAGE_PAGE ||
           copy->entry_bytes & (copy->entry_bytes - 1) || copy->count > MDR_TABLE_BYTES / copy->entry_bytes
           ? MDR_TABLE_HEADER : MDR_TABLE_OK;
}

static uint64_t list_blocks(const struct Copy *copy, const struct MdrStorageUnit *unit)
{
    return (copy->count * copy->entry_bytes + unit->block_bytes - 1) / unit->block_bytes;
}

// header, entries, usable blocks, entries, header
static bool in_order(const struct Copy *copy, const struct MdrStorageUnit *unit, bool backup)
{
    const uint64_t end = unit->blocks - 1, blocks = list_blocks(copy, unit);
    if (copy->other != (backup ? 1 : end) || copy->first > copy->last || copy->last >= end) return false;
    const uint64_t from = backup ? copy->last + 1 : 2, to = backup ? end : copy->first;
    return copy->list >= from && copy->list <= to && blocks <= to - copy->list;
}

static enum MdrTableFault add(struct MdrPartitionTable *t, const uint8_t *e, uint32_t entry)
{
    if (is_zero(e, GUID)) return MDR_TABLE_OK;
    const uint64_t first = get_le(e + BEGIN, 8), last = get_le(e + END, 8);
    t->entry = entry;
    if (is_zero(e + ID, GUID) || first > last || first < t->first || last > t->last) return MDR_TABLE_ENTRY;
    for (uint32_t i = 0; i < t->count; ++i) {
        const struct MdrPartition *p = &t->list[i];
        if ((first < p->first + p->blocks && p->first <= last) || same(p->id, e + ID, GUID)) return MDR_TABLE_OVERLAP;
    }
    if (t->count == MDR_PARTITIONS) return MDR_TABLE_FULL;
    struct MdrPartition *p = &t->list[t->count++];
    for (unsigned i = 0; i < GUID; ++i) {
        p->type[i] = e[i];
        p->id[i] = e[ID + i];
    }
    p->first = first;
    p->blocks = last - first + 1;
    p->attributes = get_le(e + ATTRIBUTES, 8);
    p->entry = entry;
    for (unsigned i = 0; i < MDR_PARTITION_NAME; ++i) p->name[i] = (uint16_t)get_le(e + NAME + 2 * i, 2);
    return MDR_TABLE_OK;
}

// Go through the entries of a copy. They are collected only after both copies passed once, so a fault in an
// entry is what the table says and no damage.
static enum MdrTableFault walk(const struct Source *from, const struct Copy *copy, uint8_t *page, bool collect,
                               struct MdrPartitionTable *t)
{
    const struct MdrStorageUnit *unit = &t->unit;
    const uint32_t total = copy->count * copy->entry_bytes, most = MDR_STORAGE_PAGE / unit->block_bytes;
    uint32_t sum = ~0u;
    for (uint32_t done = 0; done < total; done += MDR_STORAGE_PAGE) {
        const uint32_t bytes = total - done < MDR_STORAGE_PAGE ? total - done : MDR_STORAGE_PAGE;
        const uint32_t blocks = (bytes + unit->block_bytes - 1) / unit->block_bytes;
        if (!from->read(from->context, copy->list + (uint64_t)(done / MDR_STORAGE_PAGE) * most, blocks, page))
            return MDR_TABLE_READ;
        sum = checksum(sum, page, bytes);
        for (uint32_t at = 0; collect && at < bytes; at += copy->entry_bytes) {
            const enum MdrTableFault fault = add(t, page + at, (done + at) / copy->entry_bytes);
            if (fault) return fault;
        }
    }
    return ~sum == copy->sum ? MDR_TABLE_OK : MDR_TABLE_CHECKSUM;
}

static enum MdrTableFault read_table(const struct Source *from, uint8_t *page, struct MdrPartitionTable *t)
{
    const struct MdrStorageUnit *unit = &t->unit;
    struct Copy copies[2];
    enum MdrTableFault fault;
    if (!from->read(from->context, 0, 1, page)) return MDR_TABLE_READ;
    if ((fault = check_protection(page))) return fault;
    for (unsigned i = 0; i < 2; ++i) {
        const uint64_t at = i ? unit->blocks - 1 : 1;
        t->backup = i;
        if (!from->read(from->context, at, 1, page)) return MDR_TABLE_READ;
        if ((fault = parse(page, unit, at, &copies[i]))) return fault;
        if (!in_order(&copies[i], unit, i)) return MDR_TABLE_LAYOUT;
        if ((fault = walk(from, &copies[i], page, false, t))) return fault;
    }
    const struct Copy *a = &copies[0], *b = &copies[1];
    if (a->first != b->first || a->last != b->last || a->count != b->count || a->entry_bytes != b->entry_bytes ||
        a->sum != b->sum || !same(a->disk, b->disk, GUID)) return MDR_TABLE_DIFFERS;
    t->backup = false;
    t->first = a->first;
    t->last = a->last;
    t->entries = a->count;
    for (unsigned i = 0; i < GUID; ++i) t->disk[i] = a->disk[i];
    return walk(from, a, page, true, t);
}

enum MdrTableFault mdr_table_read_from(MdrTableRead *read, void *context, const struct MdrStorageUnit *unit,
                                       uint8_t *page, struct MdrPartitionTable *t)
{
    if (!t) return MDR_TABLE_READ;
    t->count = t->entry = 0;
    t->backup = false;
    // Two headers, two lists of one block and one usable block need more, which in_order finds out.
    if (!read || !unit || !page || unit->blocks < 2) return MDR_TABLE_READ;
    t->unit = *unit;
    const struct Source from = {read, context};
    const enum MdrTableFault fault = read_table(&from, page, t);
    if (fault) t->count = 0;
    else t->entry = 0;
    return fault;
}

struct Unit {
    struct MdrStorageQueue *queue;
    const struct MdrStorageUnit *unit;
};

static bool read_unit(void *context, uint64_t first, uint32_t blocks, uint8_t *page)
{
    const struct Unit *u = context;
    return mdr_queue_read(u->queue, u->unit, first, blocks, page);
}

enum MdrTableFault mdr_table_read(struct MdrStorageQueue *q, const struct MdrStorageUnit *unit, uint8_t *page,
                                  struct MdrPartitionTable *t)
{
    struct Unit from = {q, unit};
    return mdr_table_read_from(q ? read_unit : NULL, &from, unit, page, t);
}

bool mdr_partition_named(const struct MdrPartition *p, const char *name)
{
    unsigned at = 0;
    while (at < MDR_PARTITION_NAME && name[at] && p->name[at] == (uint8_t)name[at]) ++at;
    return !name[at] && (at == MDR_PARTITION_NAME || !p->name[at]);
}

const struct MdrPartition *mdr_table_find(const struct MdrPartitionTable *t, const char *name)
{
    const struct MdrPartition *found = NULL;
    for (uint32_t i = 0; t && name && *name && i < t->count; ++i) {
        if (!mdr_partition_named(&t->list[i], name)) continue;
        if (found) return NULL;
        found = &t->list[i];
    }
    return found;
}
