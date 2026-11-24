/* new file kind: D:\aa\<map>.smm. P2b's checksum, 4 KB header, 32 KB slices, exact-size validation; the shared fx layer
 * supplies checked I/O + flush/rename. No runtime pointers. D: has a separate 6 MiB LRU budget and 4 MiB free floor; Z: is unchanged.
 * , builder 5 - a STREAMED file: header | the tables' payloads (the pool chunks verbatim, 4-aligned) | the directory (one 44 B
 * struct sem_dp per table: identity, counts, payload offset / bytes / checksum). The header names the directory (dir), the file size
 * (bytes) and the directory's checksum (sum).
 * , builder 9 - APPENDED commits, asynchronous table reads:
 *   file = 4 KB head (two 512 B header slots, struct sem_dh, at 0 and 512) | commits. A commit = the new tables' payloads, then one
 *   directory SEGMENT (struct sem_ds + 44 B struct sem_dp per table) chained to the previous segment. Its header goes into the slot the
 *   committed generation does not use (generation 1 at 0, 2 at 512, 3 at 0 ..), after a flush: the committed generation stays valid until the new header sector is
 *   written (the fs rule "the old file stays valid until a complete new one is in place", without a second file or a rename). Nothing a
 *   committed header names is ever overwritten; bytes after header.bytes are an unfinished commit and are written over by the next one.
 *  - sem_load (after the map start, as soon as Halo's precache and the BSP writer are idle) reads the two slots, takes the valid one of
 *    the higher generation and walks its segment chain (<= SEM_SEGS): every saved table becomes a part record in state 4 ("on disk");
 *    the newest entry of an id wins. Parts built before the load are merged: a built table adopts a matching entry as its disk copy.
 *  - sem_stream issues ONE asynchronous read of at most SEM_ABYTES for a table whose part is drawn (sem_find): the file is opened a
 *    second time with FILE_NO_INTERMEDIATE_BUFFERING and no FILE_SYNCHRONOUS_IO_* (as Halo opens its own cache files; a buffered
 *    "asynchronous" handle did its I/O inside the call on HW: 2.5 ms per 32 KB), the read covers
 *    whole sectors and lands in the slot's slice of sem_abuf. The part is in state 5 (in flight: not drawn) with its pool chunk
 *    allocated; sem_apoll (every frame) copies what completed into the chunk (which may have moved), issues the table's next read, and
 *    at the end checks the payload checksum and the structure (sem_verify) -> state 1. A failed read / check: state 0, rebuilt from the
 *    mesh. No read is issued while Halo's precache or the BSP writer runs, or once the frame's builds + streams passed 1000 us.
 *  - sem_evict returns a saved table's part to state 4: it streams back instead of rebuilding.
 *  - the writer (sem_wstep) appends the tables that are not in the file yet. One step = ONE synchronous call (a write of <= SEM_WCH
 *    bytes gathered in the staging buffer, or the directory scan, the flush, the header). a step NEVER runs in a gameplay
 *    frame (Hardware: , h67t: one step took 9.5 ms in a frame the governor's window called slack - the commit's first step scans D:\aa,
 *    asks for the free space and creates / opens the file, none of which can be issued asynchronously): only while the game is paused
 *    or in the SEM_GRACE frames after a map start (where the owner accepts a stutter); never with a table read in flight. A commit
 *    that is under way waits for the next such frame (its tables stay as they are: sem_wpart is not evicted, a rebuild abandons it).
 *    Telem: the poke seam_wmode 1 enables slack-frame commits for A/B (SEM_WSLACK us of gov_slack_us, little build work). A commit starts when unsaved tables exist and SEM_WGAP frames passed since the last one (SEM_WURG after an
 *    unsaved table was evicted). A map change or a rebuild of the table being written abandons it (no file call: nothing committed
 *    changed). Every SEM_SEGS-th commit writes the whole directory as one segment (the chain starts again). */
