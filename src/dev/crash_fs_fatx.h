/* crash_fs_fatx.h - real FATX h7_crash_fs_ops (#987 PR 3, TELEM || PLAYTEST only -> 0 B release).
 * Reuses fsx.c (fx_open/fx_close/fx_io/fx_flush/fx_rename/fx_unlink/fx_rm/fx_each)
 * and devdir.c (DD_ROOT, FXE_*, oldest-first write-time trim). Zero invented ordinals:
 *   190 NtCreateFile (fsx.c:158), 187 NtClose (fsx.c:164),
 *   226 NtSetInformationFile (fsx.c:168; cls 10 rename fsx.c:214, cls 13 unlink fsx.c:171),
 *   236 NtWriteFile (fsx.c:178), 198 NtFlushBuffersFile (fsx.c:206),
 *   207 NtQueryDirectoryFile (fsx.c:243).
 * Fail-closed: any failed open/write/flush/rename unlinks the temp .bi~ file and
 * preserves any prior file; prune enforces keep_max <= 5u (H7_PKT_KEEP_MAX). */
#if defined(TELEM) || defined(PLAYTEST)
#ifndef H7_CRASH_FS_FATX_H
#define H7_CRASH_FS_FATX_H
#include "crash_rec.h"

#ifndef DD_ROOT
#define DD_ROOT           "\\??\\D:\\h720"
#endif
#define H7_CRASH_DIR_SUB  "crash"
#define H7_CRASH_KEEP_CAP 5u

struct h7_fx_ent { unsigned long long t; char name[16]; u8 gone; };
static struct h7_fx_ent h7_fx_tab[32];
static u32 h7_fx_tn, h7_fx_total;
static char h7_fx_p[128], h7_fx_tmp[128];
static char h7_fx_last_written[16]; /* #987: protect just-written packet from RTC-backward prune */

static int h7_fx_ieq(const char *a, const char *b)
{
    for (;; a++, b++) {
        u8 x = (u8)*a, y = (u8)*b;
        if (x >= 'A' && x <= 'Z') x = (u8)(x | 0x20u);
        if (y >= 'A' && y <= 'Z') y = (u8)(y | 0x20u);
        if (x != y) return 0;
        if (!x) return 1;
    }
}

static u32 h7_fx_str_cat(char *dst, u32 k, const char *s)
{
    while (*s && k + 1u < 128u) dst[k++] = *s++;
    dst[k] = 0;
    return k;
}

static u32 h7_fx_collect(const u8 *e, void *ctx)
{
    u32 nl = FXE_NLEN(e), i;
    (void)ctx;
    if ((FXE_ATTR(e) & 0x10u) != 0u) return 0u; /* skip subdirs */
    h7_fx_total++;
    if (h7_fx_tn >= 32u || nl >= 16u) return 0u;
    h7_fx_tab[h7_fx_tn].t = FXE_TIME(e);
    h7_fx_tab[h7_fx_tn].gone = 0u;
    for (i = 0u; i < nl; i++) h7_fx_tab[h7_fx_tn].name[i] = FXE_NAME(e)[i];
    h7_fx_tab[h7_fx_tn].name[nl] = 0;
    h7_fx_tn++;
    return 0u;
}

static int h7_crash_fatx_mkdir(void)
{
    void *h;
    u32 k = h7_fx_str_cat(h7_fx_p, 0u, DD_ROOT);
    if (fx_open(h7_fx_p, k, &h, 0x00100001u, 3u /* FILE_OPEN_IF */, 0x21u, 0x10u) < 0)
        return -1;
    fx_close(h);
    h7_fx_p[k++] = '\\';
    k = h7_fx_str_cat(h7_fx_p, k, H7_CRASH_DIR_SUB);
    if (fx_open(h7_fx_p, k, &h, 0x00100001u, 3u, 0x21u, 0x10u) < 0)
        return -1;
    fx_close(h);
    return 0;
}

static int h7_crash_fatx_write_atomic(const char *fname83, const void *buf, u32 len)
{
    void *h;
    u32 kf, kt, ok = 0u;
    if (!fname83 || !buf || !len) return -1;
    kf = h7_fx_str_cat(h7_fx_p, 0u, DD_ROOT);
    h7_fx_p[kf++] = '\\';
    kf = h7_fx_str_cat(h7_fx_p, kf, H7_CRASH_DIR_SUB);
    h7_fx_p[kf++] = '\\';
    kf = h7_fx_str_cat(h7_fx_p, kf, fname83);

    kt = h7_fx_str_cat(h7_fx_tmp, 0u, h7_fx_p);
    if (kt < 4u) return -1;
    h7_fx_tmp[kt - 1u] = '~'; /* 8.3-safe temp: <8hex>.bin -> <8hex>.bi~ */

    if (fx_open(h7_fx_tmp, kt, &h, 0x40110000u, 5u /* FILE_OVERWRITE_IF */, 0x60u, 0x80u) < 0)
        return -1;
    ok = fx_io(h, 1u, (void *)buf, len, 0);
    if (ok) ok = fx_flush(h);
    if (ok) ok = (fx_rename(h, h7_fx_p, kf, 1u) >= 0) ? 1u : 0u;
    if (!ok) fx_unlink(h); /* fail-closed: drop incomplete temp */
    fx_close(h);
    if (ok) {
        u32 i;
        for (i = 0u; i < 15u && fname83[i]; i++)
            h7_fx_last_written[i] = fname83[i];
        h7_fx_last_written[i] = 0;
    }
    return ok ? 0 : -1;
}

