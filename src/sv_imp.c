/* sv_imp.c - the staged save import on the console (#867 = #772 S3; D-arch-252, 257, 258, 316, 317). Only in a flavour whose C defines hold SAVES_FOLDER (dev now; release
 * with the page, S4). The rules and the state machine are src/sv_imp.h, run on the PC over a disk that loses power after every call by tools/h7/sv_imp_test.go; this
 * file is what that header calls to touch the real disk (the svi_* primitives, over fsx.c's fx_*) and the two places that run it:
 *   svi_boot_run   from sv_boot (sv.c), at the start of the game after the saves folder and U: exist and BEFORE Halo opens a save: finishes a committed import (swap) or
 *                  removes one that never committed. Runs every boot; with nothing waiting it costs two failed opens.
 *   svi_tick       once per Present from telem_net_tick: the import, in slices, main menu only.
 * TRIGGER (dev, until S4's page): xbx poke svs_imp_drv=<drive index of `xbx saves`: E: 0, C: 1, F: 2 .. N: 10>, then xbx poke svs_imp_req=1. It imports every valid save of that
 * drive (the scanner's records, not TDATA) into <game folder>\saves\in. Progress: svi_state (5 done = the marker is on disk, restart to swap; 6 failed), svi_err
 * (sv_imp.h SVI_E_*), svi_bytes / svi_total. Then `xbx relaunch` (or any restart) swaps them in before Halo opens a save.
 * WRITES only inside <game folder>\saves (saves\in, saves\old and, at the swap, saves\UDATA); the source partition is opened for read only (access 0x80100000, disposition
 * FILE_OPEN) and never renamed or deleted from; nothing on C:, nothing in the config area, no key, serial or EEPROM is read.
 * WHEN: main menu only (the scanner's menu test), never while Halo copies a map to Z: (0x2E2CE0) or its profile worker runs (the pointer at 0x2E3454, non-zero while a
 * worker thread exists: q_thread_cleanup_and_reset 0x305D0 waits on it). A step is one file open, one chunk (read + write, or two reads) or one folder call; steps run until
 * 8 ms of a frame are used (the design's 10 ms less one step's margin).
 * MEMORY: no new block: the import's context (struct svi_ctx, about 270 bytes) and its two chunk buffers lie in the unused tail of the 192 KB menu block, right after the
 * scanner's block (so a tail of 16 KB, which the scan needs, holds them: chunk >= 2 KB; a bigger tail gives bigger chunks, up to 16 KB). A rebuild of the menu block (a level
 * was loaded: svs_ptr is 0) stops the import with SVI_E_ABORT; what was staged without a marker is removed at the next import or start. Static: two path buffers (576 bytes).
 * Time per frame outside the menu: two compares. SIMD: rejected: cold code, file calls. */
#ifdef SAVES_FOLDER
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")

static u32 svi_mkdir(u32 loc, const char *nm);
static u32 svi_open(u32 loc, const char *nm, const char *leaf, u32 mode, void **h);
static u32 svi_rd(void *h, void *p, u32 n);
static u32 svi_wr(void *h, const void *p, u32 n);
static u32 svi_flush(void *h);
static void svi_close(void *h);
static u32 svi_stat(u32 loc, const char *nm, const char *leaf);
static u32 svi_move(u32 l1, const char *n1, u32 l2, const char *n2);
static u32 svi_del(u32 loc, const char *nm, const char *leaf);
static u32 svi_first(u32 loc, const char *nm, char *out);
static u32 svi_nlive(void);
static u32 svi_free(void);
#include "sv_imp.h"

