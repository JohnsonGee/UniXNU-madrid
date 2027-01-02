// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// SHA-256 of FIPS 180-4, in pieces of any length.
#pragma once
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

enum { MDR_SHA256_BYTES = 32 };

struct MdrSha256 {
    uint32_t state[8];
    uint64_t bytes;
    uint8_t block[64];
};

void mdr_sha256_start(struct MdrSha256 *sum);
void mdr_sha256_add(struct MdrSha256 *sum, const void *data, size_t bytes);
// Another start has to follow.
void mdr_sha256_end(struct MdrSha256 *sum, uint8_t digest[MDR_SHA256_BYTES]);

// All at once
void mdr_sha256(const void *data, size_t bytes, uint8_t digest[MDR_SHA256_BYTES]);

#ifdef __cplusplus
}
#endif
