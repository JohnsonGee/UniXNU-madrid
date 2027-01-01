// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Strings, numbers and formatted text with the semantics of the Linux kernel.
// AAPCS64 callers leave the upper bits of short arguments undefined, so narrow
// arguments are taken as 32 bits and cut here.
#include "charging/linux/LinuxAbi.h"
#include "charging/linux/LinuxPort.h"

void *lx_memcpy(void *out, const void *in, size_t n)
{
    uint8_t *o = out;
    const uint8_t *i = in;
    while (n--) *o++ = *i++;
    return out;
}

void *lx_memset(void *out, int value, size_t n)
{
    uint8_t *o = out;
    while (n--) *o++ = (uint8_t)value;
    return out;
}

int lx_bcmp(const void *a, const void *b, size_t n)
{
    const uint8_t *x = a, *y = b;
    while (n--) if (*x++ != *y++) return 1;
    return 0;
}

void *lx_memchr(const void *s, int c, size_t n)
{
    for (const uint8_t *p = s; n--; ++p) if (*p == (uint8_t)c) return (void *)p;
    return NULL;
}

size_t lx_strlen(const char *s) { size_t n = 0; while (s[n]) ++n; return n; }
size_t lx_strnlen(const char *s, size_t limit) { size_t n = 0; while (n < limit && s[n]) ++n; return n; }

int lx_strncmp(const char *a, const char *b, size_t n)
{
    for (; n--; ++a, ++b) {
        if (*a != *b) return (uint8_t)*a < (uint8_t)*b ? -1 : 1;
        if (!*a) break;
    }
    return 0;
}

int lx_strcmp(const char *a, const char *b) { return lx_strncmp(a, b, SIZE_MAX); }
bool lx_same(const char *a, const char *b) { return a && b && !lx_strcmp(a, b); }

char *lx_strchr(const char *s, int c)
{
    for (; *s != (char)c; ++s) if (!*s) return NULL;
    return (char *)s;
}

size_t lx_strcspn(const char *s, const char *reject)
{
    size_t n = 0;
    while (s[n] && !lx_strchr(reject, s[n])) ++n;
    return n;
}

char *lx_strncpy(char *out, const char *in, size_t n)
{
    for (size_t i = 0; i < n; ++i) { out[i] = *in; if (*in) ++in; }
    return out;
}

char *lx_stpcpy(char *out, const char *in)
{
    while ((*out = *in++)) ++out;
    return out;
}

char *lx_strsep(char **text, const char *separators)
{
    char *start = *text;
    if (!start) return NULL;
    char *end = start + lx_strcspn(start, separators);
    *text = *end ? end + 1 : NULL;
    *end = 0;
    return start;
}

char *lx_strstr(const char *s, const char *want)
{
    const size_t n = lx_strlen(want);
    for (; ; ++s) {
        if (!lx_strncmp(s, want, n)) return (char *)s;
        if (!*s) return NULL;
    }
}

intptr_t lx_sized_strscpy(char *out, const char *in, size_t size)
{
    if (!size) return -7;  // E2BIG
    for (size_t i = 0; i < size; ++i) if (!(out[i] = in[i])) return (intptr_t)i;
    out[size - 1] = 0;
    return -7;
}

bool lx_sysfs_streq(const char *a, const char *b)
{
    while (*a && *a == *b) ++a, ++b;
    return *a == *b || (!*a && *b == '\n' && !b[1]) || (*a == '\n' && !a[1] && !*b);
}

static bool space(char c) { return c == ' ' || (c >= '\t' && c <= '\r') || c == (char)0xa0; }

static unsigned digit(char c)
{
    if (c >= '0' && c <= '9') return (unsigned)(c - '0');
    c |= 0x20;
    return c >= 'a' && c <= 'f' ? (unsigned)(c - 'a' + 10) : 99;
}

// Base 0 takes the prefix. Returns the characters used, or 0 without a digit.
static size_t number(const char *s, size_t width, unsigned base, uint64_t *value, bool *overflow)
{
    size_t i = 0;
    const bool hex = width > 2 && s[0] == '0' && (s[1] | 0x20) == 'x' && digit(s[2]) < 16;
    if (!base) base = hex ? 16 : width && s[0] == '0' ? 8 : 10;
    if (base == 16 && hex) i = 2;
    const size_t first = i;
    uint64_t v = 0;
    for (; i < width && digit(s[i]) < base; ++i) {
        uint64_t next;
        if (__builtin_mul_overflow(v, base, &next) || __builtin_add_overflow(next, digit(s[i]), &next))
            *overflow = true;
        v = next;
    }
    *value = v;
    return i == first ? 0 : i;
}

static int parse(const char *s, unsigned base, bool sign, int64_t *value)
{
    bool negative = false, overflow = false;
    uint64_t v;
    if (sign && *s == '-') negative = true, ++s;
    else if (*s == '+') ++s;
    const size_t n = number(s, SIZE_MAX, base, &v, &overflow);
    if (!n) return -LX_EINVAL;
    s += n;
    if (*s == '\n') ++s;
    if (*s) return -LX_EINVAL;
    if (overflow || v > (sign ? (uint64_t)INT32_MAX + negative : UINT32_MAX)) return -LX_ERANGE;
    *value = negative ? -(int64_t)v : (int64_t)v;
    return 0;
}

