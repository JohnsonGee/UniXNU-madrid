// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Memory, locks, threads, work queues and timers of the Linux runtime.
//
// The port lock serializes everything, so a spin lock has nothing to do and a
// wakeup cannot be lost between a check and the following wait.
#include "charging/linux/LinuxAbi.h"
#include "charging/linux/LinuxPort.h"

// The modules read their stack guard and a few flags from the running task. The
// linker tool replaces each read of SP_EL0 by this address.
_Alignas(4096) uint64_t lx_task[512] = {[0x720 / 8] = 0x5bd1e995a7c40d00};
// THIS_MODULE of every module
_Alignas(64) uint64_t lx_module[1664 / 8];

// Read, but without an effect here
void *lx_kmalloc_caches[256];
uint64_t lx_kimage_voffset, lx_memstart_addr, lx_mem_alloc_profiling_key[2];
int lx_sys_tz[2];

struct Header { size_t size; uint64_t magic; };
enum { HEADER_MAGIC = 0x4c584d45 };

void *lx_zalloc(size_t size)
{
    if (size > 1u << 20) return NULL;
    struct Header *const h = linux_port_alloc(sizeof *h + size);
    if (!h) return NULL;
    *h = (struct Header){size, HEADER_MAGIC};
    return h + 1;
}

// Linux hands out dirty memory without __GFP_ZERO. Zeroed memory is as good.
void *lx___kmalloc_noprof(size_t size, uint32_t flags) { (void)flags; return lx_zalloc(size); }
void *lx___kmalloc_cache_noprof(void *cache, uint32_t flags, size_t size)
{
    (void)cache;
    return lx___kmalloc_noprof(size, flags);
}
void *lx_devm_kmalloc(struct lx_device *dev, size_t size, uint32_t flags)
{
    (void)dev;
    return lx___kmalloc_noprof(size, flags);
}

void lx_kfree(const void *memory)
{
    if (!memory || (uintptr_t)memory > (uintptr_t)-4096) return;
    struct Header *const h = (struct Header *)(uintptr_t)memory - 1;
    if (h->magic != HEADER_MAGIC) linux_port_stop("kfree of a foreign or freed block");
    h->magic = 0;
    linux_port_free(h, sizeof *h + h->size);
}
void lx_devm_kfree(struct lx_device *dev, const void *memory) { (void)dev; lx_kfree(memory); }

void *lx_memcpy(void *out, const void *in, size_t n);
size_t lx_strlen(const char *s);

void *lx_kmemdup_noprof(const void *in, size_t size, uint32_t flags)
{
    void *const copy = lx___kmalloc_noprof(size, flags);
    return copy ? lx_memcpy(copy, in, size) : NULL;
}
char *lx_copy_string(const char *s) { return s ? lx_kmemdup_noprof(s, lx_strlen(s) + 1, 0) : NULL; }
char *lx_kstrdup(const char *s, uint32_t flags) { (void)flags; return lx_copy_string(s); }

// Detected corruption
void lx___stack_chk_fail(void) { linux_port_stop("stack guard"); }
void lx___fortify_panic(uint32_t reason, size_t available, size_t size)
{
    (void)reason; (void)available; (void)size;
    linux_port_stop("buffer overflow");
}
void lx___check_object_size(const void *p, unsigned long n, uint32_t user) { (void)p; (void)n; (void)user; }
// The return value asks the caller to go on with its own update, which a list
// in this state does not survive.
bool lx___list_add_valid_or_report(struct lx_list *n, struct lx_list *prev, struct lx_list *next)
{
    if (next->prev != prev || prev->next != next || n == prev || n == next) linux_port_stop("list insertion");
    return true;
}
bool lx___list_del_entry_valid_or_report(struct lx_list *e)
{
    if (!e->next || !e->prev || e->prev->next != e || e->next->prev != e) linux_port_stop("list removal");
    return true;
}

void lx_list_init(struct lx_list *list) { list->next = list->prev = list; }
void lx_list_append(struct lx_list *entry, struct lx_list *head)
{
    entry->next = head;
    entry->prev = head->prev;
    head->prev->next = entry;
    head->prev = entry;
}
void lx_list_remove(struct lx_list *entry)
{
    entry->next->prev = entry->prev;
    entry->prev->next = entry->next;
    lx_list_init(entry);
}

