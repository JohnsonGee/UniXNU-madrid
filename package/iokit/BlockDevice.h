// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Publishes a disk of links/StorageDisk.h to IOStorageFamily, which finds the file systems on it.
// The device is read-only. A request to write is refused before it reaches the queue.
#pragma once
#include "links/StorageDisk.h"

class IOService;
class IOWorkLoop;
class MdrBlockDevice;

// Register the class. IOStorageFamily is an extension, so this has to wait until it is loaded.
// Repeating it does nothing.
bool mdr_block_register();

// Publish the disk below the provider. NULL after a failure. The gate of the loop serializes everything that
// uses the queue of the disk, so all disks of a link and its owner share the loop. The name appears in the name of
// the media. The disk and what it points to must stay until mdr_block_close has returned true.
MdrBlockDevice *mdr_block_open(IOService *provider, IOWorkLoop *loop, const MdrDisk *disk, const char *name);

// End the disk and clear the pointer. Later requests fail, also those of clients that still hold the
// device. On failure repeat close.
bool mdr_block_close(MdrBlockDevice **device);
