// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Room for the vendor's modules. They are not part of this repository, so every
// build leaves the room empty. tools/install_modules.py links the modules of a
// phone for these addresses and writes them into a copy of the finished kernel.
        .section __TEXT,__text,regular,pure_instructions
        .p2align 12
        .globl _lx_module_code, _lx_module_code_end
_lx_module_code:
        .fill   0x20000, 4, 0xd4209a20          // brk #0x4d1
_lx_module_code_end:

        .section __DATA,__data
        .p2align 12
        .globl _lx_module_data, _lx_module_data_end
_lx_module_data:
        .space  0x58000
_lx_module_data_end:
