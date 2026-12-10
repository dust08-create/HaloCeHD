/* xs.c - #633 (parent #624 S8): the xl stream registry. #included by xl.c after xq.c (inside its general-regs-only region), TELEM builds only.
 *
 * A STREAM is a named source of fixed-size records the PC reads by cursor. Each one registers its name, record size and a field schema (name, offset, type, size), so the PC
 * decodes by what the console says and no layout is hard-coded in Go. The table is xs_tab below; the three kinds:
 *   XK_RING  records of the telem batch ring (telem.c tl_ring, 1040 B batches of 16 x 64 B records, mixed types), filtered by the type byte (record byte 0 = filt). Not a copy: the DPC
 *            reads the existing ring. The cursor is a batch sequence number (tl_bseq: a batch is complete when its slot is behind telem_ring_head). A reply carries the matching
 *            records of whole batches [cursor, cursor + maxb) up to what fits a datagram (21 x 64 B), and says where it stopped (next), where the ring ends (head) and how many
 *            batches fell off the ring before the cursor (lost).
 *   XK_SNAP  a fixed memory block copied as one record (the profiler's pf_us / pf_mean arrays, the boot guard's record). first = head = the Present counter, next = head + 1.
 *   XK_CTR   the counter table xs_ct: ONE LINE OF C PER COUNTER (`XC("name", variable)`, any 1 / 2 / 4 byte integer). The record is the values widened to u32, in table order;
 *            the schema's names come from the table, so the PC sees a new counter at once.
 * Ops (both bypass the reply cache: idempotent, answered afresh):
 *   19 sinfo  {u16 idx, u16 first field} -> {status, u16 idx, u16 nstreams, u16 recsz, u8 kind, u8 filt, char name[16], u16 nf, u16 first, u16 cnt, u16 0, cnt x {u16 off, u8 type, u8 size, u8 nlen, name}}
 *             status 0x90 = no such stream (the second word is the stream count). A long schema comes in pieces (the PC asks again from first + cnt).
 *   20 spull  {u16 idx, u16 maxb, u32 cursor} -> {status, u16 idx, u16 count, u32 first, u32 next, u32 head, u32 lost, u16 recsz, u8 kind, u8 0, u32 presents, count x record}
 *             first = the cursor of the first batch actually read (>= the asked one: it moves up when batches fell off), next = where to ask next.
 * The DPC runs on the one CPU: the game thread is never in the middle of a ring write while this runs, except one interrupted at its flush; the oldest batch of a full ring is
 * left out for that, and each batch's own header is checked against its number. A RING pull (not a counter or snapshot pull, #634 F2) marks the capture as seen by a client
 * (tl_client_seen_this_capture), so a capture stop does not also write the ring to D:\telemNNNN.bin.
 * Types of a field: 1 u8, 2 u16, 3 u32, 4 s32, 5 f32, 6 char text (size bytes, NUL padded); size > the type's width = an array of them. */
#define XT_U8   1
#define XT_U16  2
#define XT_U32  3
#define XT_S32  4
#define XT_F32  5
#define XT_STR  6
#define XK_SNAP 1
#define XK_RING 2
#define XK_CTR  3
#define XS_E_IDX 0x90u
#define XS_HDR  32u                               /* spull reply head */
#define XS_CAP  (XL_MAXP - XS_HDR)

struct xs_f { const char *n; u16 off; u8 type, size; };               /* off 0xFFFF = a row that has no store in this flavour (skipped) */
struct xs_s { const char *name; u16 recsz; u8 kind, filt; const volatile void *base; const struct xs_f *f; u16 nf; };
struct xs_c { const char *n; const volatile void *p; u8 sz; };

#define XF(st, m, t) { #m, (u16)__builtin_offsetof(struct st, m), t, (u8)sizeof(((struct st *)0)->m) }

