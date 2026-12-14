/* sv_scan.c - the save scanner (#857 = #772 S2; D-arch-252, D-arch-256..258). Only in a flavour whose C defines hold SAVES_FOLDER (dev now; release with the page, S4).
 * READ-ONLY: it lists and reads, it never opens a file for write, delete or rename (every open below is GENERIC_READ / LIST_DIRECTORY with FILE_OPEN: access 0x80100000 or
 * 0x00100001, disposition 1). It finds the Halo saves of every partition (E:, C:, F: .. N: = partitions 1, 2, 6 .. 14), checks the signature of each with the
 * game's own XCalculateSignature routines, counts the damaged ones, de-duplicates a folder seen under two drives and sums up per drive. The rules (names, sizes,
 * signature offsets, de-dup, summaries, the SaveMeta.xbx text) are src/sv_scan.h, run on the PC by tools/h7/sv_scan_test.go.
 *
 * WHEN: only in the main menu (map type 2, the ui.map injection done) and never while Halo copies a map to Z: (byte 0x2E2CE0). Called once per Present from
 * telem_net_tick (dev builds; the release call comes with S4's page). A slice is <= SVS_SLICE_US (8 ms): steps run until the slice is used. One step is one
 * folder listing (UDATA, TDATA) or one save folder (its listing, SaveMeta.xbx, the blam file, the first 16 bytes of savegame.bin: 1 + 3 file opens), so a
 * slow disk can overshoot by one step; the longest slice is in the header (us_max). Nothing is kept open between steps.
 * MEMORY: NO new memory outside the menu block (#772 section 6): the work and result block (struct svs_blk, 11,448 bytes) lies in the UNUSED TAIL of the 192 KB menu
 * scratch (g_ui_scratch), after g_ui_bump, and is refused when that tail is under 16 KB (SVS_S_REFUSED, svs_free says how much there was). The tail is only free
 * between two ui.map injections: ui_build counts g_ui_gen, and a scan whose generation is not the current one starts again in the new tail. The directory buffer is
 * fsx.c's fx_dbuf (2 KB, game thread only, nothing kept in it between calls).
 * SIGNATURE: the game's own routines, by their stock addresses: XCalculateSignatureBegin 0x15BA5 (stdcall flags -> handle, -1 failed), the update 0x15BE3 (handle, data,
 * length), the end 0x15BFD (handle, 20 byte output): flags 0 = no EEPROM / console key; the title's XboxSignatureKey is
 * used: the slot 0x1D6750 holds a POINTER to its 16 bytes and the begin routine always takes them as the HMAC key.
 * #833 patched the five stock COMPARES to always pass, so the stock verifiers cannot tell a good save from a bad one any more; the digest is computed here and
 * compared with the stored one (svs_sig_ok). [L] on Cerbios and stock until P3 on the console.
 * NO KEY (D-arch-298 / D-arch-314): our no-keys kernel exports those 16 bytes as zero, and a digest under a zero key proves nothing. Before every digest the 16 bytes
 * are compared with zero IN PLACE (never copied, stored, printed or hashed); a null slot or an all-zero key makes the record SVF_UNCHK = "not verifiable on this
 * kernel": it is listed (names, sizes, times, campaign) but counted apart from valid and damaged (svs_unv, drive count nunv). A keyless kernel can list saves, not verify them. */
 * PC: svs_ptr = the address of the block (0 = none), svs_state (SVS_S_*), svs_free; `xbx saves` reads and prints them (tools/xbx/cmd_saves.go); the layout is sv_scan.h.
 * Time per frame outside the menu: 0 (one compare). SIMD: rejected: cold code, a few file calls per slice. */
#ifdef SAVES_FOLDER
#include "sv_scan.h"
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")

#define SVS_SLICE_US   8000u                /* a slice of menu time stops starting steps after this (the design's 10 ms less one step's margin) */
#define SVS_NEED       0x4000u              /* the menu block tail must be at least this much (16 KB) */
#define SVS_SIGKEY     0x1D6750u            /* import slot of the kernel's XboxSignatureKey (ordinal 325): it holds a pointer to the 16 key bytes the begin routine uses as the HMAC key */

