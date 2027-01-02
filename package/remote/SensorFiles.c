// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include "remote/SensorFiles.h"

// Names the interrupt of the main touch controller.
static const char touch[] = "thp_sensor_v2.json";

static uint32_t length(const char *text)
{
    uint32_t n = 0;
    while (text[n]) ++n;
    return n;
}

static bool same(const char *a, const char *b)
{
    while (*a && *a == *b) ++a, ++b;
    return *a == *b;
}

// The name at the end of a path, without what follows a name in a line
static bool is_touch(const char *name, uint32_t bytes)
{
    const uint32_t n = sizeof(touch) - 1;
    while (bytes && (name[bytes - 1] == '\n' || name[bytes - 1] == '\r' || name[bytes - 1] == ' ')) --bytes;
    if (bytes < n || (bytes > n && name[bytes - n - 1] != '/')) return false;
    for (uint32_t i = 0; i < n; ++i) if (name[bytes - n + i] != touch[i]) return false;
    return true;
}

// Copy all other lines. Returns false if they do not fit.
static bool copy_list(struct MdrSensorFiles *out, struct ArtFile *list)
{
    const char *const from = list->data;
    uint32_t bytes = 0;
    for (uint32_t at = 0, end; at < list->bytes; at = end) {
        for (end = at; end < list->bytes && from[end++] != '\n';) {}
        if (is_touch(from + at, end - at)) continue;
        if (end - at > sizeof(out->list) - bytes) return false;
        for (uint32_t i = at; i < end; ++i) out->list[bytes++] = (uint8_t)from[i];
    }
    list->data = out->list;
    list->bytes = bytes;
    return true;
}

bool mdr_sensor_files(struct MdrSensorFiles *out, const struct ArtFile *vendor, uint32_t count)
{
    bool settings = false, list = false;
    if (!out || !vendor) return false;
    out->count = 0;
    for (uint32_t i = 0; i < count; ++i) {
        const struct ArtFile *const file = &vendor[i];
        if (!file->name || (file->bytes && !file->data)) return false;
        if (is_touch(file->name, length(file->name))) continue;
        if (out->count == MDR_SENSOR_FILES) return false;
        struct ArtFile *const to = &out->files[out->count++];
        *to = *file;
        settings |= same(file->name, MDR_SENSOR_SETTINGS);
        if (!same(file->name, MDR_SENSOR_LIST)) continue;
        if (list || !copy_list(out, to)) return false;
        list = true;
    }
    return settings && list;
}

bool mdr_sensor_copy(struct ArtFolder *folder, const char *path, const void *data, uint32_t bytes)
{
    const char *const name = path ? art_folder_below(folder, path) : 0;
    return name && art_folder_add(folder, name, data, bytes);
}
