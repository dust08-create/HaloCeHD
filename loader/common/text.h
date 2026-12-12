/* SPDX-License-Identifier: GPL-2.0-only
 * One text line at a time on the loader's screen (#776, #780): s_ appends a string, h_ hex digits, d_ a decimal number, put draws the line on a row
 * (gfx.c) and starts the next. Static, included by each program's main.c; shared so both programs print the same way. Licence: loader/NOTICE.md. */
#ifndef LOADER_TEXT_H
#define LOADER_TEXT_H
#include "common.h"

static char ln[80];
static u32 ln_n;
static void s_(const char *s) { while (*s) ln[ln_n++] = *s++; }
static void h_(u32 v, u32 digits) {
    for (u32 i = digits; i-- > 0;)
        ln[ln_n++] = "0123456789ABCDEF"[(v >> (4 * i)) & 15];
}
static void d_(u32 v) {
    char t[11];
    u32 n = 0;
    do {
        t[n++] = (char)('0' + v % 10);
        v /= 10;
    } while (v);
    while (n)
        ln[ln_n++] = t[--n];
}
static void put(u32 row, u32 rgb) {
    ln[ln_n] = 0;
    gfx_clear_rows(row, 1);
    gfx_text(0, row, ln, rgb);
    ln_n = 0;
}

#endif
