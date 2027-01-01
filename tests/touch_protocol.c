// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Lets tests/test_touch_protocol.py play the controller. It replaces the driver of the serial
// engine with a function of the test.
#include "touch/TouchStream.h"

#ifdef _WIN32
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

static int (*exchange)(const uint8_t *out, uint8_t *in, size_t bytes);

void test_exchange(int (*function)(const uint8_t *out, uint8_t *in, size_t bytes)) { exchange = function; }
size_t test_stream_bytes(void) { return sizeof(struct MdrTouchStream); }

int geni_spi_transfer(struct geni_spi *spi, const uint8_t *out, uint8_t *in, size_t bytes, int keep)
{
    return spi && !keep ? exchange(out, in, bytes) : -1;
}
