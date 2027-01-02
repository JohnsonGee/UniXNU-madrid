#!/bin/sh
# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

# The first and only program of the virtual machine of tools/install_test.py. It plays Android: the programs getprop
# and service, the battery, the partitions and what install/module takes are made up. The kernel, dm-default-key and
# F2FS are real.
/bin/busybox --install -s /bin
export PATH=/bin
mount -t proc proc /proc; mount -t sysfs sysfs /sys; mount -t devtmpfs dev /dev; mount -t tmpfs tmp /tmp
mount -t tmpfs power /sys/class/power_supply; mkdir /sys/class/power_supply/battery
part=$(sed -n 's/.*part=\([a-z]*\).*/\1/p' /proc/cmdline)
KEY=$(printf '9f3c1a2b%02x' $(seq 10 21) | cut -c1-112)0123456789abcdef    # both halves must differ
FILE=/data/unixnu/ios.img
MAP=/data/unixnu/ios.map
DEVICE=/dev/unixnu                            # a file here, and the module on a phone
RECORD=13631488                               # bytes at its end: MDR_RECORD_BYTES

by_name() { grep -l "^PARTNAME=$1\$" /sys/class/block/*/uevent | sed 's|.*block/\(.*\)/uevent|/dev/\1|'; }
USERDATA=$(by_name userdata)
MISC=$(by_name misc)
METADATA=$(by_name metadata)

phone() {
    mkdir -p /tmp/phone; cd /tmp/phone
    echo madrid > ro.product.device; echo OS4.0.37.0.XEOCNXM > ro.build.version.incremental
    echo 1 > current; echo 1 > active; echo 1 > successful; echo 0 > merge
    echo 80 > /sys/class/power_supply/battery/capacity; cd /
    : > $DEVICE; grep -q "^firmware " /proc/mounts || mount -t tmpfs firmware /sys/firmware
    { printf '\320\015\376\355\000\001\000\000'; head -c 65528 /image; } > /sys/firmware/fdt     # a tree by its first words
}

handed() {                                    # what was handed over: compared, and the record for the other side
    image=$(($(stat -c %s $DEVICE) - RECORD - 2097152))
    [ $image = $(stat -c %s /image) ] && head -c $image $DEVICE | cmp - /image &&
        tail -c +$((image + 1)) $DEVICE | head -c 65536 | cmp - /sys/firmware/fdt &&
        echo "record: $(tail -c $RECORD $DEVICE | gzip | base64 -w0)" || echo "FAIL: what was handed over"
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

made() {                                      # made NAME FILE DISK: what the program says that is changed
    expect "$1" 0 "^change file $2 " mdr-install list
    grep -q "^change disk $3 " /tmp/said || { echo "FAIL: $1"; cat /tmp/said; }
}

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
    use a ${FILES:-60}; mkdir /data/holes; guest holes /data/holes || echo "FAIL: holes"; sync
    expect "check" 0 "^sizes 64 128" mdr-install check
    expect "nothing to verify" 1 "^none" mdr-install verify; made "nothing is changed" no no
    expect "nothing to remove" 0 "^removed" mdr-install remove
    unwell mdr-install create 64
    echo 49 > /sys/class/power_supply/battery/capacity; refuse "low battery" battery mdr-install create 64
    expect "a size that is not offered" 1 "^problem: size" mdr-install create 65
    [ -e /data/unixnu ] && echo "FAIL: something was made"
    expect "create" 0 "^kept" mdr-install create 64; made "a file without a disk" yes no
    expect "create again" 1 "a file already" mdr-install create 64
    expect "switch without a disk" 1 "not finished" mdr-install switch /image
    unwell mdr-install write /contents
    head -c 700000 /contents > /tmp/short
    expect "contents that end early" 1 "^failed: run" mdr-install write /tmp/short
    tr '\001' '\002' < /contents > /tmp/short
    expect "other contents" 1 "^problem: contents" mdr-install write /tmp/short
    made "nothing finished by them" yes no
    expect "write" 0 "^finished$" mdr-install write /contents; made "a file with a disk" yes yes
    expect "write again" 0 "^finished before" mdr-install write /contents
    expect "verify" 0 "^disk: finished" mdr-install verify
    rm -f $FILE 2>/dev/null; expect "delete without the flag" 0 "^kept" mdr-install verify
    unwell mdr-install switch /image
    expect "no image" 1 "^failed: /none" mdr-install switch /none
    for bytes in 0 100 296 2000000; do
        head -c $bytes /image > /tmp/short; refuse "an image of $bytes bytes" entry mdr-install switch /tmp/short
    done
    refuse "something else than an image" entry mdr-install switch /contents
    rm /sys/firmware/fdt; refuse "no device tree" tree mdr-install switch /image
    echo >> /sys/firmware/fdt; refuse "a device tree of another length" tree mdr-install switch /image
    rm $DEVICE; expect "no module" 1 "^failed: $DEVICE" mdr-install switch /image
    ln -s /dev/full $DEVICE; expect "a module without memory" 1 "^failed: entry" mdr-install switch /image; rm $DEVICE; well
    touch /data/alive || echo "FAIL: data was stopped"
    expect "switch" 0 "^ready: reboot unixnu$" mdr-install switch /image; handed
    touch /data/dead 2>/dev/null && echo "FAIL: data was not stopped";;
second)
    intact && echo "pass: files of Android after iOS wrote" || echo "FAIL: files of Android"
    made "after iOS" yes yes; expect "verify after a start" 0 "^kept" mdr-install verify
    use b ${FILES:-60}; guest clean /data $FILE; expect "verify after use and cleaning" 0 "^kept" mdr-install verify
    guest unlock $FILE; expect "the flag comes back" 0 "^kept" mdr-install verify
    rm -f $FILE 2>/dev/null; expect "delete without the flag" 0 "^kept" mdr-install verify
    expect "switch" 0 "^ready" mdr-install switch /image; handed;;
third)
    intact && echo "pass: files of Android after iOS wrote" || echo "FAIL: files of Android"
    umount /data; start_data ,checkpoint=disable
    refuse "switch before the update is committed" update mdr-install switch /image
    umount /data; start_data
    expect "verify after the update" 0 "^kept" mdr-install verify
    cp $MAP /tmp/map; guest unpin $FILE; expect "not pinned" 1 "^loose" mdr-install verify
    expect "switch with a file that is not pinned" 1 "^loose" mdr-install switch /image
    guest unlock $FILE; dd if=$FILE of=/tmp/part bs=1M count=8 2>/dev/null
    dd if=/tmp/part of=$FILE bs=1M conv=notrunc 2>/dev/null; sync       # the same bytes, which F2FS puts elsewhere
    expect "moved" 1 "^moved" mdr-install verify; made "a file that moved" moved unknown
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
    before=$(stat -f -c %a /data); expect "create over it" 0 "^kept" mdr-install create 64
    expect "write" 0 "^finished$" mdr-install write /contents
    mv $MAP /tmp/own; expect "create over a disk whose map is gone" 1 "map is gone" mdr-install create 64
    cp /tmp/map $MAP; expect "map of another file" 1 "^replaced" mdr-install verify
    cp /tmp/own $MAP; expect "its own map" 0 "^disk: finished" mdr-install verify
    expect "remove a whole file" 0 "^removed" mdr-install remove; sync
    [ $((before - $(stat -f -c %a /data))) -lt 256 ] && echo "pass: the space is back" || echo "FAIL: space"
    intact && echo "pass: files of Android" || echo "FAIL: files of Android";;
esac
echo "done: $part"; poweroff -f