struct svs_blk {
    struct svs_hdr h;
    struct svs_drv d[SVS_NPART];
    struct svs_rec r[SVS_NREC];
    u8 buf[SVS_MAIN_SIZE];                  /* the blam file */
    u8 mbuf[192];                          /* SaveMeta.xbx */
};
_Static_assert(sizeof(struct svs_blk) <= SVS_NEED - 0x1000u, "the scanner block must fit the 16 KB the tail is checked for, with room for alignment");

u32 svs_ptr;                                /* the block (0 = none: not claimed or refused) */
u32 svs_state;                              /* SVS_S_*: same as the header's, kept apart so a refusal can be seen without a block */
u32 svs_free;                               /* free bytes of the menu block tail when the scan was started */
u32 svs_req;                                /* poke 1 = scan again (once done or refused) */
static struct svs_blk *svs_b;
static u32 svs_gen;                         /* g_ui_gen the block was claimed in (0 = none; the first injection makes g_ui_gen 1); a refused tail is not retried within one generation */
static char svs_pb[112];                    /* the path under construction */
static u32 svs_pn;                          /* its length */

/* \Device\Harddisk0\Partition<part>\<what>\4D530004 into svs_pb */
static void svs_base(u32 part, const char *what)
{
    u32 k = str_cat(svs_pb, 0, "\\Device\\Harddisk0\\Partition");
    if (part >= 10u) svs_pb[k++] = (char)('0' + part / 10u);
    svs_pb[k++] = (char)('0' + part % 10u);
    svs_pb[k++] = '\\';
    k = str_cat(svs_pb, k, what);
    svs_pn = str_cat(svs_pb, k, "\\4D530004");
}
/* ... then \<name> (12 chars) and \<leaf> */
static u32 svs_sub(const struct svs_rec *r, const char *leaf)
{
    u32 k = svs_pn, i;
    svs_pb[k++] = '\\';
    for (i = 0; i < SVS_NAMELEN; i++) svs_pb[k++] = r->name[i];
    svs_pb[k] = 0;
    if (leaf) { svs_pb[k++] = '\\'; k = str_cat(svs_pb, k, leaf); }
    return k;
}

struct svs_lctx { struct svs_drv *d; u32 other; };
static u32 svs_cb_list(const u8 *e, void *ctx)               /* UDATA\4D530004: the save folders into records, the rest counted */
{
    struct svs_lctx *c = (struct svs_lctx *)ctx; u32 nl = FXE_NLEN(e), i; const char *nm = FXE_NAME(e); struct svs_rec *r;
    if (!(FXE_ATTR(e) & 0x10u) || !svs_hex12(nm, nl)) { c->other++; return 0; }
    c->d->nfold++;
    if (svs_b->h.nrec >= SVS_NREC) { svs_b->h.nover++; return 0; }
    r = &svs_b->r[svs_b->h.nrec++];
    r->drv = c->d->letter;
    for (i = 0; i < SVS_NAMELEN; i++) r->name[i] = nm[i];
    r->flo = (u32)FXE_TIME(e); r->fhi = (u32)(FXE_TIME(e) >> 32);
    c->d->nrec++;
    return 0;
}
static u32 svs_cb_file(const u8 *e, void *ctx)               /* one save folder: the sizes and times of its files */
{
    unsigned long long t;
    if (FXE_ATTR(e) & 0x10u) return 0;
    t = FXE_TIME(e);
    svs_entry((struct svs_rec *)ctx, FXE_NAME(e), FXE_NLEN(e), FXE_SIZE(e), (u32)t, (u32)(t >> 32));
    return 0;
}
static u32 svs_cb_none(const u8 *e, void *ctx) { (void)e; (void)ctx; return 0; }   /* TDATA: only counted */
/* the file svs_pb (pn chars), opened for READ only (share read + write, so the game's own writer is never blocked): up to n bytes into p, the count read (0 = not there / error) */
static u32 svs_read(u32 pn, void *p, u32 n)
{
    void *h = 0; u32 got;
    if (fx_open(svs_pb, pn, &h, 0x80100000u, 1 /* FILE_OPEN */, 0x60, 0x80) < 0) return 0;
    got = fx_rd(h, p, n);
    fx_close(h);
    return got;
}
/* the title's signature key is usable: the slot holds a pointer and the 16 bytes behind it are not all zero. Read in place and only OR-ed together: no byte of the key is
 * copied, stored, printed or hashed here. */
