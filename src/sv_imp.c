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
 * was loaded: svs_ptr is 0) stops the import with SVI_E_ABORT; what was staged without a marker is removed at the next import or start. Static: one path buffer (320 bytes).
 * Time per frame outside the menu: two compares. SIMD: rejected: cold code, file calls. */
#ifdef SAVES_FOLDER
#ifndef SVI_HOST_TEST
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")
#endif

static u32 svi_mkdir(u32 loc, const char *nm);
static u32 svi_open(u32 loc, const char *nm, const char *leaf, u32 mode, void **h);
#define svi_rd(h, p, n)  fx_rd(h, p, n)                    /* the primitives that are one fsx.c call */
#define svi_wr(h, p, n)  fx_io(h, 1u, (void *)(p), n, 0)
#define svi_flush(h)     fx_flush(h)
static void svi_close(void *h);
static u32 svi_stat(u32 loc, const char *nm, const char *leaf);
static u32 svi_move(u32 l1, const char *n1, u32 l2, const char *n2);
static u32 svi_del(u32 loc, const char *nm, const char *leaf);
static u32 svi_first(u32 loc, const char *nm, char *out);
static u32 svi_nlive(void);
static u32 svi_free(void);
#define SVI_EXT_CRC
#define svi_crc fx_crc
#include "sv_imp.h"
#include "sv_ui.h"

_Static_assert(SVU_S_IDLE == SVI_S_IDLE && SVU_S_CLEAN == SVI_S_CLEAN && SVU_S_COPY == SVI_S_COPY && SVU_S_VERIFY == SVI_S_VERIFY && SVU_S_MARK == SVI_S_MARK &&
               SVU_S_DONE == SVI_S_DONE && SVU_S_FAIL == SVI_S_FAIL && SVU_S_UNDO == SVI_S_UNDO && SVU_S_NCOPY == SVI_S_NCOPY && SVU_S_NVERIFY == SVI_S_NVERIFY, "sv_ui.h SVU_S_*");
_Static_assert(SVU_E_NONE == SVI_E_NONE && SVU_E_BUSY == SVI_E_BUSY && SVU_E_PLAN == SVI_E_PLAN && SVU_E_MANY == SVI_E_MANY && SVU_E_SPACE == SVI_E_SPACE &&
               SVU_E_MEM == SVI_E_MEM && SVU_E_READ == SVI_E_READ && SVU_E_WRITE == SVI_E_WRITE && SVU_E_VERIFY == SVI_E_VERIFY && SVU_E_DISK == SVI_E_DISK &&
               SVU_E_ABORT == SVI_E_ABORT && SVU_E_SCAN == SVI_E_SCAN, "sv_ui.h SVU_E_*");

u32 svs_imp_req;                             /* dev poke: 1 = import the drive svs_imp_drv (once the scan of it is done; cleared when taken) */
u32 svs_imp_drv;                             /* dev poke: the drive index (0 = E:, 1 = C:, 2 = F: .. 10 = N:) */
u32 svi_state;                               /* SVI_S_* of the last import (5 done, 6 failed) */
u32 svi_err;                                 /* SVI_E_* */
u32 svi_active;                              /* an import is running (sv_scan.c does not rescan meanwhile) */
u32 svi_bytes, svi_total;                    /* copied so far / to copy */
u32 svi_steps, svi_us_max;                   /* steps done, the longest slice in microseconds */
u32 svi_bres = 0xFFFFFFFFu;                  /* what the swap at the start did (SVI_B_*), 0xFFFFFFFF = not run */
static u32 svi_rn;                           /* length of <game folder>\saves, the start of fx_dm_dir (which sv_boot leaves at ...\saves\TDATA: fx_dmap runs once, nothing else writes it), 0 = not set */
static char svi_pb[320];                     /* the path under construction */
static u32 svi_srcpart;                      /* the partition being imported from */
static void *svi_oh[2];                      /* the files open right now (so an abort can close them) */
static struct svi_ctx *svi_c;
static u32 svi_gen;                          /* g_ui_gen of the running import */