u32 svs_imp_req;                             /* dev poke: 1 = import the drive svs_imp_drv (once the scan of it is done; cleared when taken) */
u32 svs_imp_drv;                             /* dev poke: the drive index (0 = E:, 1 = C:, 2 = F: .. 10 = N:) */
u32 svi_state;                               /* SVI_S_* of the last import (5 done, 6 failed) */
u32 svi_err;                                 /* SVI_E_* */
u32 svi_active;                              /* an import is running (sv_scan.c does not rescan meanwhile) */
u32 svi_bytes, svi_total;                    /* copied so far / to copy */
u32 svi_steps, svi_us_max;                   /* steps done, the longest slice in microseconds */
u32 svi_bres = 0xFFFFFFFFu;                  /* what the swap at the start did (SVI_B_*), 0xFFFFFFFF = not run */
static char svi_root[256];                   /* <game folder>\saves, NUL terminated (set at boot) */
static u32 svi_rn;                           /* its length, 0 = not set */
static char svi_pb[320];                     /* the path under construction */
static u32 svi_srcpart;                      /* the partition being imported from */
static void *svi_oh[2];                      /* the files open right now (so an abort can close them) */
static struct svi_ctx *svi_c;
static u32 svi_gen;                          /* g_ui_gen of the running import */

/* ---- paths */
static u32 svi_cat(u32 n, const char *s) { return n ? sv_add(svi_pb, sizeof svi_pb, n, s) : 0u; }
/* <loc>[\<nm>][\<leaf>] into svi_pb; its length, 0 if it does not fit or the root is not set */
static u32 svi_path(u32 loc, const char *nm, const char *leaf)
{
    u32 n, i;
    if (loc == SVI_L_SRC) {
        n = str_cat(svi_pb, 0, "\\Device\\Harddisk0\\Partition");
        if (svi_srcpart >= 10u) svi_pb[n++] = (char)('0' + svi_srcpart / 10u);
        svi_pb[n++] = (char)('0' + svi_srcpart % 10u);
        svi_pb[n] = 0;
        n = svi_cat(n, "\\UDATA\\4D530004");
    } else {
        if (!svi_rn) return 0u;
        for (i = 0; i <= svi_rn; i++) svi_pb[i] = svi_root[i];
        n = svi_cat(svi_rn, loc == SVI_L_LIVE ? "\\UDATA" : loc == SVI_L_IN ? "\\in" : "\\old");
    }
    if (nm) { n = svi_cat(n, "\\"); n = svi_cat(n, nm); }
    if (leaf) { n = svi_cat(n, "\\"); n = svi_cat(n, leaf); }
    return n;
}
static u32 svi_nf(s32 r) { return r == (s32)0xC0000034 || r == (s32)0xC000003A || r == (s32)0xC0000033; }   /* name / path not found, bad name */

