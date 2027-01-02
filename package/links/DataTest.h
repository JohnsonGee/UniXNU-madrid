// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// A test for a volume that loses power at any time, and that runs full. It works in rounds. Each round writes files,
// asks for them to be on the media, and then saves its number outside of the volume: the mark. After a start everything
// up to the mark has to be there. Only the virtual board runs it (iokit/DataTest.cpp). docs/data-volume.md has the use.
//
// What a round does:
//   MDR_DATA_LOG    adds a record of MDR_DATA_RECORD bytes, so most blocks of it are written more than once
//   MDR_DATA_NEW    makes the file of this round, and empties the one of MDR_DATA_KEPT rounds before
//   MDR_DATA_PAGES  writes some of the blocks of a file again, at their place
#pragma once
#include <stdbool.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

enum { MDR_DATA_BUFFER = 65536, MDR_DATA_RECORD = 1000, MDR_DATA_KEPT = 16, MDR_DATA_PAGE = 4096, MDR_DATA_COUNT = 64,
       MDR_DATA_LARGEST = 4 * MDR_DATA_BUFFER };

// MDR_DATA_FILL is the file that takes what is left of the volume.
enum MdrDataKind { MDR_DATA_LOG, MDR_DATA_NEW, MDR_DATA_PAGES, MDR_DATA_FILL };

// The calls return 0 or the error of the system. number is the round for MDR_DATA_NEW and otherwise 0.
struct MdrDataFiles {
    void *context;
    int (*size)(void *context, enum MdrDataKind kind, uint32_t number, uint64_t *bytes);
    int (*read)(void *context, enum MdrDataKind kind, uint32_t number, uint64_t offset, void *data, uint32_t bytes);
    // These make a file that does not exist.
    int (*write)(void *context, enum MdrDataKind kind, uint32_t number, uint64_t offset, const void *data,
                 uint32_t bytes);
    int (*resize)(void *context, enum MdrDataKind kind, uint32_t number, uint64_t bytes);
    int (*sync)(void *context, enum MdrDataKind kind, uint32_t number);      // returns once the media have it
    int (*mark)(void *context, uint32_t round);                              // the same
    uint8_t *buffer;                                                         // MDR_DATA_BUFFER bytes
};

// What is wrong. error is 0 if the file can be read but has something else than it should.
struct MdrDataFault {
    enum MdrDataKind kind;
    uint32_t number;
    uint64_t offset;
    int error;
};

// Make the files that the first round needs, and the mark of round 0. Returns 0 or an error.
int mdr_data_prepare(const struct MdrDataFiles *files);

// Do one round and mark it. It may have been begun before. Rounds count from 1 and none may be left out.
int mdr_data_round(const struct MdrDataFiles *files, uint32_t round);

// Look whether everything is there that rounds up to the mark have written. What the next round may have left is
// allowed.
bool mdr_data_check(const struct MdrDataFiles *files, uint32_t mark, struct MdrDataFault *fault);

// Write until there is an error, and return that. bytes counts what was written. Then give the space back.
int mdr_data_fill(const struct MdrDataFiles *files, uint64_t *bytes);
int mdr_data_release(const struct MdrDataFiles *files);

#ifdef __cplusplus
}
#endif
