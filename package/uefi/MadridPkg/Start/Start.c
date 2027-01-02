// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// The first C code of the firmware on the phone. It runs where the boot loader has put the image, finds out which
// memory it may use, and starts the DXE core. Up to the MMU nothing is cached, so the caches must not have older
// contents of the same memory. That is why every range is cleaned before its first write.

#include <Start.h>
#include <PhoneBoot.h>
#include <Guid/FdtHob.h>
#include <Library/ArmLib.h>
#include <Library/ArmMmuLib.h>
#include <Library/ArmSmcLib.h>
#include <Library/BaseLib.h>
#include <Library/BaseMemoryLib.h>
#include <Library/CacheMaintenanceLib.h>
#include <Library/DebugLib.h>
#include <Library/FdtLib.h>
#include <Library/HobLib.h>
#include <Library/IoLib.h>
#include <Library/MemoryAllocationLib.h>
#include <Library/PcdLib.h>
#include <Library/PeCoffLib.h>
#include <Library/PrePiHobListPointerLib.h>
#include <Library/PrePiLib.h>
#include <Library/ResetSystemLib.h>
#include <Library/TimerLib.h>

#define IMAGE_HEADER  64              // of an ARM64 image
#define STACK         SIZE_64KB
#define LARGEST_TREE  SIZE_8MB
#define LONGEST_STOP  60              // in seconds
#define GRACE         5               // seconds that the watchdog may be late
#define BLUE          0xff2060ff      // The firmware runs.
#define RED           0xffff2020      // It has stopped.
#define NORMAL        (EFI_RESOURCE_ATTRIBUTE_PRESENT | EFI_RESOURCE_ATTRIBUTE_INITIALIZED | EFI_RESOURCE_ATTRIBUTE_TESTED)

STATIC MEMORY       mBanks;
STATIC MEMORY       mFree, mLeft;     // without the reservations, and without the image and the tree too
STATIC PHONE_BOOT   mBoot;
STATIC CONST VOID   *mTree;
STATIC UINT64       mImage, mImageEnd, mOwn;
STATIC CONST CHAR8  *mScreen;         // why there is none
STATIC UINT64       mHanded;          // the record of Android, or zero if the boot loader started the image

// From EmbeddedPkg/Library/PrePiLib and the startup code of this module
VOID BuildMemoryTypeInformationHob (VOID);
VOID EFIAPI ProcessLibraryConstructorList (VOID);

// The registers of the watchdog for the processor, and its clock. This is what the public driver of Qualcomm uses.
#define WATCHDOG_CLEAR   0x04
#define WATCHDOG_ENABLE  0x08
#define WATCHDOG_BARK    0x10
#define WATCHDOG_BITE    0x14
#define WATCHDOG_HZ      32765

// The calls with which the secure firmware reads and writes a register for us, as the public driver of Qualcomm makes
// them. The second argument is the number of the others.
#define SCM_READ         0xc2000501
#define SCM_WRITE        0xc2000502
#define SCM_DEBUG        0xc2000109   // 1 and 0: the watchdog restarts the phone without a stage for debugging before it
#define SCM_INTERRUPTED  1            // The call has to go on. This is its function then.
#define SCM_ATTEMPTS     1000
#define DUMP_BITS        0x30         // 0x10: wait for a computer, 0x20: save some of the memory to the storage

// A line in the middle of the screen. Before there are letters it is the first sign of life.
STATIC VOID Show (UINT32 Colour)
{
  UINT32  *Line = (UINT32 *)(UINTN)(mBoot.Screen + MultU64x32 (mBoot.Image.ScreenStride, mBoot.Image.ScreenHeight / 2));
  UINT32  X, Y;

  for (Y = 0; mBoot.ScreenBytes != 0 && Y < mBoot.Image.ScreenHeight / 32; Y++) {
    for (X = 0; X < mBoot.Image.ScreenWidth; X++) {
      Line[X] = Colour;
    }
    Line += mBoot.Image.ScreenStride / 4;
  }
}

