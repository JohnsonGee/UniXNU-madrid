// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include "remote/SensorService.h"

// The names of the sensors in the order of enum MdrSensor
static const char *const types[MDR_SENSORS] = {"accel", "gyro", "ambient_light", "proximity",
                                                "ambient_light_back"};

bool mdr_sensors_open(struct MdrSensorService *s, const struct MdrSensorOwner *owner)
{
    if (!s || s->session || !owner || !owner->adsp || !owner->now_ms || !owner->present || !owner->take) return false;
    s->owner = *owner;
    for (unsigned i = 0; i < MDR_SENSORS; ++i) s->queues[i].count = 0;
    // The settings of the vendor name no default for the sensors at the back.
    return art_sensors_open(&s->sensors, types, MDR_SENSORS) &&
           art_sensors_any(&s->sensors, MDR_SENSOR_REAR_LIGHT);
}

static void send(struct MdrSensorService *s)
{
    const uint64_t now = s->owner.now_ms(s->owner.context);
    uint32_t bytes;
    while (s->session && (bytes = art_sensors_write(&s->sensors, now, s->message)) &&
           mdr_adsp_send(s->owner.adsp, s->owner.user, s->session, s->message, bytes) == ART_SENT)
        art_sensors_sent(&s->sensors, now);
}

// Tell the owner which sensors came or went. Reports of one that went are no longer true.
static void announce(struct MdrSensorService *s)
{
    for (unsigned i = 0; i < MDR_SENSORS; ++i) {
        const bool ready = s->sensors.sensors[i].ready;
        if (!ready) s->queues[i].count = 0;
        if (s->queues[i].present == ready) continue;
        s->queues[i].present = ready;
        s->owner.present(s->owner.context, (enum MdrSensor)i, ready);
    }
}

static void offer(struct MdrSensorService *s, unsigned sensor)
{
    const uint32_t count = s->queues[sensor].count;
    if (count && s->owner.take(s->owner.context, (enum MdrSensor)sensor, s->queues[sensor].reports, count))
        s->queues[sensor].count = 0;
}

// A message goes into the queue as a whole. If there is no room, the owner has not taken anything
// for a long time, and what is new counts more than all that waits.
static void keep(struct MdrSensorService *s, const struct ArtSensorItem *item)
{
    uint32_t *const count = &s->queues[item->sensor].count;
    if (item->count > MDR_SENSOR_QUEUE - *count) {
        s->lost += *count;
        *count = 0;
    }
    for (uint32_t i = 0; i < item->count; ++i)
        *count += mdr_sensor_report((enum MdrSensor)item->sensor, &s->samples[i], &s->queues[item->sensor].reports[*count]);
}

static void connected(void *context, uint32_t session)
{
    struct MdrSensorService *const s = context;
    s->session = session;
    if (session) art_sensors_connect(&s->sensors);
    else art_sensors_disconnect(&s->sensors);
    announce(s);
    send(s);
}

static void receive(void *context, uint32_t session, const void *message, uint32_t bytes)
{
    struct MdrSensorService *const s = context;
    struct ArtSensorItem item;
    (void)session;
    const enum ArtSensorEvent event = art_sensors_read(&s->sensors, s->owner.now_ms(s->owner.context), message, bytes,
                                                       s->samples, MDR_SENSOR_QUEUE, &item);
    if (event == ART_SENSOR_SAMPLES) keep(s, &item);
    if (event == ART_SENSOR_FULL) ++s->lost;
    announce(s);
    if (event == ART_SENSOR_SAMPLES) offer(s, item.sensor);
    send(s);
}

struct MdrAdspUser mdr_sensors_user(struct MdrSensorService *s, uint32_t port)
{
    return (struct MdrAdspUser){ART_SENSOR_SERVICE, 0, port, s, connected, receive};
}

bool mdr_sensors_set(struct MdrSensorService *s, enum MdrSensor sensor, uint32_t rate)
{
    if (!s || (unsigned)sensor >= MDR_SENSORS || !art_sensors_set(&s->sensors, sensor, rate)) return false;
    if (!rate) s->queues[sensor].count = 0;
    return true;
}

void mdr_sensors_run(struct MdrSensorService *s)
{
    if (!s || !s->owner.take) return;
    for (unsigned i = 0; i < MDR_SENSORS; ++i) offer(s, i);
    send(s);
}
