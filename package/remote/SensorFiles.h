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

enum { MDR_SENSOR_FILES = 64, MDR_SENSOR_LIST_BYTES = 4096 };

// The names and contents of the files stay where they are, and only the list is copied. Do not move
// it, and keep it as long as the ADSP can ask for files. It fits files and file_count of struct
// MdrAdspOwner.
struct MdrSensorFiles {
    struct ArtFile files[MDR_SENSOR_FILES];
    uint32_t count;
    uint8_t list[MDR_SENSOR_LIST_BYTES];
};

// False if the settings or the list are missing, or if there is no room for everything.
bool mdr_sensor_files(struct MdrSensorFiles *out, const struct ArtFile *vendor, uint32_t count);

// Copy one file of MDR_SENSOR_REGISTRY into the folder that the ADSP may change. path is its whole
// name on the phone. The owner only ever reads these files. False if it belongs to another place or
// if there is no room.
bool mdr_sensor_copy(struct ArtFolder *folder, const char *path, const void *data, uint32_t bytes);

#ifdef __cplusplus
}
#endif
