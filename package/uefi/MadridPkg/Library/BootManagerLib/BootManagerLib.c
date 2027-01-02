// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// What the boot manager does on this board. UniXNUDxe registers the menu, and nothing else can be started. When the
// menu is left, the machine is switched off, or the phone restarts. There is no setup page, no shell and no search for
// other systems.

#include <Uefi.h>
#include <Guid/SerialPortLibVendor.h>
#include <Library/DebugLib.h>
#include <Library/DevicePathLib.h>
#include <Library/MemoryAllocationLib.h>
#include <Library/PcdLib.h>
#include <Library/PlatformBootManagerLib.h>
#include <Library/UefiBootManagerLib.h>
#include <Library/UefiBootServicesTableLib.h>
#include <Library/UefiLib.h>
#include <Library/UefiRuntimeServicesTableLib.h>
#include <Protocol/GraphicsOutput.h>
#include <Protocol/SimpleTextIn.h>

#include <Phone.h>

#define NODE(Type)  { (UINT8)sizeof (Type), (UINT8)(sizeof (Type) >> 8) }

#pragma pack (1)
STATIC struct {
  VENDOR_DEVICE_PATH          Port;
  UART_DEVICE_PATH            Uart;
  VENDOR_DEVICE_PATH          Terminal;
  EFI_DEVICE_PATH_PROTOCOL    End;
} mSerial = {
  { { HARDWARE_DEVICE_PATH, HW_VENDOR_DP, NODE (VENDOR_DEVICE_PATH) }, EDKII_SERIAL_PORT_LIB_VENDOR_GUID },
  { { MESSAGING_DEVICE_PATH, MSG_UART_DP, NODE (UART_DEVICE_PATH) }, 0, FixedPcdGet64 (PcdUartDefaultBaudRate),
    FixedPcdGet8 (PcdUartDefaultDataBits), FixedPcdGet8 (PcdUartDefaultParity), FixedPcdGet8 (PcdUartDefaultStopBits) },
  { { MESSAGING_DEVICE_PATH, MSG_VENDOR_DP, NODE (VENDOR_DEVICE_PATH) }, EFI_VT_100_GUID },
  { END_DEVICE_PATH_TYPE, END_ENTIRE_DEVICE_PATH_SUBTYPE, NODE (EFI_DEVICE_PATH_PROTOCOL) }
};
#pragma pack ()

// Make every device with this protocol a part of the console.
STATIC VOID Use (CONST EFI_GUID *Protocol, CONSOLE_TYPE Console)
{
  EFI_HANDLE  *Handles;
  UINTN       Count, Index;

  if (EFI_ERROR (gBS->LocateHandleBuffer (ByProtocol, (EFI_GUID *)Protocol, NULL, &Count, &Handles))) {
    return;
  }
  for (Index = 0; Index < Count; Index++) {
    EFI_DEVICE_PATH_PROTOCOL  *Path = DevicePathFromHandle (Handles[Index]);

    if (Path != NULL) {
      EfiBootManagerUpdateConsoleVariable (Console, Path, NULL);
    }
  }
  FreePool (Handles);
}

VOID EFIAPI PlatformBootManagerBeforeConsole (VOID)
{
  EFI_DEVICE_PATH_PROTOCOL  *Serial = (EFI_DEVICE_PATH_PROTOCOL *)&mSerial;

  // From here on only trusted code of the firmware volume was loaded.
  EfiEventGroupSignal (&gEfiEndOfDxeEventGroupGuid);

  EfiBootManagerConnectAll ();
  Use (&gEfiGraphicsOutputProtocolGuid, ConOut);
  Use (&gEfiSimpleTextInProtocolGuid, ConIn);
  EfiBootManagerUpdateConsoleVariable (ConIn, Serial, NULL);
  EfiBootManagerUpdateConsoleVariable (ConOut, Serial, NULL);
  EfiBootManagerUpdateConsoleVariable (ErrOut, Serial, NULL);
}

VOID EFIAPI PlatformBootManagerAfterConsole (VOID)
{
  EfiBootManagerConnectAll ();
}

VOID EFIAPI PlatformBootManagerWaitCallback (UINT16 TimeoutRemain)
{
}

VOID EFIAPI PlatformBootManagerUnableToBoot (VOID)
{
  PhoneWait ();                 // comes back if this is no phone
  DEBUG ((DEBUG_ERROR, "MADRID: nothing is left to start, switching off\n"));
  gRT->ResetSystem (EfiResetShutdown, EFI_SUCCESS, 0, NULL);
}
