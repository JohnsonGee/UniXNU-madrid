// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// What Android's services do for the vendor's charging modules, and a guard
// between the modules and the hardware. It runs on the Linux runtime of
// package/charging/linux, in the kernel as well as in the emulator.
#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

enum mdr_charge_block {
    MDR_CHARGE_NOT_ALLOWED = 1 << 0,  // the host keeps the charge pump off
    MDR_CHARGE_NO_SHELL = 1 << 1,     // a board sensor does not answer
    MDR_CHARGE_NO_CONNECTOR = 1 << 2,
    MDR_CHARGE_TRIPPED = 1 << 3,      // the guard has stopped the pump
    MDR_CHARGE_WRONG_BATTERY = 1 << 4,
};

enum mdr_charge_trip {
    MDR_TRIP_NONE,
    MDR_TRIP_GAUGE,    // no answer
    MDR_TRIP_VOLTAGE,
    MDR_TRIP_CURRENT,
    MDR_TRIP_TEMPERATURE,
    MDR_TRIP_STOP,     // the pump could not be stopped at once
};

struct mdr_charge_state {
    bool bound;              // the modules run with the expected battery
    bool online;
    bool pumping;
    uint8_t blocked;         // enum mdr_charge_block
    uint8_t trip;            // the last enum mdr_charge_trip
    uint8_t thermal_step;    // of the current limit, 0 while cool
    uint8_t battery_level;   // of the battery's cooling device
    uint8_t percent;         // as Android shows it, more than 100 while unknown
    int shell_mc;            // hottest side of the phone
    int limit_ua;
    unsigned refused;        // writes that the guard did not pass on
    uint32_t refused_last;   // device << 24 | command or property
    bool charging, full;
};

// Start the services on a thread of the runtime, after linux_start. The charge
// pump stays off as long as it is not allowed.
bool mdr_charge_start(bool allow_pump);
void mdr_charge_allow_pump(bool allow);
// The screen limits the current further. Unknown counts as on.
void mdr_charge_screen(bool on);
void mdr_charge_read(struct mdr_charge_state *state);
// What the thread does once per second
void mdr_charge_tick(void);
// Stop the charge pump without the modules, before they are abandoned. False if it did
// not answer, which is also the case before they have used it.
bool mdr_charge_halt(void);

// Provided by the host: one transaction on the bus and one message. They take
// what the guard has passed.
int mdr_charge_i2c(uint32_t bus, uint8_t address, const uint8_t *out, unsigned out_bytes, uint8_t *in,
                        unsigned in_bytes);
int mdr_charge_glink(const void *message, size_t length);

#ifdef __cplusplus
}
#endif