// Nothing could go on from here. The log has the reason, if there is one. The watchdog restarts the phone and keeps the
// log. If it does not come, the phone restarts all the same, and nobody has to find the right keys.
STATIC VOID Stop (CONST CHAR8 *Reason)
{
  CONST UINT64  Hertz = GetPerformanceCounterProperties (NULL, NULL);
  CONST UINT64  End   = MAX (mBoot.Restart + GRACE * Hertz, GetPerformanceCounter () + LONGEST_STOP * Hertz);

  DEBUG ((DEBUG_ERROR, "MADRID: stopped: %a\n", Reason));
  Show (RED);
  while (GetPerformanceCounter () < End) {
    CpuPause ();
  }
  ResetCold ();
  CpuDeadLoop ();
}

// The first code is linked for address zero.
VOID EFIAPI StartRelocate (UINT64 Image)
{
  EFI_PEI_FV_HANDLE             Volume = (EFI_PEI_FV_HANDLE)(UINTN)(Image + FixedPcdGet64 (PcdFvBaseAddress));
  EFI_PEI_FILE_HANDLE           File   = NULL;
  PE_COFF_LOADER_IMAGE_CONTEXT  Context;
  VOID                          *Code  = NULL;

  WriteBackInvalidateDataCacheRange ((VOID *)(UINTN)Image, FixedPcdGet32 (PcdFdSize));
  if (EFI_ERROR (FfsFindNextFile (EFI_FV_FILETYPE_SECURITY_CORE, Volume, &File)) ||
      EFI_ERROR (FfsFindSectionData (EFI_SECTION_TE, File, &Code))) {
    CpuDeadLoop ();
  }
  ZeroMem (&Context, sizeof Context);
  Context.Handle    = Code;
  Context.ImageRead = PeCoffLoaderImageReadFromMemory;
  PeCoffLoaderGetImageInfo (&Context);
  if (Context.ImageAddress != (UINTN)Code) {
    Context.ImageAddress = (UINTN)Code;
    PeCoffLoaderRelocateImage (&Context);
  }
  ArmInvalidateInstructionCache ();
}

// The loader has used this memory with its caches on.
STATIC BOOLEAN ReadTree (CONST VOID *Tree)
{
  if (Tree == NULL || ((UINTN)Tree & 7) != 0) {
    return FALSE;
  }
  WriteBackInvalidateDataCacheRange ((VOID *)Tree, EFI_PAGE_SIZE);
  if (FdtCheckHeader (Tree) != 0 || FdtTotalSize (Tree) > LARGEST_TREE) {
    return FALSE;
  }
  WriteBackInvalidateDataCacheRange ((VOID *)Tree, FdtTotalSize (Tree));
  return TRUE;
}

// The memory in which Linux keeps its console for the next start
STATIC VOID FindLog (VOID)
{
  INT32         Node = FdtNodeOffsetByCompatible (mTree, -1, "ramoops"), Length;
  CONST UINT32  *Size;
  UINT64        Base, Bytes;

  if (!NodeRange (mTree, Node, &Base, &Bytes) || (Size = FdtGetProp (mTree, Node, "console-size", &Length)) == NULL ||
      Length != 4) {
    return;
  }
  Bytes = MIN (Bytes, Fdt32ToCpu (ReadUnaligned32 (Size)));
  if (Bytes < EFI_PAGE_SIZE || ((Base | Bytes) & EFI_PAGE_MASK) != 0) {
    return;
  }
  mBoot.Log      = Base;
  mBoot.LogBytes = Bytes;
  WriteBackInvalidateDataCacheRange ((VOID *)(UINTN)Base, Bytes);
  LogOpen (Base, Bytes);
}

