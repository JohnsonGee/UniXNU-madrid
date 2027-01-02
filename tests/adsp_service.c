// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Runs remote/AdspService.c for tests/test_adsp_service.py. The registers, the secure world and the
// supplies are on the other end of the pipe, as in the tests of the SoC kits. The metadata is
// real memory that nobody may touch while the secure world has it.
#include "bridge.h"
#include <string.h>
#include <sanitizer/asan_interface.h>
#include "board/BoardData.inc"
#include "remote/SensorFiles.h"
#include "remote/SensorService.h"

// Places of the blocks in tests/remote.py of the kits
enum { LOCKS = 0x1000000, CONTROLLER = 0x2000000, CHANNEL = 0x3000000, SECURE = 0x4000000, OWNER = 0x5000000 };
// What the owner says. Each has a register of its own there.
enum { SUPPLY = 0, STATE = 4, LENT = 8, LOAD = 0xc, CLOCK = 0x10, CONNECTED = 0x14, RECEIVED = 0x18, METADATA = 0x1c,
       ENDED = 0x20, PRESENT = 0x24, TAKEN = 0x28 };
enum { INIT = 0x42000201, SHUTDOWN = 0x42000206, FILES = 16 };

#define BLOCK(name, base) \
    static uint32_t read_##name(void *context, uint32_t at) { return read32(context, (base) + at); } \
    static void write_##name(void *context, uint32_t at, uint32_t value) { write32(context, (base) + at, value); }
BLOCK(locks, LOCKS)
BLOCK(controller, CONTROLLER)
BLOCK(channel, CHANNEL)

static void tell(uint32_t what, uint32_t value) { write32(&cookie, OWNER + what, value); }
static uint32_t ask(uint32_t what) { return read32(&cookie, OWNER + what); }
static uint64_t wide(void)
{
    const uint64_t high = number();
    return high << 32 | number();
}
static void tell_bytes(uint32_t what, const uint8_t *data, uint32_t bytes)
{
    tell(what, bytes);
    for (uint32_t i = 0; i < bytes; ++i) tell(what, data[i]);
}

static const struct MdrWindow windows[] = MDR_POWER_WINDOWS;
const struct MdrWindow *mdr_power_window(unsigned window)
{
    require(sizeof(windows) / sizeof(*windows) == MDR_WINDOWS && window < MDR_WINDOWS);
    return &windows[window];
}

// Supplies. They belong to the service only inside of run.
static struct MdrPower power;
static bool lent;

static bool run(void (*function)(void *, struct MdrPower *), void *context)
{
    require(!lent);
    if (!ask(LENT)) return false;
    lent = true;
    function(context, &power);
    lent = false;
    return true;
}
static void check(const struct MdrSupply *s, unsigned block)
{
    require(lent && s == &power.supply && block == MDR_ADSP_BLOCK);
}
bool mdr_supply_on(struct MdrSupply *s, unsigned block)
{
    check(s, block);
    tell(SUPPLY, 1);
    return ask(SUPPLY);
}
bool mdr_supply_off(struct MdrSupply *s, unsigned block)
{
    check(s, block);
    tell(SUPPLY, 0);
    return ask(SUPPLY);
}
bool mdr_supply_is_on(const struct MdrSupply *s, unsigned block)
{
    check(s, block);
    return ask(STATE) == 1;
}
bool mdr_supply_is_off(const struct MdrSupply *s, unsigned block)
{
    check(s, block);
    return ask(STATE) == 0;
}

static struct MdrAdspService service;
static struct MdrAdspOwner owner;
static struct MdrAdspUser users[MDR_ADSP_USERS + 1];
static struct MdrFile segments[ART_ADSP_PARTS][FILES];
static void *files[ART_ADSP_PARTS][FILES + 1];
static uint32_t lengths[ART_ADSP_PARTS];  // of the metadata
static struct ArtScm scm;
static bool closed = true;  // everything may be used for something else
static const char *answer;