/* ---- the counters: one line each ---- */
XLD u32 xs_pulls, xs_pcyc, xs_pmax;                    /* spull requests served, their DPC cycles (sum, wraps), the worst one */
XLD u32 xs_wn[2], xs_wsum[2], xs_wmax[2], xs_wlast;    /* telem_frame as a whole, by capture off / on: calls, cycles, worst; the last one */
XLD u32 xs_rn, xs_rsum, xs_rmax;                       /* the record writes alone (capture on): Presents, cycles, worst (a flush and the first allocation show here) */
#define XC(nm, v) { nm, &(v), (u8)sizeof(v) },
/* #634 F1: a u64 counter is two u32 rows, name_lo and name_hi (a single 4-byte read of a cycle sum wraps in ~3 s at 1.4 GHz); little endian: the low word is first */
#define XC64(nm, v) { nm "_lo", &(v), 4 }, { nm "_hi", (const volatile u8 *)&(v) + 4, 4 },
extern u32 pf_nbk, pf_nsite, lr_ntab;
static const struct xs_c xs_ct[] = {
    XC("presents", telem_presents) XC("frame_seq", tl_fseq)
    XC("telem.on", telem_on) XC("telem.on_last", telem_on_last) XC("ring.head", telem_ring_head) XC("ring.n", telem_ring_n) XC("ring.bseq", tl_bseq)
    XC("telem.tx_raw", telem_tx_raw) XC("telem.tx_drop", telem_tx_drop) XC("telem.batches", telem_stat[0]) XC("telem.errs", telem_stat[3])
    XC("xl.rx", xl_cnt[0]) XC("xl.tx", xl_cnt[1]) XC("xl.replays", xl_cnt[2]) XC("xl.badsum", xl_cnt[3]) XC("xl.badreq", xl_cnt[4]) XC("xl.txdrop", xl_cnt[5])
    XC("xl.arps", xl_cnt[6]) XC("xl.hellos", xl_cnt[7]) XC("xl.rx_bc", xl_cnt[8]) XC("xl.nosess", xl_cnt[9])
    XC("xw.jobs", xw_cnt[0]) XC("xw.put_blk", xw_cnt[1]) XC("xw.put_dup", xw_cnt[2]) XC("xw.put_ref", xw_cnt[3]) XC("xw.put_badlen", xw_cnt[4])
    XC("xw.get_blk", xw_cnt[5]) XC("xw.get_notrdy", xw_cnt[6]) XC("xw.get_txshort", xw_cnt[7]) XC("xw.syncs", xw_cnt[8]) XC("xw.get_req", xw_cnt[9])
    XC("xw.last_st", xw_cnt[10]) XC("xw.loops", xw_cnt[11]) XC("xw.fio", xw_fio)
    XC("xq.queued", xq_stat[0]) XC("xq.full", xq_stat[1]) XC("xq.dupid", xq_stat[2]) XC("xq.applied", xq_stat[3]) XC("xq.pads", xq_stat[4])
    XC("xq.shots", xq_stat[5]) XC("xq.scenes", xq_stat[6]) XC("xq.maps", xq_stat[7]) XC("xq.pokes", xq_stat[8]) XC("xq.flushes", xq_stat[9])
    XC("xq.idle_n", xq_cntidle) XC("xq.busy_n", xq_cntbusy) XC("xq.busy_max", xq_busymax) XC64("xq.idle_cyc", xq_cycidle) XC64("xq.busy_cyc", xq_cycbusy)
    XC("hg.beat", hg_beat) XC("hg.ints", hg_ints) XC("hg.fired", hg_fired) XC("hg.idle", hg_idle) XC("hg.limit", hg_limit) XC("hg.drop", hg_drop)
    XC("hg.tries", hg_tries) XC("hg.seq", hg_seq) XC("hg.stage", hg_stage) XC("hg.prev", hg_prev) XC("bg.on", bg_on) XC("bg.st", bg_st)
    XC("crash.relaunches", telem_relaunches) XC("crash.kbc_state", telem_kbc_state) XC("crash.kbc_n", telem_kbc_n) XC("crash.fatal_n", telem_fatal_n)
    XC("xs.pulls", xs_pulls) XC("xs.pull_cyc", xs_pcyc) XC("xs.pull_max", xs_pmax)
    XC("xs.wr_off_n", xs_wn[0]) XC("xs.wr_off_cyc", xs_wsum[0]) XC("xs.wr_off_max", xs_wmax[0])
    XC("xs.wr_on_n", xs_wn[1]) XC("xs.wr_on_cyc", xs_wsum[1]) XC("xs.wr_on_max", xs_wmax[1]) XC("xs.wr_last", xs_wlast)
    XC("xs.rec_n", xs_rn) XC("xs.rec_cyc", xs_rsum) XC("xs.rec_max", xs_rmax)
    XC("tsc_per_us", pf_tsc_us)
    XC("pf.nbk", pf_nbk) XC("pf.nsite", pf_nsite) XC("gov.ntab", lr_ntab)   /* the layout of the frame block and of lr_tab for the PC readers (the old allow rows of the dead check) */
};
#define XS_NCT ((u32)(sizeof xs_ct / sizeof xs_ct[0]))