static u32 svs_keyed(void)
{
    const volatile u32 *k = (const volatile u32 *)*(volatile u32 *)SVS_SIGKEY;
    if ((u32)k < 0x10000u) return 0;
    return svs_key_usable(k);
}
/* the 20 byte digest of the first n bytes of d, by the game's own routines; 0 = it could not be made or would prove nothing (no key) */
static u32 svs_digest(const u8 *d, u32 n, u8 *out)
{
    u32 h;
    if (!svs_keyed()) return 0;
    h = ((u32 (FX_KS *)(u32))0x15BA5u)(0);
    if (h == 0xFFFFFFFFu || !h) return 0;
    ((u32 (FX_KS *)(u32, const u8 *, u32))0x15BE3u)(h, d, n);
    ((u32 (FX_KS *)(u32, u8 *))0x15BFDu)(h, out);                           /* also frees the handle */
    return 1;
}

/* the menu block tail: claim the work block, or refuse. 1 = claimed */
static u32 svs_claim(void)
{
    u32 end = g_ui_scratch + UI_SCRATCH, p, z, zn;
    svs_b = 0; svs_ptr = 0; svs_free = 0; svs_gen = g_ui_gen;
    if (!g_ui_scratch || g_ui_bump < g_ui_scratch || g_ui_bump > end) { svs_state = SVS_S_REFUSED; return 0; }
    svs_free = end - g_ui_bump;
    p = (g_ui_bump + 31u) & ~31u;
    if (svs_free < SVS_NEED || p + sizeof(struct svs_blk) > end) { svs_state = SVS_S_REFUSED; return 0; }
    z = p; zn = sizeof(struct svs_blk);
    __asm__ volatile("rep stosb" : "+D"(z), "+c"(zn) : "a"(0) : "memory");                    /* (ui_inject.c's ui_zero is another module's) */
    svs_b = (struct svs_blk *)p; svs_ptr = p;
    svs_b->h.magic = SVS_MAGIC; svs_b->h.ver = SVS_VER; svs_b->h.state = SVS_S_RUN; svs_b->h.gen = g_ui_gen; svs_b->h.free_tail = svs_free;
    svs_state = SVS_S_RUN;
    return 1;
}

/* step: the folder listing of partition index i (UDATA records, then the TDATA count) */
static void svs_list(u32 i)
{
    struct svs_drv *d = &svs_b->d[i]; struct svs_lctx c; u32 n, part = svs_part(i);
    d->letter = (u8)svs_letter(part); d->part = (u8)part; d->tdata = SVS_TDATA_NONE; d->first = (u16)svs_b->h.nrec;
    c.d = d; c.other = 0;
    svs_base(part, "UDATA");
    n = fx_each(svs_pb, svs_pn, svs_cb_list, &c, 0xFFFFu);
    d->status = fx_last;
    if (n == 0xFFFFFFFFu) d->state = SVS_D_NONE;
    else { d->status = 0; d->other = (u16)c.other; d->state = SVS_D_LISTED; svs_b->h.cur = d->first; }
    svs_base(part, "TDATA");
    n = fx_each(svs_pb, svs_pn, svs_cb_none, 0, 0xFFFFu);
    if (n != 0xFFFFFFFFu) d->tdata = (u16)(n > 0xFFFEu ? 0xFFFEu : n);
}

