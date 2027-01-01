// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Device tree, drivers, buses and exported attributes of the Linux runtime.
#include "charging/linux/LinuxAbi.h"
#include "charging/linux/LinuxPort.h"

size_t lx_strlen(const char *s);
int lx_strncmp(const char *a, const char *b, size_t n);
void *lx_memcpy(void *out, const void *in, size_t n);
void lx_kfree(const void *memory);
intptr_t lx_sized_strscpy(char *out, const char *in, size_t size);

static void *error(int number) { return (void *)(intptr_t)-number; }

// Device tree
static uint32_t be32(const void *p)
{
    const uint8_t *b = p;
    return (uint32_t)b[0] << 24 | (uint32_t)b[1] << 16 | (uint32_t)b[2] << 8 | b[3];
}

static struct lx_node *root;

static struct lx_node *next_node(const struct lx_node *n)
{
    if (!n) return root;
    if (n->child) return n->child;
    for (; n; n = n->parent) if (n->sibling) return n->sibling;
    return NULL;
}

static bool unflatten(const uint8_t *fdt, size_t size)
{
    if (size < 40 || be32(fdt) != 0xd00dfeed || be32(fdt + 4) > size) return false;
    size = be32(fdt + 4);
    const uint32_t structure = be32(fdt + 8), strings = be32(fdt + 12), length = be32(fdt + 36);
    if (structure > size || length > size - structure || strings >= size) return false;
    const uint8_t *p = fdt + structure, *const end = p + length;
    struct lx_node *at = NULL;
    while (end - p >= 4) {
        const uint32_t token = be32(p);
        p += 4;
        if (token == 1) {
            const char *const name = (const char *)p;
            size_t n = 0;
            while (p + n < end && p[n]) ++n;
            if (p + n >= end) return false;
            p += (n + 4) & ~3ull;
            struct lx_node *const node = lx_zalloc(sizeof *node);
            if (!node) return false;
            size_t unit = 0;
            while (unit < n && name[unit] != '@') ++unit;
            char *const plain = lx_zalloc(unit + 1);
            if (!plain) return false;
            node->name = lx_memcpy(plain, name, unit);
            node->full_name = name;
            node->parent = at;
            if (at) {
                struct lx_node **last = &at->child;
                while (*last) last = &(*last)->sibling;
                *last = node;
            } else if (!root) root = node;
            else return false;
            at = node;
        } else if (token == 2) {
            if (!at) return false;
            at = at->parent;
        } else if (token == 3) {
            if (!at || end - p < 8) return false;
            const uint32_t n = be32(p), name = be32(p + 4);
            p += 8;
            if (n > (size_t)(end - p) || name >= size - strings) return false;
            struct lx_property *const property = lx_zalloc(sizeof *property);
            if (!property) return false;
            *property = (struct lx_property){(const char *)fdt + strings + name, (int)n, p, at->properties, {0}};
            at->properties = property;
            if (lx_same(property->name, "phandle") && n == 4) at->phandle = be32(p);
            p += (n + 3) & ~3u;
        } else if (token == 9) return root && !at;
        else if (token != 4) return false;
    }
    return false;
}

struct lx_property *lx_of_find_property(const struct lx_node *n, const char *name, int *length)
{
    if (!n) return NULL;
    for (struct lx_property *p = n->properties; p; p = p->next) {
        if (!lx_same(p->name, name)) continue;
        if (length) *length = p->length;
        return p;
    }
    return NULL;
}
const struct lx_property *lx_property(const struct lx_node *n, const char *name)
{
    return lx_of_find_property(n, name, NULL);
}
const void *lx_of_get_property(const struct lx_node *n, const char *name, int *length)
{
    const struct lx_property *const p = lx_of_find_property(n, name, length);
    return p ? p->value : NULL;
}
bool lx_of_property_read_bool(const struct lx_node *n, const char *name) { return lx_property(n, name); }

int lx_of_property_count_elems_of_size(const struct lx_node *n, const char *name, int size)
{
    const struct lx_property *const p = lx_property(n, name);
    if (!p) return -LX_EINVAL;
    if (!p->length) return -LX_ENODATA;
    return p->length % size ? -LX_EINVAL : p->length / size;
}