// Time
enum { OFFSET_REAL };
unsigned long lx___msecs_to_jiffies(unsigned ms)
{
    return (int)ms < 0 ? INT64_MAX / 2 : ((unsigned long)ms * LX_HZ + 999) / 1000;
}
int64_t lx_ktime_get_with_offset(int offset)
{
    return (int64_t)(offset == OFFSET_REAL ? linux_port_clock() : linux_port_time());
}
int64_t lx_ktime_get(void) { return (int64_t)linux_port_time(); }
int64_t lx_ktime_get_coarse_with_offset(int offset) { return lx_ktime_get_with_offset(offset); }

struct Time { int64_t seconds; long nanoseconds; };
struct Time lx_ns_to_timespec64(int64_t ns)
{
    struct Time t = {ns / 1000000000, ns % 1000000000};
    if (t.nanoseconds < 0) --t.seconds, t.nanoseconds += 1000000000;
    return t;
}
void lx_ktime_get_real_ts64(struct Time *t) { *t = lx_ns_to_timespec64((int64_t)linux_port_clock()); }

struct Calendar { int second, minute, hour, day, month, year, weekday, yearday, dst; };
void lx_rtc_time64_to_tm(int64_t time, struct Calendar *c)
{
    int64_t days = time / 86400;
    int rest = (int)(time % 86400);
    if (rest < 0) rest += 86400, --days;
    // Days to a civil date with years that start in March
    const int64_t z = days + 719468, era = (z >= 0 ? z : z - 146096) / 146097;
    const unsigned doe = (unsigned)(z - era * 146097);
    const unsigned yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    const unsigned doy = doe - (365 * yoe + yoe / 4 - yoe / 100), mp = (5 * doy + 2) / 153;
    const int month = (int)(mp < 10 ? mp + 3 : mp - 9);
    const int year = (int)((int64_t)yoe + era * 400) + (month <= 2);
    const bool leap = !(year % 4) && (year % 100 || !(year % 400));
    static const uint16_t before[] = {0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334};
    const int day = (int)(doy - (153 * mp + 2) / 5) + 1;
    *c = (struct Calendar){rest % 60, rest / 60 % 60, rest / 3600, day, month - 1, year - 1900,
                           (int)(((days + 4) % 7 + 7) % 7), before[month - 1] + day - 1 + (leap && month > 2), 0};
}

static void pause_for(uint64_t ns)
{
    const uint64_t deadline = linux_port_time() + ns;
    const int channel = 0;
    while (linux_port_wait(&channel, deadline)) {}
}
void lx_msleep(unsigned ms) { pause_for(ms * LX_MSEC); }
void lx_usleep_range_state(unsigned long min, unsigned long max, unsigned state)
{
    (void)max; (void)state;
    pause_for(min * 1000);
}
// The argument is in units of 2^-32 s, as scaled by udelay.
void lx___const_udelay(unsigned long loops) { linux_port_delay((loops * 1000000000ull >> 32) + 1); }

// Locks
void lx___mutex_init(struct lx_mutex *m, const char *name, void *key)
{
    (void)name; (void)key;
    *m = (struct lx_mutex){0};
    lx_list_init(&m->waiters);
}
void lx_mutex_lock(struct lx_mutex *m)
{
    const uintptr_t self = linux_port_self();
    if (m->owner == self) linux_port_stop("recursive mutex");
    while (m->owner) linux_port_wait(m, LINUX_PORT_FOREVER);
    m->owner = self;
}
void lx_mutex_unlock(struct lx_mutex *m)
{
    m->owner = 0;
    linux_port_wake(m);
}
void lx___init_rwsem(struct lx_rwsem *s, const char *name, void *key)
{
    (void)name; (void)key;
    *s = (struct lx_rwsem){0};
    lx_list_init(&s->waiters);
}
void lx__raw_spin_lock(uint32_t *lock) { (void)lock; }
void lx__raw_spin_unlock(uint32_t *lock) { (void)lock; }
unsigned long lx__raw_spin_lock_irqsave(uint32_t *lock) { (void)lock; return 0; }
void lx__raw_spin_unlock_irqrestore(uint32_t *lock, unsigned long flags) { (void)lock; (void)flags; }

