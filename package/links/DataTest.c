// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include "links/DataTest.h"

enum { TOUCHED = 4, SIZE = 8, PLACE = 9 };   // blocks that a round writes again, and what else is drawn for a round

// A number that looks random and depends on everything that says where it belongs (splitmix64)
static uint64_t draw(unsigned kind, uint32_t round, uint32_t index)
{
    uint64_t x = ((uint64_t)round << 32 | index) + (kind + 1) * 0x9e3779b97f4a7c15;
    x = (x ^ x >> 30) * 0xbf58476d1ce4e5b9;
    x = (x ^ x >> 27) * 0x94d049bb133111eb;
    return x ^ x >> 31;
}

// What a round writes at a place of a file, which is a multiple of 8
static void contents(unsigned kind, uint32_t round, uint64_t at, uint8_t *data, uint32_t bytes)
{
    uint64_t word = 0;
    for (uint32_t i = 0; i < bytes; ++i) {
        if (i % 8 == 0) word = draw(kind, round, (uint32_t)((at + i) / 8));
        data[i] = (uint8_t)(word >> i % 8 * 8);
    }
}

static uint32_t length(uint32_t round) { return 1 + draw(SIZE, round, 0) % MDR_DATA_LARGEST; }

static uint32_t place(uint32_t round, unsigned index) { return draw(PLACE, round, index) % MDR_DATA_COUNT; }

static uint32_t least(uint32_t a, uint32_t b) { return a < b ? a : b; }

static int put(const struct MdrDataFiles *f, enum MdrDataKind kind, uint32_t number, uint32_t round, uint64_t at,
               uint32_t bytes)
{
    for (uint32_t part; bytes; at += part, bytes -= part) {
        part = least(bytes, MDR_DATA_BUFFER);
        contents(kind, round, at, f->buffer, part);
        const int error = f->write(f->context, kind, number, at, f->buffer, part);
        if (error) return error;
    }
    return 0;
}

// How many of the bytes are those of the round
static uint32_t same(const uint8_t *data, unsigned kind, uint32_t round, uint64_t at, uint32_t bytes)
{
    uint64_t word = 0;
    for (uint32_t i = 0; i < bytes; ++i) {
        if (i % 8 == 0) word = draw(kind, round, (uint32_t)((at + i) / 8));
        if (data[i] != (uint8_t)(word >> i % 8 * 8)) return i;
    }
    return bytes;
}

static bool damaged(struct MdrDataFault *fault, enum MdrDataKind kind, uint32_t number, uint64_t offset, int error)
{
    *fault = (struct MdrDataFault){kind, number, offset, error};
    return false;
}

static bool compare(const struct MdrDataFiles *f, enum MdrDataKind kind, uint32_t number, uint32_t round, uint64_t at,
                    uint32_t bytes, struct MdrDataFault *fault)
{
    for (uint32_t part; bytes; at += part, bytes -= part) {
        part = least(bytes, MDR_DATA_BUFFER);
        const int error = f->read(f->context, kind, number, at, f->buffer, part);
        if (error) return damaged(fault, kind, number, at, error);
        const uint32_t good = same(f->buffer, kind, round, at, part);
        if (good != part) return damaged(fault, kind, number, at + good, 0);
    }
    return true;
}

static bool touches(uint32_t round, uint32_t page)
{
    for (unsigned i = 0; i < TOUCHED; ++i)
        if (place(round, i) == page) return true;
    return false;
}

int mdr_data_prepare(const struct MdrDataFiles *f)
{
    int error = f->resize(f->context, MDR_DATA_LOG, 0, 0);
    for (uint32_t i = 0; !error && i < MDR_DATA_COUNT; ++i)
        error = put(f, MDR_DATA_PAGES, 0, 0, (uint64_t)i * MDR_DATA_PAGE, MDR_DATA_PAGE);
    if (!error) error = f->sync(f->context, MDR_DATA_LOG, 0);
    if (!error) error = f->sync(f->context, MDR_DATA_PAGES, 0);
    return error ? error : f->mark(f->context, 0);
}

int mdr_data_round(const struct MdrDataFiles *f, uint32_t round)
{
    int error = put(f, MDR_DATA_LOG, 0, round, (uint64_t)(round - 1) * MDR_DATA_RECORD, MDR_DATA_RECORD);
    if (!error) error = put(f, MDR_DATA_NEW, round, round, 0, length(round));
    if (!error && round > MDR_DATA_KEPT) error = f->resize(f->context, MDR_DATA_NEW, round - MDR_DATA_KEPT, 0);
    for (unsigned i = 0; !error && i < TOUCHED; ++i)
        error = put(f, MDR_DATA_PAGES, 0, round, (uint64_t)place(round, i) * MDR_DATA_PAGE, MDR_DATA_PAGE);
    if (!error) error = f->sync(f->context, MDR_DATA_LOG, 0);
    if (!error) error = f->sync(f->context, MDR_DATA_NEW, round);
    if (!error) error = f->sync(f->context, MDR_DATA_PAGES, 0);
    return error ? error : f->mark(f->context, round);
}

bool mdr_data_check(const struct MdrDataFiles *f, uint32_t mark, struct MdrDataFault *fault)
{
    struct MdrDataFault other;
    uint64_t bytes = 0;
    int error = f->size(f->context, MDR_DATA_LOG, 0, &bytes);
    if (error || bytes < (uint64_t)mark * MDR_DATA_RECORD) return damaged(fault, MDR_DATA_LOG, 0, bytes, error);
    for (uint32_t round = 1; round <= mark; ++round)
        if (!compare(f, MDR_DATA_LOG, 0, round, (uint64_t)(round - 1) * MDR_DATA_RECORD, MDR_DATA_RECORD, fault))
            return false;
    // The next round may have emptied the oldest of the files that are kept.
    for (uint32_t round = mark + 2 > MDR_DATA_KEPT ? mark + 2 - MDR_DATA_KEPT : 1; round <= mark; ++round) {
        bytes = 0;
        error = f->size(f->context, MDR_DATA_NEW, round, &bytes);
        if (error || bytes != length(round)) return damaged(fault, MDR_DATA_NEW, round, bytes, error);
        if (!compare(f, MDR_DATA_NEW, round, round, 0, length(round), fault)) return false;
    }
    for (uint32_t page = 0; page < MDR_DATA_COUNT; ++page) {
        const uint64_t at = (uint64_t)page * MDR_DATA_PAGE;
        uint32_t last = mark;
        while (last && !touches(last, page)) --last;
        if (!compare(f, MDR_DATA_PAGES, 0, last, at, MDR_DATA_PAGE, fault) &&
            (fault->error || !touches(mark + 1, page) ||
             !compare(f, MDR_DATA_PAGES, 0, mark + 1, at, MDR_DATA_PAGE, &other))) return false;
    }
    return true;
}

int mdr_data_fill(const struct MdrDataFiles *f, uint64_t *bytes)
{
    contents(MDR_DATA_FILL, 0, 0, f->buffer, MDR_DATA_BUFFER);
    for (*bytes = 0;; *bytes += MDR_DATA_BUFFER) {
        const int error = f->write(f->context, MDR_DATA_FILL, 0, *bytes, f->buffer, MDR_DATA_BUFFER);
        if (error) return error;
    }
}

int mdr_data_release(const struct MdrDataFiles *f)
{
    const int error = f->resize(f->context, MDR_DATA_FILL, 0, 0);
    return error ? error : f->sync(f->context, MDR_DATA_FILL, 0);
}
