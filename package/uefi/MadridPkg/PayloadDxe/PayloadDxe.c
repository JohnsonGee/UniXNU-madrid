// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// The FAT volume behind the firmware as a read-only disk. It is a part of the image that the boot loader has copied
// into memory. The driver of UniXNU for this looks at a fixed address first, which the phone gives to its audio DSP.

#include <Uefi.h>
#include <PhoneBoot.h>
#include <Library/BaseLib.h>
#include <Library/BaseMemoryLib.h>
#include <Library/DebugLib.h>
#include <Library/HobLib.h>
#include <Library/UefiBootServicesTableLib.h>
#include <Pi/PiHob.h>
#include <Protocol/BlockIo.h>
#include <Protocol/DevicePath.h>

#define BLOCK         512
#define NODE(Type)    { (UINT8)sizeof (Type), (UINT8)(sizeof (Type) >> 8) }

STATIC CONST UINT8         *mPayload;
STATIC EFI_BLOCK_IO_MEDIA  mMedia = { .MediaPresent = TRUE, .ReadOnly = TRUE, .BlockSize = BLOCK };

#pragma pack (1)
STATIC struct {
  VENDOR_DEVICE_PATH          Payload;
  EFI_DEVICE_PATH_PROTOCOL    End;
} mPath = {
  { { HARDWARE_DEVICE_PATH, HW_VENDOR_DP, NODE (VENDOR_DEVICE_PATH) },
    { 0x8d4f7a1b, 0x26c3, 0x4e95, { 0xb0, 0xd8, 0x73, 0xa9, 0xe1, 0xc5, 0x64, 0x2f } } },
  { END_DEVICE_PATH_TYPE, END_ENTIRE_DEVICE_PATH_SUBTYPE, NODE (EFI_DEVICE_PATH_PROTOCOL) }
};
#pragma pack ()

STATIC EFI_STATUS EFIAPI Reset (EFI_BLOCK_IO_PROTOCOL *This, BOOLEAN Extended)
{
  return EFI_SUCCESS;
}

STATIC EFI_STATUS EFIAPI Read (EFI_BLOCK_IO_PROTOCOL *This, UINT32 Media, EFI_LBA Block, UINTN Bytes, VOID *Buffer)
{
  if (Media != mMedia.MediaId) {
    return EFI_MEDIA_CHANGED;
  }
  if (Bytes % BLOCK != 0) {
    return EFI_BAD_BUFFER_SIZE;
  }
  if (Buffer == NULL || Block > mMedia.LastBlock || Bytes / BLOCK > mMedia.LastBlock + 1 - Block) {
    return EFI_INVALID_PARAMETER;
  }
  CopyMem (Buffer, mPayload + Block * BLOCK, Bytes);
  return EFI_SUCCESS;
}

STATIC EFI_STATUS EFIAPI Write (EFI_BLOCK_IO_PROTOCOL *This, UINT32 Media, EFI_LBA Block, UINTN Bytes, VOID *Buffer)
{
  return EFI_WRITE_PROTECTED;
}

STATIC EFI_STATUS EFIAPI Flush (EFI_BLOCK_IO_PROTOCOL *This)
{
  return EFI_SUCCESS;
}

STATIC EFI_BLOCK_IO_PROTOCOL  mDisk = { EFI_BLOCK_IO_PROTOCOL_REVISION, &mMedia, Reset, Read, Write, Flush };

EFI_STATUS EFIAPI PayloadEntry (EFI_HANDLE Image, EFI_SYSTEM_TABLE *System)
{
  CONST VOID        *Hob = GetFirstGuidHob (&gMadridPhoneGuid);
  CONST PHONE_BOOT  *Boot;
  EFI_HANDLE        Handle = NULL;
  UINT64            Bytes;

  if (Hob == NULL) {
    return EFI_NOT_FOUND;
  }
  Boot  = GET_GUID_HOB_DATA (Hob);
  Bytes = Boot->Image.PayloadBytes;
  if (Bytes == 0) {
    DEBUG ((DEBUG_ERROR, "MADRID: the image has no payload\n"));
    return EFI_NOT_FOUND;
  }
  mPayload = (CONST UINT8 *)(UINTN)Boot->Payload;
  if (Bytes % BLOCK != 0 || CalculateCrc32 ((VOID *)mPayload, Bytes) != Boot->Image.PayloadCrc32) {
    DEBUG ((DEBUG_ERROR, "MADRID: the payload is damaged, 0x%lx bytes at 0x%lx\n", Bytes, Boot->Payload));
    return EFI_CRC_ERROR;
  }
  mMedia.LastBlock = Bytes / BLOCK - 1;
  DEBUG ((DEBUG_ERROR, "MADRID: payload 0x%lx-0x%lx\n", Boot->Payload, Boot->Payload + Bytes));
  return gBS->InstallMultipleProtocolInterfaces (&Handle, &gEfiDevicePathProtocolGuid, &mPath, &gEfiBlockIoProtocolGuid,
                                                 &mDisk, NULL);
}