/* ---- paths: SVI_L_IN and SVI_L_OLD stage inside saves\UDATA with non-hex12 prefixes (_in_ / _old_) so every
 * directory rename (IN -> LIVE, LIVE -> OLD) is a 1-sector atomic same-parent rename (OXOS dispatch.cpp:817 refuses
 * cross-parent directory renames with STATUS_NOT_SAME_DEVICE). */
#ifdef SVI_HOST_TEST
static u32 sv_part_prefix(char *b, u32 part)   /* the real one is sv_scan.c's; the host test includes this file alone */
{
    u32 k = str_cat(b, 0, "\\Device\\Harddisk0\\Partition");
    if (part >= 10u) b[k++] = (char)('0' + part / 10u);
    b[k++] = (char)('0' + part % 10u);
    b[k] = 0;
    return k;
}
#endif
static u32 svi_cat(u32 n, const char *s) { return n ? sv_add(svi_pb, sizeof svi_pb, n, s) : 0u; }
static u32 svi_path(u32 loc, const char *nm, const char *leaf)
{
    u32 n, i;
    if (loc == SVI_L_SRC) {
        n = sv_part_prefix(svi_pb, svi_srcpart);   /* sv_scan.c, included before this file */
        n = svi_cat(n, "\\UDATA\\4D530004");
        if (nm) { n = svi_cat(n, "\\"); n = svi_cat(n, nm); }
        if (leaf) { n = svi_cat(n, "\\"); n = svi_cat(n, leaf); }
        return n;
    }
    if (!svi_rn) return 0u;
    for (i = 0; i < svi_rn; i++) svi_pb[i] = fx_dm_dir[i];
    svi_pb[svi_rn] = 0;
    n = svi_cat(svi_rn, "\\UDATA");
    if (nm || leaf) {
        n = svi_cat(n, "\\");
        if (loc == SVI_L_IN) n = svi_cat(n, "_in_");
        else if (loc == SVI_L_OLD) n = svi_cat(n, "_old_");
        if (nm) { n = svi_cat(n, nm); if (leaf) { n = svi_cat(n, "\\"); n = svi_cat(n, leaf); } }
        else n = svi_cat(n, leaf);
    }
    return n;
}
static u32 svi_nf(s32 r) { return r == (s32)0xC0000034 || r == (s32)0xC000003A || r == (s32)0xC0000033; }   /* name / path not found, bad name */

