/* SPDX-License-Identifier: MPL-2.0 */
/* Copyright (c) 2027, JohnsonGee */

/*
 * The log of XNU in memory and on the screen (patches/xnu/ram-log.patch) as an ordinary program. The memory of the log,
 * the picture and the end of the device tree have pages behind them that nobody may touch, so a wrong index ends the
 * program.
 *
 * usage: test TREE LOG. TREE is a kernel.macho.adt with BASE and SIZE as the place of the log. LOG gets a copy of it.
 */
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>

#include "ram_log.c"

#define BASE    0x123456789abcdef0ULL
#define SIZE    0x8000
#define ROOM    (SIZE - 12)
#define KERNEL  0x10000000ULL
#define VIRTUAL 0xfffffff007004000ULL
#define LENGTH(a) (sizeof(a) / sizeof(*(a)))

#define check(condition) do { \
	if (!(condition)) { \
		fprintf(stderr, "%s:%d: %s\n", __FILE__, __LINE__, #condition); \
		exit(1); \
	} \
} while (0)

const uint8_t ExceptionVectorsBase[1];
unsigned char iso_font[256 * 16];       /* made up, but each character looks different */

static uint8_t   *place;        /* of the log, in the middle of a block of 32 MiB */
static uint8_t   *tree;         /* ends where its last page ends */
static uint8_t   *value;        /* of the property in it */
static uint8_t   *picture;
static uint32_t  length;
static boot_args args;
static uint8_t   expected[1 << 20];
static size_t    written;

vm_offset_t
ml_io_map(vm_offset_t physical, size_t size)
{
	check(physical == (uint64_t)place && size == SIZE);
	return physical;
}

vm_offset_t
ml_io_map_wcomb(vm_offset_t physical, size_t size)
{
	check(physical == screen.base && size == screen.size);
	return physical;
}

static uint32_t
chance(uint32_t limit)
{
	static uint64_t state = 8975;

	state = state * 6364136223846793005ULL + 1442695040888963407ULL;
	return (uint32_t)((state >> 33) % limit);
}

/* Memory in which everything but size bytes at the returned address faults. */
static uint8_t *
guarded(size_t size, size_t offset)
{
	const size_t block = 32 << 20;
	uint8_t *all = mmap(NULL, 2 * block, PROT_NONE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);

	check(all != MAP_FAILED);
	all = (uint8_t *)(((uint64_t)all + block - 1) / block * block) + offset;
	check(mprotect(all, size, PROT_READ | PROT_WRITE) == 0);
	return all;
}

static void
put(uint64_t base, uint64_t size)
{
	memcpy(value, &base, 8);
	memcpy(value + 8, &size, 8);
}

static void
head(uint32_t magic, uint32_t next, uint32_t bytes)
{
	const uint32_t words[] = {magic, next, bytes};

	memcpy(place, words, sizeof(words));
}

static struct ring
now(void)
{
	struct ring found;

	memcpy(&found, place, sizeof(found));
	return found;
}

static void
start(void)
{
	memset(&ram_log, 0, sizeof(ram_log));
	memset(&screen, 0, sizeof(screen));
	ram_log_entry(&args);
}

/* Write text and remember what the log has to contain. */
static void
append(const char *text, size_t size)
{
	check(written + size <= sizeof(expected));
	memcpy(expected + written, text, size);
	written += size;
}

static void
compare(void)
{
	const struct ring found = now();
	const size_t bytes = written < ROOM ? written : ROOM;

	check(found.magic == MAGIC && found.bytes == bytes && found.next == written % ROOM);
	for (size_t i = 0; i < bytes; i++) {
		check(place[12 + (written - bytes + i) % ROOM] == expected[written - bytes + i]);
	}
}

