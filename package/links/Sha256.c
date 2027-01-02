// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

#include "links/Sha256.h"

enum { BLOCK = 64, LENGTH = BLOCK - 8 };

static uint32_t turn(uint32_t x, unsigned n) { return x >> n | x << (32 - n); }

static void mix(uint32_t *state, const uint8_t *block)
{
    static const uint32_t k[64] = {
        0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
        0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
        0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
        0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
        0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
        0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
        0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
        0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2};
    uint32_t w[64], s[8];
    for (unsigned i = 0; i < 16; ++i, block += 4)
        w[i] = (uint32_t)block[0] << 24 | (uint32_t)block[1] << 16 | (uint32_t)block[2] << 8 | block[3];
    for (unsigned i = 16; i < 64; ++i) {
        const uint32_t a = w[i - 15], b = w[i - 2];
        w[i] = w[i - 16] + w[i - 7] + (turn(a, 7) ^ turn(a, 18) ^ a >> 3) + (turn(b, 17) ^ turn(b, 19) ^ b >> 10);
    }
    for (unsigned i = 0; i < 8; ++i) s[i] = state[i];
    for (unsigned i = 0; i < 64; ++i) {
        const uint32_t a = s[0], e = s[4];
        const uint32_t x = s[7] + (turn(e, 6) ^ turn(e, 11) ^ turn(e, 25)) + ((e & s[5]) ^ (~e & s[6])) + k[i] + w[i];
        const uint32_t y = (turn(a, 2) ^ turn(a, 13) ^ turn(a, 22)) + ((a & s[1]) ^ (a & s[2]) ^ (s[1] & s[2]));
        for (unsigned j = 7; j; --j) s[j] = s[j - 1];
        s[4] += x;
        s[0] = x + y;
    }
    for (unsigned i = 0; i < 8; ++i) state[i] += s[i];
}

void mdr_sha256_start(struct MdrSha256 *sum)
{
    *sum = (struct MdrSha256){{0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab,
                               0x5be0cd19}, 0, {0}};
}

void mdr_sha256_add(struct MdrSha256 *sum, const void *data, size_t bytes)
{
    const uint8_t *p = data;
    while (bytes) {
        const unsigned at = sum->bytes % BLOCK;
        if (!at && bytes >= BLOCK) {
            mix(sum->state, p);
            sum->bytes += BLOCK;
            p += BLOCK;
            bytes -= BLOCK;
            continue;
        }
        sum->block[at] = *p++;
        --bytes;
        if (!(++sum->bytes % BLOCK)) mix(sum->state, sum->block);
    }
}

void mdr_sha256_end(struct MdrSha256 *sum, uint8_t digest[MDR_SHA256_BYTES])
{
    const uint64_t bits = sum->bytes * 8;
    uint8_t length[8];
    for (unsigned i = 0; i < 8; ++i) length[i] = (uint8_t)(bits >> (56 - 8 * i));
    mdr_sha256_add(sum, "\x80", 1);
    while (sum->bytes % BLOCK != LENGTH) mdr_sha256_add(sum, "", 1);
    mdr_sha256_add(sum, length, sizeof(length));
    for (unsigned i = 0; i < MDR_SHA256_BYTES; ++i) digest[i] = (uint8_t)(sum->state[i / 4] >> (24 - 8 * (i % 4)));
}

void mdr_sha256(const void *data, size_t bytes, uint8_t digest[MDR_SHA256_BYTES])
{
    struct MdrSha256 sum;
    mdr_sha256_start(&sum);
    mdr_sha256_add(&sum, data, bytes);
    mdr_sha256_end(&sum, digest);
}