/* ---- the primitives sv_imp.h calls */
static u32 svi_mkdir(u32 loc, const char *nm)
{
    void *h; u32 n = svi_path(loc, nm, 0);
    if (!n || fx_open(svi_pb, n, &h, 0x00100001u, 3 /* FILE_OPEN_IF */, 0x21, 0x10) < 0) return 1u;
    fx_close(h);
    return 0u;
}
static u32 svi_open(u32 loc, const char *nm, const char *leaf, u32 mode, void **h)
{
    u32 n = svi_path(loc, nm, leaf), i; void *x = 0;
    if (!n) return 1u;
    /* read: the source and the staged files, never write access; new: write + DELETE (the undo), FILE_OVERWRITE_IF; share read + write (fx_open) */
    if (fx_open(svi_pb, n, &x, mode == SVI_M_RD ? 0x80100000u : 0x40110000u, mode == SVI_M_RD ? 1u : 5u, 0x60, 0x80) < 0) return 1u;
    for (i = 0; i < 2u; i++) if (!svi_oh[i]) { svi_oh[i] = x; break; }
    *h = x;
    return 0u;
}
static u32 svi_rd(void *h, void *p, u32 n) { return fx_rd(h, p, n); }
static u32 svi_wr(void *h, const void *p, u32 n) { return fx_io(h, 1u, (void *)p, n, 0); }
static u32 svi_flush(void *h) { return fx_flush(h); }
static void svi_close(void *h)
{
    u32 i;
    for (i = 0; i < 2u; i++) if (svi_oh[i] == h) svi_oh[i] = 0;
    fx_close(h);
}
static void svi_close_all(void) { u32 i; for (i = 0; i < 2u; i++) if (svi_oh[i]) { fx_close(svi_oh[i]); svi_oh[i] = 0; } }
static u32 svi_stat(u32 loc, const char *nm, const char *leaf)
{
    void *h; s32 r; u32 n = svi_path(loc, nm, leaf);
    if (!n) return SVI_T_ERR;
    r = fx_open(svi_pb, n, &h, 0x00100080u, 1, 0x60, 0x80);                    /* as a file: read attributes only */
    if (r >= 0) { fx_close(h); return SVI_T_FILE; }
    if (svi_nf(r)) return SVI_T_NONE;
    r = fx_open(svi_pb, n, &h, 0x00100080u, 1, 0x21, 0x10);                    /* as a folder */
    if (r >= 0) { fx_close(h); return SVI_T_DIR; }
    return svi_nf(r) ? SVI_T_NONE : SVI_T_ERR;
}
static u32 svi_move(u32 l1, const char *n1, u32 l2, const char *n2)
{
    void *h; s32 r; u32 n = svi_path(l1, n1, 0);
    if (!n || fx_open(svi_pb, n, &h, 0x00110001u, 1, 0x21, 0x10) < 0) return 1u;       /* the folder, with DELETE (rename needs it) */
    n = svi_path(l2, n2, 0);
    r = n ? fx_rename(h, svi_pb, n, 0u) : -1;                                           /* never over an existing name */
    fx_close(h);
    return r < 0 ? 1u : 0u;
}
static u32 svi_del(u32 loc, const char *nm, const char *leaf)
{
    u32 n = svi_path(loc, nm, leaf);
    return n ? fx_rm(svi_pb, n, leaf ? 0u : 1u) : 1u;
}
struct svi_fctx { u32 attr, nl; char nm[48]; };
static u32 svi_cb_first(const u8 *e, void *ctx)
{
    struct svi_fctx *f = (struct svi_fctx *)ctx; u32 nl = FXE_NLEN(e), i; const char *nm = FXE_NAME(e);
    f->attr = FXE_ATTR(e); f->nl = nl;
    if (nl < sizeof f->nm) { for (i = 0; i < nl; i++) f->nm[i] = nm[i]; f->nm[nl] = 0; }
    return 1u;
}
static u32 svi_first(u32 loc, const char *nm, char *out)
{
    struct svi_fctx f; u32 c, i, n = svi_path(loc, nm, 0);
    if (!n) return SVI_T_ERR;
    f.attr = f.nl = 0;
    c = fx_each(svi_pb, n, svi_cb_first, &f, 1u);
    if (c == 0xFFFFFFFFu) return svi_nf((s32)fx_last) ? SVI_T_NONE : SVI_T_ERR;
    if (!c) return SVI_T_NONE;
    if (f.nl >= sizeof f.nm) return SVI_T_ERR;                                         /* a name longer than FATX allows: not ours to delete */
    for (i = 0; i <= f.nl; i++) out[i] = f.nm[i];
    return (f.attr & 0x10u) ? SVI_T_DIR : SVI_T_FILE;
}
static u32 svi_cb_live(const u8 *e, void *ctx)
{
    if ((FXE_ATTR(e) & 0x10u) && svs_hex12(FXE_NAME(e), FXE_NLEN(e))) ++*(u32 *)ctx;
    return 0u;
}
static u32 svi_nlive(void)
{
    u32 cnt = 0, n = svi_path(SVI_L_LIVE, 0, 0);
    if (!n || fx_each(svi_pb, n, svi_cb_live, &cnt, 0xFFFFu) == 0xFFFFFFFFu) return 0xFFFFFFFFu;
    return cnt;
}
static u32 svi_free(void)
{
    void *h; unsigned long long av; u32 ok, n = svi_path(SVI_L_LIVE, 0, 0);
    if (!n || fx_open(svi_pb, n, &h, 0x00100001u, 1, 0x21, 0x10) < 0) return 0xFFFFFFFFu;
    ok = fx_avail(h, &av);
    fx_close(h);
    if (!ok) return 0xFFFFFFFFu;
    return av > 0xFFFFFFFEull ? 0xFFFFFFFEu : (u32)av;
}