/* A new log, or the one of the firmware goes on. */
static void
test_start(void)
{
	static const char entry[] = "MADRID: XNU entry\n", firmware[] = "UNIXNU: cut off he";

	memset(place, 0xa5, SIZE);
	written = 0;
	start();
	append(entry, sizeof(entry) - 1);
	compare();

	memset(place, 0xa5, SIZE);
	head(MAGIC, sizeof(firmware) - 1, sizeof(firmware) - 1);
	memcpy(place + 12, firmware, sizeof(firmware) - 1);
	written = 0;
	append(firmware, sizeof(firmware) - 1);
	start();
	append("\n", 1);
	append(entry, sizeof(entry) - 1);
	compare();
	/* The line was complete now, and the next start goes on, too. */
	start();
	append(entry, sizeof(entry) - 1);
	compare();
}

static void
test_wrap(void)
{
	static char text[3 * ROOM];
	static const size_t sizes[] = {0, 1, ROOM - 1, ROOM, ROOM + 1, 2 * ROOM, 3 * ROOM};

	memset(place, 0, SIZE);
	written = 0;
	start();
	append("MADRID: XNU entry\n", 18);
	for (size_t i = 0; i < 200; i++) {
		const size_t size = i < LENGTH(sizes) ? sizes[i] : chance(3000);
		for (size_t k = 0; k < size; k++) {
			text[k] = (char)(' ' + chance(90));
		}
		ram_log_write(text, (int)size);
		append(text, size);
		compare();
		if (i % 20 == 19) {     /* Restart. The log stays and begins a line, as the text above has no end of one. */
			start();
			append("\nMADRID: XNU entry\n", 19);
			compare();
		}
	}
	ram_log_write(text, -1);
	compare();
}

/* No head can make the log write somewhere else. What goes on or begins is a log that Linux accepts. */
static void
test_damaged_head(void)
{
	static const uint32_t edges[] = {0, 1, ROOM - 1, ROOM, ROOM + 1, SIZE, 0x7fffffff, 0x80000000, 0xfffffff3, 0xffffffff};

	for (uint32_t i = 0; i < 20000; i++) {
		const uint32_t next = i < 100 ? edges[i % 10] : chance(2) ? chance(ROOM + 9) : chance(0x7fffffff) * 2 + 1;
		const uint32_t bytes = i < 100 ? edges[i / 10] : chance(3) ? chance(ROOM + 9) : chance(0x7fffffff) * 2 + 1;
		const bool whole = bytes == ROOM ? next < ROOM : bytes < ROOM && next <= bytes;

		head(chance(50) ? MAGIC : MAGIC ^ 1u << chance(32), next, bytes);
		const bool known = now().magic == MAGIC;
		start();
		const struct ring found = now();
		check(found.magic == MAGIC && found.bytes <= ROOM && found.next < ROOM && found.next <= found.bytes);
		check((found.bytes >= bytes && whole && known) || found.bytes <= 19 || bytes > ROOM - 19);
		check((whole && known) || found.bytes == 18);
	}
}

static bool
untouched(void)
{
	for (size_t i = 0; i < SIZE; i++) {
		if (place[i] != 0xa5) {
			return false;
		}
	}
	return ram_log.ring == NULL && ram_log.base == 0;
}

/* Places that the log must not have, and trees without one. Writing goes nowhere then. */
static void
test_refused(void)
{
	const uint64_t base = (uint64_t)place;
	const struct { uint64_t base, size; } wrong[] = {
		{0, SIZE}, {base, 0}, {base + 4, SIZE}, {base + 0x1000, SIZE}, {base, SIZE - 4}, {base, SIZE + 0x1000},
		{base | 1ULL << 47, SIZE}, {base | 1ULL << 63, SIZE}, {base, (32 << 20) + 0x4000}, {base, ~0x3fffULL},
		{base, 32 << 20}, {(base & ~0x1ffffffULL) + 0x1ffc000, SIZE}, {KERNEL, SIZE}, {KERNEL - 0x4000, SIZE},
		{KERNEL + args.memSize - 0x4000, 0x4000},
	};
	uint8_t *const name = value - 36;

	memset(place, 0xa5, SIZE);
	for (size_t i = 0; i < LENGTH(wrong); i++) {
		put(wrong[i].base, wrong[i].size);
		start();
		ram_log_write("text", 4);
		ram_log_stage("text");
		ram_log_trap(1, 2, 3);
		ram_log_open();
		check(untouched());
	}
	put(base, SIZE);
	for (uint32_t bytes = 0; bytes < 16; bytes++) {
		memcpy(name + 32, &bytes, 4);
		start();
		check(untouched());
	}
	memcpy(name + 32, &(uint32_t){16}, 4);
	name[7] = 's';          /* "ram-logs" */
	start();
	check(untouched());
	name[7] = 0;
	for (uint32_t cut = 0; cut < length; cut++) {
		args.deviceTreeLength = cut;
		if (tree + cut < value + 16) {
			start();
			check(untouched());
		}
	}
	args.deviceTreeLength = length;
	start();
	check(!untouched());
}