static void monitor_call(void *context, uint64_t x[8])
{
    const uint64_t function = x[0], processor = x[2];
    const unsigned part = processor == 1;
    if (function == INIT) {
        // The secure world reads the headers and hashes, then it keeps the pages.
        require(x[3] == owner.parts[part].pages);
        tell_bytes(METADATA, owner.parts[part].metadata, lengths[part]);
        ASAN_POISON_MEMORY_REGION(owner.parts[part].metadata, owner.parts[part].page_bytes);
    }
    for (uint32_t i = 0; i < 16; ++i) write32(context, SECURE + 4*i, (uint32_t)(x[i / 2] >> 32*(i % 2)));
    for (uint32_t i = 0; i < 8; ++i) {
        x[i] = read32(context, SECURE + 8*i);
        x[i] |= (uint64_t)read32(context, SECURE + 8*i + 4) << 32;
    }
    if (function == SHUTDOWN && !x[0] && !x[1])
        ASAN_UNPOISON_MEMORY_REGION(owner.parts[part].metadata, owner.parts[part].page_bytes);
}

static bool load(void *context, uint64_t address, const void *from, uint32_t bytes, uint32_t total)
{
    require(context == &cookie && bytes <= total && !from == !bytes);
    tell(LOAD, (uint32_t)(address >> 32));
    tell(LOAD, (uint32_t)address);
    tell(LOAD, total);
    tell_bytes(LOAD, from, bytes);
    return ask(LOAD);
}

static uint64_t now_ms(void *context)
{
    require(context == &cookie);
    return ask(CLOCK);
}

static void send(uint32_t user, uint32_t session, const char *text)
{
    answer = 0;
    require(mdr_adsp_send(&service, user, session, text, (uint32_t)strlen(text)) == ART_SENT);
}

static void connected(void *context, uint32_t session)
{
    const uint32_t user = (uint32_t)((struct MdrAdspUser *)context - users);
    require(!closed && !lent);
    tell(CONNECTED, user);
    tell(CONNECTED, session);
    if (session && answer) send(user, session, answer);
}

static void receive(void *context, uint32_t session, const void *message, uint32_t bytes)
{
    const uint32_t user = (uint32_t)((struct MdrAdspUser *)context - users);
    require(!closed && session);
    tell(RECEIVED, user);
    tell(RECEIVED, session);
    tell_bytes(RECEIVED, message, bytes);
    if (answer) send(user, session, answer);
    // The message is still there.
    tell_bytes(RECEIVED, message, bytes);
}

// Sound. Each route plays a wave of its own or keeps what it has recorded, in frames of two
// channels with 16 bits.
enum { KEPT = 48000 };
static struct MdrAudioService audio;
static struct MdrAudioOwner audio_owner;
static struct Player {
    bool wanted;         // between a start and a stop
    bool running;        // until the end was reported
    uint32_t place;      // frames until now
    uint32_t most;       // that are filled in one period
    uint32_t stop_at;    // period in which the sound stops itself, or zero
    bool again;          // starts once more as soon as it has ended
    struct MdrSound sound;
    int16_t kept[KEPT][2];
} players[MDR_AUDIO_ROUTES];

static int16_t wave(uint32_t channel, uint32_t index)
{
    const int32_t value = (int32_t)((index*7 + channel*1009) % 0x7ffe) + 1;
    return (int16_t)(channel % 2 ? -value : value);
}

static uint32_t samples(void *context, void *data, uint32_t frames)
{
    struct Player *const p = context;
    int16_t (*const pairs)[2] = data;
    require(p->wanted && frames <= p->sound.frames && !lent);
    if (p->stop_at && !--p->stop_at) {
        p->wanted = false;
        mdr_audio_stop(&audio, (enum MdrAudioRoute)(p - players));
        return frames;
    }
    if (p - players == MDR_AUDIO_MICROPHONES) {
        require(p->place + frames <= KEPT);
        memcpy(p->kept[p->place], data, frames*sizeof(*pairs));
    } else {
        if (frames > p->most) frames = p->most;
        for (uint32_t i = 0; i < frames; ++i)
            for (uint32_t j = 0; j < 2; ++j) pairs[i][j] = wave(j, p->place + i);
    }
    p->place += frames;
    return frames;
}

static bool play(enum MdrAudioRoute route);

static void ended(void *context, bool failed)
{
    struct Player *const p = context;
    require(p->running && p->wanted == failed && !closed);
    p->running = p->wanted = false;
    tell(ENDED, (uint32_t)(p - players));
    tell(ENDED, failed);
    // The memory belongs to somebody else from now on.
    memset(audio_owner.memory[p - players].samples, 0xe5, audio_owner.memory[p - players].bytes);
    if (p->again) { p->again = false; (void)play((enum MdrAudioRoute)(p - players)); }
}

