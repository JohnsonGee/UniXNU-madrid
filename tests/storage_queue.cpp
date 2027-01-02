// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// links/StorageQueue.c against a model of a UFS device that checks every byte of a request
#include "links/StorageQueue.h"

extern "C" void *memset(void *to, int value, size_t n) {
    for (size_t i = 0; i < n; ++i) static_cast<volatile unsigned char *>(to)[i] = static_cast<unsigned char>(value);
    return to;
}
extern "C" void *memcpy(void *to, const void *from, size_t n) {
    for (size_t i = 0; i < n; ++i)
        static_cast<volatile unsigned char *>(to)[i] = static_cast<const unsigned char *>(from)[i];
    return to;
}
#define EXPECT(x) do { if (!(x)) return __LINE__; } while (0)
#define RULE(x) do { if (!(x) && !s.broken) s.broken = __LINE__; } while (0)

enum : uint64_t { LIST = 0x1234560000, DATA = 0x9876540000 };
enum { CHECK = 2, UNITS = 32 };

// What the device does with one answer
enum Damage { NONE, NO_ANSWER, CONTROLLER_ERROR, WRONG_TYPE, WRONG_TAG, WRONG_UNIT, BUSY, TARGET_FAILURE, SHORT, FLAGGED,
              SENSELESS, DAMAGES };

struct Model {
    int broken;
    unsigned requests, at;      // requests so far, and the one to damage
    Damage damage;
    bool wrong;                 // the damage makes the answer useless
    uint32_t slept;
    bool initialized, answered;
    unsigned starting, waking;  // polls that it needs
    uint8_t power;
    unsigned attentions[UNITS + 1];
    uint8_t key, code;          // answer of every command if not zero
    uint64_t last;
    uint32_t block;
    unsigned written, flushed;  // blocks and commands
    uint8_t urgency;            // that the last write should have
};
static Model s;
static uint8_t list[MDR_STORAGE_PAGE], data[MDR_STORAGE_PAGE], out[MDR_STORAGE_PAGE];
static MdrStorageQueue queue;

static uint64_t le(const uint8_t *p, unsigned n) { return n ? p[0] | le(p + 1, n - 1) << 8 : 0; }
static uint64_t be(const uint8_t *p, unsigned n) { return n ? be(p, n - 1) << 8 | p[n - 1] : 0; }
static bool zero(const uint8_t *p, unsigned from, unsigned to) {
    for (; from < to; ++from) if (p[from]) return false;
    return true;
}
static uint8_t content(uint64_t block, unsigned i) { return uint8_t(block * 31 + i * 7 + (i >> 8)); }

// What the test writes, which is not what the device has
static uint8_t change(uint64_t block, unsigned i) { return uint8_t(~content(block, i)); }

static unsigned command(const uint8_t *cmd, uint32_t bytes) {
    const uint8_t *cdb = cmd + 16;
    const unsigned unit = cmd[2] == 0xd0 ? UNITS : cmd[2];
    RULE(unit <= UNITS && be(cmd + 12, 4) == bytes && zero(cmd, 4, 12));
    RULE(cmd[1] == (!bytes ? 0 : cdb[0] == 0x2a ? 0x20 : 0x40));
    if (s.attentions[unit]) { --s.attentions[unit]; return 0x62900; }
    if (s.key) return s.key << 16 | s.code << 8;
    if (cdb[0] == 0x1b) {
        RULE(unit == UNITS && !bytes && zero(cdb, 1, 4) && zero(cdb, 5, 16) && (cdb[4] == 0x10 || cdb[4] == 0x30));
        if (!s.initialized) return 0x20401;
        s.power = cdb[4];
        return 0;
    }
    RULE(unit < UNITS);
    if (s.power != 0x10 || !s.initialized) return 0x20402;
    if (s.waking) { --s.waking; return 0x20401; }
    if (!cdb[0]) { RULE(!bytes && zero(cdb, 0, 16)); return 0; }
    if (cdb[0] == 0x9e) {
        RULE(cdb[1] == 0x10 && bytes == 32 && be(cdb + 10, 4) == 32 && zero(cdb, 2, 10) && zero(cdb, 14, 16));
        for (unsigned i = 0; i < 32; ++i) data[i] = i < 8 ? uint8_t(s.last >> (56 - 8*i))
                                                          : i < 12 ? uint8_t(s.block >> (88 - 8*i)) : 0;
        return 0;
    }
    if (cdb[0] == 0x35) { RULE(!bytes && zero(cdb, 1, 16)); ++s.flushed; return 0; }
    const uint64_t first = be(cdb + 2, 4), blocks = be(cdb + 7, 2);
    const bool write = cdb[0] == 0x2a;
    RULE((write || cdb[0] == 0x28) && cdb[1] == (write ? s.urgency : 0) && !cdb[6] && zero(cdb, 9, 16) && blocks &&
         bytes == blocks * s.block);
    if (first > s.last || blocks > s.last - first + 1) return 0x52100;
    for (uint32_t i = 0; i < bytes; ++i)
        if (write) RULE(data[i] == change(first + i / s.block, i % s.block));
        else data[i] = content(first + i / s.block, i % s.block);
    if (write) s.written += unsigned(blocks);
    return 0;
}

