// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Publishes a disk of links/StorageDisk.h to IOStorageFamily, which finds the file systems on it.
// The device takes writes if its disk was unlocked. Otherwise they are refused before they reach the queue.
#pragma once
#include "links/HashTree.h"

class IOService;
class IOWorkLoop;
class MdrBlockDevice;

// Register the class. IOStorageFamily is an extension, so this has to wait until it is loaded.
// Repeating it does nothing.
bool mdr_block_register();

// The SHA-256 of XNU, which uses the instructions of the CPU.
void mdr_block_hash(const void *data, size_t bytes, uint8_t digest[MDR_SHA256_BYTES]);

// Publish the disk below the provider. NULL after a failure. The gate of the loop serializes everything that
// uses the queue of the disk, so all disks of a link and its owner share the loop. The name appears in the name of
// the media. With a tree, which has to be open for this disk, every read goes through it, and XNU may take a volume of
// the disk as its root. Such a disk cannot be unlocked. XNU may take a volume of an unlocked disk for its data. The
// disk, the tree and what they point to must stay until mdr_block_close has returned true.
MdrBlockDevice *mdr_block_open(IOService *provider, IOWorkLoop *loop, const MdrDisk *disk, MdrHashTree *tree,
                               const char *name);

// End the disk and clear the pointer. Later requests fail, also those of clients that still hold the
// device. On failure repeat close.
bool mdr_block_close(MdrBlockDevice **device);
