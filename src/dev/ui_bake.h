/* SPDX-License-Identifier: MIT
 * ui_bake.h - #897 S1/S2: pure cache-key, DXT3 codec, ui.map tag walker, zalloc pool, and "LEAVE GAME" bitmap compositor (included by src/dev/ui_bake.c
 * inside H7BOOT and compiled verbatim by tools/hosttest/uibake_test.go). Zero kernel calls, zero I/O, zero libc dependencies, integer-only.
 *
 * The stamp is 32 bytes in the unused header region of Z:\cache002.map at 0x80..0x9F (the header is 2048 bytes: 'daeh' at 0, version 5 at +4, "ui" at +0x20,
 * 'toof' at +0x7FC; #898 probe + real ui.map). All fields are little-endian words as stored; hdr_crc32 is CRC-32 (IEEE, reflected) over the first 28 stored
 * bytes, so a torn or foreign stamp never matches. baked_crc32/flags are written by the bake (S2) and covered by hdr_crc32, but are not part of the match key. */
#ifndef UI_BAKE_H
#define UI_BAKE_H
#define UIBAKE_HDR_BYTES  2048u
#define UIBAKE_SLOT_BYTES 0x02300000u
#define UIBAKE_STAMP_OFF  0x80u
#define UIBAKE_RECIPE_VER 1u
#define UIBAKE_MAX_W      512u
#define UIBAKE_MAX_H      128u
#define UIBAKE_ARENA_SZ   (256u * 1024u)
/* uibake_state (src/bootsec.c, peek): 0 not run; 1 HIT (stamp matches, nothing to bake); 2 MISS (valid cache header, stamp absent/stale);
 * 3 the source D:\maps\ui.map could not be opened; 4 Z:\cache002.map unreadable or its header is not a ui cache header; 5 source metadata query failed;
 * 6 BAKED (cold-inflated from D:\maps\ui.map and baked "LEAVE GAME" into Z:\cache002.map); 7 ERR_BAKE (bake failed cleanly, header left unstamped).
 * uibake_err is the NTSTATUS or internal stage code of the failing call, 0 when there is none. Every outcome is non-fatal: the game boots either way. */
enum {
    UIBAKE_NOT_RUN = 0, UIBAKE_HIT = 1, UIBAKE_MISS = 2, UIBAKE_ERR_SRC = 3,
    UIBAKE_ERR_Z = 4, UIBAKE_ERR_META = 5, UIBAKE_BAKED = 6, UIBAKE_ERR_BAKE = 7
};
struct h7_uibake_stamp { u32 magic, recipe_ver, src_size, src_mtime_lo, src_mtime_hi, baked_crc32, flags, hdr_crc32; };
_Static_assert(sizeof(struct h7_uibake_stamp) == 32, "the ui_bake stamp is 32 bytes at header offset 0x80");

static __attribute__((unused)) u16 uibake_r16(const u8 *p) { return (u16)((u16)p[0] | (u16)p[1] << 8); }
static __attribute__((unused)) u32 uibake_r32(const u8 *p) { return (u32)p[0] | (u32)p[1] << 8 | (u32)p[2] << 16 | (u32)p[3] << 24; }
static __attribute__((unused)) void uibake_w16(u8 *p, u16 v) { p[0] = (u8)v; p[1] = (u8)(v >> 8); }
static __attribute__((unused)) void uibake_w32(u8 *p, u32 v) { p[0] = (u8)v; p[1] = (u8)(v >> 8); p[2] = (u8)(v >> 16); p[3] = (u8)(v >> 24); }
static __attribute__((unused)) void uibake_zero(void *dst, u32 n) { u8 *d = (u8 *)dst; while (n--) *d++ = 0; }
static __attribute__((unused)) void uibake_copy(void *dst, const void *src, u32 n)
{
    u8 *d = (u8 *)dst; const u8 *s = (const u8 *)src;
    while (n--) *d++ = *s++;
}

/* CRC-32 (IEEE 802.3, reflected, init/xorout all-ones), bitwise: compact in H7BOOT and fast enough for 28 B / 32 KB payloads (~0.3 ms on 733 MHz P3). */
static __attribute__((unused)) u32 uibake_crc32_cont(u32 crc, const u8 *p, u32 n)
{
    u32 i;
    while (n--) {
        crc ^= *p++;
        for (i = 0; i < 8u; i++) crc = crc >> 1 ^ (0xEDB88320u & (u32)-(s32)(crc & 1u));
    }
    return crc;
}
static __attribute__((unused)) u32 uibake_crc32(const u8 *p, u32 n) { return uibake_crc32_cont(0xFFFFFFFFu, p, n) ^ 0xFFFFFFFFu; }

