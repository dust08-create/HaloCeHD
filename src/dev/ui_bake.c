/* SPDX-License-Identifier: MIT
 * ui_bake.c - #897 S1/S2: the boot-only ui.map Z: cache bake, inside H7BOOT (#included by src/dev/boot_sec.c after swap.c; freed with the section
 * after boot, so 0 bytes resident RAM and 0 bytes in .cave).
 *
 * On warm hit (Z:\cache002.map carries a matching 'H7UB' stamp), returns immediately (UIBAKE_HIT). On any miss (missing/unstamped/stale
 * Z:\cache002.map), allocates a temporary 320 KB contiguous buffer, stream-inflates D:\maps\ui.map -> Z:\cache002.map via Halo's built-in
 * zlib 1.1.3 (0x00173A40 inflateInit2_ / 0x00173610 inflate / 0x00173A00 inflateEnd) with a 128 KB free-list pool, composes "LEAVE GAME"
 * into both sub-bitmaps of ui\shell\main_menu\menu_game_demos, commits the 'H7UB' stamp last, frees the temporary buffer, and returns.
 *
 * boot_main calls uibake_run only when no kernel swap is about to happen (ks_front == KA_NOOP or KA_NONE): never write to Z: before swapping kernels.
 * Kernel calls go through kthunk[]/h7_kthunk[] and swap_core.c's sw_open/sw_read/sw_close only: ZERO kx_export()/kx_has() in H7BOOT (#976). */
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")                                      /* cold boot code, integer only */
#include "ui_bake.h"

extern u32 uibake_state, uibake_err;                            /* src/bootsec.c: the results stay resident for xbx peek */

/* Indices in Halo CE's original 134 kernel thunks (h7_kthunk[], base/defaultHaloCE.xbe 0x1D6620):
 * 43 = NtSetInformationFile (ord 226), 45 = MmFreeContiguousMemory (ord 165), 51 = NtWriteFile (ord 236),
 * 54 = NtQueryInformationFile (ord 211), 62 = NtFlushBuffersFile (ord 198). */
#define UIBAKE_TK_SETINFO   43u
#define UIBAKE_TK_MMFREE    45u
#define UIBAKE_TK_NTWRITE   51u
#define UIBAKE_TK_QUERYINFO 54u
#define UIBAKE_TK_NTFLUSH   62u
#define UIBAKE_WORK_SZ      (320u * 1024u)

/* Halo CE statically linked zlib 1.1.3 (MSVC /GL LTCG register ABI, verified on base/defaultHaloCE.xbe):
 *   0x00173A40 inflateInit2_: EAX=version, ECX=windowBits, ESI=strm, [esp+4]=stream_size (56), ret 4
 *   0x00173610 inflate:       EAX=strm, EDX=flush (0 = Z_NO_FLUSH), ret
 *   0x00173A00 inflateEnd:    EAX=strm, ret
 *   zalloc/zfree callbacks:   __fastcall (ECX=opaque, EDX=items/ptr, [esp+4]=size) */
struct uibake_zstream {
    const u8 *next_in;                                          /* +0x00 */
    u32       avail_in;                                         /* +0x04 */
    u32       total_in;                                         /* +0x08 */
    u8       *next_out;                                         /* +0x0C */
    u32       avail_out;                                        /* +0x10 */
    u32       total_out;                                        /* +0x14 */
    const char *msg;                                            /* +0x18 */
    void     *state;                                            /* +0x1C */
    void *(__attribute__((fastcall)) *zalloc)(void *, u32, u32);/* +0x20 */
    void  (__attribute__((fastcall)) *zfree)(void *, void *);   /* +0x24 */
    void     *opaque;                                           /* +0x28 */
    s32       data_type;                                        /* +0x2C */
    u32       adler;                                            /* +0x30 */
    u32       reserved;                                         /* +0x34 */
};
_Static_assert(sizeof(struct uibake_zstream) == 56, "zlib 1.1.3 z_stream is 56 bytes");

