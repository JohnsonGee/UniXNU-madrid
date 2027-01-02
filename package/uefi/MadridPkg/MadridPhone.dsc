# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee
#
# UEFI for the phone itself. The boot loader starts it like a Linux kernel, with the device tree in x0. It only uses what
# is on already: the processor with its timer and interrupt controller, memory and the picture on the screen. The files
# of UniXNU follow the firmware in the same image, see tools/phone_image.py. tools/firmware.py builds the firmware.

[Defines]
  PLATFORM_NAME           = MadridPhone
  PLATFORM_GUID           = B94C3F7A-62D1-4E0B-A5C8-17E2D86F3A90
  PLATFORM_VERSION        = 0.1
  DSC_SPECIFICATION       = 0x0001001C
  OUTPUT_DIRECTORY        = Build/MadridPhone
  SUPPORTED_ARCHITECTURES = AARCH64
  BUILD_TARGETS           = DEBUG
  SKUID_IDENTIFIER        = DEFAULT
  FLASH_DEFINITION        = MadridPkg/MadridPhone.fdf

!include MadridPkg/Common.dsc.inc

[LibraryClasses]
  ArmMonitorLib|ArmPkg/Library/ArmMonitorLib/ArmMonitorLib.inf
  DebugLib|MdePkg/Library/BaseDebugLibSerialPort/BaseDebugLibSerialPort.inf
  IoLib|MdePkg/Library/BaseIoLibIntrinsic/BaseIoLibIntrinsic.inf
  # The clock of the phone is behind the power controller. This one starts at SOURCE_DATE_EPOCH.
  RealTimeClockLib|EmbeddedPkg/Library/VirtualRealTimeClockLib/VirtualRealTimeClockLib.inf
  SerialPortLib|MadridPkg/Library/LogLib/LogLib.inf

[LibraryClasses.common.DXE_RUNTIME_DRIVER]
  DebugLib|MdePkg/Library/DxeRuntimeDebugLibSerialPort/DxeRuntimeDebugLibSerialPort.inf

[PcdsFixedAtBuild]
  # The device tree of the phone says smc.
  gArmTokenSpaceGuid.PcdMonitorConduitHvc|FALSE

[Components]
  # Start, memory and hand-over from the loader
  MadridPkg/Start/Start.inf {
    <LibraryClasses>
      ExtractGuidedSectionLib|EmbeddedPkg/Library/PrePiExtractGuidedSectionLib/PrePiExtractGuidedSectionLib.inf
      MemoryAllocationLib|EmbeddedPkg/Library/PrePiMemoryAllocationLib/PrePiMemoryAllocationLib.inf
      PrePiHobListPointerLib|ArmPlatformPkg/Library/PrePiHobListPointerLib/PrePiHobListPointerLib.inf
      PrePiLib|EmbeddedPkg/Library/PrePiLib/PrePiLib.inf
      NULL|MdeModulePkg/Library/LzmaCustomDecompressLib/LzmaCustomDecompressLib.inf
  }
  EmbeddedPkg/RealTimeClockRuntimeDxe/RealTimeClockRuntimeDxe.inf

  # The screen as the boot loader left it, and the files of UniXNU
  MadridPkg/PayloadDxe/PayloadDxe.inf
  MadridPkg/ScreenDxe/ScreenDxe.inf
