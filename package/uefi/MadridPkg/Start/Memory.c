// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// What the boot loader says about the memory of the phone. Linux gets the same tree and has no other source either.
// Most reservations belong to another processor or to the hypervisor. Even a speculative access to them can stop the
// phone, so nothing outside of the list that is made here gets mapped.

#include <Start.h>
#include <Library/BaseLib.h>
#include <Library/BaseMemoryLib.h>
#include <Library/FdtLib.h>

#define ALIGNMENT  SIZE_2MB

STATIC UINT64 Cells (CONST UINT32 *Value, INT32 Count)
{
  UINT64  Number = 0;

  while (Count-- > 0) {
    Number = Number << 32 | Fdt32ToCpu (ReadUnaligned32 (Value++));
  }
  return Number;
}

// Range number Index of reg. FALSE behind the last one. A range that overflows comes back as empty and at the top.
STATIC BOOLEAN Reg (CONST VOID *Tree, INT32 Parent, INT32 Node, INT32 Index, RANGE *Range, BOOLEAN *Valid)
{
  INT32         Address = FdtAddressCells (Tree, Parent), Size = FdtSizeCells (Tree, Parent), Length;
  CONST UINT32  *Value  = FdtGetProp (Tree, Node, "reg", &Length);
  INT32         Stride  = Address + Size;
  UINT64        Bytes;

  if (Value == NULL) {
    return FALSE;
  }
  if (Address < 1 || Address > 2 || Size < 1 || Size > 2 || Length % (Stride * 4) != 0) {
    *Valid = FALSE;
    return FALSE;
  }
  if ((Index + 1) * Stride * 4 > Length) {
    return FALSE;
  }
  Value      += Index * Stride;
  Range->Base = Cells (Value, Address);
  Bytes       = Cells (Value + Address, Size);
  Range->End  = Range->Base + Bytes;
  if (Range->End < Range->Base) {
    *Valid = FALSE;
    return FALSE;
  }
  return TRUE;
}

STATIC BOOLEAN Enabled (CONST VOID *Tree, INT32 Node)
{
  CONST CHAR8  *Status = FdtGetProp (Tree, Node, "status", NULL);

  return Status == NULL || AsciiStrCmp (Status, "okay") == 0 || AsciiStrCmp (Status, "ok") == 0;
}

STATIC BOOLEAN AddBank (MEMORY *Banks, RANGE Bank)
{
  UINTN  Index;

  Bank.Base = ALIGN_VALUE (Bank.Base, EFI_PAGE_SIZE);
  Bank.End &= ~(UINT64)EFI_PAGE_MASK;
  if (Bank.Base >= Bank.End) {
    return TRUE;                // The loader leaves placeholders without a size.
  }
  for (Index = 0; Index < Banks->Count; Index++) {
    if (Bank.Base < Banks->Row[Index].End && Banks->Row[Index].Base < Bank.End) {
      return FALSE;
    }
  }
  if (Banks->Count == MEMORY_RANGES) {
    return FALSE;
  }
  Banks->Row[Banks->Count++] = Bank;
  return TRUE;
}

BOOLEAN TakeMemory (MEMORY *Free, UINT64 Base, UINT64 End)
{
  UINTN  Index;
  RANGE  Old;

  Base &= ~(UINT64)EFI_PAGE_MASK;
  End   = (End > MAX_UINT64 - EFI_PAGE_MASK) ? MAX_UINT64 : ALIGN_VALUE (End, EFI_PAGE_SIZE);
  for (Index = 0; Index < Free->Count; ) {
    Old = Free->Row[Index];
    if (End <= Old.Base || Old.End <= Base) {
      Index++;
    } else if (Old.Base < Base && End < Old.End) {
      if (Free->Count == MEMORY_RANGES) {
        return FALSE;
      }
      Free->Row[Index++].End       = Base;
      Free->Row[Free->Count].Base  = End;
      Free->Row[Free->Count++].End = Old.End;
    } else if (Old.Base < Base) {
      Free->Row[Index++].End = Base;
    } else if (End < Old.End) {
      Free->Row[Index++].Base = End;
    } else {
      Free->Row[Index] = Free->Row[--Free->Count];
    }
  }
  return TRUE;
}

