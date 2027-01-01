// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Lets the storage tests play the device. It answers the requests of links/StorageQueue.c from a
// function of the test. tests/storage_queue.cpp checks the requests themselves.
#include "links/StorageQueue.h"

#if defined(_WIN32) && !defined(TEST_PROGRAM)
void *memset(void *to, int value, size_t n)
{
    for (volatile uint8_t *p = to; n--;) *p++ = (uint8_t)value;
    return to;
}
void *memcpy(void *to, const void *from, size_t n)
{
    volatile uint8_t *p = to;
    for (const uint8_t *q = from; n--;) *p++ = *q++;
    return to;
}
#endif

// Blocks that the unit has, and the blocks of a read at out. The device refuses to measure a unit with zero
// blocks and gives the sense key and code in block_bytes as the reason. It does not answer for one with ~0.
typedef uint64_t Blocks(unsigned unit, uint32_t *block_bytes);
typedef bool Read(unsigned unit, uint64_t first, uint32_t blocks, uint8_t *out);

static Blocks *measure;
static Read *fetch;
static uint8_t descriptors[MDR_STORAGE_PAGE], data[MDR_STORAGE_PAGE];
static struct MdrStorageQueue queue;
static bool running;                      // the queue takes one request at a time

static uint64_t get_be(const uint8_t *p, unsigned bytes)
{
    uint64_t value = 0;
    while (bytes--) value = value << 8 | *p++;
    return value;
}

static void put_be(uint8_t *p, uint64_t value, unsigned bytes)
{
    while (bytes--) {
        p[bytes] = (uint8_t)value;
        value >>= 8;
    }
}

static bool submit(void *context, uint64_t generation, unsigned tag, uint32_t bytes)
{
    (void)context;
    const uint8_t *command = descriptors + MDR_QUEUE_COMMAND, *cdb = command + 16;
    uint8_t *answer = descriptors + MDR_QUEUE_RESPONSE;
    const unsigned unit = command[2];
    if (generation != queue.generation || running) return false;
    running = true;
    uint32_t block_bytes = 0;
    const uint64_t blocks = cdb[0] == 0x9e ? measure(unit, &block_bytes) : 1;
    const bool answers = cdb[0] == 0x9e ? blocks != UINT64_MAX : cdb[0] == 0x88 &&
                         fetch(unit, get_be(cdb + 2, 8), (uint32_t)get_be(cdb + 10, 4), data);
    running = false;
    if (!answers) return false;
    if (!blocks) {
        answer[7] = 2;
        answer[33] = 18;
        answer[34] = 0x70;
        answer[36] = (uint8_t)(block_bytes >> 8);
        answer[46] = (uint8_t)block_bytes;
    } else if (cdb[0] == 0x9e) {
        put_be(data, blocks - 1, 8);
        put_be(data + 8, block_bytes, 4);
    }
    (void)bytes;
    descriptors[32 * tag + 8] = 0;
    answer[0] = command[0] | 0x20;
    answer[2] = command[2];
    answer[3] = command[3];
    return true;
}

static void sleep_ms(void *context, uint32_t ms) { (void)context, (void)ms; }

// A new generation, as after each start of the link
struct MdrStorageQueue *test_storage(Blocks *blocks, Read *read)
{
    measure = blocks;
    fetch = read;
    queue = (struct MdrStorageQueue){
        .generation = queue.generation + 1, .descriptors_iova = 0x10000, .data_iova = 0x20000,
        .descriptors = descriptors, .data = data, .submit = submit, .sleep_ms = sleep_ms};
    return &queue;
}
