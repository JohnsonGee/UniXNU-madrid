// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// The only program in the machine of tools/entry_test.py. It stands in for root under Android: it loads
// install/module, hands it the files of its folder and restarts in the way that the boot argument part says.
#include <linux/module.h>

#define FOLDER "/load/"

static int node = -1;

static void say(const char *text, long value)
{
    printf("guest: %s %ld\n", text, value);
}

// Restarts in a way that leads back to Android if anything is not as expected.
static void stop(const char *text)
{
    say(text, errno);
    reboot(LINUX_REBOOT_CMD_RESTART);
    for (;;) sleep(1);
}

// Write all but the last bytes of a file, in pieces that fit nowhere. Returns 0 or the error.
static int give(const char *name, long without)
{
    static char data[300001];
    char path[64];
    struct stat s;
    snprintf(path, sizeof(path), FOLDER "%s", name);
    const int file = open(path, O_RDONLY);
    if (file < 0 || stat(path, &s)) stop("no such file");
    if (node >= 0) close(node);
    node = open("/dev/unixnu", O_WRONLY);
    if (node < 0) stop("device");
    for (long left = s.st_size - without; left > 0;) {
        const long got = read(file, data, left < (long)sizeof(data) ? left : (long)sizeof(data));
        if (got <= 0) stop("read");
        if (write(node, data, got) != got) {
            close(file);
            return errno;
        }
        left -= got;
    }
    close(file);
    return 0;
}

static void restart(const char *command)
{
    say("restart", 0);
    sys_reboot(LINUX_REBOOT_MAGIC1, LINUX_REBOOT_MAGIC2, LINUX_REBOOT_CMD_RESTART2, (void *)command);
    stop("restart");
}

// Every file whose name begins with no- has to be refused.
static void refusals(void)
{
    char names[16][32];
    int count = 0;
    struct dirent entry, *next;
    DIR *folder = opendir(FOLDER);
    while (folder && !readdir_r(folder, &entry, &next) && next)
        if (!strncmp(entry.d_name, "no-", 3) && count < 16) strlcpy(names[count++], entry.d_name, sizeof(names[0]));
    closedir(folder);
    for (int i = 0; i < count; ++i) say(names[i], give(names[i], 0));
}

int main(int count, char **words, char **variables)
{
    unsigned major = 0, minor = 0;
    char number[16] = "";
    const char *part = getenv("part");
    (void)count, (void)words, (void)variables;
    mount("proc", "/proc", "proc", 0, 0);
    mount("sysfs", "/sys", "sysfs", 0, 0);
    const int module = open("/unixnu.ko", O_RDONLY);
    if (my_syscall3(__NR_finit_module, module, "", 0) < 0) stop("module");
    const int file = open("/sys/class/misc/unixnu/dev", O_RDONLY);
    if (read(file, number, sizeof(number) - 1) <= 0) stop("number");
    for (const char *c = number, *colon = strchr(number, ':'); *c >= '0'; ++c)
        if (c < colon) major = major * 10 + (unsigned)(*c - '0');
        else if (c > colon) minor = minor * 10 + (unsigned)(*c - '0');
    // The one of nolibc knows only the first 256 minor numbers.
    if (mknod("/dev/unixnu", S_IFCHR | 0600, major << 8 | (minor & 0xff) | (minor & 0xfff00) << 12)) stop("node");
    say("ready", 0);

    if (!strcmp(part, "start")) refusals();
    if (!strcmp(part, "nothing")) restart("unixnu");
    say("gave", give("good", strcmp(part, "short") ? 0 : 1));
    say("second program", open("/dev/unixnu", O_WRONLY) < 0 ? errno : 0);
    if (!strcmp(part, "emptied")) {
        close(node);
        node = open("/dev/unixnu", O_WRONLY);
    }
    if (!strcmp(part, "crash")) {
        const int trigger = open("/proc/sysrq-trigger", O_WRONLY);
        write(trigger, "c", 1);
    }
    if (!strcmp(part, "plain")) reboot(LINUX_REBOOT_CMD_RESTART);
    restart(strcmp(part, "other") ? "unixnu" : "recovery");
    return 1;
}
