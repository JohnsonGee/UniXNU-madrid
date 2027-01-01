// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// What the Linux runtime needs from its host, and what the host may ask of it.
// One lock guards the runtime and every module. A thread that runs module code
// holds it and gives it up only in linux_port_wait, so module code is never
// preempted by other module code.
#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define LINUX_PORT_FOREVER UINT64_MAX

// Nanoseconds since boot, and since 1970
uint64_t linux_port_time(void);
uint64_t linux_port_clock(void);
// Zeroed memory, aligned to 16 bytes, or NULL
void *linux_port_alloc(size_t size);
void linux_port_free(void *memory, size_t size);
// The new thread takes the lock, calls linux_thread with these values and ends.
// Modules do not sign their function pointers, so the host cannot call them.
bool linux_port_thread(void (*function)(void *), void *context);
// A value that is unique to the running thread and not 0
uintptr_t linux_port_self(void);
// Give up the lock until somebody wakes the channel or the deadline passes.
// False means that the deadline passed first.
bool linux_port_wait(const void *channel, uint64_t deadline);
void linux_port_wake(const void *channel);
// Spin without giving up the lock.
void linux_port_delay(uint64_t nanoseconds);
void linux_port_log(const char *text, size_t length);
// A module has detected a corrupt state. Never returns.
__attribute__((noreturn)) void linux_port_stop(const char *reason);

// Write, then read after a repeated START. The bus is its register address.
// 0 or a negative Linux error.
int linux_port_i2c(uint32_t bus, uint8_t address, const uint8_t *out, unsigned out_bytes, uint8_t *in,
                   unsigned in_bytes);
// One message to the charging firmware. 0 or a negative Linux error.
int linux_port_glink(const void *message, size_t length);
// The controller is the phandle of the device tree. Input returns the level.
enum linux_port_gpio { LINUX_GPIO_INPUT, LINUX_GPIO_LOW, LINUX_GPIO_HIGH };
int linux_port_gpio(uint32_t controller, unsigned pin, enum linux_port_gpio request);
// Ask for linux_irq after every edge of this pin.
bool linux_port_irq(uint32_t controller, unsigned pin, void *cookie);
// Processed value of an ADC channel of a device. 0 or a negative Linux error.
int linux_port_adc(const char *device, const char *channel, int *value);
// A power supply has new values. Called with the lock held.
void linux_port_changed(const char *supply);

// The host calls everything below with the lock held.

// Modules are in place, see charging/linux/LinuxSpace.S.
bool linux_installed(void);
// Load them. The children of I2C controllers in their device tree become devices.
bool linux_start(void);
void linux_thread(void (*function)(void *), void *context);
// Bind the drivers that are still waiting for a device or a dependency. Returns
// the number of devices that are bound.
unsigned linux_probe(void);
void linux_glink_state(bool up);
void linux_glink_receive(const void *message, size_t length);
void linux_irq(void *cookie);
// Attributes that the vendor exports for its services, such as "charger" and
// "thermal_level". Return the length or a negative Linux error.
int linux_attribute_read(const char *device, const char *name, char *page, size_t size);
int linux_attribute_write(const char *device, const char *name, const char *text);
// Properties by their Linux number. 0 or a negative Linux error.
int linux_supply_get(const char *supply, int property, int *value);
int linux_supply_set(const char *supply, int property, int value);
int linux_cooling_set(const char *type, unsigned long state);
// Call back for every attribute and every supply.
void linux_list(void (*each)(void *context, const char *kind, const char *device, const char *name),
                void *context);

#ifdef __cplusplus
}
#endif
