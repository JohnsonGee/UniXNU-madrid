// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Reads the sensors behind the ADSP that remote/AdspService.h keeps running and hands out their
// samples as HID reports. Nothing in the kernel uses this yet.
//
// The thread that calls mdr_adsp_run makes all calls and gets all calls back. A function that is
// called back may use mdr_sensors_set.
#pragma once
#include "remote/AdspService.h"
#include "remote/SensorReports.h"

#ifdef __cplusplus
extern "C" {
#endif

enum { MDR_SENSOR_QUEUE = 128 };  // reports of one sensor that wait for the owner

struct MdrSensorOwner {
    struct MdrAdspService *adsp;
    uint32_t user;  // place in the users of the ADSP
    uint64_t (*now_ms)(void *context);
    // A sensor is there, or no longer. Its HID device may stay while it is away, as after a crash of
    // the ADSP, but its last report says nothing any more. What was turned on starts again by itself.
    void (*present)(void *context, enum MdrSensor sensor, bool present);
    // Take all reports, in the order of their time, or return false and take none. Then they come
    // again with the next run, and later ones behind them.
    bool (*take)(void *context, enum MdrSensor sensor, const struct MdrSensorReport *reports, uint32_t count);
    void *context;
};

// Start with zeroed storage and never move it. Only lost is for the owner, for a log.
struct MdrSensorService {
    uint32_t lost;  // reports that were not taken in time, and messages with too many of them

    // Private
    struct MdrSensorOwner owner;
    struct ArtSensors sensors;
    uint32_t session;
    struct {
        struct MdrSensorReport reports[MDR_SENSOR_QUEUE];
        uint32_t count;
        bool present;
    } queues[MDR_SENSORS];
    struct ArtSample samples[MDR_SENSOR_QUEUE];
    uint8_t message[ART_SENSOR_MESSAGE];
};

// Before mdr_adsp_open. The user belongs into struct MdrAdspOwner at the place that owner names.
bool mdr_sensors_open(struct MdrSensorService *service, const struct MdrSensorOwner *owner);
struct MdrAdspUser mdr_sensors_user(struct MdrSensorService *service, uint32_t port);

// Turn a sensor on with a rate in thousandths of a hertz, or off with 0. Light and proximity only
// tell changes and need any rate but 0. This works at any time, also while the ADSP is off. After a
// sensor was turned off, take gets nothing more of it.
bool mdr_sensors_set(struct MdrSensorService *service, enum MdrSensor sensor, uint32_t rate);

// After each mdr_adsp_run: send what is due and offer the reports that were not taken.
void mdr_sensors_run(struct MdrSensorService *service);

#ifdef __cplusplus
}
#endif