/* 1 when the 2048-byte header is a ui cache header ('daeh', version 5, "ui" at +0x20, 'toof' at +0x7FC). Byte checks, so no endianness assumption. */
static __attribute__((unused)) u32 uibake_header_valid(const u8 *h)
{
    return h && h[0] == 'd' && h[1] == 'a' && h[2] == 'e' && h[3] == 'h' && uibake_r32(h + 4) == 5u &&
           h[0x20] == 'u' && h[0x21] == 'i' && h[0x22] == 0 &&
           h[0x7FC] == 't' && h[0x7FD] == 'o' && h[0x7FE] == 'o' && h[0x7FF] == 'f';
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

/* ---------------- 128 KB free-list pool for zlib 1.1.3 inflate ---------------- */
struct uibake_pblk { u32 size; u32 free; };
struct uibake_pool { u8 *base; u8 *end; };

static __attribute__((unused)) void uibake_pool_init(struct uibake_pool *p, void *mem, u32 bytes)
{
    u32 usable = bytes & ~7u;
    struct uibake_pblk *b;
    p->base = (u8 *)mem;
    p->end = (u8 *)mem + usable;
    if (usable < 16u) { p->end = p->base; return; }
    b = (struct uibake_pblk *)p->base;
    b->size = usable - 8u;
    b->free = 1u;
}

static __attribute__((unused)) void *uibake_pool_alloc(struct uibake_pool *p, u32 bytes)
{
    u32 need;
    u8 *cur_p;
    if (bytes > 0xFFFFFFF0u) return 0;
    need = (bytes + 7u) & ~7u;
    if (need < 8u) need = 8u;
    for (cur_p = p->base; cur_p + 8u <= p->end; ) {
        struct uibake_pblk *cur = (struct uibake_pblk *)cur_p;
        if (cur->free) {
            while (cur_p + 8u + cur->size + 8u <= p->end) {
                struct uibake_pblk *nxt = (struct uibake_pblk *)(cur_p + 8u + cur->size);
                if (!nxt->free) break;
                cur->size += 8u + nxt->size;
            }
            if (cur->size >= need) {
                if (cur->size >= need + 16u) {
                    struct uibake_pblk *nxt = (struct uibake_pblk *)(cur_p + 8u + need);
                    nxt->size = cur->size - need - 8u;
                    nxt->free = 1u;
                    cur->size = need;
                }
                cur->free = 0u;
                uibake_zero(cur_p + 8u, cur->size);
                return cur_p + 8u;
            }
        }
        cur_p += 8u + cur->size;
    }
    return 0;
}

static __attribute__((unused)) void uibake_pool_free(struct uibake_pool *p, void *ptr)
{
    u8 *bp;
    struct uibake_pblk *cur;
    if (!ptr) return;
    bp = (u8 *)ptr - 8u;
    if (bp < p->base || bp + 8u > p->end) return;
    cur = (struct uibake_pblk *)bp;
    cur->free = 1u;
    while (bp + 8u + cur->size + 8u <= p->end) {
        struct uibake_pblk *nxt = (struct uibake_pblk *)(bp + 8u + cur->size);
        if (!nxt->free) break;
        cur->size += 8u + nxt->size;
    }
}

/* ---------------- Pure ui.map tag-index walker ---------------- */
typedef s32 (*uibake_read_fn)(void *ctx, u32 off, void *buf, u32 len);

struct uibake_bitm_sub {
    u16 width, height, format, mipmap_count;
    u32 pixels_offset, pixels_size;
};

struct uibake_bitm_req {
    const char *name;
    struct uibake_bitm_sub sub[2];
    u32 count;
    u32 found;
};

static u32 uibake_dxt3_mip_bytes(u32 w, u32 h, u32 mipmap_count)
{
    u32 levels = mipmap_count ? mipmap_count : 1u, total = 0, m;
    if (levels > 16u) levels = 16u;
    for (m = 0; m < levels; m++) {
        u32 mw = w >> m, mh = h >> m;
        if (mw < 4u) mw = 4u;
        if (mh < 4u) mh = 4u;
        total += ((mw + 3u) >> 2) * ((mh + 3u) >> 2) * 16u;
    }
    return total;
}

static s32 uibake_cached_read(uibake_read_fn rd, void *ctx, u32 win_off, const u8 *win, u32 win_len, u32 off, void *dst, u32 len)
{
    if (win && off >= win_off && off + len <= win_off + win_len && off + len >= off) {
        uibake_copy(dst, win + (off - win_off), len);
        return 0;
    }
    return rd(ctx, off, dst, len);
}

static u32 uibake_streq(const char *a, const char *b)
{
    while (*a && *a == *b) { a++; b++; }
    return *a == 0 && *b == 0;
}

/* Walk ui.map tag index via rd() and fill reqs[0..nreq-1] for matching 'bitm' tags. Returns 0 on full match, < 0 on error/missing. */
static __attribute__((unused)) s32 uibake_map_find_bitms(
    uibake_read_fn rd, void *ctx, const u8 *hdr, struct uibake_bitm_req *reqs, u32 nreq, u8 *scratch, u32 scratch_sz)
{
    u8 ih[36], entry[32], btag[0x68], bdata[48];
    char nm[128];
    u32 decomp_sz, index_off, tag_arr_va, tag_count, tag_arr_off, meta_magic;
    u32 win_len = 0, i, k, rem = nreq;
    if (!rd || !hdr || !reqs || !nreq) return -1;
    decomp_sz = uibake_r32(hdr + 0x08);
    index_off = uibake_r32(hdr + 0x10);
    if (decomp_sz < UIBAKE_HDR_BYTES + sizeof ih || index_off < UIBAKE_HDR_BYTES || index_off > decomp_sz - sizeof ih) return -2;
    if (rd(ctx, index_off, ih, sizeof ih) != 0) return -3;
    if (uibake_r32(ih + 0x20) != 0x74616773u) return -4;       /* 'tags' */
    tag_arr_va = uibake_r32(ih + 0x00);
    tag_count = uibake_r32(ih + 0x0C);
    tag_arr_off = index_off + 0x24u;
    if (!tag_count || tag_count > 4096u || tag_count * 32u > decomp_sz - tag_arr_off) return -5;
    if (tag_arr_va < tag_arr_off) return -6;
    meta_magic = tag_arr_va - tag_arr_off;
    for (i = 0; i < nreq; i++) { reqs[i].found = 0; reqs[i].count = 0; }
    if (scratch && scratch_sz >= 4096u) {
        u32 want = decomp_sz - tag_arr_off;
        if (want > scratch_sz) want = scratch_sz;
        if (rd(ctx, tag_arr_off, scratch, want) == 0) win_len = want;
    }
    for (i = 0; i < tag_count && rem > 0; i++) {
        u32 eoff = tag_arr_off + i * 32u, name_va, data_va, name_off, data_off, cnt, ptr_va, ptr_off, sub_n, j;
        if (uibake_cached_read(rd, ctx, tag_arr_off, scratch, win_len, eoff, entry, 32u) != 0) return -7;
        if (entry[0] != 'm' || entry[1] != 't' || entry[2] != 'i' || entry[3] != 'b') continue;
        name_va = uibake_r32(entry + 0x10);
        data_va = uibake_r32(entry + 0x14);
        if (name_va < meta_magic || data_va < meta_magic) continue;
        name_off = name_va - meta_magic;
        data_off = data_va - meta_magic;
        if (name_off >= decomp_sz || data_off > decomp_sz - sizeof btag) continue;
        {
            u32 nlen = decomp_sz - name_off;
            if (nlen > sizeof nm) nlen = sizeof nm;
            if (uibake_cached_read(rd, ctx, tag_arr_off, scratch, win_len, name_off, nm, nlen) != 0) continue;
            nm[sizeof nm - 1u] = 0;
        }
        for (k = 0; k < nreq; k++) {
            if (reqs[k].found || !uibake_streq(nm, reqs[k].name)) continue;
            if (uibake_cached_read(rd, ctx, tag_arr_off, scratch, win_len, data_off, btag, sizeof btag) != 0) return -8;
            cnt = uibake_r32(btag + 0x60);
            ptr_va = uibake_r32(btag + 0x64);
            if (!cnt || cnt > 64u || ptr_va < meta_magic) return -9;
            ptr_off = ptr_va - meta_magic;
            if (cnt * 48u > decomp_sz || ptr_off > decomp_sz - cnt * 48u) return -10;
            sub_n = cnt > 2u ? 2u : cnt;
            for (j = 0; j < sub_n; j++) {
                u16 w, h, btype, fmt, mips;
                u32 px_off, px_sz, min_sz;
                if (uibake_cached_read(rd, ctx, tag_arr_off, scratch, win_len, ptr_off + j * 48u, bdata, sizeof bdata) != 0) return -11;
                w = uibake_r16(bdata + 0x04);
                h = uibake_r16(bdata + 0x06);
                btype = uibake_r16(bdata + 0x0A);
                fmt = uibake_r16(bdata + 0x0C);
                mips = uibake_r16(bdata + 0x14);
                px_off = uibake_r32(bdata + 0x18);
                px_sz = uibake_r32(bdata + 0x1C);
                if (btype != 0 || fmt != 15u || (w & 3u) || (h & 3u) || !w || !h || w > UIBAKE_MAX_W || h > UIBAKE_MAX_H || mips > 16u) return -12;
                min_sz = uibake_dxt3_mip_bytes(w, h, mips);
                if (px_off < UIBAKE_HDR_BYTES || px_off >= decomp_sz || px_sz < min_sz || px_sz > decomp_sz - px_off) return -13;
                reqs[k].sub[j].width = w;
                reqs[k].sub[j].height = h;
                reqs[k].sub[j].format = fmt;
                reqs[k].sub[j].mipmap_count = mips;
                reqs[k].sub[j].pixels_offset = px_off;
                reqs[k].sub[j].pixels_size = px_sz;
            }
            reqs[k].count = sub_n;
            reqs[k].found = 1u;
            rem--;
        }
    }
    return rem == 0 ? 0 : -14;
}

/* ---------------- Pure Integer DXT3 Decode / Encode / Downsample ---------------- */
static void uibake_unpack565(u16 c, u8 *r, u8 *g, u8 *b)
{
    u32 r5 = (c >> 11) & 31u, g6 = (c >> 5) & 63u, b5 = c & 31u;
    *r = (u8)((r5 * 255u + 15u) / 31u);
    *g = (u8)((g6 * 255u + 31u) / 63u);
    *b = (u8)((b5 * 255u + 15u) / 31u);
}

static u16 uibake_pack565(u32 r, u32 g, u32 b)
{
    u32 r5 = (r * 31u + 127u) / 255u;
    u32 g6 = (g * 63u + 127u) / 255u;
    u32 b5 = (b * 31u + 127u) / 255u;
    return (u16)((r5 << 11) | (g6 << 5) | b5);
}

static __attribute__((unused)) void uibake_dxt3_decode(const u8 *dxt3, u32 w, u32 h, u8 *rgba)
{
    u32 by, bx, py, px;
    const u8 *blk = dxt3;
    for (by = 0; by < h; by += 4u) {
        for (bx = 0; bx < w; bx += 4u, blk += 16u) {
            u16 c0 = uibake_r16(blk + 8u), c1 = uibake_r16(blk + 10u);
            u32 idx = uibake_r32(blk + 12u);
            u8 pal[4][3];
            uibake_unpack565(c0, &pal[0][0], &pal[0][1], &pal[0][2]);
            uibake_unpack565(c1, &pal[1][0], &pal[1][1], &pal[1][2]);
            for (px = 0; px < 3u; px++) {
                pal[2][px] = (u8)((2u * pal[0][px] + pal[1][px] + 1u) / 3u);
                pal[3][px] = (u8)((pal[0][px] + 2u * pal[1][px] + 1u) / 3u);
            }
            for (py = 0; py < 4u; py++) {
                u16 row_a = uibake_r16(blk + py * 2u);
                u8 *row = rgba + ((by + py) * w + bx) * 4u;
                for (px = 0; px < 4u; px++) {
                    u32 a4 = (row_a >> (px * 4u)) & 0xFu;
                    u32 ci = (idx >> ((py * 4u + px) * 2u)) & 3u;
                    row[px * 4u + 0u] = pal[ci][0];
                    row[px * 4u + 1u] = pal[ci][1];
                    row[px * 4u + 2u] = pal[ci][2];
                    row[px * 4u + 3u] = (u8)(a4 * 17u);
                }
            }
        }
    }
}

static __attribute__((unused)) void uibake_dxt3_encode(const u8 *rgba, u32 w, u32 h, u8 *dxt3)
{
    u32 by, bx, py, px;
    u8 *blk = dxt3;
    for (by = 0; by < h; by += 4u) {
        for (bx = 0; bx < w; bx += 4u, blk += 16u) {
            u32 rmin = 255u, gmin = 255u, bmin = 255u, rmax = 0, gmax = 0, bmax = 0, vis = 0;
            u32 idx = 0;
            u16 c0, c1;
            u8 pal[4][3];
            for (py = 0; py < 4u; py++) {
                u16 row_a = 0;
                const u8 *row = rgba + ((by + py) * w + bx) * 4u;
                for (px = 0; px < 4u; px++) {
                    u32 r = row[px * 4u + 0u], g = row[px * 4u + 1u], b = row[px * 4u + 2u], a8 = row[px * 4u + 3u];
                    u32 a4 = (a8 * 15u + 127u) / 255u;
                    row_a |= (u16)(a4 << (px * 4u));
                    if (a4 > 0u) {
                        vis++;
                        if (r < rmin) rmin = r;
                        if (g < gmin) gmin = g;
                        if (b < bmin) bmin = b;
                        if (r > rmax) rmax = r;
                        if (g > gmax) gmax = g;
                        if (b > bmax) bmax = b;
                    }
                }
                uibake_w16(blk + py * 2u, row_a);
            }
            if (!vis) {
                uibake_zero(blk + 8u, 8u);
                continue;
            }
            c0 = uibake_pack565(rmax, gmax, bmax);
            c1 = uibake_pack565(rmin, gmin, bmin);
            uibake_w16(blk + 8u, c0);
            uibake_w16(blk + 10u, c1);
            uibake_unpack565(c0, &pal[0][0], &pal[0][1], &pal[0][2]);
            uibake_unpack565(c1, &pal[1][0], &pal[1][1], &pal[1][2]);
            for (px = 0; px < 3u; px++) {
                pal[2][px] = (u8)((2u * pal[0][px] + pal[1][px] + 1u) / 3u);
                pal[3][px] = (u8)((pal[0][px] + 2u * pal[1][px] + 1u) / 3u);
            }
            for (py = 0; py < 4u; py++) {
                const u8 *row = rgba + ((by + py) * w + bx) * 4u;
                for (px = 0; px < 4u; px++) {
                    u32 a4 = (uibake_r16(blk + py * 2u) >> (px * 4u)) & 0xFu;
                    u32 best_ci = 0, best_d = 0xFFFFFFFFu, ci;
                    if (a4 > 0u) {
                        for (ci = 0; ci < 4u; ci++) {
                            s32 dr = (s32)row[px * 4u + 0u] - (s32)pal[ci][0];
                            s32 dg = (s32)row[px * 4u + 1u] - (s32)pal[ci][1];
                            s32 db = (s32)row[px * 4u + 2u] - (s32)pal[ci][2];
                            u32 d = (u32)(dr * dr + dg * dg + db * db);
                            if (d < best_d) { best_d = d; best_ci = ci; }
                        }
                    }
                    idx |= best_ci << ((py * 4u + px) * 2u);
                }
            }
            uibake_w32(blk + 12u, idx);
        }
    }
}

static __attribute__((unused)) void uibake_downsample_2x(const u8 *src, u32 sw, u32 sh, u8 *dst, u32 dw, u32 dh)
{
    u32 y, x, c;
    for (y = 0; y < dh; y++) {
        u32 sy0 = (y * 2u < sh) ? y * 2u : sh - 1u;
        u32 sy1 = (sy0 + 1u < sh) ? sy0 + 1u : sy0;
        for (x = 0; x < dw; x++) {
            u32 sx0 = (x * 2u < sw) ? x * 2u : sw - 1u;
            u32 sx1 = (sx0 + 1u < sw) ? sx0 + 1u : sx0;
            const u8 *p00 = src + (sy0 * sw + sx0) * 4u;
            const u8 *p01 = src + (sy0 * sw + sx1) * 4u;
            const u8 *p10 = src + (sy1 * sw + sx0) * 4u;
            const u8 *p11 = src + (sy1 * sw + sx1) * 4u;
            u8 *out = dst + (y * dw + x) * 4u;
            for (c = 0; c < 4u; c++) out[c] = (u8)((p00[c] + p01[c] + p10[c] + p11[c] + 2u) >> 2);
        }
    }
}

/* Encode base RGBA (w x h) plus any mip levels into out_dxt3. Uses rgba_tmp (size >= w*h*4) when mipmap_count > 1. */
static __attribute__((unused)) u32 uibake_dxt3_encode_mips(const u8 *rgba, u32 w, u32 h, u32 mipmap_count, u8 *rgba_tmp, u8 *out_dxt3)
{
    u32 levels = mipmap_count ? mipmap_count : 1u, m, off = 0, cw = w, ch = h;
    const u8 *cur = rgba;
    if (levels > 16u) levels = 16u;
    for (m = 0; m < levels; m++) {
        u32 nw = (w >> m) ? (w >> m) : 1u;
        u32 nh = (h >> m) ? (h >> m) : 1u;
        if (m > 0u) {
            u32 pw = nw < 4u ? 4u : nw, ph = nh < 4u ? 4u : nh;
            uibake_downsample_2x(cur, cw, ch, rgba_tmp, nw, nh);
            if (pw != nw || ph != nh) {
                /* Pad mip < 4px to 4x4 block by replicating edge pixels */
                s32 py, px;
                for (py = (s32)ph - 1; py >= 0; py--) {
                    u32 sy = (u32)py < nh ? (u32)py : nh - 1u;
                    for (px = (s32)pw - 1; px >= 0; px--) {
                        u32 sx = (u32)px < nw ? (u32)px : nw - 1u;
                        uibake_copy(rgba_tmp + ((u32)py * pw + (u32)px) * 4u, rgba_tmp + (sy * nw + sx) * 4u, 4u);
                    }
                }
            }
            uibake_dxt3_encode(rgba_tmp, pw, ph, out_dxt3 + off);
            off += ((pw + 3u) >> 2) * ((ph + 3u) >> 2) * 16u;
            cur = rgba_tmp;
            cw = nw; ch = nh;
        } else {
            uibake_dxt3_encode(cur, cw, ch, out_dxt3 + off);
            off += ((cw + 3u) >> 2) * ((ch + 3u) >> 2) * 16u;
        }
    }
    return off;
}

/* ---------------- Pure "LEAVE GAME" Glyph Extraction & Composition ---------------- */
struct uibake_run { u32 x0, x1; };
struct uibake_glyph { u32 w, h; u8 *a4; };

static s32 uibake_segment_runs(const u8 *rgba, u32 w, u32 h, u32 *y0_out, u32 *y1_out, struct uibake_run *runs, u32 max_runs, u32 *nruns)
{
    u32 y, x, y0 = h, y1 = 0, in_r = 0, x0 = 0, nr = 0, i;
    for (y = 0; y < h; y++) {
        u32 ma = 0;
        for (x = 0; x < w; x++) {
            u32 a = rgba[(y * w + x) * 4u + 3u];
            if (a > ma) ma = a;
        }
        if (ma >= 34u) {
            if (y < y0) y0 = y;
            if (y > y1) y1 = y;
        }
    }
    if (y0 > y1 || y1 - y0 + 1u < 8u || y1 - y0 + 1u > 48u) return -1;
    for (x = 0; x < w; x++) {
        u32 ma = 0;
        for (y = y0; y <= y1; y++) {
            u32 a = rgba[(y * w + x) * 4u + 3u];
            if (a > ma) ma = a;
        }
        if (ma >= 60u && !in_r) { in_r = 1u; x0 = x; }
        else if (ma < 60u && in_r) {
            in_r = 0;
            if (nr < max_runs) { runs[nr].x0 = x0; runs[nr].x1 = x - 1u; nr++; }
        }
    }
    if (in_r && nr < max_runs) { runs[nr].x0 = x0; runs[nr].x1 = w - 1u; nr++; }
    for (i = 0; i < nr; i++) {
        u32 a = runs[i].x0, b = runs[i].x1;
        if (a > 0 && (i == 0 || a - 1u > runs[i - 1u].x1 + 1u)) {
            u32 ma = 0;
            for (y = y0; y <= y1; y++) { u32 v = rgba[(y * w + a - 1u) * 4u + 3u]; if (v > ma) ma = v; }
            if (ma >= 17u) runs[i].x0 = a - 1u;
        }
        if (b + 1u < w && (i + 1u == nr || b + 1u < runs[i + 1u].x0 - 1u)) {
            u32 ma = 0;
            for (y = y0; y <= y1; y++) { u32 v = rgba[(y * w + b + 1u) * 4u + 3u]; if (v > ma) ma = v; }
            if (ma >= 17u) runs[i].x1 = b + 1u;
        }
    }
    *y0_out = y0; *y1_out = y1; *nruns = nr;
    return 0;
}

static void uibake_crop_a4(const u8 *rgba, u32 w, u32 x0, u32 x1, u32 y0, u32 y1, struct uibake_glyph *g, u8 *dst)
{
    u32 gw = x1 - x0 + 1u, gh = y1 - y0 + 1u, r, c;
    g->w = gw; g->h = gh; g->a4 = dst;
    for (r = 0; r < gh; r++) {
        for (c = 0; c < gw; c++) {
            u32 a8 = rgba[((y0 + r) * w + (x0 + c)) * 4u + 3u];
            dst[r * gw + c] = (u8)((a8 * 15u + 127u) / 255u);
        }
    }
}

static void uibake_clean_L(struct uibake_glyph *g)
{
    u32 r, c, stem_end = 0;
    if (g->h < 8u || g->w < 6u) return;
    r = g->h / 2u;
    for (c = 0; c < g->w; c++) if (g->a4[r * g->w + c] >= 3u) stem_end = c;
    if (stem_end + 2u < g->w) {
        u32 top_end = (g->h * 2u) / 3u;
        for (r = 0; r < top_end; r++)
            for (c = stem_end + 2u; c < g->w; c++) g->a4[r * g->w + c] = 0;
    }
}

static void uibake_synth_V(const struct uibake_glyph *A, struct uibake_glyph *V, u8 *dst)
{
    u32 gw = A->w, gh = A->h, r, c, bar0 = gh, bar1 = 0;
    u32 mid = gw / 2u, r_ab, r_bl, l_ab, r_ab_i, l_bl, r_bl_i, den;
    V->w = gw; V->h = gh; V->a4 = dst;
    for (r = 0; r < gh; r++)
        for (c = 0; c < gw; c++) dst[r * gw + c] = A->a4[(gh - 1u - r) * gw + c];
    if (gh < 10u || gw < 8u) return;
    for (r = gh / 6u; r <= gh / 2u; r++) {
        u32 ma = 0, c0 = mid > 2u ? mid - 2u : 0, c1 = mid + 1u < gw ? mid + 1u : gw - 1u;
        for (c = c0; c <= c1; c++) if (dst[r * gw + c] > ma) ma = dst[r * gw + c];
        if (ma >= 2u) { if (r < bar0) bar0 = r; bar1 = r; }
        else if (bar0 < gh) break;
    }
    if (bar0 == 0 || bar1 + 1u >= gh || bar0 > bar1) return;
    r_ab = bar0 - 1u; r_bl = bar1 + 1u; den = r_bl - r_ab;
    l_ab = mid; while (l_ab > 0 && dst[r_ab * gw + l_ab] == 0) l_ab--;
    r_ab_i = mid; while (r_ab_i + 1u < gw && dst[r_ab * gw + r_ab_i] == 0) r_ab_i++;
    l_bl = mid; while (l_bl > 0 && dst[r_bl * gw + l_bl] == 0) l_bl--;
    r_bl_i = mid; while (r_bl_i + 1u < gw && dst[r_bl * gw + r_bl_i] == 0) r_bl_i++;
    for (r = bar0; r <= bar1; r++) {
        u32 num = r - r_ab;
        s32 li = (s32)l_ab + ((s32)num * ((s32)l_bl - (s32)l_ab) + (s32)(den / 2u)) / (s32)den;
        s32 ri = (s32)r_ab_i + ((s32)num * ((s32)r_bl_i - (s32)r_ab_i) + (s32)(den / 2u)) / (s32)den;
        u32 aa_l = (dst[r_ab * gw + l_ab] * (den - num) + dst[r_bl * gw + l_bl] * num + den / 2u) / den;
        u32 aa_r = (dst[r_ab * gw + r_ab_i] * (den - num) + dst[r_bl * gw + r_bl_i] * num + den / 2u) / den;
        if (li >= 0 && (u32)li < gw && aa_l > 0 && dst[r * gw + (u32)li] > aa_l) dst[r * gw + (u32)li] = (u8)aa_l;
        if (ri >= 0 && (u32)ri < gw && aa_r > 0 && dst[r * gw + (u32)ri] > aa_r) dst[r * gw + (u32)ri] = (u8)aa_r;
        for (c = (u32)(li + 1); (s32)c < ri && c < gw; c++) dst[r * gw + c] = 0;
    }
}

static void uibake_sample_rgb(const u8 *rgba, u32 w, u32 h, u32 min_a, u32 max_a, u8 *r_out, u8 *g_out, u8 *b_out)
{
    u32 i, n = w * h, best_a = 0, found = 0;
    for (i = 0; i < n; i++) {
        u32 a = rgba[i * 4u + 3u];
        if (a >= min_a && a <= max_a && a >= best_a) {
            best_a = a;
            *r_out = rgba[i * 4u + 0u];
            *g_out = rgba[i * 4u + 1u];
            *b_out = rgba[i * 4u + 2u];
            found = 1u;
        }
    }
    if (!found && min_a >= 200u) { *r_out = 255u; *g_out = 255u; *b_out = 255u; }
    else if (!found) { *r_out = 41u; *g_out = 149u; *b_out = 255u; }
}

/* Compose "LEAVE GAME" into both sub[0] (unfocused) and sub[1] (focused+glow) DXT3 buffers.
 * rgba_a / rgba_b: w * h * 4 bytes each (>= 64 KB for 256x64). scratch: >= 48 KB (mask_canvas + glyphs + mip temp). */
static __attribute__((unused)) s32 uibake_compose_leave_game(
    const u8 *dxt3_demos0, const u8 *dxt3_demos1, const u8 *dxt3_multi0,
    u32 w, u32 h, u32 mip0, u32 mip1,
    u8 *rgba_a, u8 *rgba_b, u8 *scratch, u32 scratch_sz,
    u8 *out_dxt3_0, u8 *out_dxt3_1)
{
    static const u8 glow_lut[37] = {
        9, 9, 9, 9, 9, 8, 8, 7, 7, 7,
        5, 5, 5, 5, 5, 5, 4, 3, 3, 3,
        2, 2, 2, 2, 2, 2, 1, 1, 1, 1,
        1, 1, 1, 1, 1, 1, 1
    };
    struct uibake_run mp_runs[16], gd_runs[16];
    struct uibake_glyph gL, gE, gA, gV, gGAME;
    u32 mp_y0, mp_y1, mp_n, gd_y0, gd_y1, gd_n, word_gap, tot_w, x_cur, gh;
    u32 mask_sz = w * h, goff = 0, i, x, y, max_a4 = 7u;
    u8 *mask, *gpool, *mip_tmp;
    u8 ink_r = 35u, ink_g = 149u, ink_b = 255u;
    u8 core_r = 255u, core_g = 255u, core_b = 255u;
    u8 glow_r = 41u, glow_g = 149u, glow_b = 255u;
    u32 gap[6];
    const struct uibake_glyph *seq[6];
    if (!dxt3_demos0 || !dxt3_multi0 || !rgba_a || !rgba_b || !scratch || !out_dxt3_0 || !out_dxt3_1) return -1;
    if (w < 128u || h < 32u || w > UIBAKE_MAX_W || h > UIBAKE_MAX_H || mask_sz > 16384u || scratch_sz < mask_sz + 16384u) return -2;

    mask = scratch;
    gpool = scratch + mask_sz;
    mip_tmp = scratch + mask_sz; /* reused after glyphs are stamped onto mask */
    uibake_zero(mask, mask_sz);

    /* 1. Extract 'L' from menu_multiplayer sub[0] */
    uibake_dxt3_decode(dxt3_multi0, w, h, rgba_a);
    if (uibake_segment_runs(rgba_a, w, h, &mp_y0, &mp_y1, mp_runs, 16u, &mp_n) != 0 || mp_n < 4u) return -3;
    if ((mp_runs[2].x1 - mp_runs[2].x0 + 1u) * (mp_y1 - mp_y0 + 1u) > 4096u) return -4;
    uibake_crop_a4(rgba_a, w, mp_runs[2].x0, mp_runs[2].x1, mp_y0, mp_y1, &gL, gpool + goff);
    goff += gL.w * gL.h;
    uibake_clean_L(&gL);

    /* 2. Extract 'A', 'E', intact 'GAME', and word_gap from menu_game_demos sub[0] */
    uibake_dxt3_decode(dxt3_demos0, w, h, rgba_a);
    uibake_sample_rgb(rgba_a, w, h, 34u, 255u, &ink_r, &ink_g, &ink_b);
    if (uibake_segment_runs(rgba_a, w, h, &gd_y0, &gd_y1, gd_runs, 16u, &gd_n) != 0 || gd_n < 5u) return -5;
    gh = gd_y1 - gd_y0 + 1u;
    if (goff + (gd_runs[1].x1 - gd_runs[1].x0 + 1u) * gh * 2u + (gd_runs[3].x1 - gd_runs[3].x0 + 1u) * gh +
        (gd_runs[3].x1 - gd_runs[0].x0 + 1u) * gh > 16384u) return -6;

    uibake_crop_a4(rgba_a, w, gd_runs[1].x0, gd_runs[1].x1, gd_y0, gd_y1, &gA, gpool + goff); goff += gA.w * gA.h;
    uibake_crop_a4(rgba_a, w, gd_runs[3].x0, gd_runs[3].x1, gd_y0, gd_y1, &gE, gpool + goff); goff += gE.w * gE.h;
    uibake_crop_a4(rgba_a, w, gd_runs[0].x0, gd_runs[3].x1, gd_y0, gd_y1, &gGAME, gpool + goff); goff += gGAME.w * gGAME.h;
    uibake_synth_V(&gA, &gV, gpool + goff); goff += gV.w * gV.h;

    word_gap = (gd_runs[4].x0 > gd_runs[3].x1 + 1u) ? (gd_runs[4].x0 - gd_runs[3].x1 - 1u) : 12u;
    if (word_gap < 8u || word_gap > 20u) word_gap = 13u;

    /* 3. Sample peak core/glow RGB from stock sub[1] if supplied */
    if (dxt3_demos1) {
        uibake_dxt3_decode(dxt3_demos1, w, h, rgba_a);
        uibake_sample_rgb(rgba_a, w, h, 240u, 255u, &core_r, &core_g, &core_b);
        uibake_sample_rgb(rgba_a, w, h, 68u, 153u, &glow_r, &glow_g, &glow_b);
    }

    /* 4. Compose "LEAVE GAME" onto 1-byte a4 mask_canvas, horizontally centered at w/2 and baseline gd_y0 */
    seq[0] = &gL; seq[1] = &gE; seq[2] = &gA; seq[3] = &gV; seq[4] = &gE; seq[5] = &gGAME;
    gap[0] = 1u; gap[1] = 1u; gap[2] = 1u; gap[3] = 1u; gap[4] = word_gap; gap[5] = 0u;
    tot_w = 0;
    for (i = 0; i < 6u; i++) tot_w += seq[i]->w + gap[i];
    if (tot_w > w) { for (i = 0; i < 4u && tot_w > w; i++) { gap[i] = 0; tot_w--; } }
    if (tot_w > w) return -7;
    x_cur = (w - tot_w) / 2u;
    for (i = 0; i < 6u; i++) {
        const struct uibake_glyph *g = seq[i];
        u32 r, c, ch = g->h < gh ? g->h : gh;
        for (r = 0; r < ch; r++) {
            for (c = 0; c < g->w; c++) {
                u8 v = g->a4[r * g->w + c];
                if (v > max_a4) max_a4 = v;
                if (v > mask[(gd_y0 + r) * w + x_cur + c]) mask[(gd_y0 + r) * w + x_cur + c] = v;
            }
        }
        x_cur += g->w + gap[i];
    }

    /* 5. Build sub[0] (unfocused) RGBA in rgba_b and encode DXT3 */
    uibake_zero(rgba_b, w * h * 4u);
    for (y = gd_y0; y <= gd_y1; y++) {
        for (x = 0; x < w; x++) {
            u32 a4 = mask[y * w + x];
            if (a4 > 0u) {
                u8 *p = rgba_b + (y * w + x) * 4u;
                p[0] = ink_r; p[1] = ink_g; p[2] = ink_b; p[3] = (u8)(a4 * 17u);
            }
        }
    }
    uibake_dxt3_encode_mips(rgba_b, w, h, mip0, mip_tmp, out_dxt3_0);

    /* 6. Build sub[1] (focused + 6px Halo outer glow) RGBA in rgba_a and encode DXT3 */
    uibake_zero(rgba_a, w * h * 4u);
    {
        u32 gy0 = gd_y0 > 6u ? gd_y0 - 6u : 0u;
        u32 gy1 = gd_y1 + 6u < h ? gd_y1 + 6u : h - 1u;
        for (y = gy0; y <= gy1; y++) {
            s32 dy0 = (s32)gd_y0 - (s32)y;
            s32 dy1 = (s32)gd_y1 - (s32)y;
            if (dy0 < -6) dy0 = -6;
            if (dy1 > 6) dy1 = 6;
            for (x = 0; x < w; x++) {
                u32 c0 = mask[y * w + x], glow = 0, a4;
                s32 dy, dx;
                if (c0 > max_a4) c0 = max_a4;
                if (c0 < max_a4) {
                    for (dy = dy0; dy <= dy1; dy++) {
                        const u8 *mrow = mask + (u32)((s32)y + dy) * w;
                        for (dx = -6; dx <= 6; dx++) {
                            s32 xx = (s32)x + dx;
                            u32 d2 = (u32)(dx * dx + dy * dy), sa, gval;
                            if (xx < 0 || (u32)xx >= w || d2 > 36u) continue;
                            sa = mrow[(u32)xx];
                            if (!sa) continue;
                            gval = (sa * glow_lut[d2] + max_a4 / 2u) / max_a4;
                            if (gval > glow) glow = gval;
                        }
                    }
                }
                a4 = (c0 * 15u + (max_a4 - c0) * glow + max_a4 / 2u) / max_a4;
                if (a4 > 15u) a4 = 15u;
                if (a4 > 0u) {
                    u8 *p = rgba_a + (y * w + x) * 4u;
                    p[0] = (u8)((s32)glow_r + (((s32)core_r - (s32)glow_r) * (s32)c0) / (s32)max_a4);
                    p[1] = (u8)((s32)glow_g + (((s32)core_g - (s32)glow_g) * (s32)c0) / (s32)max_a4);
                    p[2] = (u8)((s32)glow_b + (((s32)core_b - (s32)glow_b) * (s32)c0) / (s32)max_a4);
                    p[3] = (u8)(a4 * 17u);
                }
            }
        }
    }
    uibake_dxt3_encode_mips(rgba_a, w, h, mip1, mip_tmp, out_dxt3_1);
    return 0;
}
#endif
