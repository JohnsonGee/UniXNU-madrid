// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// The serial port of the firmware for the phone is a piece of memory. It has the format of the console log that Linux
// keeps for the next start (fs/pstore/ram_core.c), and is in the same place. If the phone falls back to Android, the
// log can be read there without writing anything. The memory is not cached, so a reset does not lose the last lines.

#include <PiDxe.h>
#include <PhoneBoot.h>
#include <Library/BaseLib.h>
#include <Library/HobLib.h>
#include <Library/SerialPortLib.h>

#define LOG_MAGIC  0x43474244   // PERSISTENT_RAM_SIG, "DBGC"

typedef struct {
  UINT32    Magic;
  UINT32    Next;               // where the next byte goes
  UINT32    Bytes;              // how many there are. When the log is full, the oldest byte is at Next.
  UINT8     Text[];
} LOG;

STATIC volatile LOG  *mLog;
STATIC UINT32        mCapacity;

STATIC VOID Use (UINT64 Base, UINT64 Bytes)
{
  mLog      = (volatile LOG *)(UINTN)Base;
  mCapacity = (UINT32)(Bytes - sizeof (LOG));
}

VOID EFIAPI LogOpen (UINT64 Base, UINT64 Bytes)
{
  Use (Base, Bytes);
  mLog->Magic = LOG_MAGIC;
  mLog->Next  = 0;
  mLog->Bytes = 0;
}

RETURN_STATUS EFIAPI SerialPortInitialize (VOID)
{
  CONST PHONE_BOOT  *Boot;
  CONST VOID        *Hob;

  if (mLog == NULL && (Hob = GetFirstGuidHob (&gMadridPhoneGuid)) != NULL) {
    Boot = GET_GUID_HOB_DATA (Hob);
    if (Boot->LogBytes != 0) {
      Use (Boot->Log, Boot->LogBytes);
    }
  }
  return RETURN_SUCCESS;
}

UINTN EFIAPI SerialPortWrite (UINT8 *Buffer, UINTN Bytes)
{
  UINT32  Next;
  UINTN   Index;

  if (mLog == NULL || Buffer == NULL) {
    return Bytes;               // No log is no error.
  }
  for (Index = 0, Next = mLog->Next; Index < Bytes; Index++) {
    mLog->Text[Next] = Buffer[Index];
    Next             = (Next + 1 == mCapacity) ? 0 : Next + 1;
    if (mLog->Bytes < mCapacity) {
      mLog->Bytes++;
    }
  }
  mLog->Next = Next;
  MemoryFence ();
  return Bytes;
}

UINTN EFIAPI SerialPortRead (UINT8 *Buffer, UINTN Bytes)
{
  return 0;
}

BOOLEAN EFIAPI SerialPortPoll (VOID)
{
  return FALSE;
}

RETURN_STATUS EFIAPI SerialPortSetControl (UINT32 Control)
{
  return RETURN_UNSUPPORTED;
}

RETURN_STATUS EFIAPI SerialPortGetControl (UINT32 *Control)
{
  return RETURN_UNSUPPORTED;
}

RETURN_STATUS EFIAPI SerialPortSetAttributes (UINT64 *BaudRate, UINT32 *ReceiveFifoDepth, UINT32 *Timeout,
                                              EFI_PARITY_TYPE *Parity, UINT8 *DataBits, EFI_STOP_BITS_TYPE *StopBits)
{
  return RETURN_UNSUPPORTED;
}