// Completions
void lx___init_swait_queue_head(struct lx_swait_head *q, const char *name, void *key)
{
    (void)name; (void)key;
    q->lock = 0;
    lx_list_init(&q->tasks);
}
void lx_complete(struct lx_completion *c)
{
    if (c->done != UINT32_MAX) ++c->done;
    linux_port_wake(c);
}
unsigned long lx_wait_for_completion_timeout(struct lx_completion *c, unsigned long jiffies)
{
    const uint64_t deadline = linux_port_time() + jiffies * LX_JIFFY;
    while (!c->done) if (!linux_port_wait(c, deadline) && !c->done) return 0;
    if (c->done != UINT32_MAX) --c->done;
    const uint64_t now = linux_port_time();
    const unsigned long left = now < deadline ? (deadline - now) / LX_JIFFY : 0;
    return left ? left : 1;
}

// Wait queues. A sleeping thread waits for its own identity.
void lx___init_waitqueue_head(struct lx_wait_head *q, const char *name, void *key)
{
    (void)name; (void)key;
    q->lock = 0;
    lx_list_init(&q->head);
}
void lx_init_wait_entry(struct lx_wait_entry *e, int flags)
{
    *e = (struct lx_wait_entry){.flags = (uint32_t)flags, .task = (void *)linux_port_self()};
    lx_list_init(&e->entry);
}
long lx_prepare_to_wait_event(struct lx_wait_head *q, struct lx_wait_entry *e, int state)
{
    (void)state;
    if (e->entry.next == &e->entry) lx_list_append(&e->entry, &q->head);
    return 0;
}
void lx_finish_wait(struct lx_wait_head *q, struct lx_wait_entry *e)
{
    (void)q;
    if (e->entry.next != &e->entry) lx_list_remove(&e->entry);
}
int lx___wake_up(struct lx_wait_head *q, unsigned mode, int count, void *key)
{
    (void)mode; (void)count; (void)key;
    for (struct lx_list *l = q->head.next; l != &q->head; l = l->next)
        linux_port_wake(((struct lx_wait_entry *)(void *)((char *)l - offsetof(struct lx_wait_entry, entry)))->task);
    return 1;
}
void lx_schedule(void) { linux_port_wait((void *)linux_port_self(), LINUX_PORT_FOREVER); }

// Threads
void linux_thread(void (*function)(void *), void *context) { function(context); }
struct Thread { int (*function)(void *); void *data; bool started; };
static void thread_main(void *context)
{
    struct Thread *const t = context;
    while (!t->started) linux_port_wait(t, LINUX_PORT_FOREVER);
    t->function(t->data);
}
void *lx_do_kthread_create(int (*function)(void *), void *data, int node, const char *name, struct lx_va *va)
{
    (void)node; (void)name; (void)va;
    struct Thread *const t = lx_zalloc(sizeof *t);
    if (!t) return (void *)(intptr_t)-LX_ENOMEM;
    *t = (struct Thread){function, data, false};
    return linux_port_thread(thread_main, t) ? t : (void *)(intptr_t)-LX_ENOMEM;
}
int lx_wake_up_process(struct Thread *t)
{
    t->started = true;
    linux_port_wake(t);
    return 1;
}

// Work queues. Threads are added while all of them are busy. An item never runs
// twice at the same time, like in Linux.
struct Worker { const struct lx_work *running; struct Worker *next; uintptr_t self; };
struct lx_workqueue { struct lx_list items; unsigned count, idle, limit; };
static struct Worker *workers;
enum { MANY = 12 };
static struct lx_workqueue shared = {.limit = MANY};
struct lx_workqueue *lx_system_wq = &shared, *lx_system_percpu_wq = &shared;

static const struct Worker *runner(const struct lx_work *work)
{
    for (const struct Worker *w = workers; w; w = w->next) if (w->running == work) return w;
    return NULL;
}

static struct lx_work *next_item(struct lx_workqueue *wq)
{
    for (struct lx_list *l = wq->items.next; l != &wq->items; l = l->next) {
        struct lx_work *const work = (struct lx_work *)(void *)((char *)l - offsetof(struct lx_work, entry));
        if (!runner(work)) return work;
    }
    return NULL;
}

