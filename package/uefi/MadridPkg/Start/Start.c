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
#include <Library/BaseLib.h>
#include <Library/BaseMemoryLib.h>
#include <Library/CacheMaintenanceLib.h>
#include <Library/DebugLib.h>
#include <Library/FdtLib.h>
#include <Library/HobLib.h>
#include <Library/MemoryAllocationLib.h>
#include <Library/PcdLib.h>
#include <Library/PeCoffLib.h>
#include <Library/PrePiHobListPointerLib.h>
#include <Library/PrePiLib.h>
#include <Library/ResetSystemLib.h>

#define IMAGE_HEADER  64              // of an ARM64 image
#define STACK         SIZE_64KB
#define LARGEST_TREE  SIZE_8MB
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

// Nothing on the phone could go on from here. The log has the reason, if there is one. Who came from Android gets back
// there, which is what a restart does.
STATIC VOID Stop (CONST CHAR8 *Reason)
{
  DEBUG ((DEBUG_ERROR, "MADRID: stopped: %a\n", Reason));
  if (mHanded != 0) {
    ResetCold ();
  }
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