static int cells(const struct lx_node *n, const char *name, size_t size, size_t min, size_t max,
                 const struct lx_property **out)
{
    const struct lx_property *const p = lx_property(n, name);
    if (!p) return -LX_EINVAL;
    if (!p->length) return -LX_ENODATA;
    if ((size_t)p->length < min * size) return -LX_EOVERFLOW;
    *out = p;
    if (!max) return (int)min;
    const size_t count = (size_t)p->length / size;
    return (int)(count < max ? count : max);
}
int lx_of_property_read_variable_u32_array(const struct lx_node *n, const char *name, uint32_t *out, size_t min,
                                           size_t max)
{
    const struct lx_property *p;
    const int count = cells(n, name, 4, min, max, &p);
    for (int i = 0; i < count; ++i) out[i] = be32((const uint8_t *)p->value + 4 * i);
    return count;
}
int lx_of_property_read_variable_u8_array(const struct lx_node *n, const char *name, uint8_t *out, size_t min,
                                          size_t max)
{
    const struct lx_property *p;
    const int count = cells(n, name, 1, min, max, &p);
    for (int i = 0; i < count; ++i) out[i] = ((const uint8_t *)p->value)[i];
    return count;
}
int lx_of_property_read_u32_index(const struct lx_node *n, const char *name, uint32_t index, uint32_t *out)
{
    const struct lx_property *p;
    const int count = cells(n, name, 4, (size_t)index + 1, 0, &p);
    if (count < 0) return count;
    *out = be32((const uint8_t *)p->value + 4 * index);
    return 0;
}
int lx_of_property_read_string_helper(const struct lx_node *n, const char *name, const char **out, size_t count,
                                      int skip)
{
    const struct lx_property *const p = lx_property(n, name);
    if (!p) return -LX_EINVAL;
    const char *s = p->value, *const end = s + p->length;
    int i = 0;
    for (; s < end && (!out || i < skip + (int)count); ++i) {
        const char *const text = s;
        while (s < end && *s) ++s;
        if (s++ == end) return -84;  // EILSEQ
        if (out && i >= skip) *out++ = text;
    }
    i -= skip;
    return i <= 0 ? -LX_ENODATA : i;
}
int lx_of_property_read_string(const struct lx_node *n, const char *name, const char **out)
{
    const int count = lx_of_property_read_string_helper(n, name, out, 1, 0);
    return count < 0 ? count : 0;
}

int lx_of_device_is_compatible(const struct lx_node *n, const char *want)
{
    const char *have;
    for (int i = 0; lx_of_property_read_string_helper(n, "compatible", &have, 1, i) > 0; ++i)
        if (lx_same(have, want)) return 1;
    return 0;
}
struct lx_node *lx_of_find_node_by_name(const struct lx_node *from, const char *name)
{
    struct lx_node *n = next_node(from);
    while (n && !lx_same(n->name, name)) n = next_node(n);
    return n;
}
struct lx_node *lx_of_find_node_opts_by_path(const char *path, const char **options)
{
    if (options) *options = NULL;
    struct lx_node *n = root;
    while (n && *path == '/' && path[1]) {
        const char *const part = ++path;
        while (*path && *path != '/') ++path;
        const size_t length = (size_t)(path - part);
        for (n = n->child; n; n = n->sibling)
            if (lx_strlen(n->full_name) == length && !lx_strncmp(n->full_name, part, length)) break;
    }
    return n;
}
void *lx___dev_fwnode(struct lx_device *dev) { return dev->of_node ? dev->of_node->fwnode : NULL; }

// Devices and drivers
enum { MAX_DEVICES = 48, MAX_DRIVERS = 48, MAX_EXPORTS = 96, MAX_SUPPLIES = 12, MAX_COOLING = 4, MAX_PINS = 12 };
struct Bound {
    struct lx_node *node;
    struct lx_i2c_adapter *adapter;  // NULL for a platform device
    struct lx_i2c_client *client;
    struct lx_platform_device *platform;
    bool bound, refused;
};
struct lx_i2c_adapter { uint32_t bus; };
static struct Bound devices[MAX_DEVICES];
static unsigned device_count;
static const struct lx_platform_driver *platform_drivers[MAX_DRIVERS];
static const struct lx_i2c_driver *i2c_drivers[MAX_DRIVERS];
static unsigned platform_driver_count, i2c_driver_count;

static bool enabled(const struct lx_node *n)
{
    const char *status;
    return lx_of_property_read_string(n, "status", &status) || lx_same(status, "ok") || lx_same(status, "okay");
}

static const struct lx_of_id *matches(const struct lx_driver *driver, const struct lx_node *n)
{
    for (const struct lx_of_id *id = driver->of_match; id && id->compatible[0]; ++id)
        if (lx_of_device_is_compatible(n, id->compatible)) return id;
    return NULL;
}

static int bind(struct Bound *d, const struct lx_platform_driver *driver)
{
    if (!d->platform) {
        if (!(d->platform = lx_zalloc(sizeof *d->platform))) return -LX_ENOMEM;
        d->platform->name = d->platform->dev.kobj.name = d->node->name;
        d->platform->id = -1;
        d->platform->dev.of_node = d->node;
    }
    d->platform->dev.driver = (void *)(uintptr_t)&driver->driver;
    return driver->probe(d->platform);
}

static int bind_client(struct Bound *d, const struct lx_i2c_driver *driver, const char *compatible)
{
    uint32_t address;
    if (lx_of_property_read_u32_index(d->node, "reg", 0, &address) || address > 0x7f) return -LX_EINVAL;
    if (!d->client) {
        if (!(d->client = lx_zalloc(sizeof *d->client))) return -LX_ENOMEM;
        d->client->addr = (uint16_t)address;
        d->client->adapter = d->adapter;
        d->client->dev.of_node = d->node;
        d->client->dev.kobj.name = d->node->full_name;
        // Linux names a client after its compatible without the vendor.
        const char *name = compatible;
        for (const char *p = compatible; *p; ++p) if (*p == ',') name = p + 1;
        lx_sized_strscpy(d->client->name, name, sizeof d->client->name);
    }
    d->client->dev.driver = (void *)(uintptr_t)&driver->driver;
    return driver->probe(d->client);
}