/* Nothing in the tree leads to an access outside of it. */
static void
test_damaged_tree(void)
{
	uint8_t *const good = malloc(length);
	uint32_t found = 0;

	memcpy(good, tree, length);
	for (uint32_t i = 0; i < 20000; i++) {
		for (uint32_t k = chance(4) + 1; k != 0; k--) {
			const uint32_t at = chance(length);
			if (tree + at < value || tree + at >= value + 16) {
				tree[at] = chance(3) ? (uint8_t)chance(256) : 0xff;
			}
		}
		start();
		found += ram_log.base != 0;
		memcpy(tree, good, length);
	}
	check(found > 1000 && found < 20000);
	free(good);
}

/* What the tables from root say about an address: its entry in the last level, or 0. */
static uint64_t
walk(const uint64_t *root, uint64_t address)
{
	static const int shifts[] = {36, 25, 14};
	uint64_t entry = (uint64_t)root;

	for (int level = 0; level < 3; level++) {
		entry = ((const uint64_t *)(entry & ARM_TTE_TABLE_MASK))[(address >> shifts[level]) & 2047];
		if ((entry & 1) == 0 || (level < 2 && (entry & 3) == 1)) {
			return entry;
		}
	}
	return entry;
}

static void
test_map(void)
{
	static uint64_t tables[2][2048] __attribute__((aligned(16384)));
	const uint64_t base = (uint64_t)place, block = 0x12345401, first = base >> 36, second = (base >> 25) & 2047;

	for (int kind = 0; kind < 3; kind++) {
		memset(place, 0, SIZE);
		memset(tables, 0, sizeof(tables));
		if (kind > 0) {
			tables[0][first] = (uint64_t)tables[1] | 3;
			tables[1][second + 1] = block;
		}
		if (kind == 2) {
			tables[1][second] = block;
		}
		start();
		ram_log_map(tables[0]);
		if (kind == 2) {        /* The entry of the kernel stays, and the log waits for its other mapping. */
			check(tables[1][second] == block && ram_log.ring == NULL && ram_log_table() == 0);
			const struct ring before = now();
			ram_log_stage("text");
			check(memcmp(&before, place, sizeof(before)) == 0);
			ram_log_open();
			ram_log_stage("text");
			check(now().bytes > before.bytes);
			continue;
		}
		check(kind == 0 || tables[1][second + 1] == block);
		for (int table = 0; table < 2; table++) {
			const uint64_t *const root = table ? (const uint64_t *)ram_log_table() : tables[0];
			for (uint64_t at = base - 0x8000; at < base + SIZE + 0x8000; at += 0x4000) {
				const uint64_t entry = walk(root, at);
				if (at < base || at >= base + SIZE) {
					check(entry == 0);
				} else {
					/* device memory for the kernel alone, without code, and with its access flag */
					check(entry == (at | 3 | 3 << 2 | 1 << 10 | 3ULL << 53));
				}
			}
		}
	}
	memset(tables, 0, sizeof(tables));
	memset(&ram_log, 0, sizeof(ram_log));
	ram_log_map(tables[0]);
	check(ram_log_table() == 0 && tables[0][first] == 0);
}

#define WIDTH   1208
#define HEIGHT  2624
#define STRIDE  4832
#define COLUMNS 48              /* of letters with 24 by 48 pixels */
#define ROWS    26
#define TOP     (HEIGHT - 27 * 48)

static char shown[ROWS][COLUMNS + 1];
static int  line, column, end;   /* A panic that begins in the row "end" stays. */
static bool full;