/* ---- the record schemas (one line per field) ---- */
static const struct xs_f xs_f_frame[] = {
    XF(tl_frame, type, XT_U8), XF(tl_frame, flags, XT_U8), XF(tl_frame, late, XT_U8), XF(tl_frame, seq, XT_U32), XF(tl_frame, frame_us, XT_U32), XF(tl_frame, cpu_us, XT_U32),
    XF(tl_frame, gpu_wait_us, XT_U32), XF(tl_frame, gpu_us, XT_U32), XF(tl_frame, wait_us, XT_U32), XF(tl_frame, lim_us, XT_U32), XF(tl_frame, target_us, XT_U16),
    XF(tl_frame, lv, XT_U8), XF(tl_frame, allow, XT_U8), XF(tl_frame, met0, XT_U16), XF(tl_frame, met1, XT_U16), XF(tl_frame, cam, XT_F32)
};
static const struct xs_f xs_f_cpu[] = {
    XF(tl_cpu, type, XT_U8), XF(tl_cpu, pts, XT_U8), XF(tl_cpu, mode, XT_U8), XF(tl_cpu, slow8, XT_U8), XF(tl_cpu, seq, XT_U32), XF(tl_cpu, tick, XT_U32), XF(tl_cpu, busy_us, XT_U32),
    XF(tl_cpu, burn_us, XT_U32), XF(tl_cpu, l2, XT_U32), XF(tl_cpu, bo, XT_U32), XF(tl_cpu, memcyc, XT_U32), XF(tl_cpu, slow_pm, XT_U32), XF(tl_cpu, tsc_per_us, XT_U32),
    XF(tl_cpu, cost_us, XT_U32), XF(tl_cpu, map, XT_STR), XF(tl_cpu, fwd, XT_F32), XF(tl_cpu, fov, XT_F32)
};
static const struct xs_f xs_f_win[] = {
    XF(tl_win, type, XT_U8), XF(tl_win, bn, XT_U8), XF(tl_win, state, XT_U8), XF(tl_win, lever, XT_U8), XF(tl_win, seq, XT_U32), XF(tl_win, cpu_us, XT_U32), XF(tl_win, gpu_us, XT_U32),
    XF(tl_win, lim_us, XT_U32), XF(tl_win, target_us, XT_U32), XF(tl_win, se_us, XT_U32), XF(tl_win, base_us, XT_U32), XF(tl_win, lv, XT_U8), XF(tl_win, probe, XT_U8),
    XF(tl_win, under_s, XT_U8), XF(tl_win, policy, XT_U8), XF(tl_win, met, XT_U16), XF(tl_win, ph_lgt, XT_U16), XF(tl_win, ph_dec, XT_U16), XF(tl_win, ph_spl, XT_U16),
    XF(tl_win, ph_all, XT_U16), XF(tl_win, probes, XT_U16), XF(tl_win, kept, XT_U16), XF(tl_win, res_h, XT_U16), XF(tl_win, res_f, XT_U16), XF(tl_win, res_n, XT_U16)
};
static const struct xs_f xs_f_ph[] = { XF(tl_ph, type, XT_U8), XF(tl_ph, seq, XT_U32), XF(tl_ph, ph, XT_U16), XF(tl_ph, pad2, XT_U16) };
static const struct xs_f xs_f_ev[] = { XF(tl_ev, type, XT_U8), XF(tl_ev, ev, XT_U8), XF(tl_ev, a, XT_U8), XF(tl_ev, b, XT_U8), XF(tl_ev, seq, XT_U32), XF(tl_ev, v0, XT_U32), XF(tl_ev, v1, XT_U32), XF(tl_ev, text, XT_STR) };
static const struct xs_f xs_f_boot[] = {
    XF(bg_rec, magic, XT_U32), XF(bg_rec, state, XT_U32), XF(bg_rec, cur, XT_STR), XF(bg_rec, bad, XT_STR), XF(bg_rec, strikes, XT_U32), XF(bg_rec, stage, XT_U32),
    XF(bg_rec, prev, XT_U32), XF(bg_rec, seq, XT_U32)
};
/* the profiler quantities (src/pf_q.h): one field per row that has a store in this flavour, the offset is its index x 4 in pf_us / pf_mean */
#define XS_PFR(id, tier, kind, parent, lever) { #id, (u16)((PQ_##id < PQ_LIVE && PQ_##id) ? PQ_##id * 4u : 0xFFFFu), XT_U32, 4 },
static const struct xs_f xs_f_pf[] = { PF_Q_LIST(XS_PFR) };

