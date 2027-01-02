// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Formats of JESD220 (UFS), JESD223 (UFSHCI) and SPC/SBC
#include "links/StorageQueue.h"

enum {
    TAG = 0,
    // Types of the packets. An answer adds ANSWER to the type of its request.
    PING = 0x00, COMMAND = 0x01, QUERY = 0x16, ANSWER = 0x20,
    HEADER = 32,                       // bytes of a request or an answer without data
    SENSE = HEADER + 2, SENSE_BYTES = 18,
    PENDING = 15,                      // status that the controller replaces
    READS = 0x40, WRITES = 0x20,       // flags of a command that returns or takes data
    FROM_DEVICE = 0x04, TO_DEVICE = 0x02,
    SHORTER = 0x20, LONGER = 0x40,     // flags of an answer whose data had another size
    CHECK_CONDITION = 2, NOT_READY = 2, UNIT_ATTENTION = 6, WAS_RESET = 0x29,
    SET_FLAG = 6, READ_FLAG = 5, DEVICE_INIT = 1,
    DEVICE_UNIT = 0xd0,                // well known unit that stands for the whole device
    TEST_UNIT_READY = 0x00, START_STOP = 0x1b, SERVICE_IN = 0x9e, READ_CAPACITY = 0x10,
    READ_10 = 0x28, WRITE_10 = 0x2a, SYNCHRONIZE_10 = 0x35,    // the forms that Linux uses for these devices
    DURABLE = 0x08,                    // not only in the cache
    ACTIVE = 0x10, POWERED_DOWN = 0x30,
    CAPACITY_BYTES = 32,
    ATTENTIONS = 4,                    // a unit can have several things to tell
    UNITS = 32,
    INIT_MS = 2000, READY_MS = 1000, PAUSE_MS = 5
};

static void put_le(uint8_t *p, uint64_t value, unsigned bytes)
{
    for (unsigned i = 0; i < bytes; ++i) p[i] = (uint8_t)(value >> 8 * i);
}

static void put_be(uint8_t *p, uint64_t value, unsigned bytes)
{
    for (unsigned i = 0; i < bytes; ++i) p[i] = (uint8_t)(value >> 8 * (bytes - 1 - i));
}

static uint64_t get_be(const uint8_t *p, unsigned bytes)
{
    uint64_t value = 0;
    for (unsigned i = 0; i < bytes; ++i) value = value << 8 | p[i];
    return value;
}

// Clear the packets and return the one to fill in.
static uint8_t *packet(struct MdrStorageQueue *q, uint8_t type)
{
    uint8_t *command = q->descriptors + MDR_QUEUE_COMMAND;
    for (unsigned i = 0; i < MDR_QUEUE_SEGMENTS + 16 - MDR_QUEUE_COMMAND; ++i) command[i] = 0;
    command[0] = type;
    command[3] = TAG;
    return command;
}

// Run the packet and return the answer to it, or NULL.
static const uint8_t *exchange(struct MdrStorageQueue *q, uint32_t bytes, uint8_t direction)
{
    uint8_t *slot = q->descriptors + 32 * TAG, *segment = q->descriptors + MDR_QUEUE_SEGMENTS;
    const uint8_t *command = q->descriptors + MDR_QUEUE_COMMAND, *answer = q->descriptors + MDR_QUEUE_RESPONSE;
    for (unsigned i = 0; i < 32; ++i) slot[i] = 0;
    slot[3] = 0x11 | (bytes ? direction : 0);  // storage command with an interrupt
    slot[8] = PENDING;
    put_le(slot + 16, q->descriptors_iova + MDR_QUEUE_COMMAND, 8);
    // Sizes and offsets in words, seen from the command
    put_le(slot + 24, (MDR_QUEUE_SEGMENTS - MDR_QUEUE_RESPONSE) / 4, 2);
    put_le(slot + 26, (MDR_QUEUE_RESPONSE - MDR_QUEUE_COMMAND) / 4, 2);
    put_le(slot + 30, (MDR_QUEUE_SEGMENTS - MDR_QUEUE_COMMAND) / 4, 2);
    if (bytes) {
        slot[28] = 1;
        put_le(segment, q->data_iova, 8);
        put_le(segment + 12, bytes - 1, 4);
    }
    if (!q->submit(q->context, q->generation, TAG, bytes) || slot[8] || answer[0] != (command[0] | ANSWER) ||
        answer[3] != TAG) return NULL;
    return answer;
}

