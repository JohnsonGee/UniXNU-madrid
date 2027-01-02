// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, JohnsonGee

// Takes the calls of ioctl of package/install/Android.c, which is compiled with another name for it. The test answers
// for the device mapper.
#include <stdarg.h>
#include <stddef.h>

typedef int Answer(unsigned long request, void *data);
static Answer *answer;

void test_answer(Answer *function) { answer = function; }

int test_ioctl(int file, unsigned long request, ...)
{
    va_list list;
    va_start(list, request);
    void *const data = va_arg(list, void *);
    va_end(list);
    (void)file;
    return answer(request, data);
}
