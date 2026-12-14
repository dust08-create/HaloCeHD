/* sv_scan.c - the save scanner (#857 = #772 S2; D-arch-252, D-arch-256..258). Only in a flavour whose C defines hold SAVES_FOLDER (dev now; release with the page, S4).
 * READ-ONLY: it lists and reads, it never opens a file for write, delete or rename (every open below is GENERIC_READ / LIST_DIRECTORY with FILE_OPEN: access 0x80100000 or
 * 0x00100001, disposition 1). It finds the Halo saves of every partition (E:, C:, F: .. N: = partitions 1, 2, 6 .. 14), checks the signature of each with the
 * game's own XCalculateSignature routines, counts the damaged ones, de-duplicates a folder seen under two drives and sums up per drive. The rules (names, sizes,
 * signature offsets, de-dup, summaries, the SaveMeta.xbx text) are src/sv_scan.h, run on the PC by tools/h7/sv_scan_test.go.
 *
 * WHEN: only in the main menu (map type 2, the ui.map injection done) and never while Halo copies a map to Z: (byte 0x2E2CE0). Called once per Present from
 * telem_net_tick (dev builds; the release call comes with S4's page). A slice is <= SC_SLICE_US (8 ms): steps run until the slice is used. One step is one
 * folder listing (UDATA, TDATA) or one save folder (its listing, SaveMeta.xbx, the blam file, the first 16 bytes of savegame.bin: 1 + 3 file opens), so a
 * slow disk can overshoot by one step; the longest slice is in the header (us_max). Nothing is kept open between steps.
 * MEMORY: NO new memory outside the menu block (#772 section 6): the work and result block (struct sc_blk, 11,448 bytes) lies in the UNUSED TAIL of the 192 KB menu
 * scratch (g_ui_scratch), after g_ui_bump, and is refused when that tail is under 16 KB (SC_S_REFUSED, sc_free says how much there was). The tail is only free
 * between two ui.map injections: ui_build counts g_ui_gen, and a scan whose generation is not the current one starts again in the new tail. The directory buffer is
 * fsx.c's fx_dbuf (2 KB, game thread only, nothing kept in it between calls).
 * SIGNATURE: the game's own routines, by their stock addresses: XCalculateSignatureBegin 0x15BA5 (stdcall flags -> handle, -1 failed), the update 0x15BE3 (handle, data,
 * length), the end 0x15BFD (handle, 20 byte output): flags 0 = save game mode (no console key); the key is the kernel's XboxSignatureKey (import slot 0x1D6750).
 * #833 patched the five stock COMPARES to always pass, so the stock verifiers cannot tell a good save from a bad one any more; the digest is computed here and
 * compared with the stored one (sc_sig_ok). [L] on Cerbios and our kernel until P3 on the console.
 * PC: sc_ptr = the address of the block (0 = none), sc_state (SC_S_*), sc_free; `xbx saves` reads and prints them (tools/xbx/cmd_saves.go); the layout is sv_scan.h.
 * Time per frame outside the menu: 0 (one compare). SIMD: rejected: cold code, a few file calls per slice. */
#ifdef SAVES_FOLDER
#include "sv_scan.h"
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")

#define SC_SLICE_US   8000u                /* a slice of menu time stops starting steps after this (the design's 10 ms less one step's margin) */
#define SC_NEED       0x4000u              /* the menu block tail must be at least this much (16 KB) */
#define SC_SIGKEY     0x1D6750u            /* import slot of the kernel's XboxSignatureKey (ordinal 77): the begin routine reads it */

struct sc_blk {
    struct sc_hdr h;
    struct sc_drv d[SC_NPART];
    struct sc_rec r[SC_NREC];
    u8 buf[SC_MAIN_SIZE];                  /* the blam file */
    u8 mbuf[192];                          /* SaveMeta.xbx */
};
_Static_assert(sizeof(struct sc_blk) <= SC_NEED - 0x1000u, "the scanner block must fit the 16 KB the tail is checked for, with room for alignment");

u32 sc_ptr;                                /* the block (0 = none: not claimed or refused) */
u32 sc_state;                              /* SC_S_*: same as the header's, kept apart so a refusal can be seen without a block */
u32 sc_free;                               /* free bytes of the menu block tail when the scan was started */
u32 sc_req;                                /* poke 1 = scan again (once done or refused) */
static struct sc_blk *sc_b;
static u32 sc_gen;                         /* g_ui_gen the block was claimed in */
static u32 sc_gen0;                        /* 1 once a scan has started in sc_gen (a refused tail is not retried within one generation) */
static char sc_pb[112];                    /* the path under construction */
static u32 sc_pn;                          /* its length */

