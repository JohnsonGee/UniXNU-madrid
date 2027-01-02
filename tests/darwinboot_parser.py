# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""The functions of the pinned DarwinBoot.c that read the kernel, with a number for every condition that refuses it."""
from ctypes import CDLL, c_char_p, c_int, c_size_t
import re
import subprocess

from sequence import HOST_FLAGS, shared_library
from build import UNIXNU

SOURCE = UNIXNU / "drivers/DarwinBoot/DarwinBootPkg/Driver/DarwinBoot.c"
FUNCTIONS = "ParseKernelHeader", "ParseKernel"
# What the two functions take from EDK II. Windows links this without a C library.
PREAMBLE = """
#include <stddef.h>
#include <stdint.h>
typedef uint8_t UINT8; typedef uint32_t UINT32; typedef uint64_t UINT64; typedef size_t UINTN;
typedef int BOOLEAN, EFI_STATUS;
enum { FALSE, TRUE };
enum { EFI_SUCCESS, EFI_LOAD_ERROR, EFI_UNSUPPORTED };
#define STATIC static
#define CONST const
#define EFI_ERROR(s) ((s) != EFI_SUCCESS)
#define EFI_PAGE_MASK 0xfff
#define MAX_UINT64 UINT64_MAX
#define SIZE_2MB 0x200000ULL
#define SIZE_32MB 0x2000000ULL
#define SIZE_256MB 0x10000000ULL
#define MIN(a, b) ((a) < (b) ? (a) : (b))
#define MAX(a, b) ((a) > (b) ? (a) : (b))
#define ZeroMem(p, n) fill ((UINT8 *)(p), n)
#define CompareMem(a, b, n) differs ((const UINT8 *)(a), (const UINT8 *)(b), n)
static void fill (UINT8 *p, UINTN n) { while (n--) { *p++ = 0; } }
static int differs (const UINT8 *a, const UINT8 *b, UINTN n) { while (n--) { if (*a++ != *b++) return 1; } return 0; }
static UINT32 U32 (const UINT8 *p) { return p[0] | p[1] << 8 | p[2] << 16 | (UINT32)p[3] << 24; }
static UINT64 U64 (const UINT8 *p) { return U32 (p) | (UINT64)U32 (p + 4) << 32; }
static int *hits;
#define HIT(n, condition) ((condition) ? (hits[n]++, 1) : 0)
"""
CALL = """
int parse (const UINT8 *data, UINTN size, int *found)
{
  static KERNEL kernel;   /* Windows checks a larger stack with a function of its C library. */
  hits = found;
  return ParseKernel (data, size, &kernel);
}
"""


def source():
    return SOURCE.read_text("utf8")


def function(text, name):
    found = re.findall(rf"^STATIC\nEFI_STATUS\n{name} \([^;]*?\)\n{{.*?^}}\n", text, re.M | re.S)
    assert len(found) == 1, name
    return found[0]


def split(text, operator):
    """The parts between an operator that is in no parentheses."""
    parts, depth, start = [], 0, 0
    for at, sign in enumerate(text):
        depth += (sign == "(") - (sign == ")")
        if not depth and text.startswith(operator, at):
            parts.append(text[start:at].strip())
            start = at + len(operator)
    return [*parts, text[start:].strip()]


def branches(text):
    """Start and end of each condition and what the program does first if it holds."""
    for match in re.finditer(r"\bif \(", text):
        depth, end = 1, match.end()
        while depth:
            depth += (text[end] == "(") - (text[end] == ")")
            end += 1
        yield match.end(), end - 1, re.match(r"[\s{]*([^;]*);", text[end:])[1]


def refusals(text):
    """Conditions, each of which is enough to refuse the kernel."""
    return [(start, end, split(text[start:end], "||")) for start, end, action in branches(text)
            if re.fullmatch(r"return EFI_(LOAD_ERROR|UNSUPPORTED)", action)]


def proofs(text):
    """Conditions that have to hold together for one segment, or the kernel is refused afterwards."""
    return [split(text[start:end], "&&") for start, end, action in branches(text)
            if action in ("Covered = TRUE", "Executable = TRUE")]


def shape():
    """What changes if the two functions begin to refuse something else. No number names a rule, so compare by hand."""
    text, found = source(), {}
    for name in FUNCTIONS:
        body = function(text, name)
        found[name] = dict(
            refusals=sum(len(conditions) for _, _, conditions in refusals(body)), proofs=[*map(len, proofs(body))],
            returns=len(re.findall(r"return [^;]*EFI_(?:LOAD_ERROR|UNSUPPORTED);", body)),
            operators=len(re.findall(r"&&|\|\|", body)))
    return found, dict(re.findall(r"^#define (WINDOW_SIZE|KERNEL_LIMIT|MAX_SEGMENTS) +(\S+)", text, re.M))


def parser(out):
    """Compile the two functions. The result returns whether they accept an image and the numbers of what held.

    The conditions of ParseKernelHeader count once for the collection and once for the kernel in it."""
    text, number, parts = source(), 0, []
    for name in FUNCTIONS:
        body, last, done = function(text, name), 0, []
        twice = name == FUNCTIONS[0]
        for start, end, conditions in refusals(body):
            row = []
            for condition in conditions:
                row.append(f"HIT ({number}{' + (Header != 0)' if twice else ''}, {condition})")
                number += 1 + twice
            done += [body[last:start], " || ".join(row)]
            last = end
        parts += [*done, body[last:]]
    types = text[text.index("#define WINDOW_SIZE"):text.index("STATIC EFI_HANDLE")]
    (out / "parser.c").write_text("".join([PREAMBLE, types, *parts, CALL]), "utf8")
    subprocess.run(["clang", "-std=gnu11", "-O1", "-fno-builtin", *HOST_FLAGS, "-c", out / "parser.c", "-o",
                    out / "parser.o"], check=True)
    library = CDLL(str(shared_library(out, "parser", [out / "parser.o"], ["parse"])))
    library.parse.argtypes, library.parse.restype = [c_char_p, c_size_t, c_int * number], c_int

    def run(data):
        found = (c_int * number)()
        return library.parse(bytes(data), len(data), found) == 0, {n for n, count in enumerate(found) if count}
    return run