static bool play(enum MdrAudioRoute route)
{
    struct Player *const p = &players[route];
    if (!mdr_audio_start(&audio, route, &p->sound)) return false;
    p->wanted = p->running = true;
    p->place = 0;
    return true;
}

// Sensors. The owner tells what it gets and takes it or not.
static struct MdrSensorService sensors;
static uint32_t refuse;           // bits of the sensors whose reports are not taken
static uint32_t off_at[2] = {UINT32_MAX, UINT32_MAX};  // the sensor turned off when it appears, or with a report

static void turn_off(uint32_t sensor, unsigned when)
{
    if (off_at[when] != sensor) return;
    off_at[when] = UINT32_MAX;
    require(mdr_sensors_set(&sensors, (enum MdrSensor)sensor, 0));
}

static void present(void *context, enum MdrSensor sensor, bool there)
{
    require(context == &cookie && !closed && !lent);
    tell(PRESENT, sensor);
    tell(PRESENT, there);
    turn_off(sensor, 0);
}

static bool take(void *context, enum MdrSensor sensor, const struct MdrSensorReport *reports, uint32_t count)
{
    const bool taken = !(refuse >> sensor & 1);
    uint32_t words = 3;
    require(context == &cookie && !closed && !lent && count && count <= MDR_SENSOR_QUEUE);
    for (uint32_t i = 0; i < count; ++i) words += 3 + reports[i].bytes;
    tell(TAKEN, words);
    tell(TAKEN, sensor);
    tell(TAKEN, taken);
    tell(TAKEN, count);
    for (uint32_t i = 0; i < count; ++i) {
        tell(TAKEN, (uint32_t)(reports[i].ticks >> 32));
        tell(TAKEN, (uint32_t)reports[i].ticks);
        tell_bytes(TAKEN, reports[i].data, reports[i].bytes);
    }
    turn_off(sensor, 1);
    return taken;
}

// Files for the sensors, as the vendor has them and as the ADSP gets them
enum { VENDOR_FILES = 80 };
static struct ArtFile vendor[VENDOR_FILES];
static uint32_t vendor_files;
static struct MdrSensorFiles chosen;
static struct ArtFolder folder;   // what the ADSP may change

static void *text(uint32_t bytes)
{
    uint8_t *const data = calloc(1, bytes + 1u);
    for (uint32_t i = 0; i < bytes; ++i) data[i] = (uint8_t)number();
    return data;
}

static void forget_vendor(void)
{
    for (uint32_t i = 0; i < vendor_files; ++i) {
        free((void *)(uintptr_t)vendor[i].name);
        free((void *)(uintptr_t)vendor[i].data);
    }
    vendor_files = 0;
}

static void forget_folder(void)
{
    free(folder.files);
    free(folder.blocks);
    folder = (struct ArtFolder){0};
    owner.folder = 0;
}

static void result(uint32_t value)
{
    printf("= %x\n", value);
    fflush(stdout);
}

