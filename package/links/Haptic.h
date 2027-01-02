// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Timed pulses of the haptic motor and the taps of the vendor. The chip counts the
// half waves of a pulse and the samples of a tap itself, so it stops without us
// too. Nothing calls this yet.
#pragma once
#include "links/ChipBus.h"

#ifdef __cplusplus
extern "C" {
#endif

enum {
    MDR_HAPTIC_PULSES = 8,   // that wait
    MDR_HAPTIC_FULL = 81,    // level that the vendor uses for a long vibration
    MDR_HAPTIC_TAP_FULL = 128,  // and the one for a tap
    MDR_HAPTIC_HERTZ = 130,  // resonance that the vendor expects, see docs/haptic-hardware.md
    MDR_HAPTIC_LATE_MS = 50, // a pulse that could not start by then is dropped
    MDR_HAPTIC_CHUNK = 64    // bytes that go into the memory of the chip at once
};
#define MDR_HAPTIC_IDLE UINT64_MAX

// Waves of the vendor's file. Its taps differ in the wave and not in the level,
// see docs/haptic-hardware.md.
enum MdrHapticTap { MDR_HAPTIC_LIGHT = 6, MDR_HAPTIC_MEDIUM = 4, MDR_HAPTIC_HEAVY = 3 };

enum MdrHapticState {
    MDR_HAPTIC_OFF,
    MDR_HAPTIC_READY,     // the chip has confirmed that the motor is still
    MDR_HAPTIC_PLAYING,
    MDR_HAPTIC_STOPPING,  // until the chip confirms it
    // The chip did not do what it should and was put into reset. Call off until
    // it returns true before the next start.
    MDR_HAPTIC_FAILED
};

struct MdrHapticPulse {
    uint64_t at_ms;
    uint16_t ms;    // rounded to half waves, and at least two. 0 for a tap, whose length is in the file.
    uint8_t level;  // 1 to MDR_HAPTIC_FULL, or to MDR_HAPTIC_TAP_FULL for a tap
    uint8_t wave;   // 0, or for a tap an enum MdrHapticTap or another number of the file
};

// Start with zeroed storage and do not move it while open. The owner serializes
// every call and gives the same clock to each of them.
struct MdrHaptic {
    bool charging;  // set by the owner. As with the vendor there is no brake after a tap then.

    // For diagnostics
    enum MdrHapticState state;
    enum ArtI2cStatus status;  // of the last transfer
    uint8_t events;            // register 0x02 after the last pulse
    uint16_t hertz;            // that the chip measured during the last pulse without a wave, or 0
    bool forced;               // the last pulse did not stop when it was told to
    unsigned dropped;          // pulses that came too late

    // Private
    struct MdrChipBus bus;
    uint16_t expected_hertz;
    const uint8_t *memory;  // what goes into the chip, or NULL
    unsigned memory_bytes, waves;
    uint8_t block[1 + MDR_HAPTIC_CHUNK];
    bool tap;        // the last pulse had a wave
    uint64_t until;  // the end of the pulse, or when the stop has to be confirmed
    struct MdrHapticPulse pulses[MDR_HAPTIC_PULSES];
    unsigned count;
};

// No register is accessed. hertz is the resonance of this motor, which may be a
// tenth away from MDR_HAPTIC_HERTZ. The chip follows the real one.
bool mdr_haptic_open(struct MdrHaptic *haptic, const struct MdrChipBusOwner *owner, unsigned hertz);

// Take the waves of the vendor, which is its file haptic_ram.bin as it is. Call
// this while the motor is off and keep the file as long as the motor is used.
// Without a file, or after false, only pulses without a wave can be played.
bool mdr_haptic_waves(struct MdrHaptic *haptic, const uint8_t *file, size_t bytes);

// Power, identify and set up the chip and write the waves into its memory, which
// takes about 0.2 s. A failure is undone. If that is not confirmed, the state is
// MDR_HAPTIC_FAILED and not MDR_HAPTIC_OFF.
bool mdr_haptic_on(struct MdrHaptic *haptic);

// Add a pulse, which may not start before the end of the one added last. The
// chip brakes the motor for half a wave after each pulse. Then call
// mdr_haptic_run.
bool mdr_haptic_play(struct MdrHaptic *haptic, const struct MdrHapticPulse *pulse);

// Start and end what is due. Returns when to call again, or MDR_HAPTIC_IDLE.
uint64_t mdr_haptic_run(struct MdrHaptic *haptic, uint64_t now_ms);

// Forget every pulse and stop the motor now. Returns what mdr_haptic_run does,
// which has to be called until the chip confirms the stop.
uint64_t mdr_haptic_cancel(struct MdrHaptic *haptic, uint64_t now_ms);

// Forget every pulse and put the chip into reset. False means that it may still
// be on, so call again.
bool mdr_haptic_off(struct MdrHaptic *haptic);

#ifdef __cplusplus
}
#endif
