// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// What the image of tools/phone_image.py tells the firmware, and what the first code of the firmware tells its drivers.
#pragma once

#include <Uefi.h>

#define PHONE_MAGIC    SIGNATURE_64 ('M', 'D', 'R', 'P', 'H', 'O', 'N', 'E')
#define PHONE_VERSION  2

// Follows the 64 bytes of the ARM64 header. In the firmware alone everything from PayloadOffset on is zero. The address
// of the screen is not here, because the boot loader writes it into the device tree.
typedef struct {
  UINT64    Magic;
  UINT32    Version;
  UINT32    FirmwareBytes;
  UINT64    PayloadOffset;    // from the ARM64 header
  UINT64    PayloadBytes;
  UINT32    PayloadCrc32;
  UINT32    ScreenWidth;      // in pixels
  UINT32    ScreenHeight;
  UINT32    ScreenStride;     // in bytes
  UINT64    DramBase;         // the bank for XNU, as its own device tree states it
  UINT64    DramBytes;
  UINT64    Record;           // where XNU looks for what Android hands over, or zero if it does not
} PHONE_IMAGE;

// What Android hands over, see package/links/FileMap.h: a pass, and the map a page after it. XNU checks both.
#define RECORD_BYTES  (13 * SIZE_1MB)
#define RECORD_MAP    SIZE_4KB
#define PASS_MAGIC    SIGNATURE_64 ('M', 'D', 'R', 'P', 'A', 'S', 'S', '1')
#define MAP_MAGIC     SIGNATURE_64 ('M', 'D', 'R', 'F', 'I', 'L', 'E', '2')

// The data of the HOB gMadridPhoneGuid. A size of zero means that there is none.
typedef struct {
  UINT64         Log, LogBytes;
  UINT64         Screen, ScreenBytes;
  UINT64         Payload;
  PHONE_IMAGE    Image;
} PHONE_BOOT;

extern EFI_GUID  gMadridPhoneGuid;

// Start a new log in this memory. Only the first code of the firmware does it. SerialPortLib adds to it from then on.
VOID EFIAPI LogOpen (UINT64 Base, UINT64 Bytes);
