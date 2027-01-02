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
OUT=/metadata/unixnu

by_name() { grep -l "^PARTNAME=$1\$" /sys/class/block/*/uevent | sed 's|.*block/\(.*\)/uevent|/dev/\1|'; }
USERDATA=$(by_name userdata)
MISC=$(by_name misc)
METADATA=$(by_name metadata)

well() {                                      # a phone that can take iOS
    mkdir -p /tmp/phone; cd /tmp/phone
    echo madrid > ro.product.device; echo OS4.0.37.0.XEOCNXM > ro.build.version.incremental
    echo 1 > current; echo 1 > active; echo 1 > successful; echo 0 > merge
    echo 80 > /sys/class/power_supply/battery/capacity
    dd if=/dev/zero of=$MISC bs=4096 count=1 conv=notrunc 2>/dev/null
    [ -d /metadata/ota ] && printf '\020\005' > /metadata/ota/state       # no state, but another field
    cd /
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

give() {                                      # hand map and pass to the host, which has no reader for F2FS
    for name in ios.map ios.pass; do echo "begin $name"; base64 $OUT/$name; echo "end $name"; done
}

SIZE=$(cat /sys/class/block/${USERDATA#/dev/}/size)
LAYER="default-key aes-xts-plain64 $KEY 0 $USERDATA 0 3 allow_discards sector_size:4096 iv_large_sectors"
dmsetup create userdata --noudevsync --table "0 $SIZE $LAYER" || echo "FAIL: dm"
if [ $part = first ]; then mkfs.f2fs -f -q /dev/dm-0 > /dev/null; mkfs.f2fs -f -q $METADATA > /dev/null; fi
mount -t f2fs $METADATA /metadata || echo "FAIL: mount of metadata"
mkdir -p /metadata/ota $OUT
start_data; well
case $part in
first)
    use a ${FILES:-60}; mkdir /data/holes; guest holes /data/holes || echo "FAIL: holes"; sync
    expect "check" 0 "^sizes 64 128" mdr-install check /image
    expect "nothing to verify" 1 "^none" mdr-install verify
    unwell mdr-install create /image 64
    echo 49 > /sys/class/power_supply/battery/capacity; refuse "low battery" battery mdr-install create /image 64
    expect "a size that is not offered" 1 "^problem: size" mdr-install create /image 65
    [ -e /data/unixnu ] && echo "FAIL: something was made"
    expect "create" 0 "^kept" mdr-install create /image 64
    expect "create again" 1 "a map already" mdr-install create /image 64
    expect "verify" 0 "^kept" mdr-install verify
    rm -f $FILE 2>/dev/null; expect "delete without the flag" 0 "^kept" mdr-install verify
    unwell mdr-install switch /image $OUT
    expect "pass on the data partition" 1 "cannot be on the data" mdr-install switch /image /data/app
    mount -o remount,ro /metadata; expect "pass cannot be written" 1 "Read-only" mdr-install switch /image $OUT
    mount -o remount,rw /metadata; touch /data/alive || echo "FAIL: data was stopped"
    expect "switch" 0 "^ready" mdr-install switch /image $OUT
    touch /data/dead 2>/dev/null && echo "FAIL: data was not stopped"; give;;
second)
    intact && echo "pass: files of Android after iOS wrote" || echo "FAIL: files of Android"
    expect "verify after a start" 0 "^kept" mdr-install verify
    use b ${FILES:-60}; guest clean /data $FILE; expect "verify after use and cleaning" 0 "^kept" mdr-install verify
    guest unlock $FILE; expect "the flag comes back" 0 "^kept" mdr-install verify
    rm -f $FILE 2>/dev/null; expect "delete without the flag" 0 "^kept" mdr-install verify
    expect "switch" 0 "^ready" mdr-install switch /image $OUT; give;;
third)
    intact && echo "pass: files of Android after iOS wrote" || echo "FAIL: files of Android"
    umount /data; start_data ,checkpoint=disable
    refuse "switch before the update is committed" update mdr-install switch /image $OUT
    umount /data; start_data
    expect "verify after the update" 0 "^kept" mdr-install verify
    cp $MAP /tmp/map; guest unpin $FILE; expect "not pinned" 1 "^loose" mdr-install verify
    expect "switch with a file that is not pinned" 1 "^loose" mdr-install switch /image $OUT
    guest unlock $FILE; dd if=$FILE of=/tmp/part bs=1M count=8 2>/dev/null
    dd if=/tmp/part of=$FILE bs=1M conv=notrunc 2>/dev/null; sync       # the same bytes, which F2FS puts elsewhere
    expect "moved" 1 "^moved" mdr-install verify
    expect "switch with a moved file" 1 "^moved" mdr-install switch /image $OUT
    cmp -s $MAP /tmp/map && echo "pass: the map stays as it was" || echo "FAIL: the map was changed"
    guest unlock $FILE; mv $FILE /data/old; expect "deleted" 1 "^gone" mdr-install verify
    expect "switch with a deleted file" 1 "^gone" mdr-install switch /image $OUT
    echo other > $FILE; expect "replaced" 1 "^replaced" mdr-install verify
    guest copy-mark /data/old $FILE; expect "replaced with the mark of the old file" 1 "^replaced" mdr-install verify
    expect "switch with a replaced file" 1 "^replaced" mdr-install switch /image $OUT
    rm $FILE /data/old; expect "remove the rest" 0 "^removed" mdr-install remove
    expect "nothing is left" 1 "^none" mdr-install verify; [ -e /data/unixnu ] && echo "FAIL: the folder is left"
    mkdir /data/unixnu; echo half > $FILE; expect "not finished" 1 "^unfinished" mdr-install verify
    expect "create over it" 1 "File exists" mdr-install create /image 64
    expect "remove" 0 "^removed" mdr-install remove
    before=$(stat -f -c %a /data); expect "create" 0 "^kept" mdr-install create /image 64
    cp /tmp/map $MAP; expect "map of another file" 1 "^replaced" mdr-install verify
    expect "remove a whole file" 0 "^removed" mdr-install remove; sync
    [ $((before - $(stat -f -c %a /data))) -lt 256 ] && echo "pass: the space is back" || echo "FAIL: space"
    intact && echo "pass: files of Android" || echo "FAIL: files of Android";;
esac
echo "done: $part"; poweroff -f