/* ---- the primitives sv_imp.h calls */
static u32 svi_mkdir(u32 loc, const char *nm)
{
    void *h; u32 n;
    if (!nm && (loc == SVI_L_IN || loc == SVI_L_OLD)) return 0u;                       /* saves\UDATA already exists */
    n = svi_path(loc, nm, 0);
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
static void svi_close(void *h)
{
    u32 i;
    for (i = 0; i < 2u; i++) if (svi_oh[i] == h) svi_oh[i] = 0;
    fx_close(h);
}
static void svi_close_all(void) { u32 i; for (i = 0; i < 2u; i++) if (svi_oh[i]) { fx_close(svi_oh[i]); svi_oh[i] = 0; } }
static u32 svi_stat(u32 loc, const char *nm, const char *leaf)
{
    void *h; s32 r; u32 n;
    if (!nm && !leaf && (loc == SVI_L_IN || loc == SVI_L_OLD)) {
        char tmp[48]; u32 t = svi_first(loc, 0, tmp);
        return t == SVI_T_ERR ? SVI_T_ERR : t == SVI_T_NONE ? SVI_T_NONE : SVI_T_DIR;
    }
    n = svi_path(loc, nm, leaf);
    if (!n) return SVI_T_ERR;
    r = fx_open(svi_pb, n, &h, 0x00100080u, 1, 0x60, 0x80);                    /* as a file, read attributes only: a folder answers STATUS_FILE_IS_A_DIRECTORY ([U] on FATX: the console run tells) */
    if (r >= 0) { fx_close(h); return SVI_T_FILE; }
    return r == (s32)0xC00000BA ? SVI_T_DIR : svi_nf(r) ? SVI_T_NONE : SVI_T_ERR;
}
static u32 svi_move(u32 l1, const char *n1, u32 l2, const char *n2)
{
    void *h; s32 r; u32 n = svi_path(l1, n1, 0);
    if (!n || fx_open(svi_pb, n, &h, 0x00110001u, 1, 0x20, 0x80) < 0) return 1u;       /* a folder or a file (NICKNAME.XBN), with DELETE (rename needs it) */
    n = svi_path(l2, n2, 0);
    r = n ? fx_rename(h, svi_pb, n, 0u) : -1;                                           /* same-parent rename inside saves\UDATA, never over an existing name */
    fx_close(h);
    return r < 0 ? 1u : 0u;
}
static u32 svi_del(u32 loc, const char *nm, const char *leaf)
{
    u32 n;
    if (!nm && !leaf && (loc == SVI_L_IN || loc == SVI_L_OLD)) return 0u;               /* never delete saves\UDATA */
    n = svi_path(loc, nm, leaf);
    return n ? fx_rm(svi_pb, n, leaf ? 0u : 1u) : 1u;
}
struct svi_fctx { u32 attr, nl, seen, live, plen, stop; const char *pfx; char nm[48]; };
static u32 svi_cb(const u8 *e, void *ctx)                                              /* the first matching entry's name and kind, and the count of save folders */
{
    struct svi_fctx *f = (struct svi_fctx *)ctx; u32 nl = FXE_NLEN(e), i; const char *nm = FXE_NAME(e);
    if (!f->seen) {
        u32 off = 0u;
        if (f->pfx) {
            if (nl <= f->plen) goto count;
            for (i = 0; i < f->plen; i++) if (svs_lc((u8)nm[i]) != (u8)f->pfx[i]) goto count;
            off = f->plen;
        }
        f->seen = 1; f->attr = FXE_ATTR(e); f->nl = nl - off;
        if (f->nl < sizeof f->nm) { for (i = 0; i < f->nl; i++) f->nm[i] = nm[off + i]; f->nm[f->nl] = 0; }
        if (f->stop) return 1u;
    }
count:
    if ((FXE_ATTR(e) & 0x10u) && svs_hex12(nm, nl)) f->live++;
    return 0u;
}
static u32 svi_first(u32 loc, const char *nm, char *out)
{
    struct svi_fctx f; u32 c, i, n = svi_path(loc, nm, 0);
    if (!n) return SVI_T_ERR;
    f.attr = f.nl = f.seen = f.live = 0; f.pfx = 0; f.plen = 0; f.stop = 1u;
    if (!nm && loc == SVI_L_IN) { f.pfx = "_in_"; f.plen = 4u; }
    else if (!nm && loc == SVI_L_OLD) { f.pfx = "_old_"; f.plen = 5u; }
    c = fx_each(svi_pb, n, svi_cb, &f, f.pfx ? 0xFFFFu : 1u);
    if (c == 0xFFFFFFFFu) return svi_nf((s32)fx_last) ? SVI_T_NONE : SVI_T_ERR;
    if (!f.seen) return SVI_T_NONE;
    if (f.nl >= sizeof f.nm) return SVI_T_ERR;                                         /* a name longer than FATX allows: not ours to delete */
    for (i = 0; i <= f.nl; i++) out[i] = f.nm[i];
    return (f.attr & 0x10u) ? SVI_T_DIR : SVI_T_FILE;
}
static u32 svi_nlive(void)
{
    struct svi_fctx f; u32 n = svi_path(SVI_L_LIVE, 0, 0);
    f.seen = f.live = f.plen = f.stop = 0; f.pfx = 0;
    if (!n || fx_each(svi_pb, n, svi_cb, &f, 0xFFFFu) == 0xFFFFFFFFu) return 0xFFFFFFFFu;
    return f.live;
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

static void svi_seed_wr(const char *dir, const char *leaf, const u8 *buf, u32 n)
{
    void *h = 0;
    if (!svi_open(SVI_L_LIVE, dir, leaf, SVI_M_NEW, &h)) {
        svi_wr(h, buf, n);
        svi_flush(h);
        svi_close(h);
    }
}

/* Auto-create starter "HaloCEHD" profile when saves\UDATA has 0 live save folders (brand-new install).
 * Folder hash: Xbox XAPI 0x13D41 of UTF-16LE "HaloCEHD" = "192CECEA36AE".
 * blam.sav (512 B): exact retail 0x30EE0 defaults (UTF-16LE name at +0, 0xFFFF at +0x18, sens 3 at +0x2A).
 * Fails softly on any I/O error (never halts boot). Uses buf (512+ B scratch, e.g. fx_dbuf). */
static void svi_seed_profile(u8 *buf)
{
    static const char dir[] = "192CECEA36AE", meta[] = "Name=HaloCEHD\r\n";
    u32 i;
    if (svi_nlive() != 0u || svi_mkdir(SVI_L_LIVE, dir)) return;
    buf[0] = 0xFFu; buf[1] = 0xFEu;
    for (i = 0; meta[i]; i++) { buf[2u + i * 2u] = (u8)meta[i]; buf[3u + i * 2u] = 0u; }
    svi_seed_wr(dir, "SaveMeta.xbx", buf, 2u + i * 2u);
    for (i = 0; i < SVS_MAIN_SIZE; i++) buf[i] = 0u;
    for (i = 0; i < 8u; i++) buf[i * 2u] = (u8)meta[5u + i];
    buf[0x18] = 0xFFu; buf[0x19] = 0xFFu;
    buf[0x2A] = 3u;
    svi_seed_wr(dir, "blam.sav", buf, SVS_MAIN_SIZE);
}

#ifndef SVI_HOST_TEST
/* ---- the start of the game: from sv_boot, <game folder>\saves is the first n chars of fx_dm_dir */
static void svi_boot_run(u32 n)
{
    svi_rn = n;
    svi_bres = svi_boot(fx_dbuf);                  /* fx_dbuf (2 KB, fsx.c) holds the marker: no primitive the swap calls lists a folder while it is read */
    svi_seed_profile(fx_dbuf);                     /* brand-new install: seed starter HaloCEHD profile if 0 live saves exist */
}

/* Warm self-relaunch on OXOS (LaunchDataPage + HalReturnToFirmware(2)): reloads our own XBE so svi_boot()
 * swaps in imported saves without returning to the dashboard. Returns on non-OXOS or error so caller falls back to smc_reset_polled(). */
void sv_relaunch_self(void)
{
    const struct fx_astr *img;
    const char *rest;
    u32 rn, in, rl, i;
    u8 *pg;
    if (!g_oxos) return;
    img = (const struct fx_astr *)kx_export(326);               /* XeImageFileName */
    if (!img || !img->buf || !img->len) return;
    pg = (u8 *)MEM_KALLOC(0x1000u, 0, 0x03FFFFFFu, 0x1000u, 4u);
    if (!pg) return;
    { u32 z = (u32)pg, zn = 0x1000u; __asm__ volatile("rep stosb" : "+D"(z), "+c"(zn) : "a"(0) : "memory"); }
    in = img->len;
    rn = sv_dlink((char *)pg + 8u, 256u);
    if (rn && in > rn + 1u && img->buf[rn] == '\\') {
        for (i = 0; i < rn; i++) if (svs_lc((u8)img->buf[i]) != svs_lc(pg[8u + i])) break;
        if (i == rn) { rest = img->buf + rn + 1u; rl = in - rn - 1u; goto build; }
    }
    for (i = 0, rn = 0; i < in; i++) if (img->buf[i] == '\\') rn = i;
    if (!rn || rn + 1u >= in || rn >= 256u) return;
    for (i = 0; i < rn; i++) pg[8u + i] = (u8)img->buf[i];
    rest = img->buf + rn + 1u; rl = in - rn - 1u;
build:
    if (rn + 1u + rl + 1u > 0x207u) return;
    *(u32 *)pg = 0xFFFFFFFFu;
    pg[8u + rn] = ';';
    for (i = 0; i < rl; i++) pg[9u + rn + i] = (u8)rest[i];
    ((void (FX_KS *)(void *, u32, u32))kx_export(178))(pg, 0x1000u, 1u);   /* MmPersistContiguousMemory */
    *(u8 **)kx_export(164) = pg;                                /* LaunchDataPage */
    ((void (FX_KS *)(u32))kx_export(49))(2u);                   /* HalReturnToFirmware(ReturnFirmwareQuickReboot) */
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

/* once per Present (31_present_pacing.asm), main menu only: import takes priority over scan */
void sv_tick(void)
{
    if (svi_active || svs_imp_req) svi_tick();
    else svs_tick();
}

static u32 svi_verify_done(const struct svi_ctx *c)
{
    u32 done = c->done, i, f;
    for (i = 0; i < c->ent && i < c->nsel; i++)
        for (f = 0; f < 3u; f++) done += svi_fsz(&c->rec[c->sel[i]], f);
    if (c->ent < c->nsel)
        for (f = 0; f < c->file && f < 3u; f++) done += svi_fsz(&c->rec[c->sel[c->ent]], f);
    return done;
}

void sv_ui_snap(struct sv_ui_info *out)
{
    u32 i, z = (u32)out, zn = sizeof *out;
    __asm__ volatile("rep stosb" : "+D"(z), "+c"(zn) : "a"(0) : "memory");
    out->scan_state = svs_state;
    out->imp_state = svi_state;
    out->imp_err = svi_err;
    out->imp_total = svi_total;
    out->imp_busy = (svi_active || svs_imp_req) ? 1u : 0u;
    out->imp_bytes = ((svi_state == SVI_S_VERIFY || svi_state == SVI_S_NVERIFY) && svi_c && svs_ptr && svi_gen == g_ui_gen)
        ? svi_verify_done(svi_c) : svi_bytes;
    for (i = 0; i < SVS_NPART; i++) out->letter[i] = (u8)svs_letter(svs_part(i));
    if (svs_state == SVS_S_DONE && svs_ptr && svs_b && svs_b->h.gen == g_ui_gen) {
        for (i = 0; i < SVS_NPART; i++) {
            if (svs_b->d[i].state != SVS_D_DONE) continue;
            u32 cnt = (u32)svs_b->d[i].nprof + (u32)svs_b->d[i].ngt;
            out->nprof[i] = svs_b->d[i].nprof;
            out->ngt[i] = svs_b->d[i].ngt;
            out->ndmg[i] = svs_b->d[i].ndmg;
            out->ndup[i] = svs_b->d[i].ndup;
            out->avail[i] = (u16)(cnt > 0xFFFFu ? 0xFFFFu : cnt);
            if (cnt) out->any_saves = 1u;
        }
    }
}

void sv_ui_scan_req(void)
{
    if (svi_active || svs_imp_req || svi_state == SVI_S_DONE) return;
    if (svs_state == SVS_S_DONE || svs_state == SVS_S_REFUSED) svs_req = 1u;
}

void sv_ui_import_req(u32 di)
{
    if (svi_active || svs_imp_req || svi_state == SVI_S_DONE) return;
    if (di >= SVS_NPART || svs_state != SVS_S_DONE || !svs_ptr || !svs_b || svs_b->h.gen != g_ui_gen) return;
    if (svs_b->d[di].state != SVS_D_DONE || ((u32)svs_b->d[di].nprof + (u32)svs_b->d[di].ngt) == 0u) return;
    svs_imp_drv = di;
    svs_imp_req = 1u;
}

void sv_ui_clear_fail(void)
{
    if (!svi_active && !svs_imp_req && svi_state == SVI_S_FAIL && svi_err != SVI_E_BUSY) {
        svi_state = SVI_S_IDLE;
        svi_err = SVI_E_NONE;
    }
}

u32 sv_ui_busy(void) { return (svi_active || svs_imp_req) ? 1u : 0u; }

#pragma GCC pop_options
#endif
#else
#include "sv_ui.h"
void sv_tick(void) {}
void sv_ui_snap(struct sv_ui_info *out) { u32 i; for (i = 0; i < sizeof *out; i++) ((u8 *)out)[i] = 0; }
void sv_ui_scan_req(void) {}
void sv_ui_import_req(u32 di) { (void)di; }
void sv_ui_clear_fail(void) {}
u32 sv_ui_busy(void) { return 0u; }
void sv_relaunch_self(void) {}
#endif