static bool probing;
unsigned linux_probe(void)
{
    unsigned bound = 0;
    bool progress = !probing;
    probing = true;
    while (progress) {
        progress = false;
        for (unsigned i = 0; i < device_count; ++i) {
            struct Bound *const d = &devices[i];
            const unsigned drivers = d->adapter ? i2c_driver_count : platform_driver_count;
            for (unsigned j = 0; !d->bound && !d->refused && j < drivers; ++j) {
                const struct lx_driver *const driver =
                    d->adapter ? &i2c_drivers[j]->driver : &platform_drivers[j]->driver;
                const struct lx_of_id *const id = matches(driver, d->node);
                if (!id) continue;
                const int result = d->adapter ? bind_client(d, i2c_drivers[j], id->compatible)
                                              : bind(d, platform_drivers[j]);
                // Only a missing dependency is worth another attempt.
                if (!result) d->bound = progress = true;
                else if (result != -LX_EPROBE_DEFER) d->refused = true;
            }
        }
    }
    probing = false;
    for (unsigned i = 0; i < device_count; ++i) bound += devices[i].bound;
    return bound;
}

int lx___platform_driver_register(const struct lx_platform_driver *driver, void *owner)
{
    (void)owner;
    if (platform_driver_count == MAX_DRIVERS) return -LX_ENOSPC;
    platform_drivers[platform_driver_count++] = driver;
    linux_probe();
    return 0;
}
int lx_i2c_register_driver(void *owner, const struct lx_i2c_driver *driver)
{
    (void)owner;
    if (i2c_driver_count == MAX_DRIVERS) return -LX_ENOSPC;
    i2c_drivers[i2c_driver_count++] = driver;
    linux_probe();
    return 0;
}
// Modules stay loaded.
void lx_platform_driver_unregister(const struct lx_platform_driver *driver) { (void)driver; }
void lx_i2c_del_driver(const struct lx_i2c_driver *driver) { (void)driver; }

static bool enumerate(void)
{
    for (struct lx_node *n = next_node(NULL); n; n = next_node(n)) {
        if (!lx_property(n, "compatible") || !enabled(n)) continue;
        struct lx_i2c_adapter *adapter = NULL;
        if (n->parent && lx_of_device_is_compatible(n->parent, "qcom,geni-i2c")) {
            static struct lx_i2c_adapter adapters[4];
            uint32_t bus;
            if (lx_of_property_read_u32_index(n->parent, "reg", 1, &bus)) return false;
            unsigned i = 0;
            while (i < 4 && adapters[i].bus && adapters[i].bus != bus) ++i;
            if (i == 4) return false;
            adapters[i].bus = bus;
            adapter = &adapters[i];
        }
        if (device_count == MAX_DEVICES) return false;
        devices[device_count++] = (struct Bound){.node = n, .adapter = adapter};
    }
    return true;
}

// I2C
static int transfer(const struct lx_i2c_client *c, const uint8_t *out, unsigned out_bytes, uint8_t *in,
                    unsigned in_bytes)
{
    return linux_port_i2c(c->adapter->bus, (uint8_t)c->addr, out, out_bytes, in, in_bytes);
}
int lx_i2c_transfer(struct lx_i2c_adapter *a, struct lx_i2c_msg *m, int count)
{
    enum { READ = 1 };
    for (int i = 0; i < count; ++i) {
        int result;
        if (!(m[i].flags & READ) && i + 1 < count && m[i + 1].flags & READ && m[i + 1].addr == m[i].addr) {
            result = linux_port_i2c(a->bus, (uint8_t)m[i].addr, m[i].buf, m[i].len, m[i + 1].buf, m[i + 1].len);
            ++i;
        } else if (m[i].flags & READ)
            result = linux_port_i2c(a->bus, (uint8_t)m[i].addr, NULL, 0, m[i].buf, m[i].len);
        else result = linux_port_i2c(a->bus, (uint8_t)m[i].addr, m[i].buf, m[i].len, NULL, 0);
        if (result) return result;
    }
    return count;
}
int lx_i2c_smbus_read_byte_data(const struct lx_i2c_client *c, uint32_t command)
{
    const uint8_t reg = (uint8_t)command;
    uint8_t value;
    const int result = transfer(c, &reg, 1, &value, 1);
    return result ? result : value;
}
int lx_i2c_smbus_read_word_data(const struct lx_i2c_client *c, uint32_t command)
{
    const uint8_t reg = (uint8_t)command;
    uint8_t value[2];
    const int result = transfer(c, &reg, 1, value, 2);
    return result ? result : value[0] | value[1] << 8;
}
int lx_i2c_smbus_read_i2c_block_data(const struct lx_i2c_client *c, uint32_t command, uint32_t length, uint8_t *out)
{
    const uint8_t reg = (uint8_t)command;
    unsigned n = (uint8_t)length;
    if (n > 32) n = 32;
    const int result = transfer(c, &reg, 1, out, n);
    return result ? result : (int)n;
}
int lx_i2c_smbus_write_byte_data(const struct lx_i2c_client *c, uint32_t command, uint32_t value)
{
    const uint8_t out[] = {(uint8_t)command, (uint8_t)value};
    return transfer(c, out, sizeof out, NULL, 0);
}
int lx_i2c_smbus_write_word_data(const struct lx_i2c_client *c, uint32_t command, uint32_t value)
{
    const uint8_t out[] = {(uint8_t)command, (uint8_t)value, (uint8_t)(value >> 8)};
    return transfer(c, out, sizeof out, NULL, 0);
}