/* \Device\Harddisk0\Partition<part>\<what>\4D530004 into sc_pb */
static void sc_base(u32 part, const char *what)
{
    u32 k = str_cat(sc_pb, 0, "\\Device\\Harddisk0\\Partition");
    if (part >= 10u) sc_pb[k++] = (char)('0' + part / 10u);
    sc_pb[k++] = (char)('0' + part % 10u);
    sc_pb[k++] = '\\';
    k = str_cat(sc_pb, k, what);
    sc_pn = str_cat(sc_pb, k, "\\4D530004");
}
/* ... then \<name> (12 chars) and \<leaf> */
static u32 sc_sub(const struct sc_rec *r, const char *leaf)
{
    u32 k = sc_pn, i;
    sc_pb[k++] = '\\';
    for (i = 0; i < SC_NAMELEN; i++) sc_pb[k++] = r->name[i];
    sc_pb[k] = 0;
    if (leaf) { sc_pb[k++] = '\\'; k = str_cat(sc_pb, k, leaf); }
    return k;
}

struct sc_lctx { struct sc_drv *d; u32 other; };
static u32 sc_cb_list(const u8 *e, void *ctx)               /* UDATA\4D530004: the save folders into records, the rest counted */
{
    struct sc_lctx *c = (struct sc_lctx *)ctx; u32 nl = FXE_NLEN(e), i; const char *nm = FXE_NAME(e); struct sc_rec *r;
    if (!(FXE_ATTR(e) & 0x10u) || !sc_hex12(nm, nl)) { c->other++; return 0; }
    c->d->nfold++;
    if (sc_b->h.nrec >= SC_NREC) { sc_b->h.nover++; return 0; }
    r = &sc_b->r[sc_b->h.nrec++];
    r->drv = c->d->letter;
    for (i = 0; i < SC_NAMELEN; i++) r->name[i] = nm[i];
    r->flo = (u32)FXE_TIME(e); r->fhi = (u32)(FXE_TIME(e) >> 32);
    c->d->nrec++;
    return 0;
}
static u32 sc_cb_file(const u8 *e, void *ctx)               /* one save folder: the sizes and times of its files */
{
    unsigned long long t;
    if (FXE_ATTR(e) & 0x10u) return 0;
    t = FXE_TIME(e);
    sc_entry((struct sc_rec *)ctx, FXE_NAME(e), FXE_NLEN(e), FXE_SIZE(e), (u32)t, (u32)(t >> 32));
    return 0;
}
static u32 sc_cb_none(const u8 *e, void *ctx) { (void)e; (void)ctx; return 0; }   /* TDATA: only counted */
/* the file sc_pb (pn chars), opened for READ only (share read + write, so the game's own writer is never blocked): up to n bytes into p, the count read (0 = not there / error) */
static u32 sc_read(u32 pn, void *p, u32 n)
{
    void *h = 0; u32 got;
    if (fx_open(sc_pb, pn, &h, 0x80100000u, 1 /* FILE_OPEN */, 0x60, 0x80) < 0) return 0;
    got = fx_rd(h, p, n);
    fx_close(h);
    return got;
}
/* the 20 byte digest of the first n bytes of d, by the game's own routines; 0 = it could not be made */
static u32 sc_digest(const u8 *d, u32 n, u8 *out)
{
    u32 h;
    if (!*(volatile u32 *)SC_SIGKEY) return 0;                              /* no key import: the begin routine would read it */
    h = ((u32 (FX_KS *)(u32))0x15BA5u)(0);
    if (h == 0xFFFFFFFFu || !h) return 0;
    ((u32 (FX_KS *)(u32, const u8 *, u32))0x15BE3u)(h, d, n);
    ((u32 (FX_KS *)(u32, u8 *))0x15BFDu)(h, out);                           /* also frees the handle */
    return 1;
}

/* the menu block tail: claim the work block, or refuse. 1 = claimed */
static u32 sc_claim(void)
{
    u32 end = g_ui_scratch + UI_SCRATCH, p;
    sc_b = 0; sc_ptr = 0; sc_free = 0; sc_gen = g_ui_gen; sc_gen0 = 1u;
    if (!g_ui_scratch || g_ui_bump < g_ui_scratch || g_ui_bump > end) { sc_state = SC_S_REFUSED; return 0; }
    sc_free = end - g_ui_bump;
    p = (g_ui_bump + 31u) & ~31u;
    if (sc_free < SC_NEED || p + sizeof(struct sc_blk) > end) { sc_state = SC_S_REFUSED; return 0; }
    ui_zero(p, sizeof(struct sc_blk));
    sc_b = (struct sc_blk *)p; sc_ptr = p;
    sc_b->h.magic = SC_MAGIC; sc_b->h.ver = SC_VER; sc_b->h.state = SC_S_RUN; sc_b->h.gen = g_ui_gen; sc_b->h.free_tail = sc_free;
    sc_state = SC_S_RUN;
    return 1;
}