static void *__attribute__((fastcall)) uibake_zalloc(void *opaque, u32 items, u32 size)
{
    u32 total = items * size;
    if (items && total / items != size) return 0;
    return uibake_pool_alloc((struct uibake_pool *)opaque, total);
}

static void __attribute__((fastcall)) uibake_zfree(void *opaque, void *ptr)
{
    uibake_pool_free((struct uibake_pool *)opaque, ptr);
}

static s32 uibake_inflate_init2(struct uibake_zstream *strm, s32 wbits, const char *ver)
{
    u32 eax_v = (u32)ver, ecx_v = (u32)wbits, esi_v = (u32)strm;
    __asm__ volatile(
        "pushl $56\n\t"
        "movl $0x00173A40, %%edx\n\t"
        "call *%%edx"
        : "+a"(eax_v), "+c"(ecx_v), "+S"(esi_v)
        :
        : "edx", "memory", "cc"
    );
    return (s32)eax_v;
}

static s32 uibake_inflate(struct uibake_zstream *strm, s32 flush)
{
    u32 eax_v = (u32)strm, edx_v = (u32)flush;
    __asm__ volatile(
        "movl $0x00173610, %%ecx\n\t"
        "call *%%ecx"
        : "+a"(eax_v), "+d"(edx_v)
        :
        : "ecx", "memory", "cc"
    );
    return (s32)eax_v;
}

static s32 uibake_inflate_end(struct uibake_zstream *strm)
{
    u32 eax_v = (u32)strm;
    __asm__ volatile(
        "movl $0x00173A00, %%ecx\n\t"
        "call *%%ecx"
        : "+a"(eax_v)
        :
        : "ecx", "edx", "memory", "cc"
    );
    return (s32)eax_v;
}

/* The source file's size and last-write time via FileNetworkOpenInformation (class 34; class 5 returned 0xC000000D on Cerbios, #898). */
static s32 uibake_src_meta(void *h, u32 *size, u32 *mtime_lo, u32 *mtime_hi)
{
    u8 info[56]; struct sw_iosb io; u32 fn, i; s32 st;
    fn = h7_kthunk[UIBAKE_TK_QUERYINFO];
    if (!fn) return (s32)0xC0000002u;
    for (i = 0; i < sizeof info; i++) info[i] = 0;
    io.status = 0; io.info = 0;
    st = ((s32 (SW_SC *)(void *, void *, void *, u32, u32))fn)(h, &io, info, sizeof info, 34u);
    if (st < 0) return st;
    if (uibake_r32(info + 44)) return (s32)0xC000000Du;         /* EndOfFile above 4 GB is not a ui.map */
    *mtime_lo = uibake_r32(info + 16);
    *mtime_hi = uibake_r32(info + 20);
    *size = uibake_r32(info + 40);
    return 0;
}

static s32 uibake_open_rw(const char *path, u32 n, void **h)
{
    struct sw_astr s; struct { void *root; struct sw_astr *name; u32 attr; } oa; struct sw_iosb io;
    s.len = (u16)n; s.max = (u16)(n + 1u); s.buf = (char *)path;
    oa.root = 0; oa.name = &s; oa.attr = 0x40u;                /* OBJ_CASE_INSENSITIVE */
    *h = 0; io.status = 0; io.info = 0;
    /* GENERIC_READ | GENERIC_WRITE | SYNCHRONIZE (0xC0100000), FILE_OVERWRITE_IF (5), FILE_SYNCHRONOUS_IO_NONALERT | FILE_NON_DIRECTORY_FILE (0x60) */
    return ((s32 (SW_SC *)(void **, u32, void *, void *, void *, u32, u32, u32, u32))kthunk[K_NTCREATE])(
        h, 0xC0100000u, &oa, &io, 0, 0x80u, 0u, 5u, 0x60u);
}