STATIC VOID FindScreen (VOID)
{
  CONST PHONE_IMAGE  *Image = &mBoot.Image;
  UINT64             Base, Bytes;

  if (!NodeRange (mTree, FdtPathOffset (mTree, "/reserved-memory/splash_region"), &Base, &Bytes)) {
    mScreen = "the boot loader left none";
  } else if (Image->ScreenWidth == 0 || Image->ScreenHeight == 0 || Image->ScreenStride / 4 < Image->ScreenWidth ||
             Image->ScreenStride % 4 != 0 || ((Base | Bytes) & EFI_PAGE_MASK) != 0) {
    mScreen = "the image does not describe it";
  } else if (MultU64x32 (Image->ScreenStride, Image->ScreenHeight) > Bytes) {
    mScreen = "its memory is too small";
  } else {
    mBoot.Screen      = Base;
    mBoot.ScreenBytes = Bytes;
  }
}

// Zero, or an error of the secure firmware
STATIC INT64 CallSecure (UINTN Function, UINTN Count, UINT64 First, UINT32 *Value)
{
  ARM_SMC_ARGS  Args    = { Function };
  UINTN         Attempt = 0;

  do {
    Args.Arg1 = Count;
    Args.Arg2 = First;
    Args.Arg3 = (Count > 1) ? *Value : 0;
    Args.Arg4 = Args.Arg5 = Args.Arg7 = 0;      // Arg6 stays as an interrupted call has left it.
    ArmCallSmc (&Args);
  } while (Args.Arg0 == SCM_INTERRUPTED && ++Attempt < SCM_ATTEMPTS);
  if (Args.Arg0 == 0 && Count == 1) {
    *Value = (UINT32)Args.Arg1;
  }
  return (INT64)Args.Arg0;
}

// A restart that keeps the memory also keeps a mark for the boot programs. The boot loader leaves it so that they would
// wait for a computer without end then, with a black screen. So it is cleared with the same two calls that Linux makes
// before a normal restart. It is a register, nothing is stored.
STATIC VOID StopDumps (VOID)
{
  INT32         Node = FdtNodeOffsetByCompatible (mTree, -1, "qcom,scm"), Length;
  CONST UINT32  *Place;
  UINT32        Offset, Mark = 0;
  UINT64        Base, Bytes;
  INT64         Status;

  if (Node < 0 || (Place = FdtGetProp (mTree, Node, "qcom,dload-mode", &Length)) == NULL || Length != 8 ||
      !NodeRange (mTree, FdtNodeOffsetByPhandle (mTree, Fdt32ToCpu (ReadUnaligned32 (Place))), &Base, &Bytes) ||
      (Offset = Fdt32ToCpu (ReadUnaligned32 (Place + 1))) % 4 != 0 || Bytes < 4 || Offset > Bytes - 4) {
    DEBUG ((DEBUG_ERROR, "MADRID: no place of the dump mark\n"));
    return;
  }
  Base       += Offset;
  mBoot.Dump  = PhoneDumpRefused;
  if ((Status = CallSecure (SCM_READ, 1, Base, &mBoot.DumpMark)) != 0) {
    DEBUG ((DEBUG_ERROR, "MADRID: dump mark at 0x%lx: refused to read it, %ld\n", Base, Status));
    return;
  }
  if ((Status = CallSecure (SCM_DEBUG, 2, 1, &Mark)) != 0 || (Status = CallSecure (SCM_WRITE, 2, Base, &Mark)) != 0 ||
      (Status = CallSecure (SCM_READ, 1, Base, &Mark)) != 0) {
    DEBUG ((DEBUG_ERROR, "MADRID: dump mark at 0x%lx: 0x%x, refused to change it, %ld\n", Base, mBoot.DumpMark, Status));
    return;
  }
  mBoot.Dump = ((Mark & DUMP_BITS) == 0) ? PhoneDumpOff : PhoneDumpOn;
  DEBUG ((DEBUG_ERROR, "MADRID: dump mark at 0x%lx: 0x%x, now 0x%x\n", Base, mBoot.DumpMark, Mark));
}