static void worker_main(void *context)
{
    struct lx_workqueue *const wq = context;
    struct Worker me = {NULL, workers, linux_port_self()};
    workers = &me;
    for (;;) {
        struct lx_work *const work = next_item(wq);
        if (!work) {
            ++wq->idle;
            linux_port_wait(wq, LINUX_PORT_FOREVER);
            --wq->idle;
            continue;
        }
        lx_list_remove(&work->entry);
        work->data &= ~1ull;
        me.running = work;
        work->func(work);
        // The item may have been freed. Only its address is used from here on.
        me.running = NULL;
        linux_port_wake(work);
        linux_port_wake(wq);
    }
}

static void enqueue(struct lx_workqueue *wq, struct lx_work *work)
{
    work->data |= 1;
    lx_list_append(&work->entry, &wq->items);
    if (!wq->idle && wq->count < wq->limit && linux_port_thread(worker_main, wq)) ++wq->count;
    linux_port_wake(wq);
}

struct lx_workqueue *lx_do_alloc_workqueue(const char *name, unsigned flags, int active, struct lx_va *va)
{
    (void)name; (void)va;
    struct lx_workqueue *const wq = lx_zalloc(sizeof *wq);
    if (!wq) return NULL;
    lx_list_init(&wq->items);
    wq->limit = flags & 1u << 17 || active == 1 ? 1 : MANY / 2;  // __WQ_ORDERED
    return wq;
}
void lx_destroy_workqueue(struct lx_workqueue *wq) { wq->limit = 0; }  // its threads stay idle

bool lx_queue_work_on(int cpu, struct lx_workqueue *wq, struct lx_work *work)
{
    (void)cpu;
    if (work->data & 1) return false;
    enqueue(wq, work);
    return true;
}

// Timers. One thread waits for the earliest deadline.
struct Deadline { struct Deadline *next; uint64_t when; void *object; bool alarm; };
static struct Deadline *deadlines, *spare;
static const char timer_channel;

static bool disarm(const void *object)
{
    for (struct Deadline **p = &deadlines; *p; p = &(*p)->next) {
        struct Deadline *const d = *p;
        if (d->object != object) continue;
        *p = d->next;
        d->next = spare;
        spare = d;
        return true;
    }
    return false;
}

static void arm(void *object, uint64_t when, bool alarm)
{
    disarm(object);
    struct Deadline *d = spare;
    if (d) spare = d->next;
    else if (!(d = lx_zalloc(sizeof *d))) linux_port_stop("no memory for a timer");
    struct Deadline **p = &deadlines;
    while (*p && (*p)->when <= when) p = &(*p)->next;
    *d = (struct Deadline){*p, when, object, alarm};
    *p = d;
    linux_port_wake(&timer_channel);
}

static void timer_main(void *context)
{
    (void)context;
    for (;;) {
        const uint64_t now = linux_port_time();
        struct Deadline *const d = deadlines;
        if (!d || d->when > now) {
            linux_port_wait(&timer_channel, d ? d->when : LINUX_PORT_FOREVER);
            continue;
        }
        void *const object = d->object;
        const bool alarm = d->alarm;
        disarm(object);
        if (alarm) {
            struct lx_alarm *const a = object;
            a->state = 0;
            a->function(a, lx_ktime_get_with_offset(a->type));
        } else {
            struct lx_delayed_work *const w = object;
            w->timer.pprev = NULL;
            enqueue(w->wq, &w->work);
        }
    }
}

void lx_timer_init_key(struct lx_timer *t, void (*function)(struct lx_timer *), unsigned flags, const char *name,
                       void *key)
{
    (void)name; (void)key;
    *t = (struct lx_timer){.function = function, .flags = flags};
}
// Only an identity for delayed work. Its timer never runs by itself.
void lx_delayed_work_timer_fn(struct lx_timer *t) { (void)t; }

bool lx_queue_delayed_work_on(int cpu, struct lx_workqueue *wq, struct lx_delayed_work *w, unsigned long delay)
{
    if (!delay) return lx_queue_work_on(cpu, wq, &w->work);
    if (w->work.data & 1) return false;
    w->work.data |= 1;
    w->wq = wq;
    w->timer.pprev = &w->timer.next;
    arm(w, linux_port_time() + delay * LX_JIFFY, false);
    return true;
}