static bool submit(void *context, uint64_t generation, unsigned tag, uint32_t bytes) {
    const Damage damage = s.requests++ == s.at ? s.damage : NONE;
    RULE(context == &s && generation == queue.generation && tag < 32 && bytes <= MDR_STORAGE_PAGE && !(bytes & 3));
    uint8_t *slot = list + 32 * tag;
    RULE(slot[3] == (!bytes ? 0x11 : list[le(slot + 16, 8) - LIST + 1] & 0x20 ? 0x13 : 0x15) && le(slot + 8, 4) == 15 && zero(slot, 0, 3) && zero(slot, 4, 8));
    const uint64_t at = le(slot + 16, 8) - LIST, reply = at + 4 * le(slot + 26, 2), table = at + 4 * le(slot + 30, 2);
    RULE(at >= 1024 && !(at & 127) && reply >= at + 32 && !(reply & 7) && !(table & 7));
    RULE(reply + 4 * le(slot + 24, 2) <= table && table + 16 <= MDR_STORAGE_PAGE && le(slot + 24, 2) * 4 >= 52);
    RULE(le(slot + 28, 2) == (bytes ? 1 : 0));
    if (bytes) RULE(le(list + table, 8) == DATA && !le(list + table + 8, 4) && le(list + table + 12, 4) == bytes - 1);
    const uint8_t *cmd = list + at;
    uint8_t *answer = list + reply;
    const bool pinged = !cmd[0], ordered = cmd[0] == 1;
    if (damage && damage <= WRONG_TAG) s.wrong = true;
    if (s.broken || damage == NO_ANSWER) return false;
    RULE(zero(answer, 0, 64));
    answer[0] = uint8_t(cmd[0] | 0x20);
    answer[2] = cmd[2];
    answer[3] = cmd[3];
    slot[8] = 0;
    unsigned sense = 0;
    if (cmd[0] == 0x16) {
        RULE(s.answered && !cmd[2] && cmd[13] == 1 && !cmd[14] && !cmd[15] && !bytes);
        RULE((cmd[12] == 6 && cmd[5] == 0x81) || (cmd[12] == 5 && cmd[5] == 1));
        answer[12] = cmd[12];
        answer[13] = cmd[13];
        if (cmd[12] == 6) s.initialized = !s.starting;
        else if (s.starting) { answer[23] = 1; s.initialized = !--s.starting; }
    } else if (cmd[0] == 1) {
        sense = command(cmd, bytes);
    } else {
        RULE(!cmd[0] && zero(cmd, 4, 32) && !cmd[1] && !cmd[2] && !bytes);
        s.answered = true;
    }
    if (sense) {
        answer[7] = CHECK;
        answer[11] = 20;
        answer[33] = 18;
        answer[34] = 0x70;
        answer[36] = uint8_t(sense >> 16);
        answer[46] = uint8_t(sense >> 8);
        answer[47] = uint8_t(sense);
    }
    // An answer with a reason for a refusal has no data to miss. The command just runs again.
    if (damage == TARGET_FAILURE) s.wrong = !pinged && !sense;
    if (damage == SHORT || damage == FLAGGED) s.wrong = ordered && !sense;
    if (damage == WRONG_UNIT || damage == BUSY || damage == SENSELESS) s.wrong = ordered;
    if (damage == CONTROLLER_ERROR) slot[8] = 7;
    if (damage == WRONG_TYPE) answer[0] ^= 1;
    if (damage == WRONG_TAG) answer[3] ^= 1;
    if (damage == WRONG_UNIT) answer[2] ^= 1;
    if (damage == BUSY) answer[7] = 8;
    if (damage == TARGET_FAILURE) answer[6] = 1;
    if (damage == SHORT) answer[15] = 4;
    if (damage == FLAGGED) answer[1] |= 0x20;
    if (damage == SENSELESS) { answer[7] = CHECK; answer[33] = 0; }
    return true;
}
static void sleep_ms(void *context, uint32_t ms) {
    RULE(context == &s && ms && ms <= 20);
    s.slept += ms;
}