// From now on the phone restarts after a while, whatever happens to the firmware or the kernel. This restart keeps the
// memory, while a command for a restart or the power key alone would lose the log.
STATIC VOID StartWatchdog (VOID)
{
  CONST UINT32  Ticks = mBoot.Image.Seconds * WATCHDOG_HZ;
  UINT64        Base, Bytes;

  if (mBoot.Image.Seconds == 0) {
    return;
  }
  if (mBoot.Dump != PhoneDumpOff) {
    DEBUG ((DEBUG_ERROR, "MADRID: no watchdog, its restart could wait for a computer without end\n"));
    return;
  }
  if (!NodeRange (mTree, FdtNodeOffsetByCompatible (mTree, -1, "qcom,msm-watchdog"), &Base, &Bytes) ||
      Bytes < WATCHDOG_BITE + 4) {
    DEBUG ((DEBUG_ERROR, "MADRID: no watchdog\n"));
    return;
  }
  MmioWrite32 (Base + WATCHDOG_ENABLE, 0);
  MmioWrite32 (Base + WATCHDOG_BARK, Ticks);
  MmioWrite32 (Base + WATCHDOG_BITE, Ticks);
  MmioWrite32 (Base + WATCHDOG_CLEAR, 1);
  MmioWrite32 (Base + WATCHDOG_ENABLE, 1);
  mBoot.Restart = GetPerformanceCounter () + MultU64x32 (GetPerformanceCounterProperties (NULL, NULL), mBoot.Image.Seconds);
  DEBUG ((DEBUG_ERROR, "MADRID: watchdog at 0x%lx, restart in %u s\n", Base,
    MmioRead32 (Base + WATCHDOG_BITE) / WATCHDOG_HZ));
}

// DarwinBoot takes any free place for XNU, and the device tree of XNU names one bank. So the DXE core only hears about
// this bank, and about the memory that the firmware itself is in.
STATIC VOID ChooseMemory (VOID)
{
  CONST RANGE  Bank = { mBoot.Image.DramBase, mBoot.Image.DramBase + mBoot.Image.DramBytes };
  CONST RANGE  Here = { mImage, mOwn + FixedPcdGet32 (PcdSystemMemoryUefiRegionSize) };
  UINTN        Index;

  if (mBoot.Image.DramBytes == 0) {
    return;                     // There is no kernel in the image.
  }
  for (Index = 0; Index < mBanks.Count; Index++) {
    if (mBanks.Row[Index].Base == Bank.Base && mBanks.Row[Index].End == Bank.End) {
      break;
    }
  }
  if (Index == mBanks.Count) {
    Stop ("the phone has other memory than the image was made for");
  }
  if (mOwn < mImageEnd) {
    Stop ("the memory behind the image is in use");
  }
  if (!KeepMemory (&mFree, &Bank, (Bank.Base <= Here.Base && Here.End <= Bank.End) ? &Bank : &Here)) {
    Stop ("the device tree has too many ranges");
  }
}

// Keep what Android handed over away from everything that the firmware and its drivers use. XNU looks for it at the
// place that the image names, so one of an earlier start must not be there when the boot loader started the image.
STATIC VOID KeepRecord (VOID)
{
  CONST UINT64  Base = mBoot.Image.Record, End = Base + RECORD_BYTES;

  if (Base == 0) {
    return;                     // This XNU does not ask for it.
  }
  if ((Base & EFI_PAGE_MASK) != 0 || End < Base || !IsFree (&mFree, Base, End) || (Base < mImageEnd && mImage < End) ||
      (Base < (UINTN)mTree + FdtTotalSize (mTree) && (UINTN)mTree < End)) {
    Stop ("there is no room for the record of Android");
  }
  if (mHanded != 0 && mHanded != Base) {
    Stop ("the record of Android is at another place");
  }
  WriteBackInvalidateDataCacheRange ((VOID *)(UINTN)Base, RECORD_BYTES);
  if (mHanded == 0) {
    ZeroMem ((VOID *)(UINTN)Base, EFI_PAGE_SIZE);
  } else if (*(UINT64 *)(UINTN)Base != PASS_MAGIC || *(UINT64 *)(UINTN)(Base + RECORD_MAP) != MAP_MAGIC) {
    Stop ("the record of Android is damaged");
  }
  if (!TakeMemory (&mFree, Base, End)) {
    Stop ("the device tree has too many ranges");
  }
}

