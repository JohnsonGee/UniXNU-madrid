// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// The picture that the boot loader shows while the phone starts, as the only mode of a graphics device. Nothing is set
// up here. The display keeps reading the same memory, so what is written there gets to the screen if the boot loader
// has left the display on and lets it refresh by itself.

#include <Uefi.h>
#include <PhoneBoot.h>
#include <Library/DebugLib.h>
#include <Library/FrameBufferBltLib.h>
#include <Library/HobLib.h>
#include <Library/MemoryAllocationLib.h>
#include <Library/UefiBootServicesTableLib.h>
#include <Pi/PiHob.h>
#include <Protocol/DevicePath.h>
#include <Protocol/GraphicsOutput.h>

#define NODE(Type)  { (UINT8)sizeof (Type), (UINT8)(sizeof (Type) >> 8) }

STATIC EFI_GRAPHICS_OUTPUT_MODE_INFORMATION  mInfo = { .PixelFormat = PixelBlueGreenRedReserved8BitPerColor };
STATIC EFI_GRAPHICS_OUTPUT_PROTOCOL_MODE     mMode = { .MaxMode = 1, .Info = &mInfo, .SizeOfInfo = sizeof mInfo };
STATIC FRAME_BUFFER_CONFIGURE                *mPixels;

#pragma pack (1)
STATIC struct {
  ACPI_ADR_DEVICE_PATH        Screen;
  EFI_DEVICE_PATH_PROTOCOL    End;
} mPath = {
  { { ACPI_DEVICE_PATH, ACPI_ADR_DP, NODE (ACPI_ADR_DEVICE_PATH) },
    ACPI_DISPLAY_ADR (1, 0, 0, 1, 0, ACPI_ADR_DISPLAY_TYPE_INTERNAL_DIGITAL, 0, 0) },
  { END_DEVICE_PATH_TYPE, END_ENTIRE_DEVICE_PATH_SUBTYPE, NODE (EFI_DEVICE_PATH_PROTOCOL) }
};
#pragma pack ()

STATIC EFI_STATUS EFIAPI Query (EFI_GRAPHICS_OUTPUT_PROTOCOL *This, UINT32 Mode, UINTN *Bytes,
                                EFI_GRAPHICS_OUTPUT_MODE_INFORMATION **Info)
{
  if (Bytes == NULL || Info == NULL || Mode != 0) {
    return EFI_INVALID_PARAMETER;
  }
  *Bytes = sizeof mInfo;
  *Info  = AllocateCopyPool (sizeof mInfo, &mInfo);
  return (*Info == NULL) ? EFI_OUT_OF_RESOURCES : EFI_SUCCESS;
}

STATIC EFI_STATUS EFIAPI Blt (EFI_GRAPHICS_OUTPUT_PROTOCOL *This, EFI_GRAPHICS_OUTPUT_BLT_PIXEL *Buffer,
                              EFI_GRAPHICS_OUTPUT_BLT_OPERATION Operation, UINTN FromX, UINTN FromY, UINTN ToX, UINTN ToY,
                              UINTN Width, UINTN Height, UINTN Delta)
{
  EFI_TPL     Level  = gBS->RaiseTPL (TPL_NOTIFY);
  EFI_STATUS  Status = FrameBufferBlt (mPixels, Buffer, Operation, FromX, FromY, ToX, ToY, Width, Height, Delta);

  gBS->RestoreTPL (Level);
  return Status;
}

STATIC EFI_STATUS EFIAPI Set (EFI_GRAPHICS_OUTPUT_PROTOCOL *This, UINT32 Mode)
{
  EFI_GRAPHICS_OUTPUT_BLT_PIXEL  Black = { 0 };

  if (Mode != 0) {
    return EFI_UNSUPPORTED;
  }
  return Blt (This, &Black, EfiBltVideoFill, 0, 0, 0, 0, mInfo.HorizontalResolution, mInfo.VerticalResolution, 0);
}

STATIC EFI_GRAPHICS_OUTPUT_PROTOCOL  mScreen = { Query, Set, Blt, &mMode };

EFI_STATUS EFIAPI ScreenEntry (EFI_HANDLE Image, EFI_SYSTEM_TABLE *System)
{
  CONST VOID        *Hob = GetFirstGuidHob (&gMadridPhoneGuid);
  CONST PHONE_BOOT  *Boot;
  EFI_HANDLE        Handle = NULL;
  EFI_STATUS        Status;
  UINTN             Bytes = 0;

  if (Hob == NULL || (Boot = GET_GUID_HOB_DATA (Hob))->ScreenBytes == 0) {
    return EFI_NOT_FOUND;
  }
  mInfo.HorizontalResolution = Boot->Image.ScreenWidth;
  mInfo.VerticalResolution   = Boot->Image.ScreenHeight;
  mInfo.PixelsPerScanLine    = Boot->Image.ScreenStride / 4;
  mMode.FrameBufferBase      = Boot->Screen;
  mMode.FrameBufferSize      = (UINTN)Boot->Image.ScreenStride * Boot->Image.ScreenHeight;

  Status = FrameBufferBltConfigure ((VOID *)(UINTN)Boot->Screen, &mInfo, NULL, &Bytes);
  if (Status != EFI_BUFFER_TOO_SMALL || (mPixels = AllocatePool (Bytes)) == NULL) {
    return EFI_OUT_OF_RESOURCES;
  }
  Status = FrameBufferBltConfigure ((VOID *)(UINTN)Boot->Screen, &mInfo, mPixels, &Bytes);
  if (EFI_ERROR (Status)) {
    return Status;
  }
  DEBUG ((DEBUG_ERROR, "MADRID: screen %ux%u at 0x%lx\n", mInfo.HorizontalResolution,
    mInfo.VerticalResolution, Boot->Screen));
  return gBS->InstallMultipleProtocolInterfaces (&Handle, &gEfiDevicePathProtocolGuid, &mPath,
                                                 &gEfiGraphicsOutputProtocolGuid, &mScreen, NULL);
}
