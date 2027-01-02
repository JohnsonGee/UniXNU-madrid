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

// Without what follows a name in a line
static uint32_t trim(const char *name, uint32_t bytes)
{
    while (bytes && (name[bytes - 1] == '\n' || name[bytes - 1] == '\r' || name[bytes - 1] == ' ')) --bytes;
    return bytes;
}

// The name at the end of a path, either of the file for the touch controller or of something that the
// ADSP made of it. That has more behind a dot.
static bool is_touch(const char *name, uint32_t bytes, bool made)
{
    const uint32_t n = sizeof(touch) - 1;
    uint32_t at = 0;
    bytes = trim(name, bytes);
    for (uint32_t i = 0; i < bytes; ++i) if (name[i] == '/') at = i + 1;
    if (made ? bytes - at <= n || name[at + n] != '.' : bytes - at != n) return false;
    for (uint32_t i = 0; i < n; ++i) if (name[at + i] != touch[i]) return false;
    return true;
}

// Where the next line begins
static uint32_t line(const char *from, uint32_t at, uint32_t bytes)
{
    while (at < bytes && from[at++] != '\n') {}
    return at;
}

// Copy all other lines. Returns false if they do not fit.
static bool copy_list(struct MdrSensorFiles *out, struct ArtFile *list)
{
    const char *const from = list->data;
    uint32_t bytes = 0;
    for (uint32_t at = 0, end; at < list->bytes; at = end) {
        end = line(from, at, list->bytes);
        if (is_touch(from + at, end - at, false)) continue;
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
        if (is_touch(file->name, length(file->name), false)) continue;
        if (out->count == MDR_SENSOR_FILES) return false;
        struct ArtFile *const to = &out->files[out->count++];
        *to = *file;
        if (!to->date) to->date = MDR_SENSOR_DATE;
        settings |= same(file->name, MDR_SENSOR_SETTINGS);
        if (!same(file->name, MDR_SENSOR_LIST)) continue;
        if (list || !copy_list(out, to)) return false;
        list = true;
    }
    return settings && list;
}

// Both lists have one name in each line, without the folder "registry/" that the files are in.
static const char parsed[] = "parsed_file_list.csv", broken[] = "corrupted_file_list.csv";

static bool add(struct ArtFolder *folder, const char *name, const struct ArtFile *file)
{
    const char *const from = file->data;
    if (!same(name, parsed) && !same(name, broken)) return art_folder_add(folder, name, from, file->bytes);
    if (!art_folder_add(folder, name, 0, 0)) return false;
    uint32_t to, bytes = 0;
    if (art_folder_find(folder, name, &to)) return false;
    for (uint32_t at = 0, end; at < file->bytes; at = end) {
        end = line(from, at, file->bytes);
        if (is_touch(from + at, end - at, true)) continue;
        if (art_folder_write(folder, to, bytes, (const uint8_t *)from + at, end - at)) return false;
        bytes += end - at;
    }
    return true;
}

// Whether there is something in the file that a line of the list names
static bool is_there(const struct ArtFolder *folder, const char *text, uint32_t bytes)
{
    static const char below[] = "registry/";
    const uint32_t n = sizeof(below) - 1;
    for (uint32_t i = 0; i < folder->places; ++i) {
        const char *const name = folder->files[i].name;
        uint32_t at = 0;
        while (at < n + bytes && name[at] && name[at] == (at < n ? below[at] : text[at - n])) ++at;
        if (at == n + bytes && !name[at]) return folder->files[i].bytes != 0;
    }
    return false;
}

// The ADSP reads only what is in its list. It parses a file again if something of it is missing.
static bool complete(const struct ArtFolder *folder, const struct ArtFile *list)
{
    const char *const from = list->data;
    for (uint32_t at = 0, end; at < list->bytes; at = end) {
        end = line(from, at, list->bytes);
        const uint32_t bytes = trim(from + at, end - at);
        if (bytes && !is_touch(from + at, bytes, true) && !is_there(folder, from + at, bytes)) return false;
    }
    return true;
}

bool mdr_sensor_registry(struct ArtFolder *folder, const struct ArtFile *phone, uint32_t count)
{
    const struct ArtFile *list = 0;
    bool good = true;
    if (!folder || !folder->files || !phone) return false;
    for (uint32_t i = 0; i < count && good; ++i) {
        const char *const name = phone[i].name ? art_folder_below(folder, phone[i].name) : 0;
        good = name && (!phone[i].bytes || phone[i].data);
        if (!good || is_touch(name, length(name), true)) continue;
        if (same(name, parsed)) list = &phone[i];
        good = add(folder, name, &phone[i]);
    }
    if (good && list && complete(folder, list)) return true;
    for (uint32_t i = 0; i < folder->places; ++i) if (*folder->files[i].name) art_folder_remove(folder, i);
    return false;
}