static void prepare() {
    s = {};
    s.at = ~0u;
    s.initialized = true;
    s.last = 1000;
    s.block = 4096;
    for (uint8_t &byte : list) byte = 0xa5;
    for (uint8_t &byte : data) byte = 0xa5;
    queue = {3, LIST, DATA, list, data, submit, sleep_ms, &s, false, false, {}};
}
static bool writes(const MdrStorageUnit &unit, uint64_t first, uint32_t blocks, bool durable = false) {
    for (uint32_t i = 0; i < MDR_STORAGE_PAGE; ++i)
        out[i] = change(first + i / unit.block_bytes, i % unit.block_bytes);
    s.urgency = durable ? 8 : 0;
    const unsigned before = s.written;
    const bool ok = mdr_queue_write(&queue, &unit, first, blocks, out, durable);
    if (ok) RULE(s.written == before + blocks);
    return ok;
}
static bool reads(const MdrStorageUnit &unit, uint64_t first, uint32_t blocks) {
    for (uint8_t &byte : out) byte = 0x5a;
    const bool ok = mdr_queue_read(&queue, &unit, first, blocks, out);
    const uint32_t bytes = ok ? blocks * unit.block_bytes : 0;
    for (uint32_t i = 0; i < MDR_STORAGE_PAGE; ++i)
        RULE(out[i] == (i < bytes ? content(first + i / unit.block_bytes, i % unit.block_bytes) : 0x5a));
    return ok;
}

static int healthy() {
    prepare();
    EXPECT(mdr_queue_start(&queue, false) && s.requests == 2 && s.power == 0x10 && !s.slept);
    EXPECT(mdr_queue_start(&queue, false) && s.requests == 4);
    static const unsigned numbers[] = {0, 4, 31};
    for (const unsigned number : numbers) {
        MdrStorageUnit unit = {};
        EXPECT(mdr_queue_unit(&queue, number, &unit) && unit.blocks == 1001 && unit.block_bytes == 4096);
        EXPECT(unit.number == number && unit.generation == 3);
        EXPECT(reads(unit, 0, 1) && reads(unit, 997, 4) && reads(unit, 1000, 1));
        const unsigned before = s.requests;
        EXPECT(!reads(unit, 1001, 1) && !reads(unit, 998, 4) && !reads(unit, 0, 5) && !reads(unit, 0, 0) &&
               !reads(unit, ~0ull, 1) && !reads(unit, 0, ~0u) && !mdr_queue_read(&queue, &unit, 0, 1, nullptr));
        ++queue.generation;     // another start
        EXPECT(!reads(unit, 0, 1) && s.requests == before);
        --queue.generation;
    }
    EXPECT(mdr_queue_power_down(&queue) && s.power == 0x30 && !s.broken);
    // Every size that a device may have
    for (uint32_t block = 256; block <= 32768; block *= 2) {
        prepare();
        s.power = 0x10;
        s.block = block;
        s.last = ~0u;
        MdrStorageUnit unit = {};
        EXPECT(mdr_queue_unit(&queue, 0, &unit) == (block >= 512 && block <= MDR_STORAGE_PAGE) && !s.broken);
        if (unit.block_bytes) EXPECT(reads(unit, s.last, 1) && reads(unit, 5, MDR_STORAGE_PAGE / block) && !s.broken);
    }
    // The commands have no room for the number of a block behind the first 2^32.
    prepare();
    s.power = 0x10;
    s.last = 1ull << 32;
    MdrStorageUnit large = {};
    EXPECT(mdr_queue_unit(&queue, 0, &large) && reads(large, s.last - 4, 4));
    EXPECT(!reads(large, s.last, 1) && !reads(large, s.last - 1, 2) && !s.broken);
    static const uint64_t ends[] = {~0ull, 1ull << 63};
    for (const uint64_t last : ends) {
        prepare();
        s.power = 0x10;
        s.last = last;
        MdrStorageUnit unit = {};
        EXPECT(!mdr_queue_unit(&queue, 0, &unit) && !unit.generation && !s.broken);
    }
    prepare();
    s.power = 0x10;
    s.block = 4097;
    MdrStorageUnit unit = {};
    EXPECT(!mdr_queue_unit(&queue, 0, &unit) && !mdr_queue_unit(&queue, 32, &unit) &&
           !mdr_queue_unit(&queue, 0, nullptr));
    return s.broken;
}