#include "helpers.h"
#define SEM_KIND 0x4D4D53u
#define SEM_BUILDER 11u                       /* 11 = the convex / concave split (no concave plain edges, SEM_E_CCV, skinned batches interior-last); 10 = rigid tables carry clusters (struct sem_c; the entry's kind word: kind | clusters << 8), faces / edges in cluster order; 9 = two header slots + appended commits (segments); 8 = the layout of 6 again (7, pp8t only, reverted); 6 = + the vertex copy at the end of every payload (sem_vp); 5 = streamed; 3 = ; 2 = */
#define SEM_WCH     0x2000u                   /* the writer: bytes per step */
#define SEM_SEGS    32u                       /* directory segments in a chain */
#define SEM_WGAP    300u                      /* frames between commits */
#define SEM_WURG    30u                       /* ... once an unsaved table was evicted */
#define SEM_WSLACK  3000u                     /* us of frame slack (gov_slack_us) a writer step needs unless the game is paused */
struct sem_dh { u32 magic, ver, kind, builder, mapsum, count, bytes, sum, hdrsum, dir, gen; };   /* count / sum / dir: the newest segment's entries, checksum, offset; bytes: the committed length */
struct sem_ds { u32 prev, prevn, prevsum, nseg; };   /* a segment's head: the older segment (offset, entries, checksum; 0 = none), the chain's length */
struct sem_dp { u32 id, hash, nv, ne, nfnn, kind, amap, emax, bytes, off, sum; };
typedef char sem_dp_size[(sizeof(struct sem_dp) == 44u) ? 1 : -1];
static const char sem_dir[] = "\\??\\D:\\aa";
/* the writer: ph 0 payloads / 1 directory / 2 flush / 3 header; off = bytes of part p gathered, psum their checksum, pos the file
 * position, dir / n / sum the segment being written (offset, entries, checksum), full = it holds every saved table, bad = the table
 * being written changed */
static struct { u32 on, epoch, off, sum, pos, n, ph, psum, bad, full, dir; struct sem_part *p; char leaf[FZ_LEAF]; } sem_w;
static struct { u32 gen, bytes, dir, n, sum, nseg; } sem_c;   /* the committed generation of this map's file (0 = none) */
static u32 sem_diskoff, sem_clock, sem_wfr;
#ifdef TELEM
u32 seam_wmode;                               /* (telem poke): 1 = writer steps in slack gameplay frames too (067's rule), for an A/B */
#define SEM_WPLAY (seam_wmode == 1u && gov_slack_us >= SEM_WSLACK && sem_buildus < 250u)
#else
#define SEM_WPLAY 0
#endif
static void *sem_rh, *sem_ah; static u32 sem_rhe;   /* the file, open for the load and the writer (synchronous) / for table reads (asynchronous, unbuffered); one
                                               * of another map generation is closed at the next use: sem_reset makes no file call */