// Pins. A number is the index into this table plus 1.
static struct Pin {
    uint32_t controller, pin;
    bool active_low;
    int (*handler)(int, void *), (*thread)(int, void *);
    void *data;
} pins[MAX_PINS];

int lx_of_get_named_gpio(const struct lx_node *n, const char *name, int index)
{
    uint32_t cell[3];
    for (unsigned i = 0; i < 3; ++i)
        if (lx_of_property_read_u32_index(n, name, (uint32_t)index * 3 + i, &cell[i])) return -LX_ENOENT;
    for (unsigned i = 0; i < MAX_PINS; ++i) {
        if (!pins[i].controller)
            pins[i] = (struct Pin){.controller = cell[0], .pin = cell[1], .active_low = cell[2] & 1};
        if (pins[i].controller == cell[0] && pins[i].pin == cell[1]) return (int)i + 1;
    }
    return -LX_ENOSPC;
}
static struct Pin *pin(unsigned number)
{
    return number && number <= MAX_PINS && pins[number - 1].controller ? &pins[number - 1] : NULL;
}
struct Pin *lx_gpio_to_desc(unsigned number) { return pin(number); }
int lx_gpio_request(unsigned number, const char *label) { (void)label; return pin(number) ? 0 : -LX_EINVAL; }
void lx_gpio_free(unsigned number) { (void)number; }
int lx_gpiod_direction_input(struct Pin *p)
{
    if (!p) return -LX_EINVAL;
    const int level = linux_port_gpio(p->controller, p->pin, LINUX_GPIO_INPUT);
    return level < 0 ? level : 0;
}
int lx_gpiod_direction_output_raw(struct Pin *p, int value)
{
    return p ? linux_port_gpio(p->controller, p->pin, value ? LINUX_GPIO_HIGH : LINUX_GPIO_LOW) : -LX_EINVAL;
}
int lx_gpiod_get_raw_value(const struct Pin *p)
{
    return p ? linux_port_gpio(p->controller, p->pin, LINUX_GPIO_INPUT) : -LX_EINVAL;
}
int lx_devm_gpio_request_one(struct lx_device *dev, unsigned number, unsigned long flags, const char *label)
{
    enum { IN = 1, OUT_HIGH = 2 };
    (void)dev; (void)label;
    struct Pin *const p = pin(number);
    return flags & IN ? lx_gpiod_direction_input(p) : lx_gpiod_direction_output_raw(p, (flags & OUT_HIGH) != 0);
}
int lx_gpiod_to_irq(const struct Pin *p) { return p ? (int)(p - pins) + 1 : -LX_EINVAL; }
int lx_irq_set_irq_wake(unsigned irq, unsigned on) { (void)on; return pin(irq) ? 0 : -LX_EINVAL; }
int lx_request_threaded_irq(unsigned irq, int (*handler)(int, void *), int (*thread)(int, void *),
                            unsigned long flags, const char *name, void *data)
{
    (void)flags; (void)name;
    struct Pin *const p = pin(irq);
    if (!p || p->data) return -LX_EINVAL;
    p->handler = handler;
    p->thread = thread;
    p->data = data;
    return linux_port_irq(p->controller, p->pin, p) ? 0 : -LX_EIO;
}
static void handle(void *context)
{
    enum { WAKE_THREAD = 2 };
    const struct Pin *const p = context;
    const int irq = lx_gpiod_to_irq(p);
    const int result = p->handler ? p->handler(irq, p->data) : WAKE_THREAD;
    if (result == WAKE_THREAD && p->thread) p->thread(irq, p->data);
}
void linux_irq(void *cookie) { lx_defer(handle, cookie); }

// The firmware has set up the pins. Its states are accepted without an effect.
void *lx_devm_pinctrl_get(struct lx_device *dev) { return dev; }
void lx_devm_pinctrl_put(void *p) { (void)p; }
void *lx_pinctrl_lookup_state(void *p, const char *name) { (void)name; return p; }
int lx_pinctrl_select_state(void *p, void *state) { (void)p; (void)state; return 0; }