static void
next_line(void)
{
	line = (line + 1) % ROWS;
	column = 0;
	full = line == end;
	if (!full && (line + 1) % ROWS != end) {
		memset(shown[(line + 1) % ROWS], ' ', COLUMNS);
	}
}

/* What has to be on the screen after this text */
static void
show(const char *text)
{
	for (; *text != 0 && !full; text++) {
		if (*text == '\n' || column == COLUMNS) {
			next_line();
		}
		if (*text != '\n' && !full) {
			shown[line][column++] = *text;
		}
	}
}

static void
see(void)
{
	const uint32_t *const pixels = (const uint32_t *)picture;

	for (int row = 0; row < ROWS; row++) {
		for (int x = 0; x < COLUMNS * 24; x++) {
			for (int y = 0; y < 48; y++) {
				const uint32_t pixel = pixels[(TOP + 48 * row + y) * (STRIDE / 4) + 24 + x];
				const uint8_t c = (uint8_t)shown[row][x / 24];
				check((pixel != 0xff000000) == (iso_font[16 * c + y / 3] >> x % 24 / 3 & 1));
				check(pixel == 0xff000000 || pixel == 0xffffffff || pixel == 0xffffd040);
			}
		}
	}
	for (int y = 0; y < HEIGHT; y++) {
		for (int x = 0; x < STRIDE / 4; x++) {
			if (y < TOP || y >= TOP + ROWS * 48 || x < 24 || x >= 24 + COLUMNS * 24) {
				check(pixels[y * (STRIDE / 4) + x] == 0xa5a5a5a5);
			}
		}
	}
}

static void
screen_on(void)
{
	args.Video = (Boot_Video){(uint64_t)picture, 1, STRIDE, WIDTH, HEIGHT, 32};
	memset(picture, 0xa5, HEIGHT * STRIDE);
	memset(shown, ' ', sizeof(shown));
	line = column = 0;
	end = -1;
	full = false;
}

/* The same text as in the log is on the lower half of the screen, and nothing else of the picture changes. */
static void
test_screen(void)
{
	char text[400];

	for (int logged = 1; logged >= 0; logged--) {
		put(logged ? (uint64_t)place : 0, SIZE);
		memset(place, 0, SIZE);
		screen_on();
		start();
		show("MADRID: XNU entry\n");
		see();
		check(((const uint32_t *)picture)[TOP * (STRIDE / 4) + 24 + 24] != 0xffffffff);
		for (int i = 0; i < 60; i++) {
			const uint32_t size = chance(i % 3 ? 60 : sizeof(text) - 1);
			for (uint32_t k = 0; k < size; k++) {
				text[k] = (char)(chance(20) ? ' ' + chance(95) : '\n');
			}
			text[size] = 0;
			ram_log_write(text, (int)size);
			show(text);
			if (i == 30) {
				if (column != 0) {
					show("\n");
				}
				ram_log_stage("mmu");
				show("MADRID: XNU mmu\n");
				ram_log_open();
			}
			if (i % 10 == 0) {
				see();
			}
		}
		ram_log_write("\r\t\0\x1b", 4);
		see();
		check((ram_log.ring != NULL) == logged);
		ram_log_screen_off();
		ram_log_write("text\n", 5);
		see();
	}
	put((uint64_t)place, SIZE);
}

/* A long panic ends when the screen is full, so that its reason stays there. The log goes on. */
static void
test_panic(void)
{
	static const char *const first[] = {"panic(cpu 0 caller 0x1): the reason", "panic"};
	char text[80];

	for (size_t kind = 0; kind < LENGTH(first); kind++) {
		put((uint64_t)place, SIZE);
		memset(place, 0, SIZE);
		screen_on();
		start();
		show("MADRID: XNU entry\n");
		/* None of these is one. */
		for (int i = 0; i < 40; i++) {
			const char *const other[] = {"no panic\n", "pani\n", "\n", "Panic\n", " panic\n", "papanic\n"};
			ram_log_write(other[i % LENGTH(other)], (int)strlen(other[i % LENGTH(other)]));
			show(other[i % LENGTH(other)]);
		}
		for (const char *c = first[kind]; *c != 0; c++) {
			ram_log_write(c, 1);
		}
		show(first[kind]);
		end = line;
		for (int i = 0; i < 40; i++) {
			const int size = snprintf(text, sizeof(text), "\npanic again %d %.*s", i, (int)chance(60),
			    "000000000000000000000000000000000000000000000000000000000000");
			ram_log_write(text, size);
			show(text);
			see();
		}
		check(full && screen.pixels == NULL && now().next > 40 * 14);
	}
	put((uint64_t)place, SIZE);
}