static const struct xs_s xs_tab[] = {
    { "ctr",   0,                          XK_CTR,  0,         0,         0,           0 },
    { "pf",    (u16)(PQ_LIVE * 4u),        XK_SNAP, 0,         pf_us,     xs_f_pf,     (u16)(sizeof xs_f_pf / sizeof xs_f_pf[0]) },
    { "pfmean",(u16)(PQ_LIVE * 4u),        XK_SNAP, 0,         pf_mean,   xs_f_pf,     (u16)(sizeof xs_f_pf / sizeof xs_f_pf[0]) },
    { "frame", sizeof(struct tl_frame),    XK_RING, TLR_FRAME, 0,         xs_f_frame,  (u16)(sizeof xs_f_frame / sizeof xs_f_frame[0]) },
    { "cpu",   sizeof(struct tl_cpu),      XK_RING, TLR_CPU,   0,         xs_f_cpu,    (u16)(sizeof xs_f_cpu / sizeof xs_f_cpu[0]) },
    { "win",   sizeof(struct tl_win),      XK_RING, TLR_WIN,   0,         xs_f_win,    (u16)(sizeof xs_f_win / sizeof xs_f_win[0]) },
    { "phase", sizeof(struct tl_ph),       XK_RING, TLR_PH,    0,         xs_f_ph,     (u16)(sizeof xs_f_ph / sizeof xs_f_ph[0]) },
    { "event", sizeof(struct tl_ev),       XK_RING, TLR_EV,    0,         xs_f_ev,     (u16)(sizeof xs_f_ev / sizeof xs_f_ev[0]) },
    { "boot",  sizeof(struct bg_rec),      XK_SNAP, 0,         &bg_r,     xs_f_boot,   (u16)(sizeof xs_f_boot / sizeof xs_f_boot[0]) },
};
#define XS_N ((u32)(sizeof xs_tab / sizeof xs_tab[0]))