struct Channel { const char *device, *name; };
struct Channel *lx_devm_iio_channel_get(struct lx_device *dev, const char *name)
{
    int value;
    const int result = linux_port_adc(dev->kobj.name, name, &value);
    if (result) return error(-result);
    struct Channel *const c = lx_zalloc(sizeof *c);
    if (!c) return error(LX_ENOMEM);
    *c = (struct Channel){dev->kobj.name, lx_copy_string(name)};
    return c;
}
int lx_iio_read_channel_processed(const struct Channel *c, int *value)
{
    return linux_port_adc(c->device, c->name, value);
}

// Zones report a thousandth of a degree.
static const char zone_device[] = "thermal-zones";
struct Channel *lx_thermal_zone_get_zone_by_name(const char *name)
{
    int value;
    const int result = linux_port_adc(zone_device, name, &value);
    if (result) return error(-result);
    struct Channel *const c = lx_zalloc(sizeof *c);
    if (!c) return error(LX_ENOMEM);
    *c = (struct Channel){zone_device, lx_copy_string(name)};
    return c;
}
int lx_thermal_zone_get_temp(const struct Channel *c, int *value) { return lx_iio_read_channel_processed(c, value); }

// Exported attributes
static struct { struct lx_kobject *object; const struct lx_attribute_group *group; } exports[MAX_EXPORTS];
static unsigned export_count;

int lx_sysfs_create_group(struct lx_kobject *object, const struct lx_attribute_group *group)
{
    if (export_count == MAX_EXPORTS) return -LX_ENOSPC;
    exports[export_count].object = object;
    exports[export_count++].group = group;
    return 0;
}
void lx_sysfs_remove_group(struct lx_kobject *object, const struct lx_attribute_group *group)
{
    for (unsigned i = 0; i < export_count; ++i)
        if (exports[i].object == object && exports[i].group == group) exports[i--] = exports[--export_count];
}
int lx_sysfs_create_file_ns(struct lx_kobject *object, struct lx_attribute *attribute, const void *ns)
{
    (void)ns;
    struct { struct lx_attribute_group group; struct lx_attribute *list[2]; } *const one = lx_zalloc(sizeof *one);
    if (!one) return -LX_ENOMEM;
    one->list[0] = attribute;
    one->group.attrs = one->list;
    return lx_sysfs_create_group(object, &one->group);
}
void lx_sysfs_remove_file_ns(struct lx_kobject *object, const struct lx_attribute *attribute, const void *ns)
{
    (void)ns;
    for (unsigned i = 0; i < export_count; ++i)
        if (exports[i].object == object && exports[i].group->attrs[0] == attribute && !exports[i].group->attrs[1])
            exports[i--] = exports[--export_count];
}
int lx_sysfs_create_link(struct lx_kobject *object, struct lx_kobject *target, const char *name)
{
    (void)object; (void)target; (void)name;
    return 0;
}
void lx_sysfs_remove_link(struct lx_kobject *object, const char *name) { (void)object; (void)name; }

static struct lx_device_attribute *attribute(const char *device, const char *name, struct lx_device **owner)
{
    for (unsigned i = 0; i < export_count; ++i) {
        if (!lx_same(exports[i].object->name, device)) continue;
        for (struct lx_attribute **a = exports[i].group->attrs; a && *a; ++a)
            if (lx_same((*a)->name, name)) {
                *owner = (struct lx_device *)(void *)exports[i].object;
                return (struct lx_device_attribute *)(void *)*a;
            }
    }
    return NULL;
}

int linux_attribute_read(const char *device, const char *name, char *out, size_t size)
{
    enum { PAGE = 4096 };
    struct lx_device *owner;
    struct lx_device_attribute *const a = attribute(device, name, &owner);
    if (!a) return -LX_ENOENT;
    if (!a->show || !size) return -LX_EIO;
    char *const page = lx_zalloc(PAGE);
    if (!page) return -LX_ENOMEM;
    intptr_t n = a->show(owner, a, page);
    if (n >= (intptr_t)size) n = (intptr_t)size - 1;
    if (n >= 0) { lx_memcpy(out, page, (size_t)n); out[n] = 0; }
    lx_kfree(page);
    return (int)n;
}
int linux_attribute_write(const char *device, const char *name, const char *value)
{
    struct lx_device *owner;
    struct lx_device_attribute *const a = attribute(device, name, &owner);
    if (!a) return -LX_ENOENT;
    return a->store ? (int)a->store(owner, a, value, lx_strlen(value)) : -LX_EIO;
}