/* No picture that the boot loader describes leads to a write outside of it. */
static void
test_other_screens(void)
{
	const uint64_t base = (uint64_t)picture, block = base & ~0x1ffffffULL;
	const Boot_Video wrong[] = {
		{0, 1, STRIDE, WIDTH, HEIGHT, 32}, {base + 2, 1, STRIDE, WIDTH, HEIGHT, 32},
		{base, 1, STRIDE + 2, WIDTH, HEIGHT, 32}, {base, 1, STRIDE - 4, WIDTH, HEIGHT, 32},
		{base, 1, 0, WIDTH, HEIGHT, 32}, {base, 1, 1 << 18, WIDTH, HEIGHT, 32}, {base, 1, STRIDE, 319, HEIGHT, 32},
		{base, 1, 1 << 17, 16385, HEIGHT, 32}, {base, 1, STRIDE, WIDTH, 239, 32}, {base, 1, STRIDE, WIDTH, 16385, 32},
		{base, 1, STRIDE, WIDTH, ~0ULL, 32}, {base, 1, STRIDE, WIDTH, HEIGHT, 16}, {base, 1, STRIDE, WIDTH, HEIGHT, 30},
		{base, 1, STRIDE, WIDTH, HEIGHT, 32 | 1 << 8},
		{block + (32 << 20) - 2000 * STRIDE, 1, STRIDE, WIDTH, HEIGHT, 32}, {~0xfffULL, 1, STRIDE, WIDTH, HEIGHT, 32},
		{1ULL << 47, 1, STRIDE, WIDTH, HEIGHT, 32}, {KERNEL, 1, STRIDE, WIDTH, HEIGHT, 32},
		{KERNEL - HEIGHT * STRIDE + 4, 1, STRIDE, WIDTH, HEIGHT, 32},
	};

	for (size_t i = 0; i < LENGTH(wrong); i++) {
		args.Video = wrong[i];
		start();
		ram_log_write("text", 4);
		ram_log_open();
		check(screen.base == 0 && screen.pixels == NULL && ram_log.ring != NULL);
	}
	for (int i = 0; i < 300; i++) {
		const uint64_t width = 300 + chance(2000), stride = 4 * (width + chance(100));
		const uint64_t height = 200 + chance((uint32_t)(HEIGHT * STRIDE / stride) - 200);

		args.Video = (Boot_Video){base + HEIGHT * STRIDE - height * stride, 1, stride, width, height, 32};
		start();
		check((screen.base != 0) == (width >= 320 && height >= 240));
		for (int k = 0; k < 60; k++) {
			ram_log_write("012345678901234567890123456789012345678901234567890123456789\n", 61);
		}
	}
	args.Video = (Boot_Video){0};
}