// Still on the small stack in front of the volume. Returns the top of the new one.
UINT64 EFIAPI StartPrepare (CONST VOID *Tree, UINT64 Image, UINT64 Handed)
{
  CONST UINT32  Bytes = FixedPcdGet32 (PcdSystemMemoryUefiRegionSize);

  CopyMem (&mBoot.Image, (CONST VOID *)(UINTN)(Image + IMAGE_HEADER), sizeof mBoot.Image);
  mHanded   = Handed;
  mImage    = Image;
  mImageEnd = Image + FixedPcdGet32 (PcdFdSize);
  if (!ReadTree (Tree)) {
    Stop ("x0 is no device tree");
  }
  mTree = Tree;
  FindLog ();
  FindScreen ();
  if (mBoot.Image.Magic != PHONE_MAGIC || mBoot.Image.Version != PHONE_VERSION ||
      mBoot.Image.FirmwareBytes != FixedPcdGet32 (PcdFdSize)) {
    Stop ("the image has no valid record");
  }
  Show (BLUE);
  StopDumps ();
  StartWatchdog ();
  if (mBoot.Image.PayloadBytes != 0) {
    if (mBoot.Image.PayloadOffset != FixedPcdGet32 (PcdFdSize) || mBoot.Image.PayloadBytes > SIZE_1GB) {
      Stop ("the payload is not behind the firmware");
    }
    mBoot.Payload = mImageEnd;
    mImageEnd    += ALIGN_VALUE (mBoot.Image.PayloadBytes, EFI_PAGE_SIZE);
  }
  if (!FindMemory (mTree, &mBanks, &mFree)) {
    Stop ("the device tree has no usable memory");
  }
  if (!IsFree (&mFree, mImage, mImageEnd)) {
    Stop ("the image is not in free memory");
  }
  KeepRecord ();
  CopyMem (&mLeft, &mFree, sizeof mLeft);
  if (!TakeMemory (&mLeft, mImage, mImageEnd) ||
      !TakeMemory (&mLeft, (UINTN)mTree, (UINTN)mTree + FdtTotalSize (mTree)) ||
      (mOwn = PickMemory (&mLeft, Bytes, mImageEnd)) == 0) {
    Stop ("there is no room for the firmware");
  }
  ChooseMemory ();
  WriteBackInvalidateDataCacheRange ((VOID *)(UINTN)mOwn, Bytes);
  return mOwn + Bytes;
}

STATIC VOID Map (ARM_MEMORY_REGION_DESCRIPTOR *Row, UINT64 Base, UINT64 Bytes, ARM_MEMORY_REGION_ATTRIBUTES Attributes)
{
  Row->PhysicalBase = Row->VirtualBase = Base;
  Row->Length       = Bytes;
  Row->Attributes   = Attributes;
}

