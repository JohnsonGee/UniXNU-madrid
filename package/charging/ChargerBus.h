// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// The bus, pins and temperature sensors that charging uses, and the fuel gauge on that
// bus. Nothing here decides how the battery is charged, see charging/ChargePolicy.h.
#pragma once
#include "ArtLinks/I2c.h"
#include "power/PowerState.h"

#ifdef __cplusplus
extern "C" {
#endif

struct MdrChargerOwner {
    // Call the function while nobody else uses the power state. False if there is none.
    bool (*run)(void (*function)(void *context, struct MdrPower *power), void *context);
    void (*sleep_ms)(unsigned ms);
    struct ArtIo engine;  // the serial engine of the bus, which only charging uses
};

// Start with zeroed storage and do not move it. The owner serializes all calls.
struct MdrCharger {
    enum ArtI2cStatus engine;  // outcome of the last start, for diagnostics

    // Private
    struct MdrChargerOwner owner;
    struct ArtI2c i2c;
    uint8_t level;
    bool ready, burn_switch;
};

struct MdrGauge {
    int percent, millivolts, milliamps;  // the current is positive while the battery charges
    int remaining, full;                 // mAh
    int decicelsius, cycles;
};

// Power the bus and connect its pins. It stays on until the next boot. Repeat it after
// false. No register is accessed without a power state.
bool mdr_charger_on(struct MdrCharger *charger, const struct MdrChargerOwner *owner);

// Write, then read after a repeated START. This and the next calls return zero or a
// negative Linux error.
int mdr_charger_i2c(struct MdrCharger *charger, uint8_t address, const uint8_t *out, unsigned out_bytes,
                       uint8_t *in, unsigned in_bytes);

// Ask the gauge for everything at once. Values that no battery of this phone can have
// are an error.
int mdr_charger_gauge(struct MdrCharger *charger, struct MdrGauge *gauge);

// The controller is the phandle in the device tree of OS4.0.37.0.XEOCNXM. Input returns
// the level, the other requests drive it. Other pins are refused.
enum MdrChargerPin { MDR_PIN_INPUT, MDR_PIN_LOW, MDR_PIN_HIGH };
int mdr_charger_pin(struct MdrCharger *charger, uint32_t controller, unsigned pin, enum MdrChargerPin request);

// Watch the interrupt of the charge pump. fired tells whether it came since the last call.
int mdr_charger_watch(struct MdrCharger *charger, uint32_t controller, unsigned pin);
bool mdr_charger_fired(struct MdrCharger *charger);

// A temperature in the unit that Android's policy takes for mC. It takes some ms.
int mdr_charger_temperature(struct MdrCharger *charger, const char *zone, int *value);

#ifdef __cplusplus
}
#endif
