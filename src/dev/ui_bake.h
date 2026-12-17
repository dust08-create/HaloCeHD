/* SPDX-License-Identifier: MIT
 * ui_bake.h - #897 S1: the pure cache-key logic of the boot-time ui.map bake (src/dev/ui_bake.c, inside H7BOOT). No kernel calls and no I/O: the host test
 * (tools/hosttest/uibake_test.go) compiles this header verbatim. The includer provides the u8/u32 typedefs (boot_sec.c, the test driver).
 *
 * The stamp is 32 bytes in the unused header region of Z:\cache002.map at 0x80..0x9F (the header is 2048 bytes: 'head' at 0, version 5 at +4, "ui" at +0x20,
 * 'foot' at +0x7FC; #898 probe). All fields are little-endian words as stored; hdr_crc32 is CRC-32 (IEEE, reflected) over the first 28 stored bytes, so a torn
 * or foreign stamp never matches. baked_crc32/flags are written by the bake (S2) and covered by hdr_crc32, but are not part of the match key. */
#ifndef UI_BAKE_H
#define UI_BAKE_H
#define UIBAKE_HDR_BYTES  2048u
#define UIBAKE_STAMP_OFF  0x80u
#define UIBAKE_RECIPE_VER 1u
/* uibake_state (src/bootsec.c, peek): 0 not run; 1 HIT (stamp matches, nothing to bake); 2 MISS (valid cache header, stamp absent/stale: S2 bakes);
 * 3 the source D:\maps\ui.map could not be opened; 4 Z:\cache002.map unreadable or its header is not a ui cache header; 5 the source metadata query failed.
 * uibake_err is the NTSTATUS of the failing call, 0 when there is none. Every outcome is non-fatal: the game boots either way. */
enum { UIBAKE_NOT_RUN = 0, UIBAKE_HIT = 1, UIBAKE_MISS = 2, UIBAKE_ERR_SRC = 3, UIBAKE_ERR_Z = 4, UIBAKE_ERR_META = 5 };
struct h7_uibake_stamp { u32 magic, recipe_ver, src_size, src_mtime_lo, src_mtime_hi, baked_crc32, flags, hdr_crc32; };
_Static_assert(sizeof(struct h7_uibake_stamp) == 32, "the ui_bake stamp is 32 bytes at header offset 0x80");

static __attribute__((unused)) u32 uibake_r32(const u8 *p) { return (u32)p[0] | (u32)p[1] << 8 | (u32)p[2] << 16 | (u32)p[3] << 24; }
static __attribute__((unused)) void uibake_w32(u8 *p, u32 v) { p[0] = (u8)v; p[1] = (u8)(v >> 8); p[2] = (u8)(v >> 16); p[3] = (u8)(v >> 24); }
/* CRC-32 (IEEE 802.3, reflected, init/xorout all-ones), bitwise: the inputs here are 28 bytes, and S2 can add a table if it checksums the baked payload. */
static __attribute__((unused)) u32 uibake_crc32(const u8 *p, u32 n)
{
    u32 crc = 0xFFFFFFFFu, i;
    while (n--) {
        crc ^= *p++;
        for (i = 0; i < 8u; i++) crc = crc >> 1 ^ (0xEDB88320u & (u32)-(s32)(crc & 1u));
    }
    return crc ^ 0xFFFFFFFFu;
}
/* 1 when the 2048-byte header is a ui cache header (#898: 'head', version 5, "ui" at +0x20, 'foot' at +0x7FC). Byte checks, so no endianness assumption. */
static __attribute__((unused)) u32 uibake_header_valid(const u8 *h)
{
    return h && h[0] == 'h' && h[1] == 'e' && h[2] == 'a' && h[3] == 'd' && uibake_r32(h + 4) == 5u &&
           h[0x20] == 'u' && h[0x21] == 'i' && h[0x22] == 0 &&
           h[0x7FC] == 'f' && h[0x7FD] == 'o' && h[0x7FE] == 'o' && h[0x7FF] == 't';
}
/* Write the stamp into a 2048-byte cache header buffer at 0x80 (S2 writes the header back after a bake). Touches only 0x80..0x9F. */
static __attribute__((unused)) void uibake_stamp_fill(u8 *h, u32 recipe_ver, u32 src_size, u32 mtime_lo, u32 mtime_hi, u32 baked_crc32, u32 flags)
{
    u8 *s = h + UIBAKE_STAMP_OFF;
    s[0] = 'H'; s[1] = '7'; s[2] = 'U'; s[3] = 'B';
    uibake_w32(s + 4, recipe_ver);
    uibake_w32(s + 8, src_size);
    uibake_w32(s + 12, mtime_lo);
    uibake_w32(s + 16, mtime_hi);
    uibake_w32(s + 20, baked_crc32);
    uibake_w32(s + 24, flags);
    uibake_w32(s + 28, uibake_crc32(s, 28u));
}
/* 1 when the header's stamp is intact (magic + hdr_crc32) and names exactly this recipe and source file: a warm hit, nothing to bake. */
static __attribute__((unused)) u32 uibake_stamp_match(const u8 *h, u32 recipe_ver, u32 src_size, u32 mtime_lo, u32 mtime_hi)
{
    const u8 *s;
    if (!h) return 0;
    s = h + UIBAKE_STAMP_OFF;
    return s[0] == 'H' && s[1] == '7' && s[2] == 'U' && s[3] == 'B' &&
           uibake_r32(s + 28) == uibake_crc32(s, 28u) &&
           uibake_r32(s + 4) == recipe_ver && uibake_r32(s + 8) == src_size &&
           uibake_r32(s + 12) == mtime_lo && uibake_r32(s + 16) == mtime_hi;
}
#endif
