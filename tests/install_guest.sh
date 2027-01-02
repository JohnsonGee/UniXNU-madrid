#!/bin/sh
# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

# The first and only program of the virtual machine of tools/install_test.py. It plays Android: the programs getprop
# and service, the battery and the partitions are made up, the kernel, dm-default-key and F2FS are real.
/bin/busybox --install -s /bin
export PATH=/bin
mount -t proc proc /proc; mount -t sysfs sysfs /sys; mount -t devtmpfs dev /dev; mount -t tmpfs tmp /tmp
mount -t tmpfs power /sys/class/power_supply; mkdir /sys/class/power_supply/battery
part=$(sed -n 's/.*part=\([a-z]*\).*/\1/p' /proc/cmdline)
KEY=$(printf '9f3c1a2b%02x' $(seq 10 21) | cut -c1-112)0123456789abcdef    # both halves must differ
FILE=/data/unixnu/ios.img
MAP=/data/unixnu/ios.map
STOCK=/data/unixnu/recovery_b.img

by_name() { grep -l "^PARTNAME=$1\$" /sys/class/block/*/uevent | sed 's|.*block/\(.*\)/uevent|/dev/\1|'; }
USERDATA=$(by_name userdata)
RECOVERY=$(by_name recovery_b)
MISC=$(by_name misc)
METADATA=$(by_name metadata)

phone() {
    mkdir -p /tmp/phone; cd /tmp/phone
    echo madrid > ro.product.device; echo OS4.0.37.0.XEOCNXM > ro.build.version.incremental
    echo 1 > current; echo 1 > active; echo 1 > successful; echo 0 > merge
    echo 80 > /sys/class/power_supply/battery/capacity; cd /
}

well() {                                      # a phone that can take iOS
    phone; dd if=/dev/zero of=$MISC bs=4096 count=1 conv=notrunc 2>/dev/null
    [ -d /metadata/ota ] && printf '\020\005' > /metadata/ota/state       # no state, but another field
}

# expect NAME STATUS WORDS COMMAND...: the command has to end with the status and say the words
expect() {
    name=$1 status=$2 words=$3; shift 3
    "$@" > /tmp/said 2>&1; got=$?
    if [ $got = $status ] && grep -q -- "$words" /tmp/said; then echo "pass: $name"
    else echo "FAIL: $name: status $got"; cat /tmp/said; fi
}

refuse() {                                    # refuse NAME PROBLEM COMMAND... and make the phone well again
    name=$1 problem=$2; shift 2
    expect "$name" 1 "^problem: $problem\$" "$@"
    [ "$(grep -c ^problem: /tmp/said)" = 1 ] || { echo "FAIL: $name: more than one problem"; cat /tmp/said; }
    well
}

unwell() {                                    # unwell PROGRAM COMMAND...: each state that forbids the command
    echo 0 > /tmp/phone/active; refuse "$2: another slot is next" slot "$@"
    echo 0 > /tmp/phone/successful; refuse "$2: slot is not proven" slot "$@"
    echo 0 > /tmp/phone/current; expect "$2: both sources name other slots" 1 "^problem: slot" "$@"; well
    echo 2 > /tmp/phone/merge; refuse "$2: update is not merged" update "$@"
    printf '\010\001\020\005' > /metadata/ota/state; refuse "$2: update has begun" update "$@"
    printf boot-recovery | dd of=$MISC conv=notrunc 2>/dev/null; refuse "$2: recovery has a command" command "$@"
    echo OS4.0.99.0.XEOCNXM > /tmp/phone/ro.build.version.incremental; refuse "$2: unknown release" release "$@"
}

start_data() {
    options=noatime,discard,fsync_mode=nobarrier,inlinecrypt,checkpoint_merge,gc_merge,atgc$1
    mount -t f2fs -o $options /dev/dm-0 /data || echo "FAIL: mount of data"
}

use() {                                       # use NAME COUNT: files of 2 MiB, of which every second one goes
    mkdir -p /data/app/$1; i=0
    while [ $i -lt $2 ]; do dd if=/dev/urandom of=/data/app/$1/$i bs=1M count=2 2>/dev/null; i=$((i + 1)); done; sync
    i=0; while [ $i -lt $2 ]; do rm /data/app/$1/$i; i=$((i + 2)); done; sync
    (cd /data/app; find . -type f ! -name sums | sort | xargs sha256sum > sums); sync
}

intact() { (cd /data/app && sha256sum -c sums > /dev/null 2>&1); }

made() {                                      # made NAME FILE DISK RECOVERY: what the program says that is changed
    expect "$1" 0 "^change file $2 " mdr-install list
    grep -q "^change disk $3 " /tmp/said && grep -q "^change recovery_a no " /tmp/said &&
        grep -q "^change recovery_b $4 " /tmp/said || { echo "FAIL: $1"; cat /tmp/said; }
}

stock() { [ "$(sha256sum < $RECOVERY)" = "$(cat /data/stock)" ]; }

SIZE=$(cat /sys/class/block/${USERDATA#/dev/}/size)
LAYER="default-key aes-xts-plain64 $KEY 0 $USERDATA 0 3 allow_discards sector_size:4096 iv_large_sectors"
layer() { dmsetup create userdata --noudevsync --table "0 $SIZE $LAYER" || echo "FAIL: dm"; }
if [ $part = serve ]; then                    # for tools/install_power.py, which says what to do
    on() { layer && start_data; }
    off() { umount /data && dmsetup remove --noudevsync userdata; }
    stty -echo; phone; echo "=== 0"
    while read -r line; do eval "$line"; echo "=== $?"; done
fi
layer
if [ $part = first ]; then mkfs.f2fs -f -q /dev/dm-0 > /dev/null; mkfs.f2fs -f -q $METADATA > /dev/null; fi
mount -t f2fs $METADATA /metadata || echo "FAIL: mount of metadata"
mkdir -p /metadata/ota
start_data; well
case $part in
first)
    sha256sum < $RECOVERY > /data/stock; dd if=/dev/zero of=/large bs=1M count=28 2>/dev/null
    use a ${FILES:-60}; mkdir /data/holes; guest holes /data/holes || echo "FAIL: holes"; sync
    expect "check" 0 "^sizes 64 128" mdr-install check /image
    expect "an image that leaves no room" 1 "^problem: entry" mdr-install check /large
    expect "nothing to verify" 1 "^none" mdr-install verify; made "nothing is changed" no no no
    expect "nothing to restore" 0 "^nothing" mdr-install restore
    expect "nothing to remove" 0 "^removed" mdr-install remove
    unwell mdr-install create /image 64
    echo 49 > /sys/class/power_supply/battery/capacity; refuse "low battery" battery mdr-install create /image 64
    expect "a size that is not offered" 1 "^problem: size" mdr-install create /image 65
    [ -e /data/unixnu ] && echo "FAIL: something was made"
    expect "create" 0 "^kept" mdr-install create /image 64; made "a file without a disk" yes no no
    expect "create again" 1 "a file already" mdr-install create /image 64
    expect "switch without a disk" 1 "not finished" mdr-install switch /image
    unwell mdr-install write /contents
    head -c 700000 /contents > /tmp/short
    expect "contents that end early" 1 "^failed: run" mdr-install write /tmp/short
    tr '\001' '\002' < /contents > /tmp/short
    expect "other contents" 1 "^problem: contents" mdr-install write /tmp/short
    made "nothing finished by them" yes no no
    expect "write" 0 "^finished$" mdr-install write /contents; made "a file with a disk" yes yes no
    expect "write again" 0 "^finished before" mdr-install write /contents
    expect "verify" 0 "^disk: finished" mdr-install verify
    rm -f $FILE 2>/dev/null; expect "delete without the flag" 0 "^kept" mdr-install verify
    unwell mdr-install switch /image; expect "a large image" 1 "^problem: entry" mdr-install switch /large
    stock || echo "FAIL: recovery"; touch /data/alive || echo "FAIL: data was stopped"
    made "before the switch" yes yes no; blockdev --setro $RECOVERY
    expect "switch" 0 "^ready" mdr-install switch /image; [ -e $STOCK ] || echo "FAIL: no copy"
    touch /data/dead 2>/dev/null && echo "FAIL: data was not stopped";;
second)
    intact && echo "pass: files of Android after iOS wrote" || echo "FAIL: files of Android"
    made "after iOS" yes yes yes; stock && echo "FAIL: recovery has no entry"
    expect "restore" 0 "^recovery_b: was restored" mdr-install restore
    stock && echo "pass: recovery is as it was" || echo "FAIL: recovery"; made "after the restore" yes yes no
    expect "restore again" 0 "^nothing" mdr-install restore
    [ -z "$(ls /data/unixnu | grep -v '^ios\.')" ] || echo "FAIL: copies are left"
    expect "verify after a start" 0 "^kept" mdr-install verify
    use b ${FILES:-60}; guest clean /data $FILE; expect "verify after use and cleaning" 0 "^kept" mdr-install verify
    guest unlock $FILE; expect "the flag comes back" 0 "^kept" mdr-install verify
    rm -f $FILE 2>/dev/null; expect "delete without the flag" 0 "^kept" mdr-install verify
    expect "switch" 0 "^ready" mdr-install switch /image;;
third)
    intact && echo "pass: files of Android after iOS wrote" || echo "FAIL: files of Android"
    cp $RECOVERY /tmp/entry; dd if=/dev/urandom of=$RECOVERY bs=4096 count=1 conv=notrunc,fsync 2>/dev/null
    sha256sum < $RECOVERY > /tmp/other
    expect "another program wrote recovery" 0 "written by another program" mdr-install restore
    [ "$(sha256sum < $RECOVERY)" = "$(cat /tmp/other)" ] && made "its contents stay" yes yes no || echo "FAIL: recovery"
    dd if=/tmp/entry of=$RECOVERY bs=1M conv=fsync 2>/dev/null
    expect "an entry without a copy" 1 "File exists" mdr-install switch /image
    dd if=/data/unixnu/recovery.old of=$RECOVERY bs=1M conv=fsync 2>/dev/null; stock || echo "FAIL: the old copy"
    umount /data; start_data ,checkpoint=disable
    refuse "switch before the update is committed" update mdr-install switch /image
    umount /data; start_data
    expect "verify after the update" 0 "^kept" mdr-install verify
    cp $MAP /tmp/map; guest unpin $FILE; expect "not pinned" 1 "^loose" mdr-install verify
    expect "switch with a file that is not pinned" 1 "^loose" mdr-install switch /image
    guest unlock $FILE; dd if=$FILE of=/tmp/part bs=1M count=8 2>/dev/null
    dd if=/tmp/part of=$FILE bs=1M conv=notrunc 2>/dev/null; sync       # the same bytes, which F2FS puts elsewhere
    expect "moved" 1 "^moved" mdr-install verify; made "a file that moved" moved unknown no
    expect "switch with a moved file" 1 "^moved" mdr-install switch /image
    expect "write to a moved file" 1 "^moved" mdr-install write /contents
    cmp -s $MAP /tmp/map && echo "pass: the map stays as it was" || echo "FAIL: the map was changed"
    guest unlock $FILE; mv $FILE /data/old; expect "deleted" 1 "^gone" mdr-install verify
    expect "switch with a deleted file" 1 "^gone" mdr-install switch /image
    echo other > $FILE; expect "replaced" 1 "^replaced" mdr-install verify
    guest copy-mark /data/old $FILE; expect "replaced with the mark of the old file" 1 "^replaced" mdr-install verify
    expect "switch with a replaced file" 1 "^replaced" mdr-install switch /image
    rm $FILE /data/old; expect "remove the rest" 0 "^removed" mdr-install remove
    expect "nothing is left" 1 "^none" mdr-install verify; [ -e /data/unixnu ] && echo "FAIL: the folder is left"
    mkdir /data/unixnu; echo half > $FILE; expect "not finished" 1 "^unfinished" mdr-install verify
    before=$(stat -f -c %a /data); expect "create over it" 0 "^kept" mdr-install create /image 64
    expect "write" 0 "^finished$" mdr-install write /contents
    mv $MAP /tmp/own; expect "create over a disk whose map is gone" 1 "map is gone" mdr-install create /image 64
    cp /tmp/map $MAP; expect "map of another file" 1 "^replaced" mdr-install verify
    cp /tmp/own $MAP; expect "its own map" 0 "^disk: finished" mdr-install verify
    expect "remove a whole file" 0 "^removed" mdr-install remove; sync
    [ $((before - $(stat -f -c %a /data))) -lt 256 ] && echo "pass: the space is back" || echo "FAIL: space"
    stock && intact && echo "pass: files of Android" || echo "FAIL: files of Android";;
esac
echo "done: $part"; poweroff -f