/* ---- the start of the game: from sv_boot, b = <game folder>\saves (n chars) */
static void svi_boot_run(const char *b, u32 n)
{
    u32 i;
    if (n >= sizeof svi_root) return;
    for (i = 0; i < n; i++) svi_root[i] = b[i];
    svi_root[n] = 0; svi_rn = n;
    svi_bres = svi_boot(fx_dbuf);                  /* fx_dbuf (2 KB, fsx.c) holds the marker: no primitive the swap calls lists a folder while it is read */
}

/* ---- the import, from the main menu */
static void svi_stop(u32 err)
{
    svi_close_all();
    svi_err = err; svi_state = SVI_S_FAIL; svi_active = 0;
}
static void svi_launch(void)
{
    struct svs_drv *d; struct svi_ctx *c; u32 p, a, end, avail, chunk, zn;
    svi_bytes = svi_total = svi_steps = svi_us_max = 0;
    if (svs_imp_drv >= SVS_NPART || svs_state != SVS_S_DONE || !svs_ptr || svs_b->h.gen != g_ui_gen || svs_b->d[svs_imp_drv].state != SVS_D_DONE) { svi_stop(SVI_E_SCAN); return; }
    d = &svs_b->d[svs_imp_drv];
    end = g_ui_scratch + UI_SCRATCH;
    p = ((u32)svs_b + (u32)sizeof(struct svs_blk) + 31u) & ~31u;                      /* right after the scanner's block */
    a = (p + (u32)sizeof(struct svi_ctx) + 31u) & ~31u;
    if (a >= end) { svi_stop(SVI_E_MEM); return; }
    avail = end - a;
    chunk = (avail >> 1) & ~511u;
    if (chunk > 0x4000u) chunk = 0x4000u;
    c = (struct svi_ctx *)p; zn = sizeof *c;
    { u32 z = p; __asm__ volatile("rep stosb" : "+D"(z), "+c"(zn) : "a"(0) : "memory"); }
    c->rec = svs_b->r;
    c->nsel = svi_pick(svs_b->r, d->first, d->nrec, c->sel, SVI_MAXSEL);
    c->a = (u8 *)a; c->b = c->a + chunk; c->chunk = chunk;
    svi_srcpart = d->part;
    svi_begin(c);
    svi_c = c; svi_gen = g_ui_gen;
    svi_state = c->state; svi_err = c->err; svi_total = c->total;
    svi_active = c->state != SVI_S_FAIL;
}

/* once per Present (telem_net_tick) */
void svi_tick(void)
{
    struct svi_ctx *c = svi_c; u32 t0, lim, us;
    if (!svi_active && !svs_imp_req) return;
    if (!svs_menu() || *(volatile u32 *)0x2E3454) return;                              /* a level, Halo's Z: copy or profile worker: wait */
    if (!svi_active) { svs_imp_req = 0; svi_launch(); return; }
    if (!svs_ptr || svi_gen != g_ui_gen) { svi_stop(SVI_E_ABORT); return; }           /* the menu block was rebuilt: the context is gone */
    t0 = rdtsc32(); lim = pf_tsc_us * SVS_SLICE_US;
    do svi_step(c); while (c->state != SVI_S_DONE && c->state != SVI_S_FAIL && rdtsc32() - t0 < lim);
    us = (rdtsc32() - t0) / (pf_tsc_us ? pf_tsc_us : 1u);
    if (us > svi_us_max) svi_us_max = us;
    svi_state = c->state; svi_err = c->err; svi_bytes = c->bytes; svi_steps = c->steps;
    if (c->state == SVI_S_DONE || c->state == SVI_S_FAIL) svi_active = 0;
}

#pragma GCC pop_options
#endif
