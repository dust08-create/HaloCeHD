/* SPDX-License-Identifier: GPL-2.0-only
 * probe0 (#776): the picture. The raw mode registers are read first (they are part of the answer for #774), then the mode is set the way a title
 * does it: AvSetDisplayMode with our own frame buffer, then AvSendTVEncoderOption(9, 0) to unblank. No EEPROM or settings call is made. The kernel
 * writes the video encoder (and only the encoder, on the SMBus) inside those two calls; this file never touches the SMBus itself.
 * Which mode word is sent, and where each value comes from:
 *   1. the mode the kernel reports as current (AvSendTVEncoderOption option 0x0D, spec/stock/17 section 5a), when the raw registers confirm it is a real
 *      picture: it is re-sent unchanged, so the kernel takes its "same mode as last time" path (spec/stock/17 section 4) and does not reprogram the encoder;
 *   2. otherwise, only on the HDTV (component, or an HDMI adapter that reports as one) pack, 0x88070701 = 640x480 progressive (spec/stock/17 section 2a:
 *      CRTC row 7; the word Halo 2 and Brute Force send in 480p), after option 0x0C (forget the mode) so the full change runs;
 *   3. otherwise no mode is sent: gfx_init returns GFX_NOMODE and the caller refuses. Composite, S-video and SCART modes need the video standard
 *      (NTSC or PAL), which is an EEPROM setting, and nothing here reads the EEPROM.
 * The AV pack is SMC register 0x04 (spec/stock/12 section 4; the values 0 SCART, 1 HDTV, 2 VGA, 4 S-video, 6 composite, 7 none: OXOS BootModeWord).
 * Licence and what is derived from OXOS: see loader/NOTICE.md. */
#include "common.h"
#include "font5x7.h"

#define NV(o) (*(volatile u32 *)(0xFD000000u + (o)))
#define AV_BASE 0xFD000000u

static u32 g_valid, g_raw_w, g_raw_h, g_raw_pitch, g_raw_depth, g_cur, g_pack = 0xFF, g_mode, g_how;
static u32 g_w = 640, g_h = 480, g_pitch = 2560, g_bpp = 4, g_phys, g_bytes, g_scale = 2, g_mx, g_my, g_cols, g_rows;
static u8 *g_fb;

static u8 crtc(u8 index) {
    *(volatile u8 *)0xFD0C03D4 = index;
    return *(volatile u8 *)0xFD0C03D5;
}

static u32 pixel(u32 rgb) { return rgb & 0xFFFFFF; } /* x8r8g8b8, the format we set */

u32 gfx_fill_word(u32 rgb) { return pixel(rgb); }

static void rect(u32 x, u32 y, u32 w, u32 h, u32 rgb) {
    if (!g_fb || x >= g_w || y >= g_h)
        return;
    if (x + w > g_w)
        w = g_w - x;
    if (y + h > g_h)
        h = g_h - y;
    u32 p = pixel(rgb);
    for (u32 j = 0; j < h; j++) {
        u32 *row = (u32 *)(g_fb + (y + j) * g_pitch + x * 4);
        for (u32 i = 0; i < w; i++)
            row[i] = p;
    }
}

/* the kernel's video calls, through the thunk table (stdcall) */
static u32 av_option(u32 option, u32 param) {
    u32 result = 0;
    ((void(__attribute__((stdcall)) *)(u32, u32, u32, u32 *))kthunk[K_AVOPT])(AV_BASE, option, param, &result);
    return result;
}
static void av_setmode(u32 mode, u32 pitch, u32 fb) {
    ((u32(__attribute__((stdcall)) *)(u32, u32, u32, u32, u32, u32))kthunk[K_AVSET])(AV_BASE, 0, mode, 0x1E /* 32 bits */, pitch, fb);
}