static int writing() {
    prepare();
    s.power = 0x10;
    MdrStorageUnit unit = {};
    EXPECT(mdr_queue_unit(&queue, 4, &unit));
    // Nothing leaves for the device unless the owner of the queue allows it.
    EXPECT(!writes(unit, 0, 1) && !writes(unit, 0, 1, true) && !mdr_queue_flush(&queue, &unit) && s.requests == 1);
    queue.writable = true;
    EXPECT(writes(unit, 0, 1) && queue.cached && writes(unit, 997, 4) && writes(unit, 1000, 1) && s.written == 6);
    EXPECT(writes(unit, 3, 2, true) && queue.cached && mdr_queue_flush(&queue, &unit) && !queue.cached);
    EXPECT(writes(unit, 3, 2, true) && !queue.cached && s.flushed == 1);
    const unsigned before = s.requests;
    EXPECT(!writes(unit, 1001, 1) && !writes(unit, 998, 4) && !writes(unit, 0, 5) && !writes(unit, 0, 0) &&
           !writes(unit, ~0ull, 1) && !mdr_queue_write(&queue, &unit, 0, 1, nullptr, false) &&
           !mdr_queue_write(&queue, nullptr, 0, 1, out, false) && !mdr_queue_flush(&queue, nullptr));
    ++queue.generation;
    EXPECT(!writes(unit, 0, 1) && !mdr_queue_flush(&queue, &unit) && s.requests == before);
    --queue.generation;
    // A reset without anything in the cache loses nothing.
    s.attentions[4] = 1;
    EXPECT(writes(unit, 0, 1) && queue.cached == 1u << 4 && !s.broken);
    // A flush is for one unit.
    MdrStorageUnit other = {};
    EXPECT(mdr_queue_unit(&queue, 31, &other) && mdr_queue_flush(&queue, &other) && queue.cached == 1u << 4);
    // With something in the cache nobody may go on as if it was written, whatever the next request is.
    for (unsigned request = 0; request < 3; ++request) {
        prepare();
        s.power = 0x10;
        queue.writable = true;
        EXPECT(mdr_queue_unit(&queue, 4, &unit) && writes(unit, 0, 1));
        s.attentions[4] = 1;
        EXPECT(!(request == 0 ? writes(unit, 1, 1) : request == 1 ? mdr_queue_flush(&queue, &unit) : reads(unit, 1, 1)));
        EXPECT(!queue.generation && !s.flushed && !reads(unit, 0, 1) && s.requests == 3 && !s.broken);
    }
    // A write that failed may have arrived. The next flush that works covers it.
    prepare();
    s.power = 0x10;
    queue.writable = true;
    EXPECT(mdr_queue_unit(&queue, 4, &unit));
    s.key = 3;
    EXPECT(!writes(unit, 0, 1, true) && queue.cached && !mdr_queue_flush(&queue, &unit) && queue.cached);
    s.key = 0;
    EXPECT(mdr_queue_flush(&queue, &unit) && !queue.cached);
    return s.broken;
}