/* The pages of the screen are in the same tables, as memory in which writes can wait for each other. */
static void
test_map_screen(void)
{
	static uint64_t tables[2][2048] __attribute__((aligned(16384)));
	const uint64_t block = 0x12345401;

	for (int kind = 0; kind < 6; kind++) {
		const bool logged = kind != 3, near = kind == 4, other = kind == 5;
		uint8_t *const old = place;

		memset(tables, 0, sizeof(tables));
		if (near) {             /* in one block with the picture */
			place = (uint8_t *)(((uint64_t)picture + HEIGHT * STRIDE + 0x7fff) & ~0x3fffULL);
			check(((uint64_t)place ^ (uint64_t)picture) >> 25 == 0);
			check(mprotect(place, SIZE, PROT_READ | PROT_WRITE) == 0);
		} else if (other) {     /* not in one entry of the first level */
			place = mmap((void *)(((uint64_t)picture & ~0xfffffffffULL) - (1ULL << 36)), SIZE, PROT_READ | PROT_WRITE,
			    MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE, -1, 0);
			check(place != MAP_FAILED);
		}
		memset(place, 0, SIZE);
		put(logged ? (uint64_t)place : 0, SIZE);
		screen_on();
		start();
		const uint64_t base = screen.base, second = base >> 25 & 2047;
		if (kind == 1 || kind == 2) {
			tables[0][base >> 36] = (uint64_t)tables[1] | 3;
			tables[1][second - (kind == 1)] = block;      /* The log is above. */
		}
		ram_log_map(tables[0]);
		check((ram_log.ring != NULL) == logged);
		check((screen.pixels != NULL) == (kind != 2 && !other));
		for (int table = 0; table < 2; table++) {
			const uint64_t *const root = table ? (const uint64_t *)ram_log_table() : tables[0];
			for (uint64_t at = base - 0x8000; at < base + screen.size + 0x4000 && screen.pixels; at += 0x4000) {
				const bool inside = at >= base && at < base + screen.size;
				check(walk(root, at) == (inside ? (at | 3 | 1 << 2 | 1 << 10 | 3ULL << 53) : 0));
			}
			for (uint64_t at = (uint64_t)place; at < (uint64_t)place + SIZE && logged; at += 0x4000) {
				check(walk(root, at) == (at | 3 | 3 << 2 | 1 << 10 | 3ULL << 53));
			}
		}
		check(kind != 2 || tables[1][second] == block);
		ram_log_stage("mmu");   /* goes where it can */
		ram_log_open();
		check(screen.pixels != NULL);
		ram_log_stage("fixups");
		show(kind == 2 || other ? "MADRID: XNU entry\nMADRID: XNU fixups\n"
		    : "MADRID: XNU entry\nMADRID: XNU mmu\nMADRID: XNU fixups\n");
		if (!near) {
			see();
		}
		place = old;
	}
	args.Video = (Boot_Video){0};
	put((uint64_t)place, SIZE);
}

/* An exception that the log or the screen causes costs this one alone. The reason is the one of the first exception. */
static void
test_trap_inside(void)
{
	static const char entry[] = "MADRID: XNU entry\n", stop[] = "MADRID: stopped: exception in the kernel, esr "
	    "0x0000000000000001, pc 0x0000000000000002, far 0x0000000000000003\n";

	for (int kind = 0; kind < 4; kind++) {
		memset(place, 0, SIZE);
		screen_on();
		start();
		written = 0;
		append(entry, sizeof(entry) - 1);
		show(entry);
		if (kind == 0) {        /* Drawing was the first thing to fail. */
			ram_log.busy = SCREEN;
			ram_log_trap(1, 2, 3);
		} else if (kind == 1) { /* Writing it was. */
			ram_log.busy = RING;
			ram_log_trap(1, 2, 3);
		} else if (kind == 2) { /* A trap is being written, and then the screen fails. */
			ram_log.traps = 1;
			ram_log.syndrome = 1;
			ram_log.pc = 2;
			ram_log.address = 3;
			ram_log.busy = SCREEN;
			ram_log_trap(4, 5, 6);
		} else {                /* Both do. */
			ram_log.busy = SCREEN;
			ram_log.ring = NULL;
			ram_log_trap(1, 2, 3);
		}
		if (kind == 0 || kind == 2) {
			append(stop, sizeof(stop) - 1);
		} else if (kind == 1) {
			show(stop);
		}
		compare();
		see();
		ram_log_trap(7, 8, 9);
		compare();
		see();
	}
	args.Video = (Boot_Video){0};
}