static s32 uibake_write_at(void *h, const void *buf, u32 len, u32 off)
{
    struct sw_iosb io; u32 at[2]; s32 st; u32 fn = h7_kthunk[UIBAKE_TK_NTWRITE];
    if (!fn) return (s32)0xC0000002u;
    at[0] = off; at[1] = 0; io.status = 0; io.info = 0;
    st = ((s32 (SW_SC *)(void *, void *, void *, void *, void *, const void *, u32, void *))fn)(h, 0, 0, 0, &io, buf, len, at);
    if (st < 0) return st;
    return io.info == len ? 0 : (s32)0xC0000001u;
}

static void uibake_flush(void *h)
{
    struct sw_iosb io; u32 fn = h7_kthunk[UIBAKE_TK_NTFLUSH];
    if (!fn) return;
    io.status = 0; io.info = 0;
    ((s32 (SW_SC *)(void *, void *))fn)(h, &io);
}

static s32 uibake_set_eof(void *h, u32 size)
{
    struct sw_iosb io; u32 eof[2]; u32 fn = h7_kthunk[UIBAKE_TK_SETINFO];
    if (!fn) return (s32)0xC0000002u;
    eof[0] = size; eof[1] = 0; io.status = 0; io.info = 0;
    return ((s32 (SW_SC *)(void *, void *, void *, u32, u32))fn)(h, &io, eof, sizeof eof, 20u); /* FileEndOfFileInformation */
}

static s32 uibake_file_read_cb(void *ctx, u32 off, void *buf, u32 len)
{
    u32 got = 0;
    s32 st = sw_read(ctx, buf, len, off, &got);
    if (st < 0) return st;
    return got == len ? 0 : (s32)0xC0000011u;
}

static s32 uibake_inflate_to_z(void *hs, void *hd, const u8 *hdr, u32 src_size, u8 *arena)
{
    static const char zver[] = "1.1.3";
    struct uibake_pool pool;
    struct uibake_zstream strm;
    u8 *in_buf = arena;
    u8 *out_buf = arena + 0x10000u;
    u32 src_pos = UIBAKE_HDR_BYTES, dst_pos = UIBAKE_HDR_BYTES, out_pos = 0;
    u32 decomp_sz = uibake_r32(hdr + 0x08);
    s32 zrc;
    if (decomp_sz <= UIBAKE_HDR_BYTES || src_size <= UIBAKE_HDR_BYTES) return -1;
    uibake_pool_init(&pool, arena + 0x20000u, 0x20000u);
    uibake_zero(&strm, sizeof strm);
    strm.zalloc = uibake_zalloc;
    strm.zfree = uibake_zfree;
    strm.opaque = &pool;
    if (uibake_inflate_init2(&strm, 15, zver) != 0) return -2;

    strm.next_in = in_buf;
    strm.avail_in = 0;
    for (;;) {
        u32 before, produced;
        if (strm.avail_in == 0 && src_pos < src_size) {
            u32 want = src_size - src_pos, got = 0;
            s32 st;
            if (want > 0x10000u) want = 0x10000u;
            st = sw_read(hs, in_buf, want, src_pos, &got);
            if (st < 0 || got == 0) { uibake_inflate_end(&strm); return st < 0 ? st : -3; }
            src_pos += got;
            strm.next_in = in_buf;
            strm.avail_in = got;
        }
        strm.next_out = out_buf + out_pos;
        strm.avail_out = 0x10000u - out_pos;
        before = strm.avail_out;
        zrc = uibake_inflate(&strm, 0);
        produced = before - strm.avail_out;
        out_pos += produced;
        /* Flush only full 64 KB blocks (and the final tail on Z_STREAM_END) so dst_pos stays 512-byte sector-aligned for direct DMA writes. */
        if (out_pos == 0x10000u || (zrc == 1 && out_pos > 0)) {
            s32 st = uibake_write_at(hd, out_buf, out_pos, dst_pos);
            if (st < 0) { uibake_inflate_end(&strm); return st; }
            dst_pos += out_pos;
            out_pos = 0;
        }
        if (zrc == 1) break;                                    /* Z_STREAM_END */
        if (zrc != 0) { uibake_inflate_end(&strm); return -4; }
        if (strm.avail_in == 0 && src_pos >= src_size && produced == 0) { uibake_inflate_end(&strm); return -5; }
    }
    uibake_inflate_end(&strm);
    return dst_pos == decomp_sz ? 0 : -6;
}