static struct sem_part *sem_wpart(void) { return sem_w.on && !sem_w.ph ? sem_w.p : 0; }
static void sem_wbad(const struct sem_part *p) { if (sem_w.on && !sem_w.ph && sem_w.p == p && sem_w.off) sem_w.bad = 1; }
static struct { u32 hash, age; } sem_lru[FZ_NTAB]; /* 512 B, eviction order only */
SE_NI u32 sem_age(const char *leaf, u32 touch)
{
    u32 i, old = 0, key = fx_crc((const u8 *)leaf, fx_len(leaf));
    for (i = 0; i < FZ_NTAB; i++) {
        if (sem_lru[i].age && sem_lru[i].hash == key) { if (touch) sem_lru[i].age = ++sem_clock; return sem_lru[i].age; }
        if (sem_lru[i].age < sem_lru[old].age) old = i;
    }
    if (touch) { sem_lru[old].hash = key; sem_lru[old].age = ++sem_clock; return sem_clock; }
    return 0;
}
SE_NI u32 sem_path(const char *leaf)
{
    u32 k = str_cat(fx_pb, 0, sem_dir); fx_pb[k++] = '\\'; return str_cat(fx_pb, k, leaf);
}
SE_NI void sem_name(char *leaf)
{
    u32 i;
    for (i = 0; i < 30u && SE_MAPNAME[i]; i++) {
        char c = SE_MAPNAME[i]; leaf[i] = ((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9')) ? c : '_';
    }
    str_cat(leaf, i, ".smm");
}
/* Scan only our model kind; leave legacy BSP caches, foreign names and folders
 * untouched. Refuse incomplete enumeration rather than undercount a budget. */
struct sem_scan { u32 oldsize, n, age; unsigned long long bytes, stamp; char oldest[FZ_LEAF]; const char *keep; };
SE_NI u32 sem_scan_cb(const u8 *e, void *ctx)
{
    struct sem_scan *c = ctx; u32 n = FXE_NLEN(e), age; char leaf[FZ_LEAF];
    if ((FXE_ATTR(e) & 0x10u) || n >= FZ_LEAF || !fz_sfx(FXE_NAME(e), n, ".smm")) return 0;
    memcpy(leaf, FXE_NAME(e), n); leaf[n] = 0;
    c->bytes += FXE_SIZE(e);
    c->n++; age = sem_age(leaf, 0);
    if (fx_ieq(leaf, c->keep)) c->oldsize = FXE_SIZE(e);
    else if (!c->oldest[0] || age < c->age || (age == c->age && FXE_TIME(e) < c->stamp)) { c->age = age; c->stamp = FXE_TIME(e); memcpy(c->oldest, leaf, n + 1u); }
    return 0;
}
/* room for this map's file growing by grow to bytes: the D:\\aa budget (other maps' files leave, oldest first) and the free-space floor */
SE_NI u32 sem_wbegin(const char *leaf, u32 bytes, u32 grow)
{
    struct sem_scan sc; void *h; u32 i, k, ok; unsigned long long avail;
    if (bytes > FZ_BUDGET) return 0;
    if (fx_open(sem_dir, sizeof(sem_dir) - 1u, &h, 0x00100001u, 3, 0x21, 0x10) < 0) return 0;
    fx_close(h);
    for (i = 0; i < FZ_NTAB; i++) {
        memset(&sc, 0, sizeof sc); sc.keep = leaf;
        if (fx_each(sem_dir, sizeof(sem_dir) - 1u, sem_scan_cb, &sc, 512u) >= 512u) return 0;
        if (sc.n < FZ_NTAB && sc.bytes <= FZ_BUDGET && sc.bytes - sc.oldsize + bytes <= FZ_BUDGET) break;
        if (!sc.oldest[0]) return 0;
        k = sem_path(sc.oldest); if (fx_rm(fx_pb, k, 0)) return 0;
    }
    if (i == FZ_NTAB || fx_open("\\??\\D:\\", 7u, &h, 0x00100001u, 1, 0x21, 0x10) < 0) return 0;
    ok = fx_avail(h, &avail); fx_close(h);
    return ok && avail >= (unsigned long long)grow + FZ_FLOOR;
}
SE_NI void sem_rclose(void) { if (sem_rh) fx_close(sem_rh); if (sem_ah) fx_close(sem_ah); sem_rh = sem_ah = 0; }
SE_NI void sem_wend(u32 ok)
{
    struct sem_part *p;
    if (ok) {
        sem_c.gen++; sem_c.bytes = sem_w.pos; sem_c.dir = sem_w.dir; sem_c.n = sem_w.n; sem_c.sum = sem_w.sum; sem_c.nseg = sem_w.full ? 1u : sem_c.nseg + 1u;
        sem_age(sem_w.leaf, 1); seam_rst[SR_WRITE]++; sem_wurg = 0;
    } else { seam_rst[SR_WFAIL]++; if (sem_w.bad && sem_w.epoch == sem_epoch) sem_dirty = 1; }   /* (an I/O failure is not retried until the next build) */
    if (sem_w.epoch == sem_epoch) for (p = sem_all; p; p = p->all) if (p->wq) {   /* the appended payloads; a table evicted unsaved meanwhile is on disk now */
        if (ok && p->wq == 1u) { p->disk = p->ndisk; if (!p->state) p->state = 4; }
        p->wq = 0;
    }
    sem_wfr = occ_frame_no; memset(&sem_w, 0, sizeof sem_w);
}
SE_NI u32 sem_hash(const struct sem_rec *r, u32 *out)
{
    u32 nv = *(const u32 *)(r->part + 0x58), ni = *(const u32 *)(r->part + 0x48), prim = *(const u16 *)(r->part + 0x44);
    u32 ib = *(const u32 *)(r->part + 0x50), ix, n, sum;
    if (!nv || nv > SE_MAXV || !ni || ni > 20000u || prim > 1u || !se_readable(ib, 8u)) return 0;
    ix = *(const u32 *)(ib + 4u); n = (prim ? ni + 2u : ni * 3u) * 2u;
    if (!se_readable(ix, n) || r->data + nv * 32u > 0x8000000u || !se_readable(r->data | 0x80000000u, nv * 32u)) return 0;
    sum = se_sum(0, (const u32 *)(r->data | 0x80000000u), nv * 32u);
    sum = se_sum(sum, (const u32 *)ix, n & ~3u);
    if (n & 2u) sum = (sum << 5 | sum >> 27) ^ *(const u16 *)(ix + (n & ~3u));
    *out = sum ^ nv ^ (ni << 16u) ^ prim; return 1;
}
/* a part's payload bytes (0: an empty table) */
SE_NI u32 sem_pb(const struct sem_part *p) { return p->ne ? sem_pbytes(p->kind, p->nn, p->nf, p->ne, p->nv, p->kind ? 0u : SEM_NCL(p)) : 0u; }
/* the structure check of a table that came from a file (counts in the record, the payload at p->tab): every index a selection follows
 * is in range, every float sane. 1 = usable. */
SE_NI u32 sem_verify(const struct sem_part *p)
{
    u32 i, k, nn = p->nn, nf = p->nf, ne = p->ne, nv = p->nv; const u16 *er; const struct sem_f *F; const struct sem_e *e;
    if (p->kind > 1u || !nv || nv > SE_MAXV || ne > SE_MAXE || nf > SEM_MAXF || !(p->emax >= 0.0f && p->emax < 1e9f)) return 0;
    if (!ne) return !nn && !nf && !p->tab;                             /* an empty table: no payload */
    if (!p->tab || !nn || !nf || nn > (p->kind ? SEMS_MAXB : 64u)) return 0;
    er = sem_er(p); F = sem_fa(p); e = sem_ea(p);
    if (er[0] || er[nn] != ne) return 0;
    for (k = 0; k < nn; k++) if (er[k] > er[k + 1u] || (p->kind && er[k] == er[k + 1u])) return 0;
    for (i = 0; i < nf; i++) {
        float q = (float)F[i].n[0] * F[i].n[0] + (float)F[i].n[1] * F[i].n[1] + (float)F[i].n[2] * F[i].n[2];
        if (!(q > 1.05e9f && q < 1.10e9f) || !(F[i].d > -1e8f && F[i].d < 1e8f) || F[i].dom >= 64u || (F[i].fl & ~SEM_F_DEF)) return 0;   /* |n| = 32767 +- 1.5% */
    }
    for (i = 0; i < ne; i++) if ((e[i].ab & 65535u) >= nv || (e[i].ab >> 16) >= nv || SEM_E_F1(e[i].fw) >= nf || SEM_E_F2(e[i].fw) >= nf) return 0;
    if (!p->kind) {
        const u16 *fr = sem_fr(p); const float *sp = sem_sp(p);
        if (fr[0] || fr[nn] != nf) return 0;
        for (k = 0; k < nn; k++) {
            if (fr[k] > fr[k + 1u]) return 0;
            for (i = fr[k]; i < fr[k + 1u]; i++) if (F[i].dom != k) return 0;
            for (i = er[k]; i < er[k + 1u]; i++)
                if (SEM_E_F1(e[i].fw) < fr[k] || SEM_E_F1(e[i].fw) >= fr[k + 1u] || SEM_E_F2(e[i].fw) < fr[k] || SEM_E_F2(e[i].fw) >= fr[k + 1u] || (e[i].fw & SEM_E_DEF)) return 0;
        }
        for (i = 0; i < 4u * nn; i++) if (!(sp[i] > -1e8f && sp[i] < 1e8f)) return 0;
        if (SEM_NCL(p)) {   /* the clusters tile every node's faces and edges; nc within ne */
            const u16 *cs = sem_cs(p); const struct sem_c *c = sem_ca(p); u32 a = 0, b = 0;
            for (k = 0; k < nn; k++) {
                for (i = cs[k]; i < cs[k + 1u] && i < SEM_NCL(p); i++) { if (c[i].nc > c[i].ne) return 0; a += c[i].nf; b += c[i].ne; }
                if (a != fr[k + 1u] || b != er[k + 1u]) return 0;
            }
            if (cs[nn] != SEM_NCL(p)) return 0;
        }
    } else {
        const u8 *bn = sem_bn(p); const u32 *op = sem_op(p);
        for (k = 0; k < nn; k++) {
            if (bn[4u * k] >= 64u) return 0;
            for (i = 1; i < 4u; i++) if (bn[4u * k + i] != 0xFFu && (bn[4u * k + i] >= 64u || bn[4u * k + i] <= bn[4u * k + i - 1u])) return 0;
        }
        for (i = 0; i < ne; i++) if ((op[i] & 65535u) >= nv || (!SEM_E_OPEN(e[i].fw) && (op[i] >> 16) >= nv)) return 0;
    }
    {   /* the vertex copy: finite positions as the builders accept them; skinned: skinning bytes Halo can draw */
        const u8 *v = sem_vp(p); u32 st = p->kind ? SEM_VSS : SEM_VSR, a, b; s32 w;
        for (i = 0; i < nv; i++, v += st) {
            const float *q = (const float *)v;
            for (k = 0; k < 3u; k++) if (!(q[k] > -1e5f && q[k] < 1e5f)) return 0;
            if (p->kind && !sems_vsk(v + 12, &a, &b, &w)) return 0;
        }
    }
    return 1;
}
SE_NI void *sem_ropen(u32 create)
{
    char leaf[FZ_LEAF]; u32 k;
    if (sem_rhe != sem_epoch) { if (sem_abusy()) return 0; sem_rclose(); }
    if (!sem_rh && !fx_corrupt) { sem_name(leaf); k = sem_path(leaf); fx_open(fx_pb, k, &sem_rh, 0xC0100000u, create ? 3u : 1u, 0x60, 0x80); sem_rhe = sem_epoch; }
    return sem_rh;
}
SE_NI u32 sem_aalloc(void)
{
    if (!sem_abuf && se_aused() + SEM_AQ * SEM_ABYTES <= se_budget()) { sem_abuf = se_kalloc(SEM_AQ * SEM_ABYTES, 4u); sem_charge(); }
    return sem_abuf;
}
SE_AI u32 sem_hok(const struct sem_dh *h)
{
    return h->magic == SE_MAGIC && h->ver == SE_VER && h->kind == SEM_KIND && h->builder == SEM_BUILDER && h->mapsum == SE_MAPSUM && h->gen &&
           h->bytes <= FZ_BUDGET && h->dir >= 4096u && h->count <= SEM_MAXPART && h->dir <= h->bytes && h->bytes - h->dir >= sizeof(struct sem_ds) + h->count * sizeof(struct sem_dp);
}
/* the header and the directory chain: every saved table becomes a part record in state 4 (an empty one: state 1) */
SE_NI void sem_load(void)
{
    struct sem_dh *h = 0, *g, hd; struct sem_ds ds; struct sem_dp *d; u32 i, n, k, sum, bad = 0, nomem = 0, at[2] = { 0, 0 }, dir, cnt, ssum, nseg = 0;
    char leaf[FZ_LEAF]; struct sem_part *p, *q, **pp;
    memset(&sem_c, 0, sizeof sem_c);
    if (sem_diskoff || (SE_FLAGS & 1u)) { seam_rst[SR_MISS]++; return; }
    if (!sem_ropen(0) || !sem_aalloc()) goto out;
    d = (struct sem_dp *)sem_abuf;
    bad = 1;
    if (!fx_io(sem_rh, 0, d, 1024u, at)) goto out;
    for (i = 0; i < 2u; i++) {
        g = (struct sem_dh *)(sem_abuf + 512u * i); sum = g->hdrsum; g->hdrsum = 0;
        if (sem_hok(g) && sum == se_sum(0, (const u32 *)g, 512u) && (!h || g->gen > h->gen)) h = g;
    }
    if (!h) goto out;
    hd = *h; dir = hd.dir; cnt = hd.count; ssum = hd.sum;
    while (dir) {
        if (++nseg > SEM_SEGS || dir < 4096u || cnt > SEM_MAXPART || dir > hd.bytes || hd.bytes - dir < sizeof ds + cnt * sizeof *d) goto out;
        at[0] = dir; if (!fx_io(sem_rh, 0, &ds, sizeof ds, at)) goto out;
        at[0] += sizeof ds; sum = se_sum(0, (const u32 *)&ds, sizeof ds);
        for (i = 0; i < cnt; i += n) {
            n = cnt - i; if (n > 704u) n = 704u;                       /* (30976 B of the 32 KB staging) */
            if (!fx_io(sem_rh, 0, d, n * sizeof *d, at)) goto out;
            at[0] += n * sizeof *d; sum = se_sum(sum, (const u32 *)d, n * sizeof *d);
            for (k = 0; k < n; k++) {
                const struct sem_dp *e = d + k;
                if (!e->nv || e->nv > SE_MAXV || (e->kind & 255u) > 1u || e->kind >> 8 > SEM_MAXF || ((e->kind & 255u) && e->kind >> 8) || (e->nfnn & 0xFFFFu) > SEM_MAXF || e->ne > SE_MAXE ||
                    e->bytes != (e->ne ? sem_pbytes(e->kind & 255u, e->nfnn >> 16, e->nfnn & 0xFFFFu, e->ne, e->nv, e->kind >> 8) : 0u) ||
                    (e->bytes && (e->off < 4096u || (e->off & 3u) || e->off > hd.bytes || e->bytes > hd.bytes - e->off))) goto out;
                for (q = sem_all; q; q = q->all) if (q->id == e->id) break;
                if (q && (q->disk || q->state > 1u)) continue;         /* a newer segment's entry (or a part with a bad format) */
                if (q && q->state) {                                    /* built before the load: the same table is its disk copy */
                    if (q->hash == e->hash && q->nv == e->nv && q->ne == e->ne && (q->nf | (u32)q->nn << 16) == e->nfnn && q->kind == (e->kind & 255u) && (q->kind || SEM_NCL(q) == e->kind >> 8) && q->amap == e->amap) {
                        q->disk = e->bytes ? e->off : 1u; q->dsum = e->sum;
                    }
                    continue;
                }
                if ((p = q)) {                                          /* seen, not built yet: unbound, so that its next draw checks the geometry (sem_find) */
                    if (sem_heads) for (pp = &sem_heads[(p->part >> 3u) & 255u]; *pp; pp = &(*pp)->next) if (*pp == p) { *pp = p->next; break; }
                    p->part = 0; p->next = 0;
                } else {
                    if (sem_count >= SEM_MAXPART || !(p = (struct sem_part *)sem_alloc(sizeof *p))) { nomem = 1; goto out; }
                    p->id = e->id; p->all = sem_all; sem_all = p; sem_count++;
                }
                p->hash = e->hash; p->nv = e->nv; p->ne = e->ne; p->nf = (u16)e->nfnn; p->nn = (u16)(e->nfnn >> 16);
                p->kind = (u8)e->kind; if (!p->kind) SEM_NCL(p) = e->kind >> 8; p->amap = e->amap; p->emax = se_f(e->emax); p->dsum = e->sum;
                p->disk = e->bytes ? e->off : 1u; p->state = e->bytes ? 4u : 1u;
            }
        }
        if (sum != ssum) goto out;
        dir = ds.prev; cnt = ds.prevn; ssum = ds.prevsum;
    }
    bad = 0; sem_c.gen = hd.gen; sem_c.bytes = hd.bytes; sem_c.dir = hd.dir; sem_c.n = hd.count; sem_c.sum = hd.sum; sem_c.nseg = nseg;
    sem_name(leaf); sem_age(leaf, 1); seam_rst[SR_HIT]++;
out:
    if (bad || !sem_c.gen) {
        seam_rst[SR_MISS]++;
        if (bad) {
            sem_rclose();
            if (!nomem) { seam_rst[SR_VERIFY]++; if (!fx_corrupt) { sem_name(leaf); k = sem_path(leaf); fx_rm(fx_pb, k, 0); } }
            /* An incomplete directory is never published to a recording draw. */
            if (sem_any()) sem_reset();
        }
    }
}
/* slot s: its table's next read is issued; data that is there is taken (into the pool chunk, wherever it is now) and the next read
 * issued, at most 4 reads per call. 1 = the table is resident now. A failed read / checksum / structure check makes the part state 0:
 * rebuilt from the mesh. */
SE_NI u32 sem_arun(struct sem_ar *s)
{
    struct sem_part *p = s->p; u32 n = sem_pb(p), at[2], pos, i; u8 *b = (u8 *)(sem_abuf + (u32)(s - sem_aq) * SEM_ABYTES);
    for (i = 0; ; i++) {
        if (s->st != 1u) {
#ifdef TELEM
            u32 t = se_tsc();
#endif
            if (i >= 4u) return 0;
            pos = p->disk + s->off; s->lead = pos & 511u; s->want = n - s->off;
            if (s->want > SEM_ABYTES - s->lead) s->want = SEM_ABYTES - s->lead;
            at[0] = pos - s->lead; at[1] = 0; s->st = 1;
            fx_aread(sem_ah, &s->io, b, (s->lead + s->want + 511u) & ~511u, at);
            SEM_T(seam_rst[SR_AISS]++; t = (se_tsc() - t) / (gov_tsc_us ? gov_tsc_us : 733u); if (t > seam_rst[SR_AIUS]) seam_rst[SR_AIUS] = t);
        }
        if (s->io.status == 0x103u) return 0;                               /* in flight */
        SEM_T(seam_rst[SR_ADONE]++);
        if ((s32)s->io.status < 0 || s->io.info < s->lead + s->want || p->state != 5u || !p->tab) break;
        sem_move32((u32 *)(p->tab + s->off), (const u32 *)(b + s->lead), s->want >> 2);
        s->sum = se_sum(s->sum, (const u32 *)(p->tab + s->off), s->want); s->off += s->want; s->st = 2;
        if (s->off < n) continue;
        if (s->sum != p->dsum || !sem_verify(p)) break;
        if (p->kind) sems_mask(p);
        p->state = 1; s->st = 0; s->p = 0; seam_rst[SR_SHIT]++; seam_rst[SR_SBYTES] += n;
        SEM_TMAX(SR_ALATF, occ_frame_no - s->fr); SEM_TMAX(SR_ALATUS, (se_tsc() - s->t0) / (gov_tsc_us ? gov_tsc_us : 733u));
        return 1;
    }
    s->st = 0; s->p = 0; sem_pfree(p); p->state = 0; p->had = 4; sem_dirty = 1; seam_rst[SR_SFAIL]++;
    return 0;
}
SE_NI void sem_aus(u32 t0)
{
    u32 us = (se_tsc() - t0) / (gov_tsc_us ? gov_tsc_us : 733u);
    sem_buildus += us; seam_rst[SR_SUS] += us;
    if (us > seam_rst[SR_SMAX]) seam_rst[SR_SMAX] = us;
}
/* every frame: the reads that completed; a slot whose part is gone (a map change) is free once its read is */
SE_NI void sem_apoll(void)
{
    u32 k, t0 = 0, n = 0; struct sem_ar *s;
    for (k = 0, s = sem_aq; k < SEM_AQ; k++, s++) {
        u32 fly = s->st == 1u && s->io.status == 0x103u;
        if (!s->st || fly) { n += fly; continue; }
        if (!s->p) { s->st = 0; continue; }
        if (s->st == 2u && (fz_busy() || se_w.h)) continue;
        if (!t0) t0 = se_tsc() | 1u;
        sem_arun(s); n += s->st == 1u;
    }
    if (t0) sem_aus(t0);
    SEM_T(seam_rst[SR_AINFL] = n; if (n > seam_rst[SR_AINMAX]) seam_rst[SR_AINMAX] = n);
}
/* the table of p (state 4): its first read is issued (state 5; 1 = resident already: the kernel had the data). A refusal by the
 * frame's budget, a full set of slots or the pool leaves it on disk (tried again later). */
SE_NI u32 sem_stream(struct sem_part *p)
{
    u32 k, j, t0 = se_tsc(); struct sem_ar *s; char leaf[FZ_LEAF]; void *rh;
    for (k = 0; k < SEM_AQ && sem_aq[k].st; k++) ;
    if (k == SEM_AQ || fz_busy() || se_w.h || sem_buildus >= sem_bcap()) { seam_rst[SR_SWAIT]++; return 0; }
    rh = sem_ropen(0);
    if (rh && !sem_ah) { sem_name(leaf); j = sem_path(leaf); fx_open(fx_pb, j, &sem_ah, 0x80100000u, 1, 0x48, 0x80); }   /* no FILE_SYNCHRONOUS_IO_*, FILE_NO_INTERMEDIATE_BUFFERING */
    if (!rh || !sem_ah || !sem_aalloc()) { sem_pfree(p); p->state = 0; p->had = 4; sem_dirty = 1; seam_rst[SR_SFAIL]++; return 0; }
    if (!sem_talloc(&p->tab, sem_pb(p))) { p->rfr = occ_frame_no + (sem_evlim ? 1u : SEM_RETRY); sem_evlim = 0; sem_aus(t0); return 0; }   /* (the pool: PFULL counted; later - next frame after the eviction cap; charged) */
    s = &sem_aq[k]; s->p = p; s->st = 2; s->off = 0; s->sum = 0; p->state = 5;
    SEM_T(s->fr = occ_frame_no; s->t0 = t0);
    k = sem_arun(s); sem_aus(t0);
    return k;
}
SE_NI void sem_wstep(void)
{
    struct sem_dh *h; struct sem_part *p; u8 *o = (u8 *)sem_abuf; u32 n, k, fill = 0, at[2] = { 0, 0 }, t0, quiet;
#ifdef TELEM
    u32 ph = !sem_w.on ? 0u : sem_w.ph == 2u ? 2u : sem_w.ph == 3u ? 3u : 1u;   /* (the step's kind: begin / write / flush / header) */
#endif
    if (fz_busy() || fx_corrupt || sem_diskoff || se_w.h) return;
    if (sem_w.on && (sem_w.epoch != sem_epoch || sem_w.bad)) { sem_wend(0); return; }
    if (!sem_w.on && (!sem_loaded || !sem_dirty || (SE_FLAGS & 2u) || occ_frame_no - sem_wfr < (sem_wurg ? SEM_WURG : SEM_WGAP))) return;
    quiet = sem_paused() || occ_frame_no - sem_gfr < SEM_GRACE;          /* a frame in which a stutter does not matter */
    DEV_SCOPE_IF(!quiet && SEM_WPLAY);       /* optional dev-only writer-in-game experiment */
    if (sem_abusy() || !(quiet || SEM_WPLAY)) { SEM_T(seam_rst[SR_WWAIT]++); return; }
    t0 = se_tsc();
    if (!sem_w.on) {
        sem_dirty = 0; n = 0; k = 0; sem_w.epoch = sem_epoch;
        sem_w.full = !sem_c.gen || sem_c.nseg >= SEM_SEGS;
        for (p = sem_all; p; p = p->all) {
            p->wq = p->state == 1u && !p->disk ? 1u : sem_w.full && p->disk ? 2u : 0u;
            if (p->wq == 1u) { n += sem_pb(p); k++; }
            fill += p->wq != 0u;
        }
        sem_w.pos = sem_c.gen ? sem_c.bytes : 4096u; n += sizeof(struct sem_ds) + fill * sizeof(struct sem_dp);
        sem_name(sem_w.leaf);
        if (!k) goto idle;
        if (sem_c.gen && sem_w.pos + n > FZ_BUDGET) {                    /* the appended file is full (superseded tables / segments are never reclaimed in
                                                                          * place): it is dropped and started again from the resident tables; the others rebuild */
            for (p = sem_all; p; p = p->all) { if (p->state == 4u) p->state = 0; p->disk = 0; p->wq = 0; }
            sem_rclose(); k = sem_path(sem_w.leaf); fx_rm(fx_pb, k, 0); memset(&sem_c, 0, sizeof sem_c); sem_dirty = 1; seam_rst[SR_WFAIL]++;
            goto done;
        }
        if (!sem_aalloc() || !sem_wbegin(sem_w.leaf, sem_w.pos + n, n) || !sem_ropen(1)) { sem_diskoff = 1; sem_wend(0); goto done; }
        sem_w.on = 1; sem_w.p = sem_all;
        if (!sem_c.gen) {                                                /* a new file: no header until the first commit is complete */
            se_zero32((u32 *)sem_abuf, 0x400u);
            if (!fx_io(sem_rh, 1, (void *)sem_abuf, 4096u, at)) sem_wend(0);
        }
        goto done;
    }
    if (sem_w.ph == 2u) { if (fx_flush(sem_rh)) sem_w.ph = 3; else sem_wend(0); goto done; }
    if (sem_w.ph == 3u) {
        h = (struct sem_dh *)o; se_zero32((u32 *)o, 128u);
        h->magic = SE_MAGIC; h->ver = SE_VER; h->kind = SEM_KIND; h->builder = SEM_BUILDER; h->mapsum = SE_MAPSUM;
        h->count = sem_w.n; h->bytes = sem_w.pos; h->sum = sem_w.sum; h->dir = sem_w.dir; h->gen = sem_c.gen + 1u; h->hdrsum = se_sum(0, (const u32 *)h, 512u);
        at[0] = (~h->gen & 1u) * 512u; sem_wend(fx_io(sem_rh, 1, h, 512u, at));
        goto done;
    }
    while (fill < SEM_WCH && sem_w.ph < 2u) {                            /* one write: payloads, then the segment (its head, the entries) */
        p = sem_w.p;
        if (!sem_w.ph) {
            struct sem_ds *ds = (struct sem_ds *)(o + fill);
            if (p) {
                if (p->wq == 1u && p->state != 1u) p->wq = 0;            /* (evicted before it was saved: rebuilt when drawn) */
                if (p->wq != 1u) { sem_w.p = p->all; continue; }
                k = sem_pb(p); n = k - sem_w.off; if (n > SEM_WCH - fill) n = SEM_WCH - fill;
                if (!sem_w.off) { p->ndisk = k ? sem_w.pos + fill : 1u; sem_w.psum = 0; }
                sem_move32((u32 *)(o + fill), (const u32 *)(p->tab + sem_w.off), n >> 2);
                sem_w.psum = se_sum(sem_w.psum, (const u32 *)(o + fill), n); sem_w.off += n; fill += n;
                if (sem_w.off == k) { p->dsum = sem_w.psum; sem_w.p = p->all; sem_w.off = 0; }
                continue;
            }
            sem_w.ph = 1; sem_w.p = sem_all; sem_w.dir = sem_w.pos + fill;
            ds->prev = sem_w.full ? 0u : sem_c.dir; ds->prevn = sem_w.full ? 0u : sem_c.n; ds->prevsum = sem_w.full ? 0u : sem_c.sum;
            ds->nseg = sem_w.full ? 1u : sem_c.nseg + 1u;
            sem_w.sum = se_sum(0, (const u32 *)ds, sizeof *ds); fill += sizeof *ds;
        } else if (!p) sem_w.ph = 2;
        else {
            if (p->wq) {
                struct sem_dp *d = (struct sem_dp *)(o + fill);
                d->id = p->id; d->hash = p->hash; d->nv = p->nv; d->ne = p->ne; d->nfnn = p->nf | (u32)p->nn << 16; d->kind = p->kind | (p->kind ? 0u : SEM_NCL(p) << 8); d->amap = p->amap;
                memcpy(&d->emax, &p->emax, 4u); d->bytes = sem_pb(p); d->off = p->wq == 1u ? p->ndisk : p->disk; d->sum = p->dsum;
                sem_w.sum = se_sum(sem_w.sum, (const u32 *)d, sizeof *d); fill += sizeof *d; sem_w.n++;
            }
            sem_w.p = p->all;
        }
    }
    at[0] = sem_w.pos; sem_w.pos += fill;
    if (fill && !fx_io(sem_rh, 1, o, fill, at)) sem_wend(0);
done:
    t0 = (se_tsc() - t0) / (gov_tsc_us ? gov_tsc_us : 733u); sem_buildus += t0;
    SEM_T(seam_rst[SR_WCH]++; if (t0 > seam_rst[SR_WUSMAX]) seam_rst[SR_WUSMAX] = t0);
    SEM_TMAX(SR_WUSB + ph, t0);                                          /* the max per kind of step, and the steps in gameplay frames */
    SEM_T(if (!quiet) { seam_rst[SR_WPLAY]++; if (t0 > seam_rst[SR_WPLAYUS]) seam_rst[SR_WPLAYUS] = t0; });
    return;
idle:
    for (p = sem_all; p; p = p->all) p->wq = 0;
}