static void
test_trap(void)
{
	static const char lines[] = "MADRID: XNU entry\n"
	    "MADRID: stopped: exception in the kernel, esr 0x0000000096000045, pc 0xfffffff007104abc, "
	    "far 0x00000000deadbeef\n";
	static const char other[] = "MADRID: XNU entry\n"
	    "MADRID: stopped: exception in the kernel, esr 0x0000000000000000, pc 0xfffffff007104abc, "
	    "far 0xffffffffffffffff\n";

	for (int mmu = 0; mmu < 2; mmu++) {
		memset(place, 0, SIZE);
		start();
		written = 0;
		if (mmu) {
			append(other, sizeof(other) - 1);
			ram_log_trap(0, VIRTUAL + 0x100abc, ~0ULL);
		} else {                /* The PC is a physical address and has to become one that the symbols have. */
			append(lines, sizeof(lines) - 1);
			ram_log_trap(0x96000045, KERNEL + 0x100abc, 0xdeadbeef);
		}
		compare();
		ram_log_trap(1, 2, 3);  /* caused by the first one */
		compare();
	}
}

static void *
writer(void *argument)
{
	char line[32];

	for (int i = 0; i < 400; i++) {
		const int size = snprintf(line, sizeof(line), "T%d %04d\n", (int)(intptr_t)argument, i);
		ram_log_write(line, size);
	}
	return NULL;
}

/* Lines of several processors stay whole, and none is lost. */
static void
test_processors(void)
{
	pthread_t threads[8];
	int next[8] = {0}, lines = 0;

	memset(place, 0, SIZE);
	start();
	ram_log_open();
	for (intptr_t i = 0; i < 8; i++) {
		check(pthread_create(&threads[i], NULL, writer, (void *)i) == 0);
	}
	for (int i = 0; i < 8; i++) {
		pthread_join(threads[i], NULL);
	}
	check(now().bytes == 18 + 8 * 400 * 8 && now().next == now().bytes);
	for (const char *at = (const char *)place + 12 + 18; *at != 0; at += 8, lines++) {
		int thread, number;
		check(sscanf(at, "T%d %d\n", &thread, &number) == 2 && at[7] == '\n' && next[thread]++ == number);
	}
	check(lines == 8 * 400);
}

int
main(int argc, char **argv)
{
	const uint64_t base = BASE;
	FILE *file;

	check(argc == 3 && (file = fopen(argv[1], "rb")) != NULL);
	static uint8_t data[1 << 20];
	length = (uint32_t)fread(data, 1, sizeof(data), file);
	check(length != 0 && length % 4 == 0 && length < sizeof(data));
	fclose(file);
	tree = guarded(sizeof(data), 0) + sizeof(data) - length;
	memcpy(tree, data, length);
	for (uint8_t *at = tree; value == NULL; at++) {
		check(at + 16 <= tree + length);
		value = memcmp(at, &base, 8) == 0 ? at : NULL;
	}
	for (int i = 0; i < 256; i++) {
		for (int y = 0; y < 16 && i != ' '; y++) {
			iso_font[16 * i + y] = (uint8_t)(y % 2 ? i : ~i);
		}
	}
	place = guarded(SIZE, 0x1230000);
	picture = guarded(HEIGHT * STRIDE, 0x1000);
	args.virtBase = VIRTUAL;
	args.physBase = KERNEL;
	args.memSize = 256 << 20;
	args.deviceTreeP = (void *)((uint64_t)tree - KERNEL + VIRTUAL);
	args.deviceTreeLength = length;
	put((uint64_t)place, SIZE);

	test_start();
	test_wrap();
	test_damaged_head();
	test_refused();
	test_damaged_tree();
	test_map();
	test_trap();
	test_processors();
	test_screen();
	test_panic();
	test_other_screens();
	test_map_screen();
	test_trap_inside();

	/* For the tools that read it: a full log of which the beginning is lost */
	memset(place, 0, SIZE);
	start();
	for (int i = 0; i < 5000; i++) {
		char line[32];
		ram_log_write(line, snprintf(line, sizeof(line), "line %d\n", i));
	}
	ram_log_stage("mmu");
	ram_log_trap(0x96000045, KERNEL, 0);
	check((file = fopen(argv[2], "wb")) != NULL && fwrite(place, 1, SIZE, file) == SIZE && fclose(file) == 0);
	return 0;
}