int lx_kstrtoint(const char *s, unsigned base, int *out)
{
    int64_t v;
    const int error = parse(s, base, true, &v);
    if (!error) *out = (int)v;
    return error;
}

int lx_kstrtouint(const char *s, unsigned base, unsigned *out)
{
    int64_t v;
    const int error = parse(s, base, false, &v);
    if (!error) *out = (unsigned)v;
    return error;
}

long lx_simple_strtol(const char *s, char **end, unsigned base)
{
    bool overflow = false;
    uint64_t v;
    const char *p = s + (*s == '-');
    const size_t n = number(p, SIZE_MAX, base, &v, &overflow);
    if (end) *end = (char *)(n ? p + n : s);
    return !n ? 0 : *s == '-' ? -(long)v : (long)v;
}

static uint64_t argument(struct lx_va *va)
{
    if (va->gr_offs < 0) {
        const uint64_t v = *(const uint64_t *)(const void *)(va->gr_top + va->gr_offs);
        va->gr_offs += 8;
        return v;
    }
    return *va->stack++;
}

struct Out { char *at, *end; size_t length; };
static void put(struct Out *o, char c)
{
    if (o->at < o->end) *o->at++ = c;
    ++o->length;
}

static void fill(struct Out *o, char c, int n) { while (n-- > 0) put(o, c); }

static void text(struct Out *o, const char *s, size_t n, int width, bool left)
{
    const int room = width - (int)n;
    if (!left) fill(o, ' ', room);
    while (n--) put(o, *s++);
    if (left) fill(o, ' ', room);
}

int lx_format(char *out, size_t size, const char *f, struct lx_va *va)
{
    struct Out o = {out, size ? out + size - 1 : out, 0};
    for (; *f; ++f) {
        if (*f != '%') { put(&o, *f); continue; }
        bool left = false, plus = false, blank = false, alternate = false, zero = false;
        for (++f; ; ++f) {
            if (*f == '-') left = true;
            else if (*f == '+') plus = true;
            else if (*f == ' ') blank = true;
            else if (*f == '#') alternate = true;
            else if (*f == '0') zero = true;
            else break;
        }
        int width = 0, precision = -1, size_class = 0;  // -2 is char, -1 short, 1 long
        if (*f == '*') {
            width = (int)argument(va);
            if (width < 0) left = true, width = -width;
            ++f;
        } else while (*f >= '0' && *f <= '9') width = width * 10 + *f++ - '0';
        if (*f == '.') {
            precision = 0;
            if (*++f == '*') { precision = (int)argument(va); ++f; }
            else while (*f >= '0' && *f <= '9') precision = precision * 10 + *f++ - '0';
        }
        for (; ; ++f) {
            if (*f == 'h') --size_class;
            else if (*f == 'l' || *f == 'z' || *f == 'j' || *f == 't' || *f == 'L') size_class = 1;
            else break;
        }
        unsigned base = 10;
        bool is_signed = false, upper = false;
        switch (*f) {
        case '%': put(&o, '%'); continue;
        case 'c': { const char c = (char)argument(va); text(&o, &c, 1, width, left); continue; }
        case 's': {
            const char *s = (const char *)argument(va);
            if (!s) s = "(null)";
            text(&o, s, lx_strnlen(s, precision < 0 ? SIZE_MAX : (size_t)precision), width, left);
            continue;
        }
        case 'd': case 'i': is_signed = true; break;
        case 'u': break;
        case 'o': base = 8; break;
        case 'X': upper = true; base = 16; break;
        case 'x': base = 16; break;
        case 'p': {
            // Extensions such as %ps name what the pointer refers to.
            while ((f[1] >= 'a' && f[1] <= 'z') || (f[1] >= 'A' && f[1] <= 'Z')) ++f;
            base = 16; size_class = 1; alternate = true;
            break;
        }
        case 0: goto done;
        default: put(&o, '%'); put(&o, *f); continue;
        }
        uint64_t v = argument(va);
        if (size_class < 1)
            v = is_signed ? (uint64_t)(size_class == 0 ? (int64_t)(int32_t)v : size_class == -1 ? (int64_t)(int16_t)v
                                                                                        : (int64_t)(int8_t)v)
                          : size_class == 0 ? (uint32_t)v : size_class == -1 ? (uint16_t)v : (uint8_t)v;
        const bool negative = is_signed && (int64_t)v < 0;
        if (negative) v = -v;
        char digits[24];
        int n = 0;
        const char *const set = upper ? "0123456789ABCDEF" : "0123456789abcdef";
        do digits[n++] = set[v % base]; while (v /= base);
        const char sign = negative ? '-' : is_signed && plus ? '+' : is_signed && blank ? ' ' : 0;
        const int prefix = (sign != 0) + (alternate && base == 16 ? 2 : 0);
        int zeros = precision > n ? precision - n : 0;
        if (zero && !left && precision < 0 && width > n + prefix) zeros = width - n - prefix;
        const int room = width - n - prefix - zeros;
        if (!left) fill(&o, ' ', room);
        if (sign) put(&o, sign);
        if (alternate && base == 16) put(&o, '0'), put(&o, upper ? 'X' : 'x');
        fill(&o, '0', zeros);
        while (n) put(&o, digits[--n]);
        if (left) fill(&o, ' ', room);
    }
done:
    if (size) *o.at = 0;
    return (int)o.length;
}