enum Outcome { FAILED, REFUSED, DONE };  // REFUSED: the device gave a reason

static enum Outcome command_once(struct MdrStorageQueue *q, uint8_t unit, const uint8_t cdb[16], uint32_t bytes,
                                 uint8_t direction)
{
    uint8_t *command = packet(q, COMMAND);
    command[1] = !bytes ? 0 : direction == TO_DEVICE ? WRITES : READS;
    command[2] = unit;
    put_be(command + 12, bytes, 4);
    for (unsigned i = 0; i < 16; ++i) command[16 + i] = cdb[i];
    q->sense = (struct MdrStorageSense){0};
    const uint8_t *answer = exchange(q, bytes, direction);
    if (!answer || answer[2] != unit) return FAILED;
    q->sense.status = answer[7];
    if (answer[7] == CHECK_CONDITION && get_be(answer + HEADER, 2) >= SENSE_BYTES && (answer[SENSE] & 0x7e) == 0x70) {
        q->sense.key = answer[SENSE + 2] & 15;
        q->sense.code = answer[SENSE + 12];
        q->sense.qualifier = answer[SENSE + 13];
        return REFUSED;
    }
    // A short read would leave old data in the page, and a short write in the media.
    return answer[6] || answer[7] || answer[1] & (SHORTER | LONGER) || get_be(answer + 12, 4) ? FAILED : DONE;
}

// Each unit reports a reset or a change of power once instead of running the next command.
static enum Outcome run(struct MdrStorageQueue *q, uint8_t unit, const uint8_t cdb[16], uint32_t bytes,
                        uint8_t direction)
{
    enum Outcome outcome = REFUSED;
    for (unsigned i = 0; i < ATTENTIONS && outcome == REFUSED; ++i) {
        outcome = command_once(q, unit, cdb, bytes, direction);
        if (outcome == REFUSED && q->sense.key != UNIT_ATTENTION) break;
        if (outcome == REFUSED && q->sense.code == WAS_RESET && q->cached) {
            q->generation = 0;         // the cache is gone, and whoever wrote to it has to start from the media
            return FAILED;
        }
    }
    return outcome;
}

static bool run_when_ready(struct MdrStorageQueue *q, uint8_t unit, const uint8_t cdb[16])
{
    for (unsigned waited = 0;; waited += PAUSE_MS) {
        const enum Outcome outcome = run(q, unit, cdb, 0, 0);
        if (outcome != REFUSED || q->sense.key != NOT_READY || waited >= READY_MS) return outcome == DONE;
        q->sleep_ms(q->context, PAUSE_MS);
    }
}

static const uint8_t *flag(struct MdrStorageQueue *q, uint8_t operation)
{
    uint8_t *command = packet(q, QUERY);
    command[5] = operation == SET_FLAG ? 0x81 : 0x01;
    command[12] = operation;
    command[13] = DEVICE_INIT;
    const uint8_t *answer = exchange(q, 0, 0);
    return answer && !answer[6] && answer[12] == operation && answer[13] == DEVICE_INIT ? answer : NULL;
}

// The device clears the flag when it is done.
static bool initialize(struct MdrStorageQueue *q)
{
    packet(q, PING);
    if (!exchange(q, 0, 0) || !flag(q, SET_FLAG)) return false;
    for (unsigned waited = 0; waited <= INIT_MS; waited += PAUSE_MS) {
        const uint8_t *answer = flag(q, READ_FLAG);
        if (!answer) return false;
        if (!answer[23]) return true;
        q->sleep_ms(q->context, PAUSE_MS);
    }
    return false;
}

