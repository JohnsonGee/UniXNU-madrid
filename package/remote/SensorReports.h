// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Turns samples of ArtSensor into HID reports on the sensor page of the USB HID Usage Tables,
// in their default units and without a driver for one certain chip.
#pragma once
#include <stddef.h>
#include "ArtSensor/Sensor.h"

#ifdef __cplusplus
extern "C" {
#endif

// The number of a sensor is also its place in struct ArtSensors. Its report ID is one higher.
enum MdrSensor {
    MDR_SENSOR_ACCELEROMETER,
    MDR_SENSOR_GYROSCOPE,
    MDR_SENSOR_LIGHT,
    MDR_SENSOR_PROXIMITY,
    MDR_SENSOR_REAR_LIGHT,  // beside the rear screen
    MDR_SENSORS
};

enum { MDR_SENSOR_REPORT = 13 };  // longest report with its ID

struct MdrSensorReport {
    uint64_t ticks;  // when it was measured, of the counter with ART_SENSOR_HERTZ
    uint32_t bytes;
    uint8_t data[MDR_SENSOR_REPORT];
};

// The descriptor of one HID device with all sensors whose bits are set. Returns its length, or 0 if it
// does not fit or a bit is unknown. Without out it only returns the length.
size_t mdr_sensor_descriptor(uint32_t sensors, uint8_t *out, size_t capacity);

// False if the sample is not valid or has too few values. Too large values become the largest one.
// Proximity needs the best quality, as with the vendor.
bool mdr_sensor_report(enum MdrSensor sensor, const struct ArtSample *sample, struct MdrSensorReport *report);

#ifdef __cplusplus
}
#endif