struct lx_class { const char *name; uint64_t rest[15]; };
struct lx_class *lx_class_create(const char *name)
{
    struct lx_class *const c = lx_zalloc(sizeof *c);
    if (!c) return error(LX_ENOMEM);
    c->name = name;
    return c;
}
void lx_class_destroy(const struct lx_class *c) { (void)c; }
struct lx_device *lx_do_device_create(const struct lx_class *class, struct lx_device *parent, uint32_t devt,
                                      void *data, const char *format, struct lx_va *va)
{
    struct lx_device *const dev = lx_zalloc(sizeof *dev);
    char name[64];
    if (!dev) return error(LX_ENOMEM);
    lx_format(name, sizeof name, format, va);
    dev->kobj.name = lx_copy_string(name);
    dev->parent = parent;
    dev->devt = devt;
    dev->driver_data = data;
    dev->class = class;
    for (const struct lx_attribute_group **g = class ? (const struct lx_attribute_group **)class->rest[1] : NULL;
         g && *g; ++g) lx_sysfs_create_group(&dev->kobj, *g);
    return dev;
}
void lx_device_destroy(const struct lx_class *class, uint32_t devt) { (void)class; (void)devt; }
void lx_device_unregister(struct lx_device *dev) { (void)dev; }
void lx_put_device(struct lx_device *dev) { (void)dev; }
int lx_device_attach(struct lx_device *dev) { (void)dev; return 0; }
int lx_bus_for_each_dev(const void *bus, struct lx_device *start, void *data, int (*each)(struct lx_device *, void *))
{
    (void)bus; (void)start; (void)data; (void)each;
    return 0;
}

// Power supplies
static struct lx_power_supply *supplies[MAX_SUPPLIES];
static unsigned supply_count;

struct lx_power_supply *lx_devm_power_supply_register(struct lx_device *parent, const struct lx_power_desc *desc,
                                                      const struct lx_power_config *config)
{
    if (supply_count == MAX_SUPPLIES) return error(LX_ENOSPC);
    struct lx_power_supply *const s = lx_zalloc(sizeof *s);
    if (!s) return error(LX_ENOMEM);
    s->desc = desc;
    s->drv_data = config ? config->drv_data : NULL;
    s->dev.kobj.name = desc->name;
    s->dev.parent = parent;
    s->dev.driver_data = s;
    for (const struct lx_attribute_group **g = config ? config->groups : NULL; g && *g; ++g)
        lx_sysfs_create_group(&s->dev.kobj, *g);
    supplies[supply_count++] = s;
    return s;
}
void lx_power_supply_unregister(struct lx_power_supply *s)
{
    for (unsigned i = 0; i < supply_count; ++i) if (supplies[i] == s) supplies[i--] = supplies[--supply_count];
}
struct lx_power_supply *lx_power_supply_get_by_name(const char *name)
{
    for (unsigned i = 0; i < supply_count; ++i) if (lx_same(supplies[i]->desc->name, name)) return supplies[i];
    return NULL;
}
void *lx_power_supply_get_drvdata(const struct lx_power_supply *s) { return s->drv_data; }
int lx_power_supply_get_property(struct lx_power_supply *s, int property, union lx_power_value *value)
{
    for (size_t i = 0; i < s->desc->count; ++i)
        if (s->desc->properties[i] == property) return s->desc->get(s, property, value);
    return -LX_EINVAL;
}
int lx_power_supply_set_property(struct lx_power_supply *s, int property, const union lx_power_value *value)
{
    return s->desc->set ? s->desc->set(s, property, value) : -LX_ENODEV;
}
void lx_power_supply_changed(struct lx_power_supply *s) { linux_port_changed(s->desc->name); }

int linux_supply_get(const char *name, int property, int *value)
{
    struct lx_power_supply *const s = lx_power_supply_get_by_name(name);
    union lx_power_value v = {.strval = NULL};
    const int result = s ? lx_power_supply_get_property(s, property, &v) : -LX_ENODEV;
    if (!result) *value = v.intval;
    return result;
}
int linux_supply_set(const char *name, int property, int value)
{
    struct lx_power_supply *const s = lx_power_supply_get_by_name(name);
    const union lx_power_value v = {.intval = value};
    return s ? lx_power_supply_set_property(s, property, &v) : -LX_ENODEV;
}

// Thermal
static struct lx_cooling *cooling[MAX_COOLING];
static unsigned cooling_count;

struct lx_cooling *lx_devm_thermal_of_cooling_device_register(struct lx_device *dev, struct lx_node *node,
                                                              const char *type, void *data,
                                                              const struct lx_cooling_ops *ops)
{
    if (cooling_count == MAX_COOLING) return error(LX_ENOSPC);
    struct lx_cooling *const c = lx_zalloc(sizeof *c);
    if (!c) return error(LX_ENOMEM);
    c->type = lx_copy_string(type);
    c->np = node;
    c->devdata = data;
    c->ops = ops;
    c->device.parent = dev;
    c->device.kobj.name = c->type;
    cooling[cooling_count++] = c;
    return c;
}
int linux_cooling_set(const char *type, unsigned long state)
{
    for (unsigned i = 0; i < cooling_count; ++i)
        if (lx_same(cooling[i]->type, type)) return cooling[i]->ops->set(cooling[i], state);
    return -LX_ENODEV;
}
struct lx_zone *lx_thermal_tripless_zone_device_register(const char *type, void *data, const struct lx_zone_ops *ops,
                                                         const void *parameters)
{
    (void)parameters;
    struct lx_zone *const z = lx_zalloc(sizeof *z);
    if (!z) return error(LX_ENOMEM);
    lx_sized_strscpy(z->type, type, sizeof z->type);
    z->devdata = data;
    z->ops = *ops;
    return z;
}