/* step: one save folder: its listing, SaveMeta.xbx, the blam file and its signature, the first bytes of savegame.bin */
static void svs_do_rec(u32 k)
{
    struct svs_rec *r = &svs_b->r[k]; u32 n, pn; u8 g[SVS_SIG_LEN];
    pn = svs_sub(r, 0);
    n = fx_each(svs_pb, pn, svs_cb_file, r, 64u);
    if (n != 0xFFFFFFFFu) {
        svs_sized(r);
        if (r->flags & SVF_META) {
            pn = svs_sub(r, "SaveMeta.xbx");
            n = svs_read(pn, svs_b->mbuf, r->szmeta < sizeof svs_b->mbuf ? r->szmeta : (u32)sizeof svs_b->mbuf);
            if (n) svs_label(svs_b->mbuf, n, r->label, SVS_LABEL);
        }
        if (r->flags & SVF_MAIN) {
            pn = svs_sub(r, r->kind == SVS_K_PROFILE ? "blam.sav" : "blam.lst");
            if (svs_read(pn, svs_b->buf, SVS_MAIN_SIZE) == SVS_MAIN_SIZE) {
                if (!svs_digest(svs_b->buf, svs_signed(r), g)) r->flags |= SVF_UNCHK;
                else if (svs_sig_ok(r, svs_b->buf, g)) r->flags |= SVF_SIG;
            } else r->flags &= (u8)~SVF_MAIN;                          /* it vanished or could not be read: not a good file */
        }
        if (r->flags & SVF_BIN) {
            pn = svs_sub(r, "savegame.bin");
            n = svs_read(pn, svs_b->buf, 16u);
            if (n == 16u && svs_any(svs_b->buf, 16u)) r->flags |= SVF_BINDATA;
        }
    }
    r->flags |= SVF_DONE;
}

/* one step of the scan */
static void svs_step(void)
{
    struct svs_hdr *h = &svs_b->h; u32 i;
    h->steps++;
    if (h->drive >= SVS_NPART) {                                         /* all drives read: duplicates, then the sums */
        svs_dedup(svs_b->r, h->nrec);
        for (i = 0; i < SVS_NPART; i++) if (svs_b->d[i].state == SVS_D_LISTED) { svs_sum(&svs_b->d[i], svs_b->r); svs_b->d[i].state = SVS_D_DONE; }
        h->scans++; h->state = SVS_S_DONE; svs_state = SVS_S_DONE;
        return;
    }
    i = h->drive;
    if (svs_b->d[i].state == SVS_D_NEW) { svs_list(i); if (svs_b->d[i].state == SVS_D_NONE) h->drive++; return; }
    if (h->cur < (u32)svs_b->d[i].first + svs_b->d[i].nrec) { svs_do_rec(h->cur++); return; }
    h->drive++;
}

/* menu only: ui.map injected (status 1) or its array restored (6), map type 2 (main menu), and Halo's Z: copy not running */
static u32 svs_menu(void)
{
    return *(volatile u16 *)STK_MAP_TYPE == 2u && (g_ui_inject_status == 1u || g_ui_inject_status == 6u) && !*(volatile u8 *)0x2E2CE0;
}

/* once per Present (telem_net_tick); the work of one slice */
void svs_tick(void)
{
    u32 t0, lim, us;
    if (!svs_menu()) return;
    if (svs_gen && svs_gen != g_ui_gen) { svs_gen = 0; svs_b = 0; svs_ptr = 0; svs_state = SVS_S_IDLE; }   /* the menu block was rebuilt: what was in its tail is gone, start again */
    if (svs_state == SVS_S_DONE || svs_state == SVS_S_REFUSED) {
        if (!svs_req) return;
        svs_req = 0; svs_gen = 0; svs_b = 0; svs_ptr = 0; svs_state = SVS_S_IDLE;
    }
    if (!svs_gen && !svs_claim()) return;                                   /* refused: svs_gen is set, so it is not tried again in this generation */
    if (svs_b->h.state != SVS_S_RUN) return;
    t0 = rdtsc32(); lim = pf_tsc_us * SVS_SLICE_US;
    do svs_step(); while (svs_b->h.state == SVS_S_RUN && rdtsc32() - t0 < lim);
    us = (rdtsc32() - t0) / (pf_tsc_us ? pf_tsc_us : 1u);
    svs_b->h.ticks++; svs_b->h.us_total += us;
    if (us > svs_b->h.us_max) svs_b->h.us_max = us;
}

#pragma GCC pop_options
#endif