XLF static u32 xs_len(const char *s) { const char *e = s; while (*e) e++; return (u32)(e - s); }   /* (fsx.c fx_len is static in the release code; the DPC keeps its own copy) */
XLF static u32 xs_recsz(const struct xs_s *s) { return s->kind == XK_CTR ? XS_NCT * 4u : s->recsz; }
XLF static u32 xs_nf(const struct xs_s *s)
{
    u32 k, n = 0;
    if (s->kind == XK_CTR) return XS_NCT;
    for (k = 0; k < s->nf; k++) if (s->f[k].off != 0xFFFFu) n++;
    return n;
}
/* the k-th field that has a store (k < xs_nf) */
XLF static void xs_fld(const struct xs_s *s, u32 k, struct xs_f *o)
{
    u32 i;
    if (s->kind == XK_CTR) { o->n = xs_ct[k].n; o->off = (u16)(k * 4u); o->type = XT_U32; o->size = 4; return; }
    for (i = 0; i < s->nf; i++) if (s->f[i].off != 0xFFFFu) { if (!k--) { *o = s->f[i]; return; } }
}

XLF static u32 xl_op_sinfo(const u8 *q, u32 n, u8 *r)
{
    const struct xs_s *s; u32 idx, first, nf, k, o, i, len, cnt = 0; struct xs_f f = { 0, 0, 0, 0 };
    if (n < 4u) return *(u32 *)r = XL_E_BAD, 4u;
    idx = *(const u16 *)q; first = *(const u16 *)(q + 2);
    if (idx >= XS_N) { *(u32 *)r = XS_E_IDX; *(u32 *)(r + 4) = XS_N; return 8u; }
    s = &xs_tab[idx]; nf = xs_nf(s);
    *(u32 *)r = 0; *(u16 *)(r + 4) = (u16)idx; *(u16 *)(r + 6) = (u16)XS_N; *(u16 *)(r + 8) = (u16)xs_recsz(s); r[10] = s->kind; r[11] = s->filt;
    len = xs_len(s->name);
    for (i = 0; i < 16u; i++) r[12 + i] = i < len && i < 15u ? (u8)s->name[i] : 0;
    *(u16 *)(r + 28) = (u16)nf; *(u16 *)(r + 30) = (u16)first; *(u16 *)(r + 34) = 0;
    for (k = first, o = 36u; k < nf; k++) {
        xs_fld(s, k, &f); len = xs_len(f.n);
        if (len > 40u) len = 40u;
        if (o + 5u + len > XL_MAXP - 4u) break;
        *(u16 *)(r + o) = f.off; r[o + 2] = f.type; r[o + 3] = f.size; r[o + 4] = (u8)len;
        for (i = 0; i < len; i++) r[o + 5 + i] = (u8)f.n[i];
        o += 5u + len; cnt++;
    }
    *(u16 *)(r + 32) = (u16)cnt;
    return o;
}