BOOLEAN IsFree (CONST MEMORY *Free, UINT64 Base, UINT64 End)
{
  UINTN  Index;

  for (Index = 0; Index < Free->Count; Index++) {
    if (Free->Row[Index].Base <= Base && Base < End && End <= Free->Row[Index].End) {
      return TRUE;
    }
  }
  return FALSE;
}

UINT64 PickMemory (CONST MEMORY *Free, UINT64 Bytes, UINT64 After)
{
  UINT64  Best = 0, Base;
  UINTN   Index;

  for (Index = 0; Index < Free->Count; Index++) {
    Base = ALIGN_VALUE (MAX (Free->Row[Index].Base, After), ALIGNMENT);
    if (Base != 0 && Base < Free->Row[Index].End && Free->Row[Index].End - Base >= Bytes &&
        (Best == 0 || Base < Best)) {
      Best = Base;
    }
  }
  return (Best == 0 && After != 0) ? PickMemory (Free, Bytes, 0) : Best;
}

BOOLEAN NodeRange (CONST VOID *Tree, INT32 Node, UINT64 *Base, UINT64 *Bytes)
{
  RANGE    Range;
  BOOLEAN  Valid = TRUE;

  if (Node < 0 || !Enabled (Tree, Node) ||
      !Reg (Tree, FdtParentOffset (Tree, Node), Node, 0, &Range, &Valid) || Range.Base == Range.End) {
    return FALSE;
  }
  *Base  = Range.Base;
  *Bytes = Range.End - Range.Base;
  return TRUE;
}

BOOLEAN KeepMemory (MEMORY *Free, CONST RANGE *One, CONST RANGE *Other)
{
  CONST RANGE  *Low = (One->Base < Other->Base) ? One : Other, *High = (Low == One) ? Other : One;

  return TakeMemory (Free, 0, Low->Base) && TakeMemory (Free, High->End, MAX_UINT64) &&
         (Low->End >= High->Base || TakeMemory (Free, Low->End, High->Base));
}

BOOLEAN FindMemory (CONST VOID *Tree, MEMORY *Banks, MEMORY *Free)
{
  INT32        Parent, Node, Index;
  CONST CHAR8  *Type;
  RANGE        Range;
  BOOLEAN      Valid = TRUE;
  UINT64       Base, Bytes;

  Banks->Count = 0;
  for (Node = FdtFirstSubnode (Tree, 0); Node >= 0; Node = FdtNextSubnode (Tree, Node)) {
    Type = FdtGetProp (Tree, Node, "device_type", NULL);
    if (Type == NULL || AsciiStrCmp (Type, "memory") != 0 || !Enabled (Tree, Node)) {
      continue;
    }
    for (Index = 0; Reg (Tree, 0, Node, Index, &Range, &Valid); Index++) {
      Valid = Valid && AddBank (Banks, Range);
    }
  }
  if (!Valid || Banks->Count == 0) {
    return FALSE;
  }
  CopyMem (Free, Banks, sizeof *Free);

  for (Index = 0; Index < FdtGetNumberOfReserveMapEntries (Tree); Index++) {
    if (FdtGetReserveMapEntry (Tree, Index, &Base, &Bytes) != 0 || Base + Bytes < Base ||
        !TakeMemory (Free, Base, Base + Bytes)) {
      return FALSE;
    }
  }
  // A node without reg asks for memory that Linux may place. Nobody has done that yet.
  Parent = FdtPathOffset (Tree, "/reserved-memory");
  if (Parent < 0) {
    return FALSE;
  }
  for (Node = FdtFirstSubnode (Tree, Parent); Node >= 0; Node = FdtNextSubnode (Tree, Node)) {
    if (!Enabled (Tree, Node)) {
      continue;
    }
    for (Index = 0; Reg (Tree, Parent, Node, Index, &Range, &Valid); Index++) {
      Valid = Valid && TakeMemory (Free, Range.Base, Range.End);
    }
  }
  return Valid;
}
