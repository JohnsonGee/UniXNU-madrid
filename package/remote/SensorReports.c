// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include "remote/SensorReports.h"

// A reader may multiply two ranges and still has to stay below 2^63.
enum { LARGEST = 1000000000 };
#define LE32(v) (uint8_t)(v), (uint8_t)((uint32_t)(v) >> 8), (uint8_t)((uint32_t)(v) >> 16), (uint8_t)((uint32_t)(v) >> 24)

// Without a unit the default of each usage holds: G, degrees per second and lux.
#define START(usage, id) 0x05, 0x20, 0x09, usage, 0xa1, 0x01, 0x85, (id) + 1
#define THREE_AXES(first, exponent) \
    0x0a, first, 0x04, 0x0a, (first) + 1, 0x04, 0x0a, (first) + 2, 0x04, \
    0x17, LE32(-LARGEST), 0x27, LE32(LARGEST), 0x55, exponent, 0x75, 32, 0x95, 3, 0x81, 0x02, 0xc0

static const uint8_t accelerometer[] = {
    START(0x73, MDR_SENSOR_ACCELEROMETER), THREE_AXES(0x53, 0x0a)  // 10^-6 G
};
static const uint8_t gyroscope[] = {
    START(0x76, MDR_SENSOR_GYROSCOPE), THREE_AXES(0x57, 0x0b)      // 10^-5 degrees per second
};
// Illuminance in 10^-3 lux
#define ONE_LIGHT(id) \
    START(0x41, id), 0x0a, 0xd1, 0x04, 0x15, 0, 0x27, LE32(LARGEST), 0x55, 0x0d, 0x75, 32, 0x95, 1, 0x81, 0x02, 0xc0
static const uint8_t light[] = {ONE_LIGHT(MDR_SENSOR_LIGHT)};
static const uint8_t rear_light[] = {ONE_LIGHT(MDR_SENSOR_REAR_LIGHT)};
static const uint8_t proximity[] = {
    START(0x12, MDR_SENSOR_PROXIMITY), 0x0a, 0xb1, 0x04,           // Human Presence
    0x15, 0, 0x25, 1, 0x55, 0, 0x75, 1, 0x95, 1, 0x81, 0x02, 0x75, 7, 0x81, 0x03, 0xc0
};
static const struct { const uint8_t *data; size_t bytes; } parts[MDR_SENSORS] = {
    {accelerometer, sizeof(accelerometer)}, {gyroscope, sizeof(gyroscope)},
    {light, sizeof(light)}, {proximity, sizeof(proximity)}, {rear_light, sizeof(rear_light)}
};

size_t mdr_sensor_descriptor(uint32_t sensors, uint8_t *out, size_t capacity)
{
    if (sensors >> MDR_SENSORS) return 0;
    size_t length = 0;
    for (unsigned i = 0; i < MDR_SENSORS; ++i) if (sensors >> i & 1) length += parts[i].bytes;
    if (!out) return length;
    if (capacity < length) return 0;
    for (unsigned i = 0; i < MDR_SENSORS; ++i) {
        if (!(sensors >> i & 1)) continue;
        __builtin_memcpy(out, parts[i].data, parts[i].bytes);
        out += parts[i].bytes;
    }
    return length;
}

static int64_t limit(int64_t value, int64_t low, int64_t high)
{
    return value < low ? low : value > high ? high : value;
}

// value*multiplier/divisor to the nearest whole number. A million of any unit is out of range in
// any case, and up to there the product fits.
static uint32_t scale(int64_t value, int64_t multiplier, int64_t divisor)
{
    const int64_t product = limit(value, -INT64_C(1000000000000), INT64_C(1000000000000))*multiplier;
    return (uint32_t)limit((product + (product < 0 ? -divisor : divisor)/2)/divisor, -LARGEST, LARGEST);
}

bool mdr_sensor_report(enum MdrSensor sensor, const struct ArtSample *sample, struct MdrSensorReport *report)
{
    if ((unsigned)sensor >= MDR_SENSORS || !sample || !report ||
        sample->quality < (sensor == MDR_SENSOR_PROXIMITY ? 3u : 1u)) return false;
    const bool turns = sensor == MDR_SENSOR_GYROSCOPE;
    const uint32_t count = turns || sensor == MDR_SENSOR_ACCELEROMETER ? 3 : 1;
    if (sample->count < count) return false;
    report->ticks = sample->ticks;
    report->bytes = 1;
    report->data[0] = (uint8_t)(sensor + 1);
    if (sensor == MDR_SENSOR_PROXIMITY) {
        report->data[report->bytes++] = sample->values[0] != 0;
        return true;
    }
    for (unsigned i = 0; i < count; ++i) {
        const int64_t value = sample->values[i];
        // The ADSP follows Android, where a phone on its back measures 9.8 m/s^2 upwards. HID and
        // iOS call that -1 G. Both turn the same way.
        const uint32_t scaled = count == 1 ? scale(value < 0 ? 0 : value, 1, 1000)
                                : turns    ? scale(value, 5729578, 1000000)
                                           : scale(value, -100000, 980665);
        const uint8_t bytes[] = {LE32(scaled)};
        for (unsigned k = 0; k < sizeof(bytes); ++k) report->data[report->bytes++] = bytes[k];
    }
    return true;
}