/* step: the folder listing of partition index i (UDATA records, then the TDATA count) */
static void sc_list(u32 i)
{
    struct sc_drv *d = &sc_b->d[i]; struct sc_lctx c; u32 n, part = sc_part(i);
    d->letter = (u8)sc_letter(part); d->part = (u8)part; d->tdata = SC_TDATA_NONE; d->first = (u16)sc_b->h.nrec;
    c.d = d; c.other = 0;
    sc_base(part, "UDATA");
    n = fx_each(sc_pb, sc_pn, sc_cb_list, &c, 0xFFFFu);
    d->status = fx_last;
    if (n == 0xFFFFFFFFu) d->state = SC_D_NONE;
    else { d->status = 0; d->other = (u16)c.other; d->state = SC_D_LISTED; sc_b->h.cur = d->first; }
    sc_base(part, "TDATA");
    n = fx_each(sc_pb, sc_pn, sc_cb_none, 0, 0xFFFFu);
    if (n != 0xFFFFFFFFu) d->tdata = (u16)(n > 0xFFFEu ? 0xFFFEu : n);
}

/* step: one save folder: its listing, SaveMeta.xbx, the blam file and its signature, the first bytes of savegame.bin */
static void sc_do_rec(u32 k)
{
    struct sc_rec *r = &sc_b->r[k]; u32 n, pn; u8 g[SC_SIG_LEN];
    pn = sc_sub(r, 0);
    n = fx_each(sc_pb, pn, sc_cb_file, r, 64u);
    if (n != 0xFFFFFFFFu) {
        sc_sized(r);
        if (r->flags & SCF_META) {
            pn = sc_sub(r, "SaveMeta.xbx");
            n = sc_read(pn, sc_b->mbuf, r->szmeta < sizeof sc_b->mbuf ? r->szmeta : (u32)sizeof sc_b->mbuf);
            if (n) sc_label(sc_b->mbuf, n, r->label, SC_LABEL);
        }
        if (r->flags & SCF_MAIN) {
            pn = sc_sub(r, r->kind == SC_K_PROFILE ? "blam.sav" : "blam.lst");
            if (sc_read(pn, sc_b->buf, SC_MAIN_SIZE) == SC_MAIN_SIZE) {
                if (!sc_digest(sc_b->buf, sc_signed(r), g)) r->flags |= SCF_UNCHK;
                else if (sc_sig_ok(r, sc_b->buf, g)) r->flags |= SCF_SIG;
            } else r->flags &= (u8)~SCF_MAIN;                          /* it vanished or could not be read: not a good file */
        }
        if (r->flags & SCF_BIN) {
            pn = sc_sub(r, "savegame.bin");
            n = sc_read(pn, sc_b->buf, 16u);
            if (n == 16u && sc_any(sc_b->buf, 16u)) r->flags |= SCF_BINDATA;
        }
    }
    r->flags |= SCF_DONE;
}

/* one step of the scan */
static void sc_step(void)
{
    struct sc_hdr *h = &sc_b->h; u32 i;
    h->steps++;
    if (h->drive >= SC_NPART) {                                         /* all drives read: duplicates, then the sums */
        sc_dedup(sc_b->r, h->nrec);
        for (i = 0; i < SC_NPART; i++) if (sc_b->d[i].state == SC_D_LISTED) { sc_sum(&sc_b->d[i], sc_b->r); sc_b->d[i].state = SC_D_DONE; }
        h->scans++; h->state = SC_S_DONE; sc_state = SC_S_DONE;
        return;
    }
    i = h->drive;
    if (sc_b->d[i].state == SC_D_NEW) { sc_list(i); if (sc_b->d[i].state == SC_D_NONE) h->drive++; return; }
    if (h->cur < (u32)sc_b->d[i].first + sc_b->d[i].nrec) { sc_do_rec(h->cur++); return; }
    h->drive++;
}

/* menu only: ui.map injected (status 1) or its array restored (6), map type 2 (main menu), and Halo's Z: copy not running */
static u32 sc_menu(void)
{
    return *(volatile u16 *)STK_MAP_TYPE == 2u && (g_ui_inject_status == 1u || g_ui_inject_status == 6u) && !*(volatile u8 *)0x2E2CE0;
}

/* once per Present (telem_net_tick); the work of one slice */
void sc_tick(void)
{
    u32 t0, lim, us;
    if (!sc_menu()) return;
    if (sc_gen0 && sc_gen != g_ui_gen) { sc_gen0 = 0; sc_b = 0; sc_ptr = 0; sc_state = SC_S_IDLE; }   /* the menu block was rebuilt: what was in its tail is gone, start again */
    if (sc_state == SC_S_DONE || sc_state == SC_S_REFUSED) {
        if (!sc_req) return;
        sc_req = 0; sc_gen0 = 0; sc_b = 0; sc_ptr = 0; sc_state = SC_S_IDLE;
    }
    if (!sc_gen0 && !sc_claim()) return;                                  /* refused: sc_gen0 is set, so it is not tried again in this generation */
    if (sc_b->h.state != SC_S_RUN) return;
    t0 = rdtsc32(); lim = pf_tsc_us * SC_SLICE_US;
    do sc_step(); while (sc_b->h.state == SC_S_RUN && rdtsc32() - t0 < lim);
    us = (rdtsc32() - t0) / (pf_tsc_us ? pf_tsc_us : 1u);
    sc_b->h.ticks++; sc_b->h.us_total += us;
    if (us > sc_b->h.us_max) sc_b->h.us_max = us;
}

#pragma GCC pop_options
#endif
