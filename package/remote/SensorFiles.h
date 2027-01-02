// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Chooses which files of the vendor the ADSP gets for its sensors (docs/sensor-hardware.md).
// Everything goes on as it is, except what would let the ADSP read the touch screen: its chip
// belongs to our own driver.
#pragma once
#include "ArtRemote/Files.h"

#ifdef __cplusplus
extern "C" {
#endif

#define MDR_SENSOR_SETTINGS "/vendor/etc/sensors/sns_reg_config"
// Where the ADSP keeps what it made of the files, and the factory calibration. On the phone this is in
// persist, which nobody can restore, so the ADSP only ever gets a copy.
#define MDR_SENSOR_REGISTRY "/mnt/vendor/persist/sensors/registry/"
#define MDR_SENSOR_LIST "/odm/etc/sensors/config/json.lst"  // one name of a file in its folder for each line

enum {
    MDR_SENSOR_FILES = 64, MDR_SENSOR_LIST_BYTES = 4096,
    // What all files of the official package have. The ADSP parses one again if it has another date
    // than last time, and may put the defaults of the file over the calibration then.
    MDR_SENSOR_DATE = 1230768000,
    // Room for the folder below: about 340 files with 140 kB, and what the ADSP adds
    MDR_SENSOR_PLACES = 512, MDR_SENSOR_BLOCKS = 1024
};

// The names and contents of the files stay where they are, and only the list is copied. Do not move
// it, and keep it as long as the ADSP can ask for files. It fits files and file_count of struct
// MdrAdspOwner.
struct MdrSensorFiles {
    struct ArtFile files[MDR_SENSOR_FILES];
    uint32_t count;
    uint8_t list[MDR_SENSOR_LIST_BYTES];
};

// A file without a date gets MDR_SENSOR_DATE. False if the settings or the list are missing, or if
// there is no room for everything.
bool mdr_sensor_files(struct MdrSensorFiles *out, const struct ArtFile *vendor, uint32_t count);

// Copy all files of MDR_SENSOR_REGISTRY into an open folder that the ADSP may change then. Their names
// are the whole ones on the phone, and the owner only ever reads them there. What the ADSP made of the
// file for the touch screen stays out. False if there is no list of them, if one of the list is not there
// or empty, or if something does not fit. The folder is empty then. It can still be used, but the
// ADSP fills it without a calibration.
bool mdr_sensor_registry(struct ArtFolder *folder, const struct ArtFile *phone, uint32_t count);

#ifdef __cplusplus
}
#endif
