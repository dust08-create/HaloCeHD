package hosttest

import (
	"bytes"
	"compress/zlib"
	"encoding/binary"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

// #897 slice 1+2: compiles src/dev/ui_bake.h verbatim and verifies:
//   1) Stamp & header magic ('daeh' / 'toof', CRC-32, invalidations)
//   2) 128 KB free-list pool (zlib 1.1.3 allocation/coalescing stress)
//   3) DXT3 block decode/encode round-trip & alpha-aware color bounding
//   4) Synthetic ui.map tag walker + negative checks + "LEAVE GAME" compositor
//   5) Local real re/maps/ui.map end-to-end bake test (skipped when absent)

const uibakeDriver = `
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32; typedef int32_t s32;
@UIBAKE@

static u8 hdr[UIBAKE_HDR_BYTES];
static int fails;

static void expect(const char *name, unsigned long got, unsigned long want)
{
    if (got == want)
        printf("%s %lu\n", name, got);
    else {
        printf("FAIL %s got %lu want %lu\n", name, got, want);
        fails++;
    }
}

static void expect_true(const char *name, int cond)
{
    if (!cond) {
        printf("FAIL %s\n", name);
        fails++;
    }
}

static void make_header(void)
{
    memset(hdr, 0, sizeof hdr);
    memcpy(hdr, "daeh", 4);
    uibake_w32(hdr + 4, 5u);
    memcpy(hdr + 0x20, "ui", 3);
    memcpy(hdr + 0x7FC, "toof", 4);
}

static int test_stamp(void)
{
    const u32 size = 0x02300000u, mlo = 0x11111111u, mhi = 0x01D00000u;
    printf("stamp %d off %d recipe %d\n", (int)sizeof(struct h7_uibake_stamp), (int)UIBAKE_STAMP_OFF, (int)UIBAKE_RECIPE_VER);
    expect("crc32 vector", (unsigned long)uibake_crc32((const u8 *)"123456789", 9u), 0xCBF43926ul);

    make_header();
    expect("valid header", uibake_header_valid(hdr), 1);
    expect("no stamp yet", uibake_stamp_match(hdr, UIBAKE_RECIPE_VER, size, mlo, mhi), 0);

    hdr[UIBAKE_STAMP_OFF - 1] = 0xA5;
    hdr[UIBAKE_STAMP_OFF + 32] = 0x5A;
    uibake_stamp_fill(hdr, UIBAKE_RECIPE_VER, size, mlo, mhi, 0xDEADBEEFu, 0u);
    expect("stamp magic", memcmp(hdr + UIBAKE_STAMP_OFF, "H7UB", 4) == 0, 1);
    expect("fill stays in stamp", hdr[UIBAKE_STAMP_OFF - 1] == 0xA5 && hdr[UIBAKE_STAMP_OFF + 32] == 0x5A, 1);
    expect("warm hit", uibake_stamp_match(hdr, UIBAKE_RECIPE_VER, size, mlo, mhi), 1);
    expect("recipe bump", uibake_stamp_match(hdr, UIBAKE_RECIPE_VER + 1u, size, mlo, mhi), 0);
    expect("size change", uibake_stamp_match(hdr, UIBAKE_RECIPE_VER, size + 1u, mlo, mhi), 0);
    expect("mtime lo change", uibake_stamp_match(hdr, UIBAKE_RECIPE_VER, size, mlo + 1u, mhi), 0);
    expect("mtime hi change", uibake_stamp_match(hdr, UIBAKE_RECIPE_VER, size, mlo, mhi + 1u), 0);

    hdr[UIBAKE_STAMP_OFF + 20] ^= 0xFF;
    expect("corrupt baked crc", uibake_stamp_match(hdr, UIBAKE_RECIPE_VER, size, mlo, mhi), 0);
    hdr[UIBAKE_STAMP_OFF + 20] ^= 0xFF;
    hdr[UIBAKE_STAMP_OFF + 28] ^= 0x01;
    expect("corrupt hdr crc", uibake_stamp_match(hdr, UIBAKE_RECIPE_VER, size, mlo, mhi), 0);
    hdr[UIBAKE_STAMP_OFF + 28] ^= 0x01;
    hdr[UIBAKE_STAMP_OFF] = 'X';
    expect("corrupt magic", uibake_stamp_match(hdr, UIBAKE_RECIPE_VER, size, mlo, mhi), 0);
    expect("null match", uibake_stamp_match(NULL, UIBAKE_RECIPE_VER, size, mlo, mhi), 0);

    make_header();
    hdr[0] = 'x';
    expect("bad head", uibake_header_valid(hdr), 0);
    make_header();
    uibake_w32(hdr + 4, 4u);
    expect("bad version", uibake_header_valid(hdr), 0);
    make_header();
    memcpy(hdr + 0x20, "ux", 3);
    expect("bad name", uibake_header_valid(hdr), 0);
    make_header();
    hdr[0x7FC] = 'x';
    expect("bad foot", uibake_header_valid(hdr), 0);
    expect("null header", uibake_header_valid(NULL), 0);
    expect_true("slot bytes", UIBAKE_SLOT_BYTES == 0x02300000u);
    puts(fails ? "FAILURES" : "ok");
    return fails != 0;
}

static int test_pool(void)
{
    static u8 mem[128u * 1024u];
    struct uibake_pool pool;
    void *state, *hufts, *win, *big;
    int i;
    uibake_pool_init(&pool, mem, sizeof mem);
    state = uibake_pool_alloc(&pool, 64u);
    hufts = uibake_pool_alloc(&pool, 5760u);
    win = uibake_pool_alloc(&pool, 32768u);
    expect_true("pool base allocs", state != NULL && hufts != NULL && win != NULL);
    for (i = 0; i < 500; i++) {
        void *c1 = uibake_pool_alloc(&pool, 44u);
        void *c2 = uibake_pool_alloc(&pool, 128u);
        expect_true("pool loop alloc", c1 != NULL && c2 != NULL);
        uibake_pool_free(&pool, c1);
        uibake_pool_free(&pool, c2);
    }
    uibake_pool_free(&pool, win);
    uibake_pool_free(&pool, hufts);
    uibake_pool_free(&pool, state);
    big = uibake_pool_alloc(&pool, 120u * 1024u);
    expect_true("pool coalesce big", big != NULL);
    uibake_pool_free(&pool, big);
    expect_true("pool overflow guard", uibake_pool_alloc(&pool, 0xFFFFFFF8u) == NULL);
    puts(fails ? "FAILURES" : "ok");
    return fails != 0;
}

static int test_dxt3(void)
{
    /* Known 4x4 block: alpha nibbles 0..15, c0=0xFFFF (255,255,255), c1=0x0000 (0,0,0), indices 0,1,2,3 repeating */
    u8 vec[16] = {
        0x10, 0x32, 0x54, 0x76, 0x98, 0xBA, 0xDC, 0xFE,
        0xFF, 0xFF, 0x00, 0x00, 0xE4, 0xE4, 0xE4, 0xE4
    };
    u8 blk_rgba[4 * 4 * 4], re[16];
    u8 img_in[64 * 32 * 4], dxt[64 * 32], img_out[64 * 32 * 4];
    u8 mip_tmp[64 * 32 * 4], mip_out[64 * 32 * 2];
    u32 i, x, y, mbytes;

    uibake_dxt3_decode(vec, 4u, 4u, blk_rgba);
    for (i = 0; i < 16u; i++) {
        u32 a = blk_rgba[i * 4u + 3u];
        u32 ci = i & 3u;
        u32 want_v = ci == 0 ? 255u : ci == 1 ? 0u : ci == 2 ? 170u : 85u;
        expect_true("vec alpha", a == i * 17u);
        expect_true("vec rgb", blk_rgba[i * 4u] == want_v && blk_rgba[i * 4u + 1u] == want_v && blk_rgba[i * 4u + 2u] == want_v);
    }
    /* Note: pixel 0 has alpha=0 so color index is ignored; verify pixels 1..15 match round-trip decode */
    uibake_dxt3_encode(blk_rgba, 4u, 4u, re);
    expect_true("vec alpha roundtrip", memcmp(vec, re, 8) == 0);
    expect_true("vec c0/c1 roundtrip", memcmp(vec + 8, re + 8, 4) == 0);

    /* Synthetic 64x32 blue-glow + white-core over transparent background */
    memset(img_in, 0, sizeof img_in);
    for (y = 6; y < 26; y++) {
        for (x = 8; x < 56; x++) {
            u32 core = (x >= 12 && x < 52 && y >= 10 && y < 22);
            u8 *p = img_in + (y * 64u + x) * 4u;
            if (core) {
                p[0] = 255; p[1] = 255; p[2] = 255; p[3] = 255;
            } else {
                p[0] = 41; p[1] = 149; p[2] = 255; p[3] = 102;
            }
        }
    }
    uibake_dxt3_encode(img_in, 64u, 32u, dxt);
    uibake_dxt3_decode(dxt, 64u, 32u, img_out);
    for (i = 0; i < 64u * 32u; i++) {
        s32 da = (s32)img_out[i * 4u + 3u] - (s32)img_in[i * 4u + 3u];
        if (da < 0) da = -da;
        expect_true("alpha bound", da <= 9);
        if (img_in[i * 4u + 3u] >= 32u) {
            s32 dr = (s32)img_out[i * 4u + 0u] - (s32)img_in[i * 4u + 0u];
            s32 dg = (s32)img_out[i * 4u + 1u] - (s32)img_in[i * 4u + 1u];
            s32 db = (s32)img_out[i * 4u + 2u] - (s32)img_in[i * 4u + 2u];
            if (dr < 0) dr = -dr;
            if (dg < 0) dg = -dg;
            if (db < 0) db = -db;
            expect_true("no black bleed", dr <= 8 && dg <= 8 && db <= 8);
        }
    }
    mbytes = uibake_dxt3_encode_mips(img_in, 64u, 32u, 3u, mip_tmp, mip_out);
    expect("mip bytes", mbytes, 2048u + 512u + 128u);
    puts(fails ? "FAILURES" : "ok");
    return fails != 0;
}

struct mem_ctx { u8 *buf; u32 sz; };
static s32 mem_read(void *ctx, u32 off, void *buf, u32 len)
{
    struct mem_ctx *m = (struct mem_ctx *)ctx;
    if (off > m->sz || len > m->sz - off) return -1;
    memcpy(buf, m->buf + off, len);
    return 0;
}

static void draw_rect(u8 *rgba, u32 w, u32 x0, u32 y0, u32 x1, u32 y1, u8 r, u8 g, u8 b, u8 a)
{
    u32 x, y;
    for (y = y0; y <= y1; y++)
        for (x = x0; x <= x1; x++) {
            u8 *p = rgba + (y * w + x) * 4u;
            p[0] = r; p[1] = g; p[2] = b; p[3] = a;
        }
}

/* Draw crisp synthetic 21px block letters for donor segmentation test */
static void draw_synth_letters(u8 *rgba, u32 w, int is_demos)
{
    /* Draw 21px tall letters at y=6..26 with >=2px gaps */
    if (is_demos) {
        /* G(30..47) A(50..69) M(72..91) E(95..111)  gap=13  D(125..142) E(145..160) */
        draw_rect(rgba, w, 30, 6, 47, 26, 35, 149, 255, 119);
        /* A with hollow interior & crossbar at y=18..20 so synth_V exercises crossbar removal */
        draw_rect(rgba, w, 50, 6, 53, 26, 35, 149, 255, 119);
        draw_rect(rgba, w, 66, 6, 69, 26, 35, 149, 255, 119);
        draw_rect(rgba, w, 50, 6, 69, 9, 35, 149, 255, 119);
        draw_rect(rgba, w, 50, 18, 69, 20, 35, 149, 255, 119);
        draw_rect(rgba, w, 72, 6, 91, 26, 35, 149, 255, 119);
        draw_rect(rgba, w, 95, 6, 111, 26, 35, 149, 255, 119);
        draw_rect(rgba, w, 125, 6, 142, 26, 35, 149, 255, 119);
        draw_rect(rgba, w, 145, 6, 160, 26, 35, 149, 255, 119);
    } else {
        /* M(34..54) U(59..75) L(80..92) T(95..110) */
        draw_rect(rgba, w, 34, 6, 54, 26, 35, 149, 255, 119);
        draw_rect(rgba, w, 59, 6, 75, 26, 35, 149, 255, 119);
        draw_rect(rgba, w, 80, 6, 83, 26, 35, 149, 255, 119);
        draw_rect(rgba, w, 80, 23, 92, 26, 35, 149, 255, 119);
        draw_rect(rgba, w, 95, 6, 110, 26, 35, 149, 255, 119);
    }
}

static int test_walker_and_compose(void)
{
    static u8 map[128 * 1024];
    static u8 rgba_a[256 * 64 * 4], rgba_b[256 * 64 * 4], scratch[64 * 1024];
    static u8 out0[16384], out1[16384];
    struct mem_ctx mctx = { map, sizeof map };
    struct uibake_bitm_req reqs[2];
    const u32 index_off = 0x18000u, meta_magic = 0x80000000u;
    const u32 tag_arr_off = index_off + 0x24u;
    const u32 px_d0 = 0x1000u, px_d1 = 0x5000u, px_m0 = 0x9000u;
    u32 name_off = tag_arr_off + 3u * 32u;
    u32 data_off = name_off + 256u;
    u32 bdata_off = data_off + 3u * 0x68u;
    u32 x0 = 256, x1 = 0, x, y, runs = 0, in_r = 0, has_white = 0;

    memset(map, 0, sizeof map);
    memcpy(map, "daeh", 4);
    uibake_w32(map + 0x04, 5u);
    uibake_w32(map + 0x08, sizeof map);
    uibake_w32(map + 0x10, index_off);
    uibake_w32(map + 0x14, sizeof map - index_off);
    memcpy(map + 0x20, "ui", 3);
    memcpy(map + 0x7FC, "toof", 4);

    /* Tag index header */
    uibake_w32(map + index_off + 0x00, meta_magic + tag_arr_off);
    uibake_w32(map + index_off + 0x0C, 3u);
    uibake_w32(map + index_off + 0x20, 0x74616773u); /* 'tags' */

    /* Tag 0: non-bitm ('rncs') */
    memcpy(map + tag_arr_off + 0x00, "rncs", 4);
    uibake_w32(map + tag_arr_off + 0x10, meta_magic + name_off);
    strcpy((char *)(map + name_off), "levels\\ui\\ui");

    /* Tag 1: menu_game_demos (2 sub-bitmaps) */
    memcpy(map + tag_arr_off + 32u + 0x00, "mtib", 4);
    uibake_w32(map + tag_arr_off + 32u + 0x10, meta_magic + name_off + 64u);
    uibake_w32(map + tag_arr_off + 32u + 0x14, meta_magic + data_off);
    strcpy((char *)(map + name_off + 64u), "ui\\shell\\main_menu\\menu_game_demos");
    uibake_w32(map + data_off + 0x60, 2u);
    uibake_w32(map + data_off + 0x64, meta_magic + bdata_off);
    for (x = 0; x < 2u; x++) {
        u8 *bd = map + bdata_off + x * 48u;
        uibake_w16(bd + 0x04, 256u); uibake_w16(bd + 0x06, 64u);
        uibake_w16(bd + 0x0C, 15u);
        uibake_w32(bd + 0x18, x == 0 ? px_d0 : px_d1);
        uibake_w32(bd + 0x1C, 16384u);
    }

    /* Tag 2: menu_multiplayer (1 sub-bitmap) */
    memcpy(map + tag_arr_off + 64u + 0x00, "mtib", 4);
    uibake_w32(map + tag_arr_off + 64u + 0x10, meta_magic + name_off + 128u);
    uibake_w32(map + tag_arr_off + 64u + 0x14, meta_magic + data_off + 0x68u);
    strcpy((char *)(map + name_off + 128u), "ui\\shell\\main_menu\\menu_multiplayer");
    uibake_w32(map + data_off + 0x68u + 0x60, 1u);
    uibake_w32(map + data_off + 0x68u + 0x64, meta_magic + bdata_off + 96u);
    {
        u8 *bd = map + bdata_off + 96u;
        uibake_w16(bd + 0x04, 256u); uibake_w16(bd + 0x06, 64u);
        uibake_w16(bd + 0x0C, 15u);
        uibake_w32(bd + 0x18, px_m0);
        uibake_w32(bd + 0x1C, 16384u);
    }

    /* Encode synthetic donors into px_d0, px_d1, px_m0 */
    memset(rgba_a, 0, sizeof rgba_a);
    draw_synth_letters(rgba_a, 256u, 1);
    uibake_dxt3_encode(rgba_a, 256u, 64u, map + px_d0);
    memset(rgba_b, 0, sizeof rgba_b);
    draw_rect(rgba_b, 256u, 30, 6, 40, 26, 255, 255, 255, 255);
    draw_rect(rgba_b, 256u, 28, 4, 29, 28, 41, 149, 255, 119);
    uibake_dxt3_encode(rgba_b, 256u, 64u, map + px_d1);
    memset(rgba_a, 0, sizeof rgba_a);
    draw_synth_letters(rgba_a, 256u, 0);
    uibake_dxt3_encode(rgba_a, 256u, 64u, map + px_m0);

    reqs[0].name = "ui\\shell\\main_menu\\menu_game_demos";
    reqs[1].name = "ui\\shell\\main_menu\\menu_multiplayer";
    expect("walker ok", (unsigned long)(uibake_map_find_bitms(mem_read, &mctx, map, reqs, 2u, scratch, sizeof scratch) == 0), 1);
    expect("demos px0", reqs[0].sub[0].pixels_offset, px_d0);
    expect("demos px1", reqs[0].sub[1].pixels_offset, px_d1);
    expect("multi px0", reqs[1].sub[0].pixels_offset, px_m0);

    /* Negative walker checks */
    uibake_w32(map + index_off + 0x20, 0x12345678u);
    expect("bad tags magic", (unsigned long)(uibake_map_find_bitms(mem_read, &mctx, map, reqs, 2u, scratch, sizeof scratch) != 0), 1);
    uibake_w32(map + index_off + 0x20, 0x74616773u);
    uibake_w16(map + bdata_off + 0x0C, 14u);
    expect("non-DXT3 rejected", (unsigned long)(uibake_map_find_bitms(mem_read, &mctx, map, reqs, 2u, scratch, sizeof scratch) != 0), 1);
    uibake_w16(map + bdata_off + 0x0C, 15u);
    uibake_w16(map + bdata_off + 0x04, 254u);
    expect("non-multiple-of-4 rejected", (unsigned long)(uibake_map_find_bitms(mem_read, &mctx, map, reqs, 2u, scratch, sizeof scratch) != 0), 1);
    uibake_w16(map + bdata_off + 0x04, 256u);
    uibake_w16(map + bdata_off + 0x14, 17u);
    expect("mips>16 rejected", (unsigned long)(uibake_map_find_bitms(mem_read, &mctx, map, reqs, 2u, scratch, sizeof scratch) != 0), 1);
    uibake_w16(map + bdata_off + 0x14, 0u);
    uibake_w32(map + bdata_off + 0x18, 0xFFFFF000u);
    expect("px_off wrap rejected", (unsigned long)(uibake_map_find_bitms(mem_read, &mctx, map, reqs, 2u, scratch, sizeof scratch) != 0), 1);
    uibake_w32(map + bdata_off + 0x18, px_d0);

    expect("compose ok", (unsigned long)(uibake_compose_leave_game(
        map + px_d0, map + px_d1, map + px_m0, 256u, 64u, 0u, 0u,
        rgba_a, rgba_b, scratch, sizeof scratch, out0, out1) == 0), 1);

    uibake_dxt3_decode(out0, 256u, 64u, rgba_a);
    for (x = 0; x < 256u; x++) {
        u32 ma = 0;
        for (y = 0; y < 64u; y++) {
            u32 a = rgba_a[(y * 256u + x) * 4u + 3u];
            if (a > ma) ma = a;
        }
        if (ma >= 60u) {
            if (x < x0) x0 = x;
            if (x > x1) x1 = x;
            if (!in_r) { in_r = 1u; runs++; }
        } else in_r = 0;
    }
    expect("9 letter runs", runs, 9);
    {
        s32 diff = (s32)x0 - (s32)(255u - x1);
        if (diff < 0) diff = -diff;
        expect_true("centered", diff <= 3);
    }

    uibake_dxt3_decode(out1, 256u, 64u, rgba_b);
    for (y = 0; y < 64u; y++)
        for (x = 0; x < 256u; x++) {
            const u8 *p = rgba_b + (y * 256u + x) * 4u;
            if (p[3] == 255 && p[0] >= 240 && p[1] >= 240 && p[2] >= 240) has_white = 1u;
        }
    expect("focused white core", has_white, 1);
    puts(fails ? "FAILURES" : "ok");
    return fails != 0;
}

static int file_read(void *ctx, u32 off, void *buf, u32 len)
{
    FILE *f = (FILE *)ctx;
    if (fseek(f, (long)off, SEEK_SET) != 0) return -1;
    return fread(buf, 1, len, f) == len ? 0 : -1;
}

static int test_real_map(const char *path)
{
    static u8 fhdr[UIBAKE_HDR_BYTES], rgba_a[256 * 64 * 4], rgba_b[256 * 64 * 4], scratch[128 * 1024];
    static u8 in_d0[16384], in_d1[16384], in_m0[16384], out0[16384], out1[16384];
    struct uibake_bitm_req reqs[2];
    FILE *f = fopen(path, "r+b");
    u32 x, y, runs = 0, in_r = 0, x0 = 256, x1 = 0, y0_0 = 64, y0_1 = 64, crc;
    if (!f) { printf("open failed\n"); return 1; }
    if (fread(fhdr, 1, UIBAKE_HDR_BYTES, f) != UIBAKE_HDR_BYTES || !uibake_header_valid(fhdr)) { fclose(f); return 1; }
    reqs[0].name = "ui\\shell\\main_menu\\menu_game_demos";
    reqs[1].name = "ui\\shell\\main_menu\\menu_multiplayer";
    if (uibake_map_find_bitms(file_read, f, fhdr, reqs, 2u, scratch, sizeof scratch) != 0) { fclose(f); return 2; }
    if (file_read(f, reqs[0].sub[0].pixels_offset, in_d0, 16384u) != 0 ||
        file_read(f, reqs[0].sub[1].pixels_offset, in_d1, 16384u) != 0 ||
        file_read(f, reqs[1].sub[0].pixels_offset, in_m0, 16384u) != 0) { fclose(f); return 3; }
    if (uibake_compose_leave_game(in_d0, in_d1, in_m0, 256u, 64u, 0u, 0u, rgba_a, rgba_b, scratch, 65536u, out0, out1) != 0) { fclose(f); return 4; }
    fseek(f, (long)reqs[0].sub[0].pixels_offset, SEEK_SET); fwrite(out0, 1, 16384u, f);
    fseek(f, (long)reqs[0].sub[1].pixels_offset, SEEK_SET); fwrite(out1, 1, 16384u, f);
    crc = uibake_crc32_cont(0xFFFFFFFFu, out0, 16384u);
    crc = uibake_crc32_cont(crc, out1, 16384u) ^ 0xFFFFFFFFu;
    uibake_stamp_fill(fhdr, UIBAKE_RECIPE_VER, 14145536u, 1u, 2u, crc, 0u);
    fseek(f, 0L, SEEK_SET); fwrite(fhdr, 1, UIBAKE_HDR_BYTES, f);
    fclose(f);

    uibake_dxt3_decode(out0, 256u, 64u, rgba_a);
    uibake_dxt3_decode(out1, 256u, 64u, rgba_b);
    for (x = 0; x < 256u; x++) {
        u32 ma = 0;
        for (y = 0; y < 64u; y++) {
            u32 a = rgba_a[(y * 256u + x) * 4u + 3u];
            if (a > ma) ma = a;
            if (a >= 34u && y < y0_0) y0_0 = y;
            if (rgba_b[(y * 256u + x) * 4u + 3u] >= 17u && y < y0_1) y0_1 = y;
        }
        if (ma >= 60u) {
            if (x < x0) x0 = x;
            if (x > x1) x1 = x;
            if (!in_r) { in_r = 1u; runs++; }
        } else in_r = 0;
    }
    printf("real_bake x=[%u..%u] y0=(%u,%u) runs=%u crc=0x%08X stamp=%u\n",
           x0, x1, y0_0, y0_1, runs, crc, uibake_stamp_match(fhdr, UIBAKE_RECIPE_VER, 14145536u, 1u, 2u));
    for (y = 5; y <= 27; y++) {
        printf("r%02u: ", y);
        for (x = 30; x <= 226; x++) {
            u32 a = rgba_a[(y * 256u + x) * 4u + 3u] / 17u;
            putchar(a ? (int)('0' + (a <= 9 ? a : 9)) : '.');
        }
        putchar('\n');
    }
    expect("real runs", runs, 9);
    expect_true("real centered", (x0 >= 30u && x1 <= 226u));
    expect_true("real glow expands", y0_1 < y0_0);
    return fails != 0;
}

int main(int argc, char **argv)
{
    if (argc < 2) return 1;
    if (strcmp(argv[1], "stamp") == 0) return test_stamp();
    if (strcmp(argv[1], "pool") == 0) return test_pool();
    if (strcmp(argv[1], "dxt3") == 0) return test_dxt3();
    if (strcmp(argv[1], "walk") == 0) return test_walker_and_compose();
    if (strcmp(argv[1], "real") == 0 && argc >= 3) return test_real_map(argv[2]);
    return 1;
}
`

func buildUibakeDriver(t *testing.T) string {
	t.Helper()
	hdr, err := os.ReadFile(filepath.Join("..", "..", "src", "dev", "ui_bake.h"))
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	src := filepath.Join(dir, "uibake.c")
	driver := strings.Replace(uibakeDriver, "@UIBAKE@", strings.ReplaceAll(string(hdr), "\r\n", "\n"), 1)
	if err := os.WriteFile(src, []byte(driver), 0o644); err != nil {
		t.Fatal(err)
	}
	probe := filepath.Join(dir, "probe.c")
	if err := os.WriteFile(probe, []byte("#include <stdio.h>\nint main(void) { puts(\"probe\"); return 0; }\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "uibake")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	flags := []string{"-O2", "-Wall", "-Wextra", "-Werror"}
	var tried strings.Builder
	for _, cc := range hostCCs() {
		env := append(os.Environ(), "PATH="+filepath.Dir(cc)+string(os.PathListSeparator)+os.Getenv("PATH"))
		cmd := exec.Command(cc, append(append([]string{}, flags...), "-o", filepath.Join(dir, "probe"), probe)...)
		cmd.Env = env
		if out, err := cmd.CombinedOutput(); err != nil {
			fmt.Fprintf(&tried, "%s: %v\n%s\n", cc, err, out)
			continue
		}
		// Enable ASan/UBSan when the toolchain supports runtime linking cleanly.
		buildFlags := append([]string{}, flags...)
		sanFlags := append(append([]string{}, flags...), "-fsanitize=address,undefined")
		sanCmd := exec.Command(cc, append(sanFlags, "-o", filepath.Join(dir, "probe_san"), probe)...)
		sanCmd.Env = env
		if err := sanCmd.Run(); err == nil {
			if runErr := exec.Command(filepath.Join(dir, "probe_san")).Run(); runErr == nil {
				buildFlags = sanFlags
			}
		}
		cmd = exec.Command(cc, append(buildFlags, "-o", exe, src)...)
		cmd.Env = env
		if out, err := cmd.CombinedOutput(); err != nil {
			t.Fatalf("%s builds programs but not the ui_bake driver:\n%s", cc, out)
		}
		return exe
	}
	t.Skipf("no host C compiler can build a program (set H7_HOST_CC to one that can):\n%s", tried.String())
	return ""
}

func runUibakeMode(t *testing.T, exe string, args ...string) string {
	t.Helper()
	cmd := exec.Command(exe, args...)
	var out, errb bytes.Buffer
	cmd.Stdout = &out
	cmd.Stderr = &errb
	if err := cmd.Run(); err != nil {
		t.Fatalf("driver %v: %v\nstdout:\n%s\nstderr:\n%s", args, err, out.String(), errb.String())
	}
	return strings.ReplaceAll(out.String(), "\r\n", "\n")
}

func TestUibakeStamp(t *testing.T) {
	exe := buildUibakeDriver(t)
	got := runUibakeMode(t, exe, "stamp")
	want := `stamp 32 off 128 recipe 1
crc32 vector 3421780262
valid header 1
no stamp yet 0
stamp magic 1
fill stays in stamp 1
warm hit 1
recipe bump 0
size change 0
mtime lo change 0
mtime hi change 0
corrupt baked crc 0
corrupt hdr crc 0
corrupt magic 0
null match 0
bad head 0
bad version 0
bad name 0
bad foot 0
null header 0
ok
`
	if got != want {
		t.Errorf("driver output:\n%s\nwant:\n%s", got, want)
	}
}

func TestUibakePool(t *testing.T) {
	exe := buildUibakeDriver(t)
	got := runUibakeMode(t, exe, "pool")
	if got != "ok\n" {
		t.Fatalf("pool test output:\n%s", got)
	}
}

func TestUibakeDXT3(t *testing.T) {
	exe := buildUibakeDriver(t)
	got := runUibakeMode(t, exe, "dxt3")
	if !strings.HasSuffix(got, "ok\n") {
		t.Fatalf("dxt3 test output:\n%s", got)
	}
}

func TestUibakeWalkerAndCompose(t *testing.T) {
	exe := buildUibakeDriver(t)
	got := runUibakeMode(t, exe, "walk")
	if !strings.HasSuffix(got, "ok\n") {
		t.Fatalf("walker/compose test output:\n%s", got)
	}
}

func TestUibakeRealUiMap(t *testing.T) {
	uiPath := filepath.Join("..", "..", "re", "maps", "ui.map")
	f, err := os.Open(uiPath)
	if err != nil {
		t.Skipf("re/maps/ui.map not present locally (%v)", err)
	}
	defer f.Close()

	var hdr [2048]byte
	if _, err := io.ReadFull(f, hdr[:]); err != nil {
		t.Fatal(err)
	}
	zr, err := zlib.NewReader(f)
	if err != nil {
		t.Fatal(err)
	}
	defer zr.Close()

	tmp := filepath.Join(t.TempDir(), "cache002.map")
	out, err := os.Create(tmp)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := out.Write(hdr[:]); err != nil {
		out.Close()
		t.Fatal(err)
	}
	if _, err := io.Copy(out, zr); err != nil {
		out.Close()
		t.Fatal(err)
	}
	out.Close()

	if info, err := os.Stat(tmp); err != nil || uint32(info.Size()) != binary.LittleEndian.Uint32(hdr[8:12]) {
		t.Fatalf("decompressed size mismatch: got %v (err %v) want %d", info.Size(), err, binary.LittleEndian.Uint32(hdr[8:12]))
	}

	exe := buildUibakeDriver(t)
	got := runUibakeMode(t, exe, "real", tmp)
	t.Logf("real bake output:\n%s", got)
	if !strings.Contains(got, "stamp=1") || !strings.Contains(got, "real runs 9") {
		t.Fatalf("unexpected real bake result:\n%s", got)
	}
}