static int scan(const char *s, const char *f, struct lx_va *va)
{
    const char *const start = s;
    int count = 0;
    while (*f) {
        if (space(*f)) {
            while (space(*f)) ++f;
            while (space(*s)) ++s;
            continue;
        }
        if (*f != '%' || f[1] == '%') {
            if (*f == '%') ++f;
            if (*f++ != *s) return count;
            ++s;
            continue;
        }
        ++f;
        const bool skip = *f == '*';
        if (skip) ++f;
        size_t width = 0;
        while (*f >= '0' && *f <= '9') width = width * 10 + (size_t)(*f++ - '0');
        int size_class = 0;
        for (; *f == 'h' || *f == 'l' || *f == 'z' || *f == 'L'; ++f) size_class += *f == 'h' ? -1 : 1;
        const char kind = *f++;
        if (kind == 'n') { if (!skip) *(int *)argument(va) = (int)(s - start); continue; }
        if (!*s) return count ? count : -1;
        if (kind == 'c') {
            if (!width) width = 1;
            char *out = skip ? NULL : (char *)argument(va);
            for (; width-- && *s; ++s) if (out) *out++ = *s;
            count += !skip;
            continue;
        }
        if (kind == '[') {
            const bool invert = *f == '^';
            if (invert) ++f;
            const char *const set = f;
            do ++f; while (*f && *f != ']');
            const char *const end = f;
            if (*f) ++f;
            char *out = skip ? NULL : (char *)argument(va);
            size_t n = 0;
            for (; *s && (!width || n < width); ++s, ++n) {
                bool in = false;
                for (const char *p = set; p < end; ++p) {
                    if (p + 2 < end && p[1] == '-') { in |= *s >= p[0] && *s <= p[2]; p += 2; }
                    else in |= *s == *p;
                }
                if (in == invert) break;
                if (out) *out++ = *s;
            }
            if (!n) return count;
            if (out) *out = 0;
            count += !skip;
            continue;
        }
        while (space(*s)) ++s;
        if (kind == 's') {
            char *out = skip ? NULL : (char *)argument(va);
            size_t n = 0;
            for (; *s && !space(*s) && (!width || n < width); ++s, ++n) if (out) *out++ = *s;
            if (out) *out = 0;
            count += !skip;
            continue;
        }
        const unsigned base = kind == 'x' || kind == 'X' ? 16 : kind == 'o' ? 8 : kind == 'i' ? 0 : 10;
        if (!width) width = SIZE_MAX;
        const bool negative = *s == '-' && (kind == 'd' || kind == 'i');
        if (negative || *s == '+') ++s, --width;
        bool overflow = false;
        uint64_t v;
        const size_t n = number(s, width, base, &v, &overflow);
        if (!n) return count;
        s += n;
        if (negative) v = -v;
        if (skip) continue;
        void *const out = (void *)argument(va);
        if (size_class > 0) *(uint64_t *)out = v;
        else if (size_class == 0) *(uint32_t *)out = (uint32_t)v;
        else if (size_class == -1) *(uint16_t *)out = (uint16_t)v;
        else *(uint8_t *)out = (uint8_t)v;
        ++count;
    }
    return count;
}

static int clip(int n, size_t size) { return !size ? 0 : (size_t)n < size ? n : (int)size - 1; }

// Entries of variadic functions, called by charging/linux/LinuxEntry.S
int lx_do_snprintf(char *out, size_t size, const char *f, struct lx_va *va) { return lx_format(out, size, f, va); }
int lx_do_scnprintf(char *out, size_t size, const char *f, struct lx_va *va)
{
    return clip(lx_format(out, size, f, va), size);
}
int lx_do_sprintf(char *out, const char *f, struct lx_va *va) { return lx_format(out, INT32_MAX, f, va); }
int lx_do_sscanf(const char *s, const char *f, struct lx_va *va) { return scan(s, f, va); }

// A level such as "\0016" comes before the text.
int lx_do_printk(const char *f, struct lx_va *va)
{
    char line[512];
    linux_port_log(line, (size_t)clip(lx_format(line, sizeof line, *f == 1 && f[1] ? f + 2 : f, va), sizeof line));
    return 0;
}
int lx_do_dev_err(const struct lx_device *dev, const char *f, struct lx_va *va)
{
    (void)dev;
    return lx_do_printk(f, va);
}

int lx_vsnprintf(char *out, size_t size, const char *f, struct lx_va *va) { return lx_format(out, size, f, va); }

int lx_kobject_uevent_env(struct lx_kobject *kobj, int action, char **extra)
{
    (void)kobj;
    (void)action;
    for (; extra && *extra; ++extra) linux_port_log(*extra, lx_strlen(*extra));
    return 0;
}