/* the ring: matching records of whole batches [cursor, cursor + maxb) into d (cap bytes); returns the record count */
XLF static u32 xs_ring(const struct xs_s *s, u32 cursor, u32 maxb, u8 *d, u32 cap, u32 *first, u32 *next, u32 *head, u32 *lost)
{
    const struct tl_batch *ring = tl_ring; u32 h, n, avail, newest, oldest, b, cnt = 0, per = s->recsz, i;
    *lost = 0;
    /* #634 F4: the ring holds nothing (never allocated, or a capture restart emptied it: tl_bseq goes on counting across a restart): the cursor snaps to where the next
     * batch will be, and the batches the PC had not pulled before that are lost (a cursor ahead of tl_bseq = another boot: nothing is counted) */
    if (!ring) { if ((s32)(tl_bseq - cursor) > 0) *lost = tl_bseq - cursor; *first = *next = *head = tl_bseq; return 0; }
    h = telem_ring_head; n = telem_ring_n;
    __asm__ volatile("" ::: "memory");
    if (!n || h >= TL_RING) { if ((s32)(tl_bseq - cursor) > 0) *lost = tl_bseq - cursor; *first = *next = *head = tl_bseq; return 0; }
    newest = ring[(h + TL_RING - 1u) % TL_RING].bseq;
    avail = n >= TL_RING ? TL_RING - 1u : n;                                   /* a full ring: the oldest slot may be the one the game thread is writing */
    oldest = newest - (avail - 1u);
    *head = newest + 1u;
    if ((s32)(cursor - *head) > 0) cursor = *head;                              /* the PC is ahead (a new capture restarted the ring): nothing yet */
    else if ((s32)(cursor - oldest) < 0) { *lost = oldest - cursor; cursor = oldest; }
    *first = cursor;
    if (maxb > 64u) maxb = 64u;
    for (b = cursor; b != *head && b - cursor < maxb; b++) {
        const struct tl_batch *bt = &ring[(h + TL_RING - 1u - (newest - b)) % TL_RING];
        u32 m = 0, k;
        if (bt->bseq != b || bt->n > TL_RECN) break;                            /* not this batch (overwritten / torn): stop here, the PC asks again */
        for (k = 0; k < bt->n; k++) if (bt->rec[k][0] == s->filt) m++;
        if ((cnt + m) * per > cap) break;                                       /* a batch is never split: the next request starts at it */
        for (k = 0; k < bt->n; k++) if (bt->rec[k][0] == s->filt) { for (i = 0; i < per; i++) d[cnt * per + i] = bt->rec[k][i]; cnt++; }
    }
    *next = b;
    return cnt;
}

XLF static u32 xl_op_spull(const u8 *q, u32 n, u8 *r)
{
    const struct xs_s *s; u32 idx, maxb, cursor, cnt = 0, first, next, head, lost = 0, rs, t0 = rdtsc32(), dt, k;
    if (n < 8u) return *(u32 *)r = XL_E_BAD, 4u;
    idx = *(const u16 *)q; maxb = *(const u16 *)(q + 2); cursor = *(const u32 *)(q + 4);
    if (idx >= XS_N) { *(u32 *)r = XS_E_IDX; *(u32 *)(r + 4) = XS_N; return 8u; }
    s = &xs_tab[idx]; rs = xs_recsz(s);
    if (!rs || rs > XS_CAP) return *(u32 *)r = XL_E_BIG, 4u;
    if (s->kind == XK_RING) tl_client_seen_this_capture = 1;                   /* #634 F2: only a ring pull consumes the capture (a counter or snapshot pull does not) */
    first = next = head = telem_presents;
    if (s->kind == XK_RING) cnt = xs_ring(s, cursor, maxb ? maxb : 2u, r + XS_HDR, XS_CAP, &first, &next, &head, &lost);
    else {
        u8 *d = r + XS_HDR;
        if (s->kind == XK_CTR) {
            for (k = 0; k < XS_NCT; k++) {
                const struct xs_c *c = &xs_ct[k];
                *(u32 *)(d + k * 4u) = c->sz >= 4u ? *(const volatile u32 *)c->p : c->sz == 2u ? *(const volatile u16 *)c->p : *(const volatile u8 *)c->p;
            }
        } else xl_cpy(d, (const void *)s->base, rs);
        cnt = 1; next = head + 1u;
    }
    *(u32 *)r = 0; *(u16 *)(r + 4) = (u16)idx; *(u16 *)(r + 6) = (u16)cnt; *(u32 *)(r + 8) = first; *(u32 *)(r + 12) = next; *(u32 *)(r + 16) = head; *(u32 *)(r + 20) = lost;
    *(u16 *)(r + 24) = (u16)rs; r[26] = s->kind; r[27] = 0; *(u32 *)(r + 28) = telem_presents;
    dt = rdtsc32() - t0; xs_pulls++; xs_pcyc += dt; if (dt > xs_pmax) xs_pmax = dt;
    return XS_HDR + cnt * rs;
}