// Take a pending item back. False if it was not pending.
static bool withdraw(struct lx_work *work, struct lx_timer *timer)
{
    if (!(work->data & 1)) return false;
    if (timer && timer->pprev) {
        disarm(work);
        timer->pprev = NULL;
    } else lx_list_remove(&work->entry);
    work->data &= ~1ull;
    return true;
}

static void drain(const struct lx_work *work)
{
    const struct Worker *w;
    while ((w = runner(work)) && w->self != linux_port_self()) linux_port_wait(work, LINUX_PORT_FOREVER);
}

bool lx_cancel_work(struct lx_work *w) { return withdraw(w, NULL); }
bool lx_cancel_delayed_work(struct lx_delayed_work *w) { return withdraw(&w->work, &w->timer); }
bool lx_cancel_work_sync(struct lx_work *w)
{
    const bool pending = withdraw(w, NULL);
    drain(w);
    return pending;
}
bool lx_cancel_delayed_work_sync(struct lx_delayed_work *w)
{
    const bool pending = withdraw(&w->work, &w->timer);
    drain(&w->work);
    return pending;
}
bool lx_mod_delayed_work_on(int cpu, struct lx_workqueue *wq, struct lx_delayed_work *w, unsigned long delay)
{
    const bool pending = withdraw(&w->work, &w->timer);
    lx_queue_delayed_work_on(cpu, wq, w, delay);
    return pending;
}
unsigned lx_work_busy(struct lx_work *w) { return (w->data & 1) | (runner(w) ? 2u : 0); }

void lx_alarm_init(struct lx_alarm *a, int type, void (*function)(struct lx_alarm *, int64_t))
{
    *a = (struct lx_alarm){.function = function, .type = type};
}
void lx_alarm_start(struct lx_alarm *a, int64_t when)
{
    a->expires = when;
    a->state = 1;
    if (a->type == 0) when += (int64_t)(linux_port_time() - linux_port_clock());
    arm(a, when < 0 ? 0 : (uint64_t)when, true);
}
void lx_alarm_start_relative(struct lx_alarm *a, int64_t delay)
{
    lx_alarm_start(a, lx_ktime_get_with_offset(a->type) + delay);
}
int lx_alarm_try_to_cancel(struct lx_alarm *a) { a->state = 0; return disarm(a); }
int lx_alarm_cancel(struct lx_alarm *a) { return lx_alarm_try_to_cancel(a); }

// Notifiers run in the order of their priority.
int lx_blocking_notifier_chain_register(struct lx_notifier_head *head, struct lx_notifier *n)
{
    struct lx_notifier **p = &head->head;
    while (*p && (*p)->priority >= n->priority) {
        if (*p == n) return -17;  // EEXIST
        p = &(*p)->next;
    }
    n->next = *p;
    *p = n;
    return 0;
}
int lx_blocking_notifier_chain_unregister(struct lx_notifier_head *head, struct lx_notifier *n)
{
    for (struct lx_notifier **p = &head->head; *p; p = &(*p)->next)
        if (*p == n) { *p = n->next; return 0; }
    return -LX_ENOENT;
}
int lx_blocking_notifier_call_chain(struct lx_notifier_head *head, unsigned long value, void *data)
{
    int result = 0;
    for (struct lx_notifier *n = head->head, *next; n; n = next) {
        next = n->next;
        result = n->call(n, value, data);
        if (result & 0x8000) break;
    }
    return result;
}
int lx_register_reboot_notifier(struct lx_notifier *n) { (void)n; return 0; }
int lx_unregister_reboot_notifier(struct lx_notifier *n) { (void)n; return 0; }

struct Deferred { struct lx_work work; void (*call)(void *); void *context; };
static void deferred_main(struct lx_work *work)
{
    struct Deferred *const d = (struct Deferred *)(void *)work;
    d->call(d->context);
    lx_kfree(d);
}
bool lx_defer(void (*call)(void *), void *context)
{
    struct Deferred *const d = lx_zalloc(sizeof *d);
    if (!d) return false;
    *d = (struct Deferred){{.func = deferred_main}, call, context};
    lx_list_init(&d->work.entry);
    return lx_queue_work_on(0, &shared, &d->work);
}

bool lx_runtime_start(void)
{
    lx_list_init(&shared.items);
    return linux_port_thread(timer_main, NULL);
}