// Free memory for the DXE core, the log and the screen without a cache, and nothing else.
STATIC VOID DeclareMemory (VOID)
{
  ARM_MEMORY_REGION_DESCRIPTOR  *Table = AllocateZeroPool ((mFree.Count + 3) * sizeof *Table), *Row = Table;
  UINTN                         Index;

  if (Table == NULL) {
    Stop ("there is no room for the memory map");
  }
  for (Index = 0; Index < mFree.Count; Index++) {
    CONST RANGE  *Range = &mFree.Row[Index];

    DEBUG ((DEBUG_INFO, "MADRID: memory 0x%lx-0x%lx\n", Range->Base, Range->End));
    BuildResourceDescriptorHob (EFI_RESOURCE_SYSTEM_MEMORY, NORMAL | EFI_RESOURCE_ATTRIBUTE_WRITE_BACK_CACHEABLE,
      Range->Base, Range->End - Range->Base);
    Map (Row++, Range->Base, Range->End - Range->Base, ARM_MEMORY_REGION_ATTRIBUTE_WRITE_BACK);
  }
  if (mBoot.LogBytes != 0) {
    BuildResourceDescriptorHob (EFI_RESOURCE_MEMORY_RESERVED, NORMAL | EFI_RESOURCE_ATTRIBUTE_WRITE_COMBINEABLE,
      mBoot.Log, mBoot.LogBytes);
    Map (Row++, mBoot.Log, mBoot.LogBytes, ARM_MEMORY_REGION_ATTRIBUTE_UNCACHED_UNBUFFERED);
  }
  if (mBoot.ScreenBytes != 0) {
    BuildResourceDescriptorHob (EFI_RESOURCE_MEMORY_RESERVED, NORMAL | EFI_RESOURCE_ATTRIBUTE_WRITE_COMBINEABLE,
      mBoot.Screen, mBoot.ScreenBytes);
    Map (Row++, mBoot.Screen, mBoot.ScreenBytes, ARM_MEMORY_REGION_ATTRIBUTE_UNCACHED_UNBUFFERED);
  }
  if (EFI_ERROR (ArmConfigureMmu (Table, NULL, NULL))) {
    Stop ("the MMU cannot be configured");
  }
}

// The memory of the boot loader is used again later, and with it its copy of the tree.
STATIC VOID KeepTree (VOID)
{
  UINTN   Pages = EFI_SIZE_TO_PAGES ((UINTN)FdtTotalSize (mTree) + FixedPcdGet32 (PcdDeviceTreeAllocationPadding));
  UINT64  Copy  = (UINTN)AllocatePages (Pages);

  if (Copy == 0 || FdtOpenInto (mTree, (VOID *)(UINTN)Copy, (INT32)EFI_PAGES_TO_SIZE (Pages)) != 0) {
    Stop ("there is no room for the device tree");
  }
  BuildGuidDataHob (&gFdtHobGuid, &Copy, sizeof Copy);
}

VOID EFIAPI StartMain (VOID)
{
  CONST UINT32  Bytes  = FixedPcdGet32 (PcdSystemMemoryUefiRegionSize);
  UINT64        Volume = mImage + FixedPcdGet64 (PcdFvBaseAddress);

  PrePeiSetHobList (HobConstructor ((VOID *)(UINTN)mOwn, Bytes, (VOID *)(UINTN)mOwn, (VOID *)(UINTN)(mOwn + Bytes - STACK)));
  ProcessLibraryConstructorList ();
  DEBUG ((DEBUG_ERROR, "MADRID: image 0x%lx-0x%lx, device tree 0x%lx, own memory 0x%lx, EL%d\n", mImage, mImageEnd,
    (UINT64)(UINTN)mTree, mOwn, ArmReadCurrentEL () >> 2));
  if (mHanded != 0) {
    DEBUG ((DEBUG_ERROR, "MADRID: record of Android 0x%lx, %a\n", mHanded,
      mBoot.Image.Record != 0 ? "kept for XNU" : "which this XNU does not take"));
  }
  if (mScreen != NULL) {
    DEBUG ((DEBUG_ERROR, "MADRID: no screen: %a\n", mScreen));
  }
  KeepTree ();
  DeclareMemory ();
  BuildMemoryTypeInformationHob ();
  BuildStackHob (mOwn + Bytes - STACK, STACK);
  BuildCpuHob (ArmGetPhysicalAddressBits (), FixedPcdGet8 (PcdPrePiCpuIoSize));
  BuildMemoryAllocationHob (mImage, mImageEnd - mImage, EfiBootServicesData);
  BuildGuidDataHob (&gMadridPhoneGuid, &mBoot, sizeof mBoot);
  SetBootMode (BOOT_WITH_FULL_CONFIGURATION);
  BuildFvHob (Volume, FixedPcdGet32 (PcdFvSize));
  if (EFI_ERROR (DecompressFirstFv ()) || EFI_ERROR (LoadDxeCoreFromFv (NULL, SIZE_128KB))) {
    Stop ("the volume of the firmware is damaged");
  }
  Stop ("the DXE core came back");
}
