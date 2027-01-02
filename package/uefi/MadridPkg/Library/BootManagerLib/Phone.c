// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// What is on the phone when nothing is left to start. Everything can be read on a photograph.

#include <Uefi.h>
#include <PhoneBoot.h>
#include <Library/BaseLib.h>
#include <Library/BaseMemoryLib.h>
#include <Library/DebugLib.h>
#include <Library/HobLib.h>
#include <Library/PrintLib.h>
#include <Library/TimerLib.h>
#include <Library/UefiBootServicesTableLib.h>
#include <Library/UefiRuntimeServicesTableLib.h>
#include <Protocol/GraphicsOutput.h>
#include <Protocol/HiiFont.h>

#include "Phone.h"

#define WAIT     60             // seconds, if the image has no time for the restart
#define COLUMNS  40             // the longest line here has 35
#define GRACE    5              // seconds that the watchdog may be late

// What happened to the mark that Start.c clears. Without the watchdog it is the reason.
STATIC CONST CHAR16  *CONST mDump[] = {
  [PhoneDumpUnknown] = L"The dump mark was not found.",
  [PhoneDumpRefused] = L"The dump mark: change refused.",
  [PhoneDumpOn]      = L"The dump mark is 0x%x: it stays.",
  [PhoneDumpOff]     = L"The dump mark was 0x%x: cleared.",
};

STATIC EFI_GRAPHICS_OUTPUT_PROTOCOL  *mScreen;
STATIC EFI_HII_FONT_PROTOCOL         *mFont;

// One line with letters several times as large as those of the console
STATIC VOID EFIAPI Write (UINTN Row, CONST CHAR16 *Format, ...)
{
  STATIC EFI_GRAPHICS_OUTPUT_BLT_PIXEL  Small[EFI_GLYPH_HEIGHT][COLUMNS * EFI_GLYPH_WIDTH];
  STATIC CHAR16                         String[COLUMNS + 1];
  CONST UINTN                           Scale  = MAX (1, mScreen->Mode->Info->HorizontalResolution / 400);
  CONST UINTN                           Height = EFI_GLYPH_HEIGHT * Scale;
  EFI_IMAGE_OUTPUT                      Text, *Blt = &Text;
  VA_LIST                               List;
  UINTN                                 X, Y;

  VA_START (List, Format);
  UnicodeVSPrint (String, sizeof String, Format, List);
  VA_END (List);
  ZeroMem (Small, sizeof Small);
  Text.Width        = COLUMNS * EFI_GLYPH_WIDTH;
  Text.Height       = EFI_GLYPH_HEIGHT;
  Text.Image.Bitmap = &Small[0][0];
  mFont->StringToImage (mFont, EFI_HII_IGNORE_IF_NO_GLYPH | EFI_HII_OUT_FLAG_CLIP, String, NULL, &Blt, 0, 0, NULL, NULL,
    NULL);
  // The upper half of the screen without the round corners. The lower one is for XNU.
  for (Y = 0; Y < EFI_GLYPH_HEIGHT; Y++) {
    for (X = 0; X < COLUMNS * EFI_GLYPH_WIDTH; X++) {
      mScreen->Blt (mScreen, &Small[Y][X], EfiBltVideoFill, 0, 0, (X + EFI_GLYPH_WIDTH) * Scale,
        (Row + 4) * Height + Y * Scale, Scale, Scale, 0);
    }
  }
}

VOID PhoneWait (VOID)
{
  EFI_GRAPHICS_OUTPUT_BLT_PIXEL  Black = { 0 };
  CONST VOID                     *Hob = GetFirstGuidHob (&gMadridPhoneGuid);
  CONST PHONE_BOOT               *Boot;
  UINT64                         Hertz, Now, End;
  UINT32                         Left, Shown = MAX_UINT32;
  BOOLEAN                        Letters;

  if (Hob == NULL) {
    return;
  }
  Boot  = GET_GUID_HOB_DATA (Hob);
  Hertz = GetPerformanceCounterProperties (NULL, NULL);
  Now   = GetPerformanceCounter ();
  End   = (Boot->Restart != 0) ? Boot->Restart :
          Now + MultU64x32 (Hertz, (Boot->Image.Seconds != 0) ? Boot->Image.Seconds : WAIT);
  DEBUG ((DEBUG_ERROR, "MADRID: nothing is left to start, waiting for the restart\n"));
  Letters = Boot->ScreenBytes != 0 &&
            !EFI_ERROR (gBS->LocateProtocol (&gEfiGraphicsOutputProtocolGuid, NULL, (VOID **)&mScreen)) &&
            !EFI_ERROR (gBS->LocateProtocol (&gEfiHiiFontProtocolGuid, NULL, (VOID **)&mFont));
  if (Letters) {
    mScreen->Blt (mScreen, &Black, EfiBltVideoFill, 0, 0, 0, 0, mScreen->Mode->Info->HorizontalResolution,
      mScreen->Mode->Info->VerticalResolution, 0);
    Write (0, L"UniXNU for the phone");
    Write (2, (Boot->Image.PayloadBytes == 0) ? L"This image has no kernel." : L"The kernel was not started.");
    Write (3, (Boot->LogBytes == 0) ? L"There is no log." : L"The log is at 0x%lx.", Boot->Log);
    Write (4, L"The timer has %ld Hz.", Hertz);
    Write (5, mDump[Boot->Dump], Boot->DumpMark);
    Write (9, L"Then the screen can be black for");
    Write (10, L"minutes. Do not press anything.");
    Write (12, L"Only if it does not restart at all:");
    Write (13, L"hold only the power key for 12 s,");
    Write (14, L"let go when the screen changes.");
  }
  // The seconds change, so a picture that stands still shows that the screen does not refresh.
  for ( ; Now < End + MultU64x32 (Hertz, GRACE); Now = GetPerformanceCounter ()) {
    Left = (Now < End) ? (UINT32)DivU64x64Remainder (End - Now + Hertz - 1, Hertz, NULL) : 0;
    if (Letters && Left != Shown) {
      Write (7, L"Restart in %3u s", Left);
      Shown = Left;
    }
    gBS->Stall (50000);
  }
  // This one loses the log, but the phone gets back to its own system.
  DEBUG ((DEBUG_ERROR, "MADRID: restarting without the watchdog\n"));
  gRT->ResetSystem (EfiResetCold, EFI_SUCCESS, 0, NULL);
  CpuDeadLoop ();
}