static bool usable(const struct MdrStorageQueue *q)
{
    return q && q->generation && q->submit && q->sleep_ms && q->descriptors && q->data;
}

static bool change_power(struct MdrStorageQueue *q, uint8_t condition)
{
    const uint8_t cdb[16] = {START_STOP, [4] = condition};
    return run_when_ready(q, DEVICE_UNIT, cdb);
}

bool mdr_queue_start(struct MdrStorageQueue *q, bool cold)
{
    const uint8_t ready[16] = {TEST_UNIT_READY};
    return usable(q) && (!cold || initialize(q)) && change_power(q, ACTIVE) && run_when_ready(q, 0, ready);
}

bool mdr_queue_power_down(struct MdrStorageQueue *q) { return usable(q) && change_power(q, POWERED_DOWN); }

bool mdr_queue_unit(struct MdrStorageQueue *q, unsigned number, struct MdrStorageUnit *unit)
{
    if (!usable(q) || number >= UNITS || !unit) return false;
    const uint8_t cdb[16] = {SERVICE_IN, READ_CAPACITY, [13] = CAPACITY_BYTES};
    if (run(q, (uint8_t)number, cdb, CAPACITY_BYTES, FROM_DEVICE) != DONE) return false;
    const uint64_t last = get_be(q->data, 8), block = get_be(q->data + 8, 4);
    if (last > INT64_MAX || block < 512 || block > MDR_STORAGE_PAGE || block & (block - 1)) return false;
    *unit = (struct MdrStorageUnit){q->generation, last + 1, (uint32_t)block, (uint8_t)number};
    return true;
}

// The bytes of a range that one request can move, or 0
static uint32_t size(const struct MdrStorageQueue *q, const struct MdrStorageUnit *unit, uint64_t first,
                     uint32_t blocks)
{
    return usable(q) && unit && unit->generation == q->generation && blocks && first < unit->blocks &&
           blocks <= unit->blocks - first && first + blocks - 1 <= UINT32_MAX &&
           blocks <= MDR_STORAGE_PAGE / unit->block_bytes ? blocks * unit->block_bytes : 0;
}

static bool move(struct MdrStorageQueue *q, const struct MdrStorageUnit *unit, uint64_t first, uint32_t blocks,
                 uint32_t bytes, uint8_t direction, bool durable)
{
    uint8_t cdb[16] = {direction == TO_DEVICE ? WRITE_10 : READ_10, durable ? DURABLE : 0};
    put_be(cdb + 2, first, 4);
    put_be(cdb + 7, blocks, 2);
    return run(q, unit->number, cdb, bytes, direction) == DONE;
}

bool mdr_queue_read(struct MdrStorageQueue *q, const struct MdrStorageUnit *unit, uint64_t first, uint32_t blocks,
                    void *out)
{
    const uint32_t bytes = size(q, unit, first, blocks);
    if (!out || !bytes || !move(q, unit, first, blocks, bytes, FROM_DEVICE, false)) return false;
    for (uint32_t i = 0; i < bytes; ++i) ((uint8_t *)out)[i] = q->data[i];
    return true;
}

bool mdr_queue_write(struct MdrStorageQueue *q, const struct MdrStorageUnit *unit, uint64_t first, uint32_t blocks,
                     const void *data, bool durable)
{
    const uint32_t bytes = size(q, unit, first, blocks);
    if (!data || !bytes || !q->writable) return false;
    for (uint32_t i = 0; i < bytes; ++i) q->data[i] = ((const uint8_t *)data)[i];
    const bool done = move(q, unit, first, blocks, bytes, TO_DEVICE, durable);
    if (!done || !durable) q->cached |= 1u << unit->number;   // it may have arrived without an answer
    return done;
}

bool mdr_queue_flush(struct MdrStorageQueue *q, const struct MdrStorageUnit *unit)
{
    const uint8_t all[16] = {SYNCHRONIZE_10};
    if (!usable(q) || !unit || unit->generation != q->generation || !q->writable ||
        run(q, unit->number, all, 0, 0) != DONE) return false;
    q->cached &= ~(1u << unit->number);
    return true;
}