void linux_list(void (*each)(void *, const char *, const char *, const char *), void *context)
{
    for (unsigned i = 0; i < export_count; ++i)
        for (struct lx_attribute **a = exports[i].group->attrs; a && *a; ++a)
            each(context, "attribute", exports[i].object->name, (*a)->name);
    for (unsigned i = 0; i < supply_count; ++i) each(context, "supply", supplies[i]->desc->name, "");
    for (unsigned i = 0; i < cooling_count; ++i) each(context, "cooling", cooling[i]->type, "");
    for (unsigned i = 0; i < device_count; ++i)
        each(context, devices[i].bound ? "bound" : devices[i].refused ? "refused" : "waiting", devices[i].node->name,
             "");
}

// System sleep is the business of the host.
struct lx_wakeup { const char *name; uint64_t rest[23]; };
struct lx_wakeup *lx_wakeup_source_register(struct lx_device *dev, const char *name)
{
    (void)dev;
    struct lx_wakeup *const w = lx_zalloc(sizeof *w);
    if (w) w->name = lx_copy_string(name);
    return w;
}
void lx_wakeup_source_unregister(struct lx_wakeup *w) { (void)w; }
void lx___pm_stay_awake(struct lx_wakeup *w) { (void)w; }
void lx___pm_relax(struct lx_wakeup *w) { (void)w; }
void lx_pm_relax(struct lx_device *dev) { (void)dev; }
void lx_pm_wakeup_dev_event(struct lx_device *dev, unsigned ms, uint32_t hard) { (void)dev; (void)ms; (void)hard; }
void lx_device_set_wakeup_capable(struct lx_device *dev, uint32_t capable) { (void)dev; (void)capable; }
int lx_device_wakeup_enable(struct lx_device *dev) { (void)dev; return 0; }
void lx_device_wakeup_disable(struct lx_device *dev) { (void)dev; }

// Character devices and debugfs serve vendor tools that do not exist here.
int lx_alloc_chrdev_region(uint32_t *dev, unsigned first, unsigned count, const char *name)
{
    (void)first; (void)count; (void)name;
    *dev = 240u << 20;
    return 0;
}
void lx_unregister_chrdev_region(uint32_t dev, unsigned count) { (void)dev; (void)count; }
void lx_cdev_init(void *cdev, const void *ops) { (void)cdev; (void)ops; }
int lx_cdev_add(void *cdev, uint32_t dev, unsigned count) { (void)cdev; (void)dev; (void)count; return 0; }
void lx_cdev_del(void *cdev) { (void)cdev; }
void *lx_debugfs_create_dir(const char *name, void *parent) { (void)name; (void)parent; return error(LX_ENODEV); }
void *lx_debugfs_create_file_full(const char *name, uint32_t mode, void *parent, void *data, const void *aux,
                                  const void *ops)
{
    (void)name; (void)mode; (void)parent; (void)data; (void)aux; (void)ops;
    return error(LX_ENODEV);
}
void lx_debugfs_create_u32(const char *name, uint32_t mode, void *parent, uint32_t *value)
{
    (void)name; (void)mode; (void)parent; (void)value;
}
void *lx_debugfs_lookup(const char *name, void *parent) { (void)name; (void)parent; return NULL; }
void lx_debugfs_remove(void *entry) { (void)entry; }
int lx_do_seq_printf(void *file, const char *format, struct lx_va *va)
{
    (void)file; (void)format; (void)va;
    return 0;
}

// These belong to file operations, which nobody can reach.
#define UNREACHABLE(name) void lx_##name(void) { linux_port_stop(#name); }
UNREACHABLE(debugfs_attr_read)
UNREACHABLE(debugfs_attr_write)
UNREACHABLE(simple_attr_open)
UNREACHABLE(simple_attr_release)
UNREACHABLE(seq_lseek)
UNREACHABLE(seq_read)
UNREACHABLE(seq_write)
UNREACHABLE(single_open)
UNREACHABLE(single_release)
UNREACHABLE(remap_pfn_range)
UNREACHABLE(validate_usercopy_range)
UNREACHABLE(__arch_copy_from_user)
UNREACHABLE(__arch_copy_to_user)
UNREACHABLE(alt_cb_patch_nops)
UNREACHABLE(param_ops_uint)
uint32_t lx___get_random_u32_below(uint32_t ceiling) { return ceiling ? (uint32_t)(linux_port_time() % ceiling) : 0; }

// The firmware of the charger
struct Client {
    const char *name;
    uint32_t id;
    void *priv;
    int (*message)(void *priv, void *data, size_t length);
    void (*state)(void *priv, int state);
};
static struct Client client;
static bool link_up;