static int slow() {
    // A device that was reset
    prepare();
    s.initialized = false;
    s.starting = 20;
    s.waking = 9;
    for (unsigned &count : s.attentions) count = 2;
    EXPECT(mdr_queue_start(&queue, true) && s.initialized && s.slept > 100 && s.slept < 200 && !s.broken);
    prepare();
    s.initialized = false;
    s.starting = ~0u;
    EXPECT(!mdr_queue_start(&queue, true) && s.slept >= 2000 && s.slept < 2100 && !s.broken);
    prepare();
    s.waking = ~0u;
    EXPECT(!mdr_queue_start(&queue, false) && s.slept >= 1000 && s.slept < 1100 && !s.broken);
    EXPECT(queue.sense.status == CHECK && queue.sense.key == 2 && queue.sense.code == 4 && queue.sense.qualifier == 1);
    // A unit that never stops telling something new
    prepare();
    s.attentions[0] = ~0u;
    EXPECT(!mdr_queue_start(&queue, false) && s.requests < 10 && !s.slept && queue.sense.key == 6 && !s.broken);
    // Medium errors are not worth a wait.
    prepare();
    s.power = 0x10;
    MdrStorageUnit unit = {};
    EXPECT(mdr_queue_unit(&queue, 0, &unit));
    s.key = 3;
    s.code = 0x11;
    EXPECT(!reads(unit, 0, 1) && s.requests == 2 && !s.slept && queue.sense.key == 3 && queue.sense.code == 0x11);
    s.key = 0;
    EXPECT(reads(unit, 0, 1) && !queue.sense.status && !s.broken);
    return 0;
}

static int closed() {
    for (unsigned i = 0; i < 5; ++i) {
        prepare();
        if (i == 0) queue.generation = 0;
        if (i == 1) queue.submit = nullptr;
        if (i == 2) queue.sleep_ms = nullptr;
        if (i == 3) queue.descriptors = nullptr;
        if (i == 4) queue.data = nullptr;
        MdrStorageUnit unit = {0, 10, 4096, 0};
        EXPECT(!mdr_queue_start(&queue, true) && !mdr_queue_power_down(&queue) && !mdr_queue_unit(&queue, 0, &unit) &&
               !reads(unit, 0, 1) && !s.requests && !s.broken);
    }
    return mdr_queue_start(nullptr, false) || mdr_queue_read(&queue, nullptr, 0, 1, out) ? __LINE__ : 0;
}

static unsigned runs, failures;
// Damage each answer of a start and a read in every way. Nothing wrong may pass as data.
static int damaged() {
    for (unsigned damage = NO_ANSWER; damage < DAMAGES; ++damage)
        for (unsigned at = 0;; ++at) {
            prepare();
            s.initialized = false;
            s.starting = 3;
            s.attentions[0] = s.attentions[UNITS] = 1;
            s.damage = Damage(damage);
            s.at = at;
            MdrStorageUnit unit = {};
            const bool started = mdr_queue_start(&queue, true);
            const bool sized = started && mdr_queue_unit(&queue, 0, &unit);
            const bool read = sized && reads(unit, 7, 2);
            queue.writable = true;
            const bool stored = read && writes(unit, 9, 3) && mdr_queue_flush(&queue, &unit);
            EXPECT(!s.broken && stored == !s.wrong && stored == (s.flushed && !queue.cached));
            if (s.requests <= at) break;
            ++runs;
            failures += !stored;
        }
    return 0;
}

// Zero or the line of the first failed check. The counts cover the damaged answers.
extern "C" int mdr_power_test(unsigned counts[2]) {
    int (*const parts[])() = {healthy, writing, slow, closed, damaged};
    for (auto part : parts)
        if (const int line = part()) return line;
    counts[0] = runs;
    counts[1] = failures;
    return 0;
}

#ifndef _WIN32
#include <stdio.h>
int main() {
    unsigned counts[2] = {};
    const int line = mdr_power_test(counts);
    printf("%d %d %u %u\n", line, s.broken, counts[0], counts[1]);
    return line != 0;
}
#endif