static int h7_crash_fatx_prune(u32 keep_max)
{
    u32 dl, round, i, o, del, left;
    if (!keep_max || keep_max > H7_CRASH_KEEP_CAP)
        keep_max = H7_CRASH_KEEP_CAP;
    dl = h7_fx_str_cat(h7_fx_p, 0u, DD_ROOT);
    h7_fx_p[dl++] = '\\';
    dl = h7_fx_str_cat(h7_fx_p, dl, H7_CRASH_DIR_SUB);
    for (round = 0u; round < 4u; round++) {
        h7_fx_tn = 0u;
        h7_fx_total = 0u;
        if (fx_each(h7_fx_p, dl, h7_fx_collect, 0, 64u) == 0xFFFFFFFFu)
            return -1;
        left = h7_fx_total;
        if (left <= keep_max) return 0;
        for (del = 0u; left > keep_max; ) {
            for (o = 32u, i = 0u; i < h7_fx_tn; i++) {
                if (h7_fx_tab[i].gone)
                    continue;
                if (h7_fx_last_written[0] && h7_fx_ieq(h7_fx_tab[i].name, h7_fx_last_written))
                    continue; /* never prune the just-written packet across RTC reset */
                if (o == 32u || h7_fx_tab[i].t < h7_fx_tab[o].t)
                    o = i;
            }
            if (o == 32u) break;
            h7_fx_tab[o].gone = 1u;
            {
                u32 ql = h7_fx_str_cat(h7_fx_tmp, 0u, h7_fx_p);
                h7_fx_tmp[ql++] = '\\';
                ql = h7_fx_str_cat(h7_fx_tmp, ql, h7_fx_tab[o].name);
                if (fx_rm(h7_fx_tmp, ql, 0u) == 0u) { left--; del++; }
            }
        }
        if (!del) break;
    }
    return 0;
}

static const struct h7_crash_fs_ops g_h7_crash_fatx_ops = {
    h7_crash_fatx_mkdir,
    h7_crash_fatx_write_atomic,
    h7_crash_fatx_prune
};

#if defined(PLAYTEST) && !defined(TELEM)
#define PT_OXOS_H7PK_ORD 451u /* oxos_h7pk data export */
static u32 pt_wd_ctx_done;
static void pt_wd_flush_and_register(void)
{
    u8 *pk;
    wd_game_ctx_t *ctx;
    static const char pt_tag[] = "PLAYTEST";
    u32 i;
    if (pt_wd_ctx_done || !g_oxos || !kx_has(PT_OXOS_H7PK_ORD))
        return;
    pt_wd_ctx_done = 1u;
    pk = (u8 *)kx_export(PT_OXOS_H7PK_ORD);
    if (!pk)
        return;
    if (h7_crash_pkt_handoff_take(pk, &g_h7_crash_packet)) {
        volatile u32 *r = kern_rb_cell();
        if (r)
            h7_crash_rb_set_pending(r, g_h7_crash_packet.rec.telem[H7_TELEM_SEQ],
                                    g_h7_crash_packet.rec.trigger);
        (void)h7_crash_boot_flush(r, &g_h7_crash_packet, &g_h7_crash_fatx_ops, &g_h7_crash_ui);
    }
    ctx = (wd_game_ctx_t *)(pk + WD_GAME_CTX_OFF);
    ctx->magic = 0u;
    __asm__ volatile("" ::: "memory");
    ctx->version = WD_GAME_CTX_VER;
    ctx->crumbs_va = (wd_u32)(u32)&g_h7_crumbs[0];
    ctx->crumb_head_va = (wd_u32)(u32)&g_h7_crumb_head;
    ctx->dv_mem_va = 0u;
    ctx->frame_va = (wd_u32)(u32)&pt_ft_n;
    ctx->gov_lv_va = (wd_u32)(u32)&gov_lv[0];
    ctx->gov_allow_va = (wd_u32)(u32)&gov_allow;
    ctx->gov_res_va = (wd_u32)(u32)&gov_res_steps;
    ctx->pt_ft_va = (wd_u32)(u32)&pt_ft[0][0];
    ctx->pt_ft_n_va = (wd_u32)(u32)&pt_ft_n;
    ctx->map_va = 0x2DE9E4u;
    ctx->bsp_va = 0x1F845Cu;
    ctx->cam_va = 0x271550u;
    for (i = 0u; i < 16u; i++) ctx->build_tag[i] = i < sizeof(pt_tag) ? pt_tag[i] : 0;
    __asm__ volatile("" ::: "memory");
    ctx->magic = WD_GAME_CTX_MAGIC;
}
#endif

#endif /* H7_CRASH_FS_FATX_H */
#endif /* TELEM || PLAYTEST */
