// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// What the loader left for the firmware of QEMU, in the form that the drivers ask for. UniXNURamDiskDxe expects the
// same as on a phone: a HOB with the address of the device tree, and the initrd in /chosen. The initrd is reserved,
// because the DXE core would otherwise use that memory before anybody has read the volume.

#include <PiPei.h>
#include <Guid/EarlyPL011BaseAddress.h>
#include <Guid/FdtHob.h>
#include <Library/BaseLib.h>
#include <Library/BaseMemoryLib.h>
#include <Library/DebugLib.h>
#include <Library/FdtLib.h>
#include <Library/FdtSerialPortAddressLib.h>
#include <Library/HobLib.h>
#include <Library/MemoryAllocationLib.h>
#include <Library/PcdLib.h>

// The name of this HOB is part of the interface of UniXNURamDiskDxe.
STATIC CONST EFI_GUID  mEntryArgument = {
  0xDAEE82E6, 0x8090, 0x4E72, { 0xBF, 0xB9, 0x78, 0xC1, 0x3C, 0xD4, 0xE3, 0x59 }
};

STATIC UINT64 Address (CONST VOID *Fdt, INT32 Node, CONST CHAR8 *Name)
{
  INT32       Length;
  CONST VOID  *Value = FdtGetProp (Fdt, Node, Name, &Length);

  if (Value != NULL && Length == 8) {
    return Fdt64ToCpu (ReadUnaligned64 (Value));
  }
  return (Value != NULL && Length == 4) ? Fdt32ToCpu (ReadUnaligned32 (Value)) : 0;
}

STATIC BOOLEAN Overlap (UINT64 Start, UINT64 End, UINT64 Base, UINT64 Top)
{
  return Start < Top && End > Base;
}

// Keep the DXE core away from the initrd. Returns FALSE if the loader named memory that cannot hold it.
STATIC BOOLEAN ReserveInitrd (CONST VOID *Fdt)
{
  CONST EFI_HOB_HANDOFF_INFO_TABLE  *Hob = GetHobList ();
  UINT64  Bottom = PcdGet64 (PcdSystemMemoryBase), Image = PcdGet64 (PcdFdBaseAddress), Start, End;
  INT32   Chosen = FdtPathOffset (Fdt, "/chosen");

  if (Chosen < 0) {
    return TRUE;
  }
  Start = Address (Fdt, Chosen, "linux,initrd-start");
  End   = Address (Fdt, Chosen, "linux,initrd-end");
  if (Start == 0 && End == 0) {
    return TRUE;
  }
  if (Start < Bottom || End <= Start || End - Bottom > PcdGet64 (PcdSystemMemorySize) ||
      Overlap (Start, End, Hob->EfiMemoryBottom, Hob->EfiMemoryTop) ||
      Overlap (Start, End, Image, Image + FixedPcdGet32 (PcdFdSize))) {
    DEBUG ((DEBUG_ERROR, "MADRID: initrd 0x%lx-0x%lx is not in free memory\n", Start, End));
    return FALSE;
  }
  Start &= ~(UINT64)EFI_PAGE_MASK;
  BuildMemoryAllocationHob (Start, ALIGN_VALUE (End - Start, EFI_PAGE_SIZE), EfiReservedMemoryType);
  return TRUE;
}

EFI_STATUS EFIAPI PlatformPeim (VOID)
{
  CONST VOID                *Found = (CONST VOID *)(UINTN)PcdGet64 (PcdDeviceTreeInitialBaseAddress);
  EARLY_PL011_BASE_ADDRESS  Uart = { 0 };
  FDT_SERIAL_PORTS          Ports;
  UINT64                    Copy;
  UINTN                     Pages;

  if (Found == NULL || FdtCheckHeader (Found) != 0) {
    return EFI_NOT_FOUND;
  }

  // The memory of the firmware image is used again later, and with it the copy of the device tree behind its header.
  Pages = EFI_SIZE_TO_PAGES ((UINTN)FdtTotalSize (Found) + FixedPcdGet32 (PcdDeviceTreeAllocationPadding));
  Copy  = (UINTN)AllocatePages (Pages);
  if (Copy == 0 || FdtOpenInto (Found, (VOID *)(UINTN)Copy, (INT32)EFI_PAGES_TO_SIZE (Pages)) != 0) {
    return EFI_OUT_OF_RESOURCES;
  }
  BuildGuidDataHob (&gFdtHobGuid, &Copy, sizeof Copy);

  if (!EFI_ERROR (FdtSerialGetPorts (Found, "arm,pl011", &Ports))) {
    Uart.ConsoleAddress = Uart.DebugAddress = Ports.BaseAddress[0];
  }
  BuildGuidDataHob (&gEarlyPL011BaseAddressGuid, &Uart, sizeof Uart);

  // The volume with this code also holds the compressed one with the drivers.
  BuildFvHob (PcdGet64 (PcdFvBaseAddress), FixedPcdGet32 (PcdFvSize));

  // Without this HOB UniXNURamDiskDxe does not look for an initrd at all.
  if (ReserveInitrd (Found)) {
    BuildGuidDataHob (&mEntryArgument, &Copy, sizeof Copy);
  }
  return EFI_SUCCESS;
}