/* Build "<XeImageFileName folder>\\maps\\ui.map" in buf (cap bytes), returning its length (0 on failure).
 * Avoids any hardcoded D:\maps\ui.map literal (h7 check dpath) and works on direct autoboot + every BIOS including StellarOS. */
static u32 uibake_src_path(char *buf, u32 cap)
{
    static const char rel[] = "maps\\ui.map";
    const struct fx_astr *img = (const struct fx_astr *)kthunk[K_IMAGENAME];
    u32 n, i;
    if (!img || !img->buf || !img->len) return 0;
    for (n = img->len; n && img->buf[n - 1u] != '\\'; n--) ;
    if (!n || n + sizeof rel > cap) return 0;
    for (i = 0; i < n; i++) buf[i] = img->buf[i];
    for (i = 0; i < sizeof rel; i++) buf[n + i] = rel[i];
    return n + sizeof rel - 1u;
}

void uibake_run(void)
{
    static const char dst[] = "\\??\\Z:\\cache002.map";         /* slot 2 = ui.map; Z: is mounted at kernel_init on Cerbios and OXOS (#898) */
#if defined(TELEM) || defined(PLAYTEST)
    static const char src_fallback[] = "\\??\\D:\\maps\\ui.map"; /* dev/playtest launched from a subfolder (e.g. h720dev\xbx\) */
#endif
    static const char tag_demos[] = "ui\\shell\\main_menu\\menu_game_demos";
    static const char tag_multi[] = "ui\\shell\\main_menu\\menu_multiplayer";
    static char src[288];
    static u8 hdr[UIBAKE_HDR_BYTES];                            /* static: 2 KB stays off the boot stack, in H7BOOT bss freed after boot */
    struct uibake_bitm_req reqs[2];
    void *hs = 0, *hd = 0;
    u8 *arena = 0;
    s32 st;
    u32 got, size, mtime_lo, mtime_hi, arena_va = 0, crc, sz0, sz1, m0_sz, src_len;

    uibake_state = UIBAKE_ERR_META; uibake_err = 0;
    if (!kthunk[K_NTCREATE] || !kthunk[K_NTREAD] || !kthunk[K_NTCLOSE] || !kthunk[K_MMALLOC] ||
        !h7_kthunk[UIBAKE_TK_SETINFO] || !h7_kthunk[UIBAKE_TK_MMFREE] || !h7_kthunk[UIBAKE_TK_NTWRITE]) {
        uibake_err = 0xC0000002u;
        return;
    }

    src_len = uibake_src_path(src, sizeof src);
    st = src_len ? sw_open(src, src_len, 1u, 0x60u, &hs) : (s32)0xC000003Au;
#if defined(TELEM) || defined(PLAYTEST)
    if (st < 0 || !hs) st = sw_open(src_fallback, sizeof src_fallback - 1u, 1u, 0x60u, &hs);
#endif
    if (st < 0 || !hs) { uibake_state = UIBAKE_ERR_SRC; uibake_err = st < 0 ? (u32)st : 0xC0000001u; return; }
    st = uibake_src_meta(hs, &size, &mtime_lo, &mtime_hi);
    if (st < 0) { sw_close(hs); uibake_err = (u32)st; return; }
    st = sw_read(hs, hdr, UIBAKE_HDR_BYTES, 0, &got);
    if (st < 0 || got != UIBAKE_HDR_BYTES || !uibake_header_valid(hdr)) {
        sw_close(hs);
        uibake_state = UIBAKE_ERR_SRC;
        uibake_err = st < 0 ? (u32)st : 0xC000000Du;
        return;
    }

    /* Fast path: warm hit check on Z:\cache002.map (reuses hdr to avoid a second 2 KB static buffer in H7BOOT) */
    if (sw_open(dst, sizeof dst - 1u, 1u, 0x60u, &hd) >= 0 && hd) {
        st = sw_read(hd, hdr, UIBAKE_HDR_BYTES, 0, &got);
        sw_close(hd);
        hd = 0;
        if (st >= 0 && got == UIBAKE_HDR_BYTES && uibake_header_valid(hdr) &&
            uibake_stamp_match(hdr, UIBAKE_RECIPE_VER, size, mtime_lo, mtime_hi)) {
            sw_close(hs);
            uibake_state = UIBAKE_HIT;
            return;
        }
        st = sw_read(hs, hdr, UIBAKE_HDR_BYTES, 0, &got);
        if (st < 0 || got != UIBAKE_HDR_BYTES) {
            sw_close(hs);
            uibake_state = UIBAKE_ERR_SRC;
            uibake_err = st < 0 ? (u32)st : 0xC000000Du;
            return;
        }
    }

    /* Cold bake: allocate 320 KB temporary contiguous arena (freed before returning) */
    arena_va = k_alloc(UIBAKE_WORK_SZ, 0u, 0x03FFFFFFu, 0x1000u, 0x04u);
    if (!arena_va) { sw_close(hs); uibake_state = UIBAKE_ERR_BAKE; uibake_err = 0xC000009Au; return; }
    arena = (u8 *)arena_va;

    /* Open/overwrite Z:\cache002.map and write an ALL-ZERO 2048 B header first (crash-safe: invalid 'daeh'/'toof' until commit) */
    st = uibake_open_rw(dst, sizeof dst - 1u, &hd);
    if (st < 0 || !hd) {
        uibake_state = UIBAKE_ERR_Z;
        uibake_err = st < 0 ? (u32)st : 0xC0000001u;
        goto out;
    }
    uibake_zero(arena, UIBAKE_HDR_BYTES);
    st = uibake_write_at(hd, arena, UIBAKE_HDR_BYTES, 0u);
    if (st < 0) { uibake_state = UIBAKE_ERR_BAKE; uibake_err = (u32)st; goto out; }

    /* Stream-inflate D:\maps\ui.map -> Z:\cache002.map */
    st = uibake_inflate_to_z(hs, hd, hdr, size, arena);
    sw_close(hs);
    hs = 0;
    if (st != 0) { uibake_state = UIBAKE_ERR_BAKE; uibake_err = (u32)st; goto out; }

    /* Walk Z:\cache002.map tag index using 128 KB window at arena + 0x20000 */
    reqs[0].name = tag_demos;
    reqs[1].name = tag_multi;
    st = uibake_map_find_bitms(uibake_file_read_cb, hd, hdr, reqs, 2u, arena + 0x20000u, 0x20000u);
    if (st != 0 || reqs[0].count < 2u || reqs[1].count < 1u) {
        uibake_state = UIBAKE_ERR_BAKE;
        uibake_err = (u32)(st ? st : -20);
        goto out;
    }
    if (reqs[0].sub[0].width != reqs[1].sub[0].width || reqs[0].sub[0].height != reqs[1].sub[0].height ||
        reqs[0].sub[1].width != reqs[0].sub[0].width || reqs[0].sub[1].height != reqs[0].sub[0].height) {
        uibake_state = UIBAKE_ERR_BAKE;
        uibake_err = (u32)-21;
        goto out;
    }
    m0_sz = uibake_dxt3_mip_bytes(reqs[0].sub[0].width, reqs[0].sub[0].height, 1u);
    sz0 = uibake_dxt3_mip_bytes(reqs[0].sub[0].width, reqs[0].sub[0].height, reqs[0].sub[0].mipmap_count);
    sz1 = uibake_dxt3_mip_bytes(reqs[0].sub[1].width, reqs[0].sub[1].height, reqs[0].sub[1].mipmap_count);
    if (m0_sz > 16384u || sz0 > 24576u || sz1 > 24576u) {
        uibake_state = UIBAKE_ERR_BAKE;
        uibake_err = (u32)-22;
        goto out;
    }

    /* Arena Phase 2 layout (320 KB = 0x50000):
     *   +0x00000 (64 KB): rgba_a
     *   +0x10000 (64 KB): rgba_b
     *   +0x20000 (64 KB): compositor scratch
     *   +0x30000 (24 KB): in_demos0
     *   +0x36000 (24 KB): in_demos1
     *   +0x3C000 (24 KB): in_multi0
     *   +0x42000 (24 KB): out_demos0
     *   +0x48000 (24 KB): out_demos1 */
    {
        u8 *rgba_a = arena;
        u8 *rgba_b = arena + 0x10000u;
        u8 *cscr = arena + 0x20000u;
        u8 *in_d0 = arena + 0x30000u;
        u8 *in_d1 = arena + 0x36000u;
        u8 *in_m0 = arena + 0x3C000u;
        u8 *out_d0 = arena + 0x42000u;
        u8 *out_d1 = arena + 0x48000u;

        if (uibake_file_read_cb(hd, reqs[0].sub[0].pixels_offset, in_d0, m0_sz) != 0 ||
            uibake_file_read_cb(hd, reqs[0].sub[1].pixels_offset, in_d1, m0_sz) != 0 ||
            uibake_file_read_cb(hd, reqs[1].sub[0].pixels_offset, in_m0, m0_sz) != 0) {
            uibake_state = UIBAKE_ERR_BAKE;
            uibake_err = (u32)-23;
            goto out;
        }
        st = uibake_compose_leave_game(
            in_d0, in_d1, in_m0,
            reqs[0].sub[0].width, reqs[0].sub[0].height,
            reqs[0].sub[0].mipmap_count, reqs[0].sub[1].mipmap_count,
            rgba_a, rgba_b, cscr, 0x10000u, out_d0, out_d1);
        if (st != 0) {
            uibake_state = UIBAKE_ERR_BAKE;
            uibake_err = (u32)(st - 100);
            goto out;
        }
        if (uibake_write_at(hd, out_d0, sz0, reqs[0].sub[0].pixels_offset) != 0 ||
            uibake_write_at(hd, out_d1, sz1, reqs[0].sub[1].pixels_offset) != 0) {
            uibake_state = UIBAKE_ERR_BAKE;
            uibake_err = (u32)-24;
            goto out;
        }
        crc = uibake_crc32_cont(0xFFFFFFFFu, out_d0, sz0);
        crc = uibake_crc32_cont(crc, out_d1, sz1) ^ 0xFFFFFFFFu;
    }

    /* Extend Z:\cache002.map to Halo's fixed 0x02300000 cache002 slot size, flush pixel data, then commit 'daeh'/'toof' + 'H7UB' header LAST */
    if (uibake_r32(hdr + 0x08) < UIBAKE_SLOT_BYTES) {
        st = uibake_set_eof(hd, UIBAKE_SLOT_BYTES);
        if (st < 0) { uibake_state = UIBAKE_ERR_BAKE; uibake_err = (u32)st; goto out; }
    }
    uibake_flush(hd);
    uibake_stamp_fill(hdr, UIBAKE_RECIPE_VER, size, mtime_lo, mtime_hi, crc, 0u);
    st = uibake_write_at(hd, hdr, UIBAKE_HDR_BYTES, 0u);
    if (st < 0) { uibake_state = UIBAKE_ERR_BAKE; uibake_err = (u32)st; goto out; }
    uibake_flush(hd);
    uibake_state = UIBAKE_BAKED;
    uibake_err = 0;

out:
    if (hd) sw_close(hd);
    if (hs) sw_close(hs);
    if (arena_va) ((void (SW_SC *)(u32))h7_kthunk[UIBAKE_TK_MMFREE])(arena_va);
}
#pragma GCC pop_options
