/* SPDX-License-Identifier: MPL-2.0 */
/* Copyright (c) 2027, JohnsonGee */

/* What ram_log.c needs of the header of XNU, for pages of 16 KiB. The values are those of the architecture, or of our
 * own MAIR for the two kinds of memory. */
#pragma once
#include <stdint.h>

#define ARM_PGBYTES             16384
#define ARM_TT_L1_SHIFT         36
#define ARM_TT_L2_SHIFT         25
#define ARM_TT_L2_SIZE          (1ULL << ARM_TT_L2_SHIFT)
#define L2_TABLE_INDEX(va)      (((va) >> 25) & 2047)
#define L3_TABLE_INDEX(va)      (((va) >> 14) & 2047)
#define ARM_TTE_VALID           1ULL
#define ARM_TTE_TYPE_TABLE      2ULL
#define ARM_TTE_TABLE_MASK      0x0000fffffffff000ULL
#define ARM_PTE_TYPE_VALID      3ULL
#define CACHE_ATTRINDX_DISABLE  3
#define CACHE_ATTRINDX_WRITECOMB 1
#define ARM_PTE_ATTRINDX(x)     ((uint64_t)(x) << 2)
#define AP_RWNA                 0
#define ARM_PTE_AP(x)           ((uint64_t)(x) << 6)
#define ARM_PTE_AF              (1ULL << 10)
#define ARM_PTE_PNX             (1ULL << 53)
#define ARM_PTE_NX              (1ULL << 54)
