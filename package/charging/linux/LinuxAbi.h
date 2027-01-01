// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Binary interface of the vendor kernel (6.18.21-android17-5, arm64, 4 KiB) as
// far as its charging modules use it. Sizes and offsets were read from the BTF
// of that kernel. Every function that a module calls is exported as lx_<name>.
#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define LX_AT(type, field, offset) _Static_assert(offsetof(struct type, field) == (offset), #type "." #field)
#define LX_SIZE(type, bytes) _Static_assert(sizeof(struct type) == (bytes), #type)

enum { LX_EPERM = 1, LX_ENOENT = 2, LX_EIO = 5, LX_ENXIO = 6, LX_ENOMEM = 12, LX_ENODEV = 19, LX_EINVAL = 22,
       LX_ENOSPC = 28, LX_ERANGE = 34, LX_ENODATA = 61, LX_EOVERFLOW = 75, LX_ETIMEDOUT = 110,
       LX_EPROBE_DEFER = 517 };
enum { LX_HZ = 250 };
#define LX_MSEC 1000000ull
#define LX_JIFFY (1000 * LX_MSEC / LX_HZ)

struct lx_list { struct lx_list *next, *prev; };

struct lx_work {
    uint64_t data;  // bit 0 is set while the work is pending
    struct lx_list entry;
    void (*func)(struct lx_work *);
};
LX_SIZE(lx_work, 32);

struct lx_timer {
    void *next, **pprev;  // pprev is not NULL while the timer runs
    uint64_t expires;
    void (*function)(struct lx_timer *);
    uint32_t flags;
};
LX_SIZE(lx_timer, 40);

struct lx_delayed_work {
    struct lx_work work;
    struct lx_timer timer;
    struct lx_workqueue *wq;
    int cpu;
    uint64_t reserved[2];
};
LX_SIZE(lx_delayed_work, 104);

struct lx_alarm {
    uint64_t node[3];
    int64_t expires;
    uint64_t hrtimer[8];
    void (*function)(struct lx_alarm *, int64_t now);
    int type, state;  // type 0 counts wall clock time, type 1 time since boot
    void *data;
};
LX_SIZE(lx_alarm, 120);
LX_AT(lx_alarm, function, 96);

struct lx_mutex {
    uint64_t owner;
    uint32_t wait_lock, osq;
    struct lx_list waiters;
    uint64_t oem;
};
LX_SIZE(lx_mutex, 40);

struct lx_swait_head { uint32_t lock; struct lx_list tasks; };
LX_SIZE(lx_swait_head, 24);
struct lx_completion { uint32_t done; struct lx_swait_head wait; };
LX_SIZE(lx_completion, 32);

struct lx_wait_head { uint32_t lock; struct lx_list head; };
LX_SIZE(lx_wait_head, 24);
struct lx_wait_entry {
    uint32_t flags;
    void *task, *func;
    struct lx_list entry;
};
LX_SIZE(lx_wait_entry, 40);

struct lx_rwsem { uint64_t count, owner; uint32_t osq, wait_lock; struct lx_list waiters; uint64_t vendor[3]; };
LX_SIZE(lx_rwsem, 64);
struct lx_notifier {
    int (*call)(struct lx_notifier *, unsigned long, void *);
    struct lx_notifier *next;
    int priority;
};
LX_SIZE(lx_notifier, 24);
struct lx_notifier_head { struct lx_rwsem rwsem; struct lx_notifier *head; };
LX_SIZE(lx_notifier_head, 72);

struct lx_attribute { const char *name; uint16_t mode; };
LX_SIZE(lx_attribute, 16);
struct lx_attribute_group {
    const char *name;
    uint16_t (*visible)(void *, struct lx_attribute *, int);
    void *bin_visible, *bin_size;
    struct lx_attribute **attrs;
    void **bin_attrs;
};
LX_SIZE(lx_attribute_group, 48);
struct lx_device;
struct lx_device_attribute {
    struct lx_attribute attr;
    intptr_t (*show)(struct lx_device *, struct lx_device_attribute *, char *);
    intptr_t (*store)(struct lx_device *, struct lx_device_attribute *, const char *, size_t);
};
LX_SIZE(lx_device_attribute, 32);

struct lx_kobject { const char *name; struct lx_list entry; struct lx_kobject *parent; uint64_t rest[8]; };
LX_SIZE(lx_kobject, 96);

struct lx_property { const char *name; int length; const void *value; struct lx_property *next; uint64_t attr[9]; };
LX_SIZE(lx_property, 104);

struct lx_node {
    const char *name;  // without the unit address
    uint32_t phandle;
    const char *full_name;
    uint64_t fwnode[9];
    struct lx_property *properties, *dead;
    struct lx_node *parent, *child, *sibling;
    struct lx_kobject kobj;
    uint64_t flags;
    void *data;
};
LX_SIZE(lx_node, 248);
LX_AT(lx_node, properties, 96);

struct lx_device {
    struct lx_kobject kobj;
    struct lx_device *parent;
    void *priv;
    const char *init_name;
    const void *type, *bus;
    void *driver, *platform_data, *driver_data;
    uint64_t gap1[75];
    struct lx_node *of_node;
    void *fwnode;
    uint32_t devt, id;
    uint64_t gap2[3];
    const void *class;
    const struct lx_attribute_group **groups;
    uint64_t gap3[13];
};
LX_SIZE(lx_device, 928);
LX_AT(lx_device, driver_data, 152);
LX_AT(lx_device, of_node, 760);
LX_AT(lx_device, class, 808);