int main(void)
{
    char op;
    const struct ArtMonitor monitor = {&cookie, monitor_call, pause_once};
    while (scanf(" %c", &op) == 1) {
        if (op == 'o') {
            // Everything that does not depend on the firmware
            const uint32_t polls = number();
            owner.memory = bridge(polls);
            owner.locks = (struct ArtIo){&cookie, read_locks, write_locks, pause_once, polls};
            owner.ipcc = (struct ArtIo){&cookie, read_controller, write_controller, pause_once, polls};
            owner.aoss = (struct ArtIo){&cookie, read_channel, write_channel, pause_once, polls};
            owner.memory_bytes = number();
            owner.scm = &scm;
            owner.run = run;
            owner.load = load;
            owner.now_ms = now_ms;
            owner.context = &cookie;
            owner.users = users;
            result(art_scm_open(&scm, &monitor));
        } else if (op == 'f') {
            // A file of exactly this size. Number zero is the .mdt, the others follow from .b00 on.
            const uint32_t part = number(), file = number(), bytes = number();
            require(closed && part < ART_ADSP_PARTS && file <= FILES);
            free(files[part][file]);
            uint8_t *const data = files[part][file] = bytes ? malloc(bytes) : 0;
            for (uint32_t i = 0; i < bytes; ++i) data[i] = (uint8_t)number();
            *(file ? &segments[part][file - 1] : &owner.parts[part].image) = (struct MdrFile){data, bytes};
            result(1);
        } else if (op == 'a') {
            // The places of a part
            const uint32_t part = number();
            struct MdrAdspPart *const p = &owner.parts[part];
            require(closed && part < ART_ADSP_PARTS);
            p->memory = wide();
            p->memory_bytes = wide();
            p->pages = wide();
            p->page_bytes = wide();
            p->count = number();
            p->segments = p->count ? segments[part] : 0;
            lengths[part] = number();
            free(p->metadata);
            p->metadata = number() ? malloc(p->page_bytes) : 0;
            result(1);
        } else if (op == 'u') {
            owner.count = number();
            for (uint32_t i = 0; i < owner.count; ++i) {
                const uint32_t name = number(), instance = number();
                if (i <= MDR_ADSP_USERS) users[i] = (struct MdrAdspUser){name, instance, number(), &users[i], connected,
                                                                             receive};
            }
            result(1);
        } else if (op == 'b') {
            // One missing thing at a time
            const struct MdrAdspOwner good = owner;
            require(closed && !mdr_adsp_open(0, &owner) && !mdr_adsp_open(&service, 0));
            for (unsigned i = 0; i < 5; ++i) {
                if (i == 0) owner.scm = 0;
                if (i == 1) owner.run = 0;
                if (i == 2) owner.load = 0;
                if (i == 3) owner.now_ms = 0;
                if (i == 4) owner.users = 0;
                require(!mdr_adsp_open(&service, &owner));
                owner = good;
            }
            for (unsigned i = 0; i < 2; ++i) {
                const struct MdrAdspUser user = users[0];
                if (i) users[0].receive = 0; else users[0].connected = 0;
                require(!mdr_adsp_open(&service, &owner));
                users[0] = user;
            }
            require(mdr_adsp_run(0) == MDR_ADSP_IDLE && !mdr_adsp_close(0) && !mdr_adsp_running(0));
            require(mdr_adsp_run(&service) == MDR_ADSP_IDLE && mdr_adsp_close(&service));
            require(mdr_adsp_send(0, 0, 1, "a", 1) == ART_SENT_NEVER);
            require(mdr_adsp_send(&service, 0, 1, "a", 1) == ART_SENT_NEVER);
            mdr_adsp_watchdog(0);
            mdr_adsp_watchdog(&service);
            result(1);
        } else if (op == 'O') {
            const bool done = mdr_adsp_open(&service, &owner);
            closed = closed && !done;
            result(done);
        } else if (op == 'R') {
            const uint32_t ms = mdr_adsp_run(&service);
            mdr_sensors_run(&sensors);
            result(ms);
        } else if (op == 'C') {
            const bool done = mdr_adsp_close(&service);
            if (done && !closed) {
                // The owner gives its pages away.
                closed = true;
                for (unsigned i = 0; i < ART_ADSP_PARTS; ++i)
                    memset(owner.parts[i].metadata, 0xe5, owner.parts[i].page_bytes);
            }
            result(done);
        } else if (op == 'W') {
            mdr_adsp_watchdog(&service);
            result(mdr_adsp_running(&service));
        } else if (op == 'A') {
            answer = number() ? "hello" : 0;
            result(1);
        } else if (op == 'S') {
            const uint32_t user = number(), session = number(), bytes = number();
            uint8_t *const data = malloc(bytes ? bytes : 1);
            for (uint32_t i = 0; i < bytes; ++i) data[i] = (uint8_t)number();
            result(mdr_adsp_send(&service, user, session, data, bytes));
            free(data);
        } else if (op == 'e') {
            // The interface of a route and its memory. Kind zero is one that nobody knows.
            const uint32_t route = number();
            struct ArtEndpoint *const e = &audio_owner.endpoints[route];
            require(closed && route < MDR_AUDIO_ROUTES);
            e->kind = number();
            e->index = (uint16_t)number();
            e->format.rate = number();
            e->format.bits = (uint16_t)number();
            e->format.channels = (uint16_t)number();
            e->lines = 1;
            e->slots = (1u << e->format.channels) - 1;
            e->count = e->format.channels;
            e->width = 32;
            audio_owner.memory[route].address = wide();
            audio_owner.memory[route].bytes = number();
            free(audio_owner.memory[route].samples);
            audio_owner.memory[route].samples = malloc(audio_owner.memory[route].bytes);
            owner.audio = &audio;
            result(mdr_audio_open(&audio, &audio_owner));
        } else if (op == 'E') {
            // The interfaces of the phone in the same memory
            require(closed);
            mdr_audio_endpoints(audio_owner.endpoints);
            result(mdr_audio_open(&audio, &audio_owner));
        } else if (op == 'p') {
            const uint32_t route = number();
            struct Player *const p = &players[route];
            p->sound = (struct MdrSound){{number(), 16, 2}, 0, 0, p, samples, ended};
            p->sound.frames = number();
            p->sound.periods = number();
            p->most = number();
            p->stop_at = number();
            p->again = number();
            result(play(route));
        } else if (op == 'q') {
            const uint32_t route = number();
            players[route].wanted = false;
            mdr_audio_stop(&audio, route);
            result(players[route].running);
        } else if (op == 'r') {
            result(mdr_audio_ready(&audio));
        } else if (op == 'k') {
            // What was recorded, as in tests/audio.c of the kits
            const struct Player *const p = &players[MDR_AUDIO_MICROPHONES];
            printf("= 1");
            for (uint32_t i = 0; i < p->place*4; ++i) printf("%02x", ((const uint8_t *)p->kept)[i]);
            puts("");
            fflush(stdout);
        } else if (op == 'M' || op == 'N') {
            // The ADSP reads or writes samples, or behind the routes the memory of a call for files.
            const uint32_t route = number(), at = number(), bytes = number(), call = route - MDR_AUDIO_ROUTES;
            const bool sound = route < MDR_AUDIO_ROUTES;
            require(sound ? players[route].running : call < ART_RPC_CALLS && !closed);
            require(at + bytes <= (sound ? audio_owner.memory[route].bytes : owner.file_memory[call].bytes));
            uint8_t *const data = (uint8_t *)(sound ? audio_owner.memory[route].samples :
                                              owner.file_memory[call].data) + at;
            if (op == 'N') require(scanf(" %c", &op) == 1 && op == '1');
            else printf("= 1");
            for (uint32_t i = 0; i < bytes; ++i) {
                unsigned v = data[i];
                if (op == 'M') printf("%02x", v);
                else { require(scanf("%2x", &v) == 1); data[i] = (uint8_t)v; }
            }
            if (op == 'M') { puts(""); fflush(stdout); }
            else result(1);
        } else if (op == 'n') {
            // One more file of the vendor: name and content. Without a name there are none any more.
            const uint32_t bytes = number();
            require(closed && vendor_files < VENDOR_FILES);
            if (bytes) {
                vendor[vendor_files].name = text(bytes);
                vendor[vendor_files].bytes = number();
                vendor[vendor_files].data = text(vendor[vendor_files].bytes);
                ++vendor_files;
            } else forget_vendor();
            result(vendor_files);
        } else if (op == 'm') {
            // What the ADSP gets of them
            struct ArtFile bad = {0, 0, 0, 0};
            require(closed && !mdr_sensor_files(0, vendor, vendor_files) && !mdr_sensor_files(&chosen, 0, 1));
            require(!mdr_sensor_files(&chosen, &bad, 1));
            bad.name = MDR_SENSOR_LIST, bad.bytes = 1;
            require(!mdr_sensor_files(&chosen, &bad, 1));
            const bool done = mdr_sensor_files(&chosen, vendor, vendor_files);
            owner.files = done ? chosen.files : 0;
            owner.file_count = done ? chosen.count : 0;
            result(owner.file_count);
        } else if (op == 'i') {
            const struct ArtFile *const file = &chosen.files[number()];
            require(file->date == MDR_SENSOR_DATE);
            putchar('=');
            for (const char *c = file->name; *c; ++c) printf(" %x", (uint8_t)*c);
            printf(" 0");
            for (uint32_t i = 0; i < file->bytes; ++i) printf(" %x", ((const uint8_t *)file->data)[i]);
            puts("");
            fflush(stdout);
        } else if (op == 'F') {
            // A folder that can be changed, with room for so many files and blocks. Without room there is none.
            const uint32_t places = number(), blocks = number();
            require(closed);
            forget_folder();
            _Static_assert(MDR_SENSOR_PLACES == 512 && MDR_SENSOR_BLOCKS == 1024, "see test_real_size");
            if (places) {
                struct ArtFolderFile *const list = calloc(places, sizeof(*list));
                owner.folder = &folder;
                require(art_folder_open(&folder, MDR_SENSOR_REGISTRY, list, places,
                                        calloc(blocks, sizeof(struct ArtFolderBlock)), blocks));
            }
            result(folder.places);
        } else if (op == 'c') {
            // Fill it with the files of the phone. Each one: path and content.
            const uint32_t count = number();
            struct ArtFile *const phone = calloc(count + 1u, sizeof(*phone));
            for (uint32_t i = 0; i < count; ++i) {
                phone[i].name = text(number());
                phone[i].bytes = number();
                phone[i].data = text(phone[i].bytes);
            }
            const struct ArtFile bad[] = {{0, "a", 1, 0}, {MDR_SENSOR_REGISTRY "a", 0, 1, 0}};
            require(closed && !mdr_sensor_registry(0, phone, count) && !mdr_sensor_registry(&folder, 0, count));
            require(!mdr_sensor_registry(&folder, &bad[0], 1) && !mdr_sensor_registry(&folder, &bad[1], 1));
            result(mdr_sensor_registry(&folder, phone, count));
            for (uint32_t i = 0; i < count; ++i) {
                free((void *)(uintptr_t)phone[i].name);
                free((void *)(uintptr_t)phone[i].data);
            }
            free(phone);
        } else if (op == 'd') {
            // One file of it: name and content
            const uint32_t i = number();
            putchar('=');
            if (i < folder.places && *folder.files[i].name) {
                for (const char *c = folder.files[i].name; *c; ++c) printf(" %x", (uint8_t)*c);
                printf(" 0");
                uint8_t byte;
                for (uint32_t at = 0; art_folder_read(&folder, i, at, &byte, 1); ++at) printf(" %x", byte);
            }
            puts("");
            fflush(stdout);
        } else if (op == 'w') {
            // Memory for one of the calls
            const uint32_t call = number();
            require(closed && call < ART_RPC_CALLS);
            struct ArtRpcMemory *const m = &owner.file_memory[call];
            free(m->data);
            m->address = wide();
            m->bytes = number();
            m->data = malloc(m->bytes);
            result(1);
        } else if (op == 'j') {
            const struct ArtFiles *const f = &service.files;
            printf("= %x %x %x %x %x %x", f->step, (uint32_t)f->error, f->opened, f->missing, f->refused, f->rpc.strays);
            for (const char *c = f->last; *c; ++c) printf(" %x", (uint8_t)*c);
            puts("");
            fflush(stdout);
        } else if (op == 'h') {
            // The sensors are one of the users.
            const uint32_t user = number(), port = number();
            const struct MdrSensorOwner mine = {&service, user, now_ms, present, take, &cookie};
            struct MdrSensorOwner bad = mine;
            require(closed && user < owner.count && !mdr_sensors_open(0, &mine) && !mdr_sensors_open(&sensors, 0));
            bad.adsp = 0;
            require(!mdr_sensors_open(&sensors, &bad));
            bad = mine, bad.now_ms = 0;
            require(!mdr_sensors_open(&sensors, &bad));
            bad = mine, bad.present = 0;
            require(!mdr_sensors_open(&sensors, &bad));
            bad = mine, bad.take = 0;
            require(!mdr_sensors_open(&sensors, &bad));
            require(!mdr_sensors_set(0, MDR_SENSOR_LIGHT, 1) && !mdr_sensors_set(&sensors, MDR_SENSORS, 1));
            mdr_sensors_run(0);
            users[user] = mdr_sensors_user(&sensors, port);
            result(mdr_sensors_open(&sensors, &mine) && mdr_sensors_open(&sensors, &mine));
        } else if (op == 't') {
            const uint32_t sensor = number();
            result(mdr_sensors_set(&sensors, (enum MdrSensor)sensor, number()));
        } else if (op == 'y') {
            refuse = number();
            result(1);
        } else if (op == 'z') {
            const uint32_t when = number();
            off_at[when] = number();
            result(1);
        } else if (op == 'l') {
            const bool again = sensors.session && !mdr_sensors_open(&sensors, &sensors.owner);
            printf("= %x %x\n", sensors.lost, again);
            fflush(stdout);
        } else if (op == 'D') {
            // A descriptor in exactly so much memory. Without any, only its length.
            const uint32_t mask = number(), bytes = number();
            uint8_t *const data = bytes ? malloc(bytes) : 0;
            const size_t length = mdr_sensor_descriptor(mask, data, bytes);
            printf("= %zx", length);
            for (size_t i = 0; data && i < length; ++i) printf(" %x", data[i]);
            puts("");
            fflush(stdout);
            free(data);
        } else if (op == 'v') {
            // One sample
            const uint32_t sensor = number();
            struct ArtSample sample = {.ticks = wide(), .count = number(), .quality = number()};
            for (uint32_t i = 0; i < ART_SENSOR_VALUES; ++i) sample.values[i] = (int64_t)wide();
            struct MdrSensorReport report = {0};
            require(!mdr_sensor_report((enum MdrSensor)sensor, 0, &report) &&
                    !mdr_sensor_report((enum MdrSensor)sensor, &sample, 0));
            printf("= %x", mdr_sensor_report((enum MdrSensor)sensor, &sample, &report));
            printf(" %x %x", (uint32_t)(report.ticks >> 32), (uint32_t)report.ticks);
            require(report.bytes <= sizeof(report.data));
            for (uint32_t i = 0; i < report.bytes; ++i) printf(" %x", report.data[i]);
            puts("");
            fflush(stdout);
        } else if (op == 'B') {
            // One missing thing at a time
            const struct MdrSound good = {{48000, 16, 2}, 480, 4, &players[0], samples, ended};
            static struct MdrAudioService none;
            require(!mdr_audio_open(0, &audio_owner) && !mdr_audio_open(&audio, 0) && !mdr_audio_ready(0));
            mdr_audio_stop(0, MDR_AUDIO_SPEAKER);
            mdr_audio_stop(&audio, MDR_AUDIO_ROUTES);
            require(!mdr_audio_start(0, 0, &good) && !mdr_audio_start(&audio, 0, 0));
            require(!mdr_audio_start(&audio, MDR_AUDIO_ROUTES, &good) && !mdr_audio_start(&none, 0, &good));
            for (unsigned i = 0; i < 7; ++i) {
                struct MdrSound bad = good;
                if (i == 0) bad.samples = 0;
                if (i == 1) bad.ended = 0;
                if (i == 2) bad.frames = UINT32_MAX;
                if (i == 3) bad.periods = UINT32_MAX;
                if (i == 4) bad.periods = ART_AUDIO_PERIODS + 1;
                if (i == 5) bad.periods = 8, bad.frames = 4096;  // more than its memory
                if (i == 6) bad.format.channels = UINT16_MAX;
                require(!mdr_audio_start(&audio, MDR_AUDIO_SPEAKER, &bad) && !mdr_audio_busy(&audio));
            }
            result(1);
        } else if (op == 's') {
            printf("= %x %x %x %x", mdr_adsp_running(&service), service.starts, service.failures, service.strays);
            for (const char *c = service.reason; *c; ++c) printf(" %x", (uint8_t)*c);
            puts("");
            fflush(stdout);
        } else abort();
    }
    forget_vendor();
    forget_folder();
    for (unsigned i = 0; i < ART_RPC_CALLS; ++i) free(owner.file_memory[i].data);
    for (unsigned i = 0; i < MDR_AUDIO_ROUTES; ++i) free(audio_owner.memory[i].samples);
    for (unsigned i = 0; i < ART_ADSP_PARTS; ++i) {
        for (unsigned k = 0; k <= FILES; ++k) free(files[i][k]);
        if (owner.parts[i].metadata) ASAN_UNPOISON_MEMORY_REGION(owner.parts[i].metadata, owner.parts[i].page_bytes);
        free(owner.parts[i].metadata);
    }
    return 0;
}
