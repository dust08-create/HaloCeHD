/* SPDX-License-Identifier: GPL-2.0-only
 * probe0 (#776): text on the picture the host kernel left. No mode set, no encoder access: the mode (size, pitch, depth) is read from the NV2A's
 * display registers, a frame buffer of our own is allocated and the scan-out start address is pointed at it.
 * Licence and what is derived from OXOS: see loader/NOTICE.md. */
#include "probe0.h"
#include "font5x7.h"

_Static_assert(sizeof font5x7 == 64 * 5, "the font table is 64 glyphs");

#define NV(o) (*(volatile u32 *)(0xFD000000u + (o)))

static u32 g_valid, g_raw_w, g_raw_h, g_raw_pitch, g_raw_depth;
static u32 g_w = 640, g_h = 480, g_pitch = 2560, g_bpp = 4, g_phys, g_bytes, g_scale = 2, g_mx, g_my, g_cols, g_rows;
static u8 *g_fb;

static u8 crtc(u8 index) {
    *(volatile u8 *)0xFD0C03D4 = index;
    return *(volatile u8 *)0xFD0C03D5;
}

static u32 pixel(u32 rgb) {
    if (g_bpp == 2)
        return ((rgb >> 8) & 0xF800) | ((rgb >> 5) & 0x07E0) | ((rgb >> 3) & 0x001F);
    return rgb & 0xFFFFFF;
}

u32 gfx_fill_word(u32 rgb) {
    u32 p = pixel(rgb);
    return g_bpp == 2 ? (p | p << 16) : p;
}

static void rect(u32 x, u32 y, u32 w, u32 h, u32 rgb) {
    if (!g_fb || x >= g_w || y >= g_h)
        return;
    if (x + w > g_w)
        w = g_w - x;
    if (y + h > g_h)
        h = g_h - y;
    u32 p = pixel(rgb);
    for (u32 j = 0; j < h; j++) {
        u8 *row = g_fb + (y + j) * g_pitch + x * g_bpp;
        if (g_bpp == 2) {
            for (u32 i = 0; i < w; i++)
                ((u16 *)row)[i] = (u16)p;
        } else {
            for (u32 i = 0; i < w; i++)
                ((u32 *)row)[i] = p;
        }
    }
}

int gfx_init(void) {
    u32 w = (NV(0x680820) & 0xFFFF) + 1, h = (NV(0x680800) & 0xFFFF) + 1;
    u32 pitch = (u32)(crtc(0x13) | ((crtc(0x19) & 0xE0) << 3) | ((crtc(0x25) & 0x20) << 6)) * 8;
    u32 depth = crtc(0x28) & 3;
    u32 bpp = depth == 3 ? 4 : depth == 2 ? 2 : 0;
    g_raw_w = w;
    g_raw_h = h;
    g_raw_pitch = pitch;
    g_raw_depth = depth;
    if (bpp && w >= 320 && w <= 1920 && h >= 200 && h <= 1080 && pitch >= w * bpp && pitch <= 8192) {
        g_valid = 1;
        g_w = w;
        g_h = h;
        g_pitch = pitch;
        g_bpp = bpp;
    } /* else keep 640x480 at 32 bits, 2560 bytes a line, the boot picture's mode */
    g_bytes = (g_pitch * g_h + 0xFFF) & ~0xFFFu;
    u32 va = k_alloc(g_bytes, 0, STAGE_WIN_HI, 0x1000, 0x404 /* read-write, write-combined */);
    if (!va)
        return 0;
    g_fb = (u8 *)va;
    g_phys = k_phys(va);
    memset(g_fb, 0, g_bytes);
    u32 s = g_w / 320 < g_h / 240 ? g_w / 320 : g_h / 240;
    g_scale = s < 1 ? 1 : s > 6 ? 6 : s;
    g_mx = 8 * g_scale;
    g_my = 8 * g_scale;
    g_cols = (g_w - 2 * g_mx) / (6 * g_scale);
    g_rows = (g_h - 2 * g_my) / (8 * g_scale) - 1; /* the last row of cells is the stage bar */
    NV(0x600800) = g_phys;                          /* scan-out start: our buffer */
    return 1;
}

u32 gfx_cols(void) { return g_cols; }
u32 gfx_rows(void) { return g_rows; }
u32 gfx_fb_phys(void) { return g_phys; }
u32 gfx_fb_dwords(void) { return g_bytes / 4; }
u32 gfx_mode_w(void) { return g_w; }
u32 gfx_mode_h(void) { return g_h; }
u32 gfx_mode_pitch(void) { return g_pitch; }
u32 gfx_mode_bytes(void) { return g_bpp; }
u32 gfx_mode_valid(void) { return g_valid; }
u32 gfx_raw(u32 which) { return which == 0 ? g_raw_w : which == 1 ? g_raw_h : which == 2 ? g_raw_pitch : g_raw_depth; }

void gfx_clear_rows(u32 row, u32 n) {
    rect(g_mx, g_my + row * 8 * g_scale, g_w - 2 * g_mx, n * 8 * g_scale, 0);
}

void gfx_text(u32 col, u32 row, const char *s, u32 rgb) {
    u32 x = g_mx + col * 6 * g_scale, y = g_my + row * 8 * g_scale;
    for (; *s && col < g_cols; s++, col++, x += 6 * g_scale) {
        u32 c = (u8)*s;
        if (c >= 'a' && c <= 'z')
            c -= 32;
        if (c < 0x20 || c > 0x5F)
            c = '?';
        const u8 *g = font5x7[c - 0x20];
        rect(x, y, 6 * g_scale, 8 * g_scale, 0); /* the cell's background, so a line can be drawn over an older one */
        for (u32 i = 0; i < 5; i++)
            for (u32 j = 0; j < 7; j++)
                if (g[i] >> j & 1)
                    rect(x + i * g_scale, y + j * g_scale, g_scale, g_scale, rgb);
    }
}

void gfx_box(u32 index, u32 rgb) {
    u32 y = g_my + g_rows * 8 * g_scale + g_scale;
    rect(g_mx + index * 10 * g_scale, y, 8 * g_scale, 6 * g_scale, rgb);
}