struct lx_platform_device { const char *name; int id; struct lx_device dev; uint64_t rest[9]; };
LX_SIZE(lx_platform_device, 1016);

struct lx_i2c_client {
    uint16_t flags, addr;
    char name[20];
    struct lx_i2c_adapter *adapter;
    struct lx_device dev;
    int init_irq, irq;
    uint64_t rest[4];
};
LX_SIZE(lx_i2c_client, 1000);
struct lx_i2c_msg { uint16_t addr, flags, len; uint8_t *buf; };
LX_SIZE(lx_i2c_msg, 16);

struct lx_of_id { char name[32], type[32], compatible[128]; const void *data; };
LX_SIZE(lx_of_id, 200);
struct lx_i2c_id { char name[24]; uint64_t data; };
LX_SIZE(lx_i2c_id, 32);

struct lx_driver {
    const char *name;
    const void *bus;
    void *owner;
    const char *mod_name;
    bool suppress;
    int probe_type;
    const struct lx_of_id *of_match;
    void *rest[16];
};
LX_SIZE(lx_driver, 176);
struct lx_platform_driver {
    int (*probe)(struct lx_platform_device *);
    void (*remove)(struct lx_platform_device *);
    void (*shutdown)(struct lx_platform_device *);
    void *suspend, *resume;
    struct lx_driver driver;
    uint64_t rest[3];
};
LX_SIZE(lx_platform_driver, 240);
struct lx_i2c_driver {
    uint32_t class;
    int (*probe)(struct lx_i2c_client *);
    void (*remove)(struct lx_i2c_client *);
    void (*shutdown)(struct lx_i2c_client *);
    void *alert, *command;
    struct lx_driver driver;
    const struct lx_i2c_id *id_table;
    uint64_t rest[5];
};
LX_SIZE(lx_i2c_driver, 272);

union lx_power_value { int intval; const char *strval; };
struct lx_power_supply;
struct lx_power_desc {
    const char *name;
    int type;
    uint8_t behaviours;
    uint32_t charge_types, usb_types;
    const int *properties;
    size_t count;
    int (*get)(struct lx_power_supply *, int, union lx_power_value *);
    int (*set)(struct lx_power_supply *, int, const union lx_power_value *);
    int (*writable)(struct lx_power_supply *, int);
    void (*external_changed)(struct lx_power_supply *);
    bool no_thermal;
    int apm;
    uint64_t reserved;
};
LX_SIZE(lx_power_desc, 88);
struct lx_power_config { void *fwnode, *drv_data; const struct lx_attribute_group **groups; void *rest[4]; };
LX_SIZE(lx_power_config, 56);
struct lx_power_supply {
    const struct lx_power_desc *desc;
    void *names[4], *drv_data;
    struct lx_device dev;
    uint64_t rest[38];
};
LX_SIZE(lx_power_supply, 1280);

struct lx_cooling;
struct lx_cooling_ops {
    int (*max)(struct lx_cooling *, unsigned long *);
    int (*current)(struct lx_cooling *, unsigned long *);
    int (*set)(struct lx_cooling *, unsigned long);
    void *rest[4];
};
struct lx_cooling {
    int id;
    const char *type;
    unsigned long max_state;
    struct lx_device device;
    struct lx_node *np;
    void *devdata, *stats;
    const struct lx_cooling_ops *ops;
    uint64_t rest[11];
};
LX_SIZE(lx_cooling, 1072);
LX_AT(lx_cooling, devdata, 960);

struct lx_zone;
struct lx_zone_ops { void *bind; int (*get_temp)(struct lx_zone *, int *); void *rest[9]; };
LX_SIZE(lx_zone_ops, 88);
struct lx_zone {
    int id;
    char type[20];
    uint64_t gap1[137];
    void *devdata;
    uint64_t gap2[7];
    struct lx_zone_ops ops;
    uint64_t gap3[28];
};
LX_SIZE(lx_zone, 1496);
LX_AT(lx_zone, devdata, 1120);
LX_AT(lx_zone, ops, 1184);

// The state of a variadic call, laid out as the AArch64 va_list
struct lx_va { const uint64_t *stack; const char *gr_top, *vr_top; int gr_offs, vr_offs; };
LX_SIZE(lx_va, 32);

// The start of lx_module_data once modules are installed. Offsets count from
// there. The addresses are those of the kernel file, before its slide.
struct lx_image {
    uint64_t magic, code, data;
    uint32_t code_bytes, data_bytes;
    uint32_t modules;                       // their entry points, ending with NULL
    uint32_t tree, tree_bytes;              // the cut device tree
    uint32_t relocations, relocation_count; // offsets of 64-bit addresses
    uint32_t reserved;
};
LX_SIZE(lx_image, 56);
#define LX_IMAGE_MAGIC 0x3147414d49584cull  // LXIMAG1

// Shared between the parts of the runtime
int lx_format(char *out, size_t size, const char *format, struct lx_va *va);
bool lx_same(const char *a, const char *b);
void *lx_zalloc(size_t size);
char *lx_copy_string(const char *text);
const struct lx_property *lx_property(const struct lx_node *node, const char *name);
void lx_list_init(struct lx_list *list);
void lx_list_append(struct lx_list *entry, struct lx_list *head);
void lx_list_remove(struct lx_list *entry);
bool lx_runtime_start(void);
// Runs the handlers of an interrupt on a thread of their own.
bool lx_defer(void (*call)(void *), void *context);