struct Client *lx_pmic_glink_register_client(struct lx_device *dev, const struct Client *data)
{
    (void)dev;
    if (client.message) return error(17);
    client = *data;
    return &client;
}
int lx_pmic_glink_write(struct Client *c, const void *data, size_t length)
{
    (void)c;
    return link_up ? linux_port_glink(data, length) : -107;  // ENOTCONN
}
void linux_glink_state(bool up)
{
    link_up = up;
    if (client.state) client.state(client.priv, up);
}
void linux_glink_receive(const void *message, size_t length)
{
    // The handler may write to the buffer.
    void *const copy = length >= 12 && client.message ? lx_zalloc(length + 256) : NULL;
    if (!copy) return;
    lx_memcpy(copy, message, length);
    if (*(const uint32_t *)message == client.id) client.message(client.priv, copy, length);
    lx_kfree(copy);
}

// Vendor services outside the charging modules. The charger partition on the
// flash keeps counters and limits over a restart. A failure makes the modules
// go on without them.
#define NO_RECORD(name) int lx_charger_partition_##name(void *value) { (void)value; return -1; }
NO_RECORD(get_eu_model)
NO_RECORD(get_mishow)
NO_RECORD(read_batt_emerg_sn)
NO_RECORD(read_batt_safe_ilim)
NO_RECORD(read_batt_safe_vlim)
NO_RECORD(read_cuv_count)
NO_RECORD(read_hscd_count)
NO_RECORD(read_new_soc_smooth_active)
NO_RECORD(read_ocd_count)
NO_RECORD(read_remove_charger_raw_soc)
NO_RECORD(read_remove_charger_ui_soc)
NO_RECORD(write_batt_emerg_sn)
NO_RECORD(write_batt_missing_count)
NO_RECORD(write_batt_missing_time)
NO_RECORD(write_batt_safe_ilim)
NO_RECORD(write_batt_safe_vlim)
NO_RECORD(write_cuv_count)
NO_RECORD(write_eu_model)
NO_RECORD(write_hcsd_count)
NO_RECORD(write_new_soc_smooth_active)
NO_RECORD(write_ocd_count)
NO_RECORD(write_remove_charger_raw_soc)
NO_RECORD(write_remove_charger_ui_soc)

// The Chinese production phone
int lx_get_hw_version_platform(void) { return 0; }
int lx_get_hw_country_version(void) { return 0; }
int lx_get_hw_version_major(void) { return 9; }
int lx_get_hw_version_minor(void) { return 0; }
int lx_get_hw_version_build(void) { return 0; }
int lx_get_hw_id_value(void) { return 0x10900; }
const char *lx_product_name_get(void) { return "madrid"; }

void lx_mca_wireless_rev_set_wired_chg_ok(uint32_t ok) { (void)ok; }
void *lx_cdev_tevent_alloc(unsigned code) { (void)code; return NULL; }
int lx_cdev_tevent_add_int(void *e, const char *key, long value) { (void)e; (void)key; (void)value; return 0; }
int lx_cdev_tevent_add_str(void *e, const char *key, const char *value) { (void)e; (void)key; (void)value; return 0; }
int lx_cdev_tevent_write(void *e) { (void)e; return 0; }
void lx_cdev_tevent_destroy(void *e) { (void)e; }

extern uint8_t lx_module_code[], lx_module_code_end[], lx_module_data[], lx_module_data_end[];

bool linux_installed(void) { return ((const struct lx_image *)(void *)lx_module_data)->magic == LX_IMAGE_MAGIC; }

// Add the slide of the kernel to every address in the data of the modules.
static bool relocate(struct lx_image *image)
{
    const uint64_t slide = (uintptr_t)lx_module_code - image->code;
    const size_t room = (size_t)(lx_module_data_end - lx_module_data);
    if ((uintptr_t)lx_module_data - image->data != slide || image->data_bytes > room || image->data_bytes < 8 ||
        image->code_bytes > (size_t)(lx_module_code_end - lx_module_code) ||
        image->relocations > room || image->relocation_count > (room - image->relocations) / 4 ||
        image->tree > room || image->tree_bytes > room - image->tree || image->modules > image->data_bytes)
        return false;
    const uint32_t *const at = (const uint32_t *)(void *)(lx_module_data + image->relocations);
    for (uint32_t i = 0; i < image->relocation_count; ++i) {
        if (at[i] % 8 || at[i] > image->data_bytes - 8) return false;
        *(uint64_t *)(void *)(lx_module_data + at[i]) += slide;
    }
    image->code += slide;
    image->data += slide;
    return true;
}

bool linux_start(void)
{
    struct lx_image *const image = (struct lx_image *)(void *)lx_module_data;
    if (root || !linux_installed() || !relocate(image) || !unflatten(lx_module_data + image->tree, image->tree_bytes) ||
        !enumerate() || !lx_runtime_start()) return false;
    for (int (*const *init)(void) = (int (*const *)(void))(void *)(lx_module_data + image->modules); *init; ++init)
        if ((*init)()) return false;
    return true;
}