int gfx_init(void) {
    /* the raw registers, before anything is changed */
    u32 w = (NV(0x680820) & 0xFFFF) + 1, h = (NV(0x680800) & 0xFFFF) + 1;
    u32 pitch = (u32)(crtc(0x13) | ((crtc(0x19) & 0xE0) << 3) | ((crtc(0x25) & 0x20) << 6)) * 8;
    u32 depth = crtc(0x28) & 3;
    u32 bpp = depth == 3 ? 4 : depth == 2 ? 2 : 0;
    g_raw_w = w;
    g_raw_h = h;
    g_raw_pitch = pitch;
    g_raw_depth = depth;
    g_valid = bpp && w >= 320 && w <= 1920 && h >= 200 && h <= 1080 && pitch >= w * bpp && pitch <= 8192;

    /* which mode word */
    u32 smc = 0;
    if (k_smb_read(0x04, &smc) == 0)
        g_pack = smc & 7;
    g_cur = av_option(0x0D, 0); /* query: the current mode word, changes nothing */
    if (g_cur && g_valid) {
        g_mode = g_cur;
        g_how = 1;
        g_w = w;
        g_h = h;
    } else if (g_pack == 1) {
        g_mode = 0x88070701;
        g_how = 2;
        g_w = 640;
        g_h = 480;
    } else {
        g_how = 0;
        return GFX_NOMODE;
    }
    g_bpp = 4;
    g_pitch = g_w * 4;
    g_bytes = (g_pitch * g_h + 0xFFF) & ~0xFFFu;
    u32 va = k_alloc(g_bytes, 0, STAGE_WIN_HI, 0x1000, 0x404 /* read-write, write-combined */);
    if (!va)
        return GFX_NOFB;
    g_fb = (u8 *)va;
    g_phys = k_phys(va);
    for (u32 i = 0; i < g_bytes / 4; i++)
        ((u32 *)g_fb)[i] = 0;
    if (g_how == 2)
        av_option(0x0C, 0); /* forget the current mode so the next call is a full change */
    av_setmode(g_mode, g_pitch, g_phys);
    av_option(9, 0); /* the picture on */
    u32 s = g_w / 320 < g_h / 240 ? g_w / 320 : g_h / 240;
    g_scale = s < 1 ? 1 : s > 6 ? 6 : s;
    g_mx = 8 * g_scale;
    g_my = 8 * g_scale;
    g_cols = (g_w - 2 * g_mx) / (6 * g_scale);
    g_rows = (g_h - 2 * g_my) / (8 * g_scale) - 1; /* the last row of cells is the stage bar */
    return GFX_OK;
}

u32 gfx_cols(void) { return g_cols; }
u32 gfx_rows(void) { return g_rows; }
u32 gfx_fb_phys(void) { return g_phys; }
u32 gfx_fb_dwords(void) { return g_bytes / 4; }
#ifndef LOADER_HW_CAVE /* the accessors only probe0 reads */
u32 gfx_mode_w(void) { return g_w; }
u32 gfx_mode_h(void) { return g_h; }
u32 gfx_mode_pitch(void) { return g_pitch; }
u32 gfx_mode_bytes(void) { return g_bpp; }
u32 gfx_mode_valid(void) { return g_valid; }
u32 gfx_raw(u32 which) { return which == 0 ? g_raw_w : which == 1 ? g_raw_h : which == 2 ? g_raw_pitch : g_raw_depth; }
u32 gfx_mode_word(void) { return g_mode; }
u32 gfx_mode_how(void) { return g_how; }
u32 gfx_cur_word(void) { return g_cur; }
u32 gfx_pack(void) { return g_pack; }
#endif

void gfx_clear_rows(u32 row, u32 n) {
    rect(g_mx, g_my + row * 8 * g_scale, g_w - 2 * g_mx, n * 8 * g_scale, 0);
}

void gfx_text(u32 col, u32 row, const char *s, u32 rgb) {
    u32 x = g_mx + col * 6 * g_scale, y = g_my + row * 8 * g_scale;
    for (; *s && col < g_cols; s++, col++, x += 6 * g_scale) {
        u32 c = (u8)*s;
        if (c >= 'a' && c <= 'z')
            c -= 32;
        if (c < 0x20 || c > 0x7F || !font5x7[c - 0x20][0])
            c = '?';
        FONT_ROWP g = font5x7[c - 0x20];
        rect(x, y, 6 * g_scale, 8 * g_scale, 0); /* the cell's background, so a line can be drawn over an older one */
        for (u32 j = 0; j < 7; j++)
            for (u32 i = 0; i < 5; i++)
                if (FONT_LIT(g, j, i))
                    rect(x + i * g_scale, y + j * g_scale, g_scale, g_scale, rgb);
    }
}

#ifndef LOADER_HW_CAVE
void gfx_box(u32 index, u32 rgb) {
    u32 y = g_my + g_rows * 8 * g_scale + g_scale;
    rect(g_mx + index * 10 * g_scale, y, 8 * g_scale, 6 * g_scale, rgb);
}
#endif
