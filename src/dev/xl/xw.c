/* xw.c - #629 (parent #624 S4): the xl worker thread and the bulk path. #included by xl.c (inside its general-regs-only region), TELEM builds only.
 *
 * Two halves:
 *  - the receive DPC (xl_handle -> xw_op_*): job submit / poll / end, the block server (get) and the block sink (put). No file call, no wait: it only
 *    moves bytes between the datagram and a 1 MB ring (XW_RB blocks of XW_BS) and sets an event.
 *  - the worker (xw_sys, one system thread, own handles, bounded waits): runs one job at a time from the slot xw->j: ls, rm, df, hash, copy, rename,
 *    mkdir, put (bundle stream in), get (bundle stream out). It never touches fx_* state (fx_dbuf / fx_pb, fx_busy: fx_busy means the GAME thread is in a
 *    mod file call, it matters to the file layer, so the worker counts its own calls in xw_fio), runs below normal priority, and it
 *    waits (a jobend ends the wait) while Halo's core save / load or precache runs (bytes 0x2E36B5 / 0x2E36B6 / 0x2E2CE0).
 *
 * Stream (put and get, one format, a single file is a bundle of one): {record}* END.  record = 16 B {u32 'XLBF', u32 size, u16 nlen, u16 flags, u32 0}
 * + name (nlen, NUL padded to 4) + data (size) + pad to 4 + u32 crc32 of the data.  END = 16 B {u32 'XLBE', u32 file count, 0, 0}.  The names are relative
 * to D:\ ('/' or '\'), no drive, no '..', no leading dot. Each file is written as <name>.tmp, its crc checked, flushed, renamed over <name>.
 *
 * Block b = stream bytes [b * XW_BS, +XW_BS) (the last block is short). Get: the worker fills the ring ahead of the PC's cumulative ack (a block is
 * generated only while b < ack + XW_RB); the DPC serves any block in [ack, prod) on request (op 10), so it keeps no per-request state; a block not yet
 * generated gets a "not ready" reply with the produced count. Put: op 12 blocks land at slot b % XW_RB when b is in [comm, comm + XW_RB); the DPC keeps
 * the contiguous prefix rxc; the worker consumes [comm, rxc), clears the slot bits THEN advances comm; op 13 returns the state, rxc, comm and a bitmap of
 * the 256 blocks from rxc (the gap report). Neither side stalls forever: 60 s without progress ends the job (the .tmp file is deleted).
 * Storage guard (D-proc-139, as shotfs.c): a put / copy needs free space >= XW_FLOOR (64 MiB) + the stream, and a folder over XW_ENTCAP (700) entries takes no new file. */
#define XW_BS        1280u                /* bytes per bulk block */
#define XW_RB        768u                 /* ring blocks: 983,040 B */
#define XW_RING      (XW_BS * XW_RB)
#define XW_CH        64u                  /* blocks per file call (80 KB) */
#define XW_FLOOR     0x04000000u          /* 64 MiB kept free (shotfs.c SS_FLOOR) */
#define XW_ENTCAP    700u                 /* entries per folder (shotfs.c SS_ENT_CAP) */
#define XW_STALL_MS  60000u
#define XW_E_BUSY    0x30u                /* DPC reply status: the job slot is in use */
#define XW_E_NOJOB   0x31u
#define XW_E_NOTRDY  0x32u
#define XW_E_NOWK    0x33u                /* no worker (memory or thread refused) */
#define XW_E_SPACE   0x40u                /* job results */
#define XW_E_FULL    0x41u
#define XW_E_NAME    0x42u
#define XW_E_CRC     0x43u
#define XW_E_STALL   0x44u
#define XW_E_CORE    0x45u
#define XW_E_PROT    0x46u
#define XW_E_STREAM  0x47u
#define XW_E_ABORT   0x48u
#define XW_E_READ    0x49u
#define XW_E_WRITE   0x4Au
#define XW_E_CMD     0x4Bu
#define XW_E_OLD     0xC0F0004Cu          /* (#631, a negative NTSTATUS-shaped value so every caller's r < 0 test takes it) a rename over an existing file failed after the old file was moved aside AND the move back failed: the old file is at <dst>.old (named in the job result) */
#define XW_MAGF      0x46424C58u          /* 'XLBF' */
#define XW_MAGE      0x45424C58u          /* 'XLBE' */
enum { XW_LS = 1, XW_RM, XW_DF, XW_HASH, XW_COPY, XW_RENAME, XW_PUT, XW_GET, XW_MKDIR, XW_FSTEST, XW_FATSUM };   /* (#780: 10 and 11, xf.c) */

typedef s32 (KS *xw_thr_t)(void **, u32, u32, u32, u32 *, void *, void *, u32, u32, void *);
typedef s32 (KS *xw_setev_t)(void *, s32, u32);
typedef void (KS *xw_evinit_t)(void *, u32, u32);
typedef s32 (KS *xw_wait_t)(void *, u32, u32, u8, s32 *);
typedef u8 (KS *xw_irql_t)(void);

struct xw_job {
    u32 id; volatile u32 state;           /* state: 0 free, 1 queued, 2 running, 3 done, 4 failed */
    u32 cmd, a0, a1, rn, st, v0, v1, rl, rdy, pad;
    u8 req[1200]; u8 res[1200];
};
struct xw {
    struct xw_job j;
    volatile u32 xjob, abort;             /* xjob: the id of the stream the DPC may serve / take (0 = none) */
    u32 total, nblk;
    volatile u32 rxc, comm, ack, prod;    /* put: rxc (DPC) / comm (worker); get: ack (DPC) / prod (worker) */
    u32 bits[XW_RB / 32u];
    u32 crct[256];
    u32 gsz[64]; void *gh[64];
    u8 dbuf[2048] __attribute__((aligned(8)));
    u8 ring[XW_RING];
};
XLD static struct xw *xw;
XLD u32 xw_up;                                /* 0 not tried, 1 thread running, 0xE000000n: 1 memory, 2 thread */
XLD u32 xw_cnt[12];                           /* jobs, put blocks, put dup, put refused, put bad length, get blocks, get not ready, get tx shortfall, syncs, get requests, last job status, worker loops */
XLD static u32 xw_ev[4] __attribute__((aligned(4)));
XLD static xw_setev_t xw_setev;
XLD static xw_wait_t xw_waitf;
XLD static u32 xw_nt;                         /* the last NTSTATUS the worker saw */
XLD u32 xw_tm[6];                             /* worker microseconds: put file open / folders / guard, put data writes, put flush, put rename, get data reads, (spare) */
XLD u32 xw_dbg[8];                           /* the last size query: status, end of file lo / hi, allocation (class 34), then the same for class 5 */
XLD static u32 xw_info;

/* ------------------------------------------------------------------------------------------------------------ DPC half */
#define XW_BIT(w, s)  ((w)->bits[(s) >> 5] >> ((s) & 31u) & 1u)
XLF static u32 xw_job_hdr(struct xw *w, u8 *r, u32 id)           /* the common head of a poll / sync reply */
{
    struct xw_job *j = &w->j;
    *(u32 *)r = 0; *(u32 *)(r + 4) = id; *(u32 *)(r + 8) = j->state; *(u32 *)(r + 12) = j->st; *(u32 *)(r + 16) = j->rdy;
    return 20;
}
XLF static u32 xw_op_job(const u8 *q, u32 n, u8 *r)
{
    struct xw *w = xw; struct xw_job *j; u32 cmd, id, i;
    if (!w || xw_up != 1u) return *(u32 *)r = XW_E_NOWK, 4u;
    if (n < 16u || n > 16u + sizeof j->req) return *(u32 *)r = XL_E_BAD, 4u;
    j = &w->j;
    cmd = *(const u16 *)q; id = *(const u32 *)(q + 4);
    if (!id || cmd < XW_LS || cmd > XW_FATSUM) return *(u32 *)r = XL_E_BAD, 4u;
    if (j->id == id && j->state) { xw_job_hdr(w, r, id); return 20; }          /* the same job again (a resend the reply cache no longer holds) */
    if (j->state == 1u || j->state == 2u) return *(u32 *)r = XW_E_BUSY, 4u;
    j->id = 0; w->abort = 0; w->xjob = 0;
    j->cmd = cmd; j->a0 = *(const u32 *)(q + 8); j->a1 = *(const u32 *)(q + 12); j->rn = n - 16u;
    j->st = j->v0 = j->v1 = j->rl = j->rdy = 0;
    xl_cpy(j->req, q + 16, j->rn);
    if (cmd == XW_PUT) {
        u32 total = j->a0;
        if (total < 16u || total > 0x7FFFF000u) return *(u32 *)r = XL_E_BAD, 4u;
        w->total = total; w->nblk = (total + XW_BS - 1u) / XW_BS; w->rxc = 0; w->comm = 0;
        for (i = 0; i < XW_RB / 32u; i++) w->bits[i] = 0;
        w->ack = w->prod = 0;
    } else if (cmd == XW_GET) {
        if (!j->a0 || j->a0 > 64u || !j->rn) return *(u32 *)r = XL_E_BAD, 4u;
        w->ack = w->prod = 0; w->rxc = w->comm = 0;
    }
    xw_cnt[0]++;
    j->id = id;
    if (cmd == XW_PUT) w->xjob = id;                                              /* blocks may arrive at once */
    __atomic_store_n(&j->state, 1u, __ATOMIC_RELEASE);
    xw_setev(xw_ev, 0, 0);
    xw_job_hdr(w, r, id);
    return 20;
}
XLF static u32 xw_op_poll(const u8 *q, u32 n, u8 *r)
{
    struct xw *w = xw; struct xw_job *j; u32 id, st, rl = 0;
    if (!w || xw_up != 1u) return *(u32 *)r = XW_E_NOWK, 4u;
    if (n < 4u) return *(u32 *)r = XL_E_BAD, 4u;
    j = &w->j; id = *(const u32 *)q;
    if (j->id != id || !j->state) return *(u32 *)r = XW_E_NOJOB, 4u;
    st = j->state;
    xw_job_hdr(w, r, id);
    *(u32 *)(r + 20) = j->v0; *(u32 *)(r + 24) = j->v1;
    if (st >= 3u) { rl = j->rl; xl_cpy(r + 48, j->res, rl); }
    *(u32 *)(r + 28) = rl; *(u32 *)(r + 32) = w->rxc; *(u32 *)(r + 36) = w->comm; *(u32 *)(r + 40) = w->ack; *(u32 *)(r + 44) = w->prod;
    return 48u + rl;
}
XLF static u32 xw_op_jend(const u8 *q, u32 n, u8 *r)
{
    struct xw *w = xw; struct xw_job *j; u32 id;
    if (!w || xw_up != 1u) return *(u32 *)r = XW_E_NOWK, 4u;
    if (n < 4u) return *(u32 *)r = XL_E_BAD, 4u;
    j = &w->j; id = *(const u32 *)q;
    if (j->id != id || !j->state) return *(u32 *)r = XW_E_NOJOB, 4u;
    if (j->state >= 3u) j->state = 0;                                              /* a finished job: the slot is free */
    else { w->abort = 1; xw_setev(xw_ev, 0, 0); }                                  /* a running one ends itself (a .tmp file is deleted) */
    xw_job_hdr(w, r, id);
    return 20;
}
/* get: payload {u32 job, u32 first block, u16 count, u16 0, u32 ack}; the data goes out as op 11 datagrams {u32 job, u32 block, u32 tx shortfalls} + the block.
 * Nothing is sent back when every asked block went out; otherwise one reply (status 0x32) says how far the worker is. */
XLF static u32 xw_op_getreq(const u8 *q, u32 n, u8 *r, u32 session, u32 seq)
{
    struct xw *w = xw; u32 id, first, cnt, ackb, k, prod, b, len, short_ = 0, miss = 0; u8 hb[28];
    if (!w || xw_up != 1u) return *(u32 *)r = XW_E_NOWK, 4u;
    if (n < 16u) return *(u32 *)r = XL_E_BAD, 4u;
    id = *(const u32 *)q; first = *(const u32 *)(q + 4); cnt = *(const u16 *)(q + 8); ackb = *(const u32 *)(q + 12);
    xw_cnt[9]++;
    if (w->j.id != id || w->j.cmd != XW_GET || w->xjob != id || w->j.state != 2u) { xw_job_hdr(w, r, id); *(u32 *)r = XW_E_NOJOB; return 20; }
    if (ackb > w->ack && ackb <= w->nblk) {
        w->ack = ackb;
        if (w->prod + 48u >= ackb + XW_RB) xw_setev(xw_ev, 0, 0);               /* the ring was (nearly) full: the worker may go on */
    }
    if (cnt > 64u) cnt = 64u;
    prod = w->prod;
    *(u32 *)hb = XL_MAGIC; hb[4] = (u8)XL_VER; hb[5] = 11; *(u16 *)(hb + 6) = (u16)XL_F_REPLY; *(u32 *)(hb + 8) = session; *(u32 *)(hb + 12) = seq;
    *(u32 *)(hb + 16) = id;
    for (k = 0; k < cnt; k++) {
        b = first + k;
        if (b >= w->nblk) break;
        if (b < w->ack) continue;                                                   /* gone from the ring (the PC has it) */
        if (b >= prod) { miss = 1; break; }
        len = (b + 1u == w->nblk) ? w->total - b * XW_BS : XW_BS;
        *(u32 *)(hb + 20) = b; *(u32 *)(hb + 24) = xl_cnt[5];
        if (xl_frame(xl_pc_mac, hb, 28, 0x0800u, xl_pc_ip, xl_pc_port, 0, w->ring + (b % XW_RB) * XW_BS, len)) { short_ = 1; xw_cnt[7]++; break; }
        xw_cnt[5]++;
    }
    if (!miss && !short_) return 0;
    if (miss) xw_cnt[6]++;
    *(u32 *)r = XW_E_NOTRDY; *(u32 *)(r + 4) = id; *(u32 *)(r + 8) = w->prod; *(u32 *)(r + 12) = w->ack; *(u32 *)(r + 16) = xl_cnt[5]; *(u32 *)(r + 20) = short_;
    return 24;
}
/* put: payload {u32 job, u32 block} + the block. No reply. */
XLF static u32 xw_op_putdata(const u8 *q, u32 n)
{
    struct xw *w = xw; u32 id, blk, want, slot, comm;
    if (n < 8u) return 0;
    id = *(const u32 *)q; blk = *(const u32 *)(q + 4);
    if (!w || w->xjob != id || w->j.cmd != XW_PUT) { xw_cnt[3]++; return 0; }
    comm = w->comm;
    if (blk >= w->nblk || blk < comm || blk >= comm + XW_RB) { xw_cnt[blk < comm ? 2 : 3]++; return 0; }
    want = (blk + 1u == w->nblk) ? w->total - blk * XW_BS : XW_BS;
    if (n - 8u != want) { xw_cnt[4]++; return 0; }
    slot = blk % XW_RB;
    if (XW_BIT(w, slot)) { xw_cnt[2]++; return 0; }
    xl_cpy(w->ring + slot * XW_BS, q + 8, want);
    w->bits[slot >> 5] |= 1u << (slot & 31u);
    xw_cnt[1]++;
    if (blk == w->rxc) {
        u32 x = blk + 1u, lim = comm + XW_RB;
        if (lim > w->nblk) lim = w->nblk;
        while (x < lim && XW_BIT(w, x % XW_RB)) x++;
        w->rxc = x;
        if (x - w->comm >= 8u || x == w->nblk) xw_setev(xw_ev, 0, 0);
    }
    return 0;
}
/* put sync: payload {u32 job}; reply {0, job, state, st, rdy, rxc, comm, nblk, tx shortfalls, 32 B bitmap of the blocks rxc .. rxc+255} */
XLF static u32 xw_op_putsync(const u8 *q, u32 n, u8 *r)
{
    struct xw *w = xw; u32 id, i, x, lim;
    if (!w || xw_up != 1u) return *(u32 *)r = XW_E_NOWK, 4u;
    if (n < 4u) return *(u32 *)r = XL_E_BAD, 4u;
    id = *(const u32 *)q; xw_cnt[8]++;
    if (w->j.id != id || w->j.cmd != XW_PUT || !w->j.state) return *(u32 *)r = XW_E_NOJOB, 4u;
    xw_job_hdr(w, r, id);
    x = w->rxc; *(u32 *)(r + 20) = x; *(u32 *)(r + 24) = w->comm; *(u32 *)(r + 28) = w->nblk; *(u32 *)(r + 32) = xl_cnt[5];
    for (i = 0; i < 8u; i++) *(u32 *)(r + 36 + 4u * i) = 0;
    lim = w->comm + XW_RB; if (lim > w->nblk) lim = w->nblk;
    if (w->xjob == id) for (i = 0; i < 256u; i++) if (x + i < lim && XW_BIT(w, (x + i) % XW_RB)) r[36 + (i >> 3)] |= (u8)(1u << (i & 7u));
    return 68;
}

/* ------------------------------------------------------------------------------------------------------------ worker half */
XLD s32 xw_prio;                              /* KeSetPriorityThread's return: the previous priority (8 = normal) */
XLD u32 xw_fio;                             /* the worker's own "in a file call" count: NOT fx_busy (that one means the game thread is in a mod file call) */
XLF static void xw_busy(s32 d) { __atomic_fetch_add(&xw_fio, (u32)d, __ATOMIC_RELAXED); }
XLF static u32 xw_crc(u32 c, const u8 *p, u32 n)
{
    const u32 *t = xw->crct;
    while (n--) c = t[(c ^ *p++) & 255u] ^ (c >> 8);
    return c;
}
XLF static u32 xw_wait(u32 ms)                 /* 1 = the event, 0 = timed out */
{
    s32 to[2];
    to[0] = -(s32)(ms * 10000u); to[1] = -1;
    return xw_waitf(xw_ev, 0, 0, 0, to) == 0;
}
XLF static u32 xw_core(void) { return *(volatile u8 *)0x2E36B5 | *(volatile u8 *)0x2E36B6 | *(volatile u8 *)0x2E2CE0; }   /* core save / load / precache */
XLF static u32 xw_gate(void)                   /* wait (bounded) while Halo's own file work runs: 1 = clear */
{
    u32 t;
    for (t = 0; t < 3000u && xw_core() && !xw->abort; t++) xw_wait(10);                   /* a jobend (abort) ends the wait */
    return !xw_core() && !xw->abort;
}
XLF static u32 xw_gst(void) { return xw->abort ? XW_E_ABORT : XW_E_CORE; }               /* why xw_gate said no */
XLF static s32 xw_open(const char *p, u32 n, void **h, u32 access, u32 disp, u32 opts, u32 attr, u32 share)
{
    struct tl_astr nm; struct tl_oattr oa; struct tl_iosb io; s32 r;
    nm.len = (u16)n; nm.max = (u16)(n + 1u); nm.buf = (char *)p; oa.root = 0; oa.name = &nm; oa.attr = 0x40;
    *h = 0; io.status = 0; io.info = 0;
    xw_busy(1);
    r = ((k_create_t)kx_export(190))(h, access, &oa, &io, 0, attr, share, disp, opts);
    xw_busy(-1);
    xw_info = io.info; xw_nt = (u32)r;
    if (r < 0) *h = 0;
    return r;
}
XLF static void xw_close(void *h) { xw_busy(1); ((k_close_t)kx_export(187))(h); xw_busy(-1); }
XLF static s32 xw_setinfo(void *h, void *info, u32 len, u32 cls)
{
    struct tl_iosb io; s32 r;
    xw_busy(1); r = ((k_setinfo_t)kx_export(226))(h, &io, info, len, cls); xw_busy(-1);
    xw_nt = (u32)r; return r;
}
XLF static void xw_unlink(void *h) { u32 d = 1; xw_setinfo(h, &d, 1, 13); }
XLF static u32 xw_io(void *h, u32 wr, void *p, u32 n)       /* 1 = all n moved (sequential, the file position) */
{
    struct tl_iosb io; s32 r;
    io.status = 0; io.info = 0;
    xw_busy(1);
    r = wr ? ((k_write_t)kx_export(236))(h, 0, 0, 0, &io, p, n, 0) : ((k_read_t)kx_export(219))(h, 0, 0, 0, &io, p, n, 0);
    xw_busy(-1);
    xw_nt = (u32)r;
    return r >= 0 && io.info == n;
}
XLF static u32 xw_flush(void *h)
{
    struct tl_iosb io; s32 r;
    xw_busy(1); r = ((k_flush_t)kx_export(198))(h, &io); xw_busy(-1);
    xw_nt = (u32)r; return r >= 0;
}
XLF static u32 xw_size(void *h, u32 *lo)                    /* 1 and the size (< 4 GiB) */
{
    struct tl_iosb io; u32 info[16], i; s32 r;
    for (i = 0; i < 16u; i++) info[i] = 0;
    xw_busy(1); r = ((k_qinfo_t)kx_export(211))(h, &io, info, 56, 34); xw_busy(-1);          /* FileNetworkOpenInformation: 4 times (32), allocation (8), end of file (8), attributes */
    xw_nt = (u32)r; xw_dbg[0] = (u32)r; xw_dbg[1] = info[10]; xw_dbg[2] = info[11]; xw_dbg[3] = info[8];
    if (r >= 0 && !info[11]) { *lo = info[10]; return 1; }
    for (i = 0; i < 16u; i++) info[i] = 0;
    xw_busy(1); r = ((k_qinfo_t)kx_export(211))(h, &io, info, 24, 5); xw_busy(-1);           /* FileStandardInformation: allocation (8), end of file (8) */
    xw_nt = (u32)r; xw_dbg[4] = (u32)r; xw_dbg[5] = info[2]; xw_dbg[6] = info[3]; xw_dbg[7] = info[0];
    if (r < 0 || info[3]) return 0;
    *lo = info[2]; return 1;
}
XLF static s32 xw_rename_over(void *h, const char *dst, u32 n)       /* the open file h over the full path dst; a name collision: delete the target, rename again */
{
    struct { u32 repl; void *root; struct tl_astr name; } ri; s32 r, rr; void *hx, *hy; char ob[140];
    ri.repl = 1; ri.root = 0; ri.name.len = (u16)n; ri.name.max = (u16)(n + 1u); ri.name.buf = (char *)dst;
    r = xw_setinfo(h, &ri, 16, 10);
    if (r != (s32)0xC0000035 || n > 128u) return r;
    /* the kernel refuses to replace: the old file goes aside first (<dst>.old), the new one takes the name, and only then the old one is deleted. A boot file (dev.xbe) is
     * never without a copy: a failed second rename puts the old one back. */
    xl_cpy(ob, dst, n); xl_cpy(ob + n, ".old", 5);
    if (xw_open(ob, n + 4u, &hy, 0x00110000u, 1, 0x60, 0x80, 3) >= 0) { xw_unlink(hy); xw_close(hy); }       /* a stale <dst>.old from an earlier cut */
    if (xw_open(dst, n, &hx, 0x00110000u, 1, 0x60, 0x80, 3) < 0) { ri.repl = 0; return xw_setinfo(h, &ri, 16, 10); }
    ri.name.len = (u16)(n + 4u); ri.name.max = (u16)(n + 5u); ri.name.buf = ob; ri.repl = 0;
    rr = xw_setinfo(hx, &ri, 16, 10);                                                                         /* the old file -> <dst>.old */
    if (rr < 0) { xw_close(hx); return rr; }
    ri.name.len = (u16)n; ri.name.max = (u16)(n + 1u); ri.name.buf = (char *)dst; ri.repl = 0;
    r = xw_setinfo(h, &ri, 16, 10);                                                                           /* the new file -> dst */
    if (r < 0) {
        ri.name.len = (u16)n; ri.name.buf = (char *)dst; ri.repl = 0;
        if (xw_setinfo(hx, &ri, 16, 10) < 0) {                                                                /* back: the old file is dst again; if that fails the old file stays at <dst>.old: a distinct status, and the job result names it (#631) */
            xl_cpy(xw->j.res, ob, n + 4u); xw->j.rl = n + 4u; r = (s32)XW_E_OLD;
        }
    } else xw_unlink(hx);                                                                                  /* done: the old copy goes */
    xw_close(hx);
    return r;
}
XLF static u32 xw_qdir(void *h, u32 first)                   /* one directory call into xw->dbuf: bytes (0 = no more) */
{
    struct tl_iosb io; s32 r;
    io.status = 0; io.info = 0;
    xw_busy(1); r = ((k_qdir_t)kx_export(207))(h, 0, 0, 0, &io, xw->dbuf, sizeof xw->dbuf, 1, 0, first); xw_busy(-1);
    xw_nt = (u32)r;
    return r < 0 ? 0u : io.info;
}
XLF static u32 xw_free(unsigned long long *av, unsigned long long *tot)
{
    void *h; u32 i[6]; struct tl_iosb io; s32 r; u32 bpu;
    if (xw_open("\\??\\D:\\", 7, &h, 0x00100001u, 1, 0x21, 0x10, 3) < 0) return 0;
    io.status = 0; io.info = 0;
    xw_busy(1); r = ((k_qinfo_t)kx_export(218))(h, &io, i, 24, 3); xw_busy(-1);             /* FileFsSizeInformation: total (8), available (8), sectors / unit, bytes / sector */
    xw_close(h);
    if (r < 0) return 0;
    bpu = i[4] * i[5];
    if (!bpu) return 0;
    *tot = ((unsigned long long)i[1] << 32 | i[0]) * bpu;
    *av = ((unsigned long long)i[3] << 32 | i[2]) * bpu;
    return 1;
}
/* entries in folder p (n chars): the count, or 0xFFFFFFFF when it does not exist */
XLF static u32 xw_dircount(const char *p, u32 n)
{
    void *h; u32 first = 1, cnt = 0, got;
    if (xw_open(p, n, &h, 0x00100001u, 1, 0x21, 0x10, 3) < 0) return 0xFFFFFFFFu;
    for (;;) {
        const u8 *e = xw->dbuf;
        got = xw_qdir(h, first); first = 0;
        if (!got) break;
        for (;;) {
            u32 nl = *(const u32 *)(e + 60); const char *nm = (const char *)(e + 64);
            if (!(nl == 1u && nm[0] == '.') && !(nl == 2u && nm[0] == '.' && nm[1] == '.')) cnt++;
            if (!*(const u32 *)e) break;
            e += *(const u32 *)e;
        }
    }
    xw_close(h);
    return cnt;
}
/* a name (n bytes, relative to D:\, '/' = '\') -> the NT path in o (>= 128 B), its length; 0 = refused */
XLF static u32 xw_pathc(char *o, const u8 *nm, u32 n, u32 cap);
XLF static u32 xw_path(char *o, const u8 *nm, u32 n) { return xw_pathc(o, nm, n, 42u); }     /* read / delete / list: any FATX name (42) */
XLF static u32 xw_wpath(char *o, const u8 *nm, u32 n) { return xw_pathc(o, nm, n, 38u); }    /* a write destination (put, copy, rename target): 38 so the .tmp / .old suffix still fits (#631 review L4) */
XLF static u32 xw_pathc(char *o, const u8 *nm, u32 n, u32 cap)
{
    static const char pre[] = "\\??\\D:\\";
    u32 i, k = 7, comp = 0;
    if (!n || n > 110u) return 0;
    for (i = 0; i < 7u; i++) o[i] = pre[i];
    for (i = 0; i < n; i++) {
        u8 c = nm[i];
        if (c == '/') c = '\\';
        if (c < 0x20u || c > 0x7Eu || c == ':' || c == '*' || c == '?' || c == '"' || c == '<' || c == '>' || c == '|') return 0;
        if (c == '\\') { if (!comp || i + 1u == n) return 0; comp = 0; }
        else { if (++comp > cap) return 0; if (comp == 1u && c == '.') return 0; }                  /* no empty part, no leading dot ('.', '..', hidden); 38 so the .tmp / .old suffix still fits FATX's 42 (#631) */
        o[k++] = (char)c;
    }
    o[k] = 0;
    return k;
}
XLF static u32 xw_lc(u8 c) { return c >= 'A' && c <= 'Z' ? c | 0x20u : c; }
XLF static u32 xw_has(const u8 *a, u32 n, const char *b)     /* the first part of a (up to '\' or '/'), or all of it, equals b, case-insensitive; `whole` below */
{
    u32 i;
    for (i = 0; i < n && a[i] != '\\' && a[i] != '/'; i++) if (!b[i] || xw_lc(a[i]) != (u32)(u8)b[i]) return 0;
    return !b[i];
}
/* protected names (the boot chain, the game's folders): rm / rename source / write over them is refused. wr: the write of the PC's own deploy
 * files (dev.xbe, good.xbe, rescue.xbe, the ini, the boot flag) is allowed, the game's own files and folders are not. */
XLF static u32 xw_isdef(const u8 *nm, u32 n)                    /* exactly default.xbe in the game root (any case) */
{
    static const char d[] = "default.xbe"; u32 i;
    if (n != 11u) return 0;
    for (i = 0; i < 11u; i++) if (xw_lc(nm[i]) != (u32)(u8)d[i]) return 0;
    return 1;
}
/* wr: 0 = rm / rename source, 1 = write target (put, copy, mkdir), 2 = rename target (#793, D-proc-241: `xbx install` renames its checked staging file over default.xbe;
 * that one name is allowed here and only here, and never for a folder as the source (xw_rename passes mode 1 then): put, copy-to, rm, mkdir and a rename FROM default.xbe stay refused, as does every other default* name) */
XLF static u32 xw_prot(const u8 *nm, u32 n, u32 wr)
{
    if (wr == 2u && xw_isdef(nm, n)) return 0;
    static const char *const dirs[] = { "maps", "bink", "xdemos", "_resources", "default.xbe", "default.tbn", "fanart.jpg", "icon.png", 0 };
    static const char *const own[] = { "dev.xbe", "good.xbe", "rescue.xbe", "halo_hd.ini", "ini.old", "h720boot.flg", "crash.log", 0 };
    u32 i, root = 1;
    for (i = 0; i < n; i++) if (nm[i] == '\\' || nm[i] == '/') root = 0;
    for (i = 0; dirs[i]; i++) if (xw_has(nm, n, dirs[i])) return 1;
    if (n >= 7u && root) { static const char d[] = "default"; for (i = 0; i < 7u && xw_lc(nm[i]) == (u32)(u8)d[i]; i++) ; if (i == 7u) return 1; }
    if (!wr && root) for (i = 0; own[i]; i++) if (xw_has(nm, n, own[i])) return 1;
    return 0;
}
XLF static u32 xw_dirl(const char *p, u32 n)                   /* length of the folder part of the file path p (7 = D:\ itself) */
{
    u32 i, dl = 7;
    for (i = 8; i < n; i++) if (p[i] == '\\') dl = i;
    return dl;
}
XLF static u32 xw_eq(const char *a, const char *b, u32 n)
{
    u32 i;
    for (i = 0; i < n; i++) if (a[i] != b[i]) return 0;
    return 1;
}
static u32 xw_room(const char *p, u32 pl, u32 size, u32 spacetoo);
XLF static u32 xw_mkdirs(const char *p, u32 n)                 /* every folder up to p[0..n) (n = a folder path's length): 0 ok, else the status */
{
    u32 i, st; void *h; s32 r;
    for (i = 8; i <= n; i++) {
        if (i < n && p[i] != '\\') continue;
        if (xw_open(p, i, &h, 0x00100001u, 1 /* FILE_OPEN */, 0x21, 0x10, 3) >= 0) { xw_close(h); continue; }   /* there already */
        st = xw_room(p, i, 0, 1);                                                  /* a new folder is a new entry of its parent, and needs the space floor (D-proc-139) */
        if (st) return st;
        r = xw_open(p, i, &h, 0x00100001u, 3 /* FILE_OPEN_IF */, 0x21, 0x10, 3);
        if (r < 0) return (u32)r;
        xw_close(h);
    }
    return 0;
}

/* ---- jobs */
XLF static const u8 *xw_arg(struct xw_job *j, u32 k, u32 *n)   /* the k-th NUL-separated name of the request */
{
    u32 i = 0, s = 0;
    for (;;) {
        for (i = s; i < j->rn && j->req[i]; i++) ;
        if (!k--) { *n = i - s; return j->req + s; }
        if (i >= j->rn) { *n = 0; return j->req + j->rn; }
        s = i + 1u;
    }
}
XLF static u32 xw_ls(struct xw_job *j)
{
    char p[128]; u32 n, pl, skip = j->a0, idx = 0, cnt = 0, first = 1, o = 0, more = 0; const u8 *nm = xw_arg(j, 0, &n); void *h; s32 r;
    if (!n || (n == 1u && nm[0] == '.')) { xl_cpy(p, "\\??\\D:\\", 8); pl = 7; }
    else { pl = xw_path(p, nm, n); if (!pl) return XW_E_NAME; }
    r = xw_open(p, pl, &h, 0x00100001u, 1, 0x21, 0x10, 3);
    if (r < 0) return (u32)r;
    for (;;) {
        const u8 *e = xw->dbuf; u32 got = xw_qdir(h, first);
        first = 0;
        if (!got) break;
        for (;;) {
            u32 nl = *(const u32 *)(e + 60); const char *en = (const char *)(e + 64);
            if (!(nl == 1u && en[0] == '.') && !(nl == 2u && en[0] == '.' && en[1] == '.')) {
                if (idx++ >= skip) {
                    u32 need = 20u + ((nl + 3u) & ~3u);
                    if (o + need > sizeof j->res) { more = 1; goto out; }
                    *(u32 *)(j->res + o) = *(const u32 *)(e + 40); *(u32 *)(j->res + o + 4) = *(const u32 *)(e + 56);
                    *(u32 *)(j->res + o + 8) = *(const u32 *)(e + 24); *(u32 *)(j->res + o + 12) = *(const u32 *)(e + 28); *(u32 *)(j->res + o + 16) = nl;
                    xl_cpy(j->res + o + 20, en, nl);
                    while (nl & 3u) j->res[o + 20 + nl++] = 0;
                    o += need; cnt++;
                }
            }
            if (!*(const u32 *)e) break;
            e += *(const u32 *)e;
        }
    }
out:
    xw_close(h);
    j->rl = o; j->v0 = cnt; j->v1 = more;
    return 0;
}
XLF static u32 xw_rm(struct xw_job *j)
{
    char p[128]; u32 n, pl, isdir = j->a0 & 1u; const u8 *nm = xw_arg(j, 0, &n); void *h; s32 r;
    pl = xw_path(p, nm, n);
    if (!pl) return XW_E_NAME;
    if (xw_prot(nm, n, 0)) return XW_E_PROT;
    r = xw_open(p, pl, &h, 0x00110000u | (isdir ? 1u : 0u), 1, isdir ? 0x21u : 0x60u, isdir ? 0x10u : 0x80u, 3);
    if (r < 0) return (u32)r;
    r = xw_setinfo(h, &(u32){ 1 }, 1, 13);
    xw_close(h);
    return r < 0 ? (u32)r : 0u;
}
XLF static u32 xw_df(struct xw_job *j)
{
    unsigned long long av, tot;
    if (!xw_free(&av, &tot)) return XW_E_READ;
    j->v0 = (u32)av; j->v1 = (u32)(av >> 32);
    *(u32 *)j->res = (u32)tot; *(u32 *)(j->res + 4) = (u32)(tot >> 32); j->rl = 8;
    return 0;
}
XLF static u32 xw_hash(struct xw_job *j)
{
    char p[128]; u32 n, pl, c = 0xFFFFFFFFu, tot = 0, m; const u8 *nm = xw_arg(j, 0, &n); void *h; s32 r;
    pl = xw_path(p, nm, n);
    if (!pl) return XW_E_NAME;
    r = xw_open(p, pl, &h, 0x80100000u, 1, 0x60, 0x80, 3);
    if (r < 0) return (u32)r;
    for (;;) {
        struct tl_iosb io; s32 rr; io.status = 0; io.info = 0;
        if (!xw_gate()) { xw_close(h); return xw_gst(); }
        xw_busy(1); rr = ((k_read_t)kx_export(219))(h, 0, 0, 0, &io, xw->ring, 0x10000u, 0); xw_busy(-1);
        m = rr >= 0 ? io.info : 0u;
        if (rr == (s32)0xC0000011 || (rr >= 0 && !m)) break;
        if (rr < 0) { xw_close(h); return (u32)rr; }
        c = xw_crc(c, xw->ring, m); tot += m;
        if (xw->abort) { xw_close(h); return XW_E_ABORT; }
    }
    xw_close(h);
    j->v0 = ~c; j->v1 = tot;
    return 0;
}
/* guard for a new file of `size` bytes at the full path p: 0 ok */
XLF static u32 xw_room(const char *p, u32 pl, u32 size, u32 spacetoo)
{
    unsigned long long av, tot; u32 dl = xw_dirl(p, pl), c;
    if (spacetoo) {
        if (!xw_free(&av, &tot)) return XW_E_SPACE;
        if (av < (unsigned long long)XW_FLOOR + size) return XW_E_SPACE;
    }
    c = xw_dircount(p, dl);
    if (c != 0xFFFFFFFFu && c >= XW_ENTCAP) return XW_E_FULL;
    return 0;
}
XLF static u32 xw_copy(struct xw_job *j)
{
    char sp[128], dp[132]; u32 n1, n2, p1, p2, size, c = 0xFFFFFFFFu, moved = 0, st; const u8 *a = xw_arg(j, 0, &n1), *b = xw_arg(j, 1, &n2); void *hs, *hd; s32 r;
    p1 = xw_path(sp, a, n1); p2 = xw_wpath(dp, b, n2);
    if (!p1 || !p2) return XW_E_NAME;
    if (xw_prot(b, n2, 1)) return XW_E_PROT;
    r = xw_open(sp, p1, &hs, 0x80100000u, 1, 0x60, 0x80, 3);
    if (r < 0) return (u32)r;
    if (!xw_size(hs, &size)) { xw_close(hs); return XW_E_READ; }
    st = xw_room(dp, p2, size, 1);
    if (!st && xw_dirl(dp, p2) > 7u) st = xw_mkdirs(dp, xw_dirl(dp, p2));
    if (st) { xw_close(hs); return st; }
    xl_cpy(dp + p2, ".tmp", 5);
    r = xw_open(dp, p2 + 4u, &hd, 0x40110000u, 5, 0x60, 0x80, 0);
    if (r < 0) { xw_close(hs); return (u32)r; }
    while (moved < size && !st) {
        u32 m = size - moved > 0x10000u ? 0x10000u : size - moved;
        if (!xw_gate()) st = xw_gst();
        else if (xw->abort) st = XW_E_ABORT;
        else if (!xw_io(hs, 0, xw->ring, m)) st = XW_E_READ;
        else if (!xw_io(hd, 1, xw->ring, m)) st = XW_E_WRITE;
        else { c = xw_crc(c, xw->ring, m); moved += m; }
    }
    if (!st && !xw_flush(hd)) st = XW_E_WRITE;
    if (!st) { r = xw_rename_over(hd, dp, p2); if (r < 0) st = (u32)r; }
    if (st) xw_unlink(hd);
    xw_close(hd); xw_close(hs);
    j->v0 = ~c; j->v1 = moved;
    return st;
}
XLF static u32 xw_rename(struct xw_job *j)
{
    char sp[128], dp[128]; u32 n1, n2, p1, p2, isdir = j->a0 & 1u, st = 0; const u8 *a = xw_arg(j, 0, &n1), *b = xw_arg(j, 1, &n2); void *h; s32 r;
    p1 = xw_path(sp, a, n1); p2 = xw_wpath(dp, b, n2);
    if (!p1 || !p2) return XW_E_NAME;
    if (xw_prot(a, n1, 0) || xw_prot(b, n2, isdir ? 1u : 2u)) return XW_E_PROT;
    if (xw_dirl(dp, p2) > 7u) st = xw_mkdirs(dp, xw_dirl(dp, p2));                  /* (a parent folder that cannot be made shows as the rename error) */
    if (!st) st = xw_room(dp, p2, 0, 0);                                              /* the target's folder: the 700-entry cap only; a pure rename allocates nothing, so it is exempt from the 64 MiB floor (#631; a new parent folder still meets the floor in xw_mkdirs) */
    if (st) return st;
    r = xw_open(sp, p1, &h, 0x00110000u | (isdir ? 1u : 0u), 1, isdir ? 0x21u : 0x60u, isdir ? 0x10u : 0x80u, 3);
    if (r < 0) return (u32)r;
    r = xw_rename_over(h, dp, p2);
    xw_close(h);
    return r < 0 ? (u32)r : 0u;
}
XLF static u32 xw_mkdir(struct xw_job *j)
{
    char p[128]; u32 n, pl; const u8 *nm = xw_arg(j, 0, &n);
    pl = xw_path(p, nm, n);
    if (!pl) return XW_E_NAME;
    if (xw_prot(nm, n, 1)) return XW_E_PROT;
    return xw_mkdirs(p, pl);
}

/* ---- put: the stream parser */
struct xw_ps {
    u32 ph, need, got, size, crc, files, nlen, pad, fl, tl, dirl, dirc, expect, pos;      /* pos: stream bytes consumed so far */
    u8 *dst; void *h;
    u8 hd[16], nm[124], pd[4], cr[4];
    char fin[132], tmp[136], dir[132];
};
XLD static struct xw_ps xw_ps;
XLF static void xw_ps_set(struct xw_ps *s, u32 ph, u8 *dst, u32 need) { s->ph = ph; s->dst = dst; s->need = need; s->got = 0; }
XLF static u32 xw_ps_drop(struct xw_ps *s, u32 st)             /* a failed file: the .tmp goes */
{
    if (s->h) { xw_unlink(s->h); xw_close(s->h); s->h = 0; }
    return st;
}
XLF static u32 xw_ps_begin(struct xw_ps *s)                    /* the name is complete: guard, folders, the .tmp file open */
{
    u32 i, dl, c, same; s32 r;
    for (i = 0; i < s->nlen; i++) if (s->nm[i] == 0) return XW_E_NAME;
    s->fl = xw_wpath(s->fin, s->nm, s->nlen);
    if (!s->fl) return XW_E_NAME;
    if (xw_prot(s->nm, s->nlen, 1)) return XW_E_PROT;
    {   /* the header's size must fit in what is left of the stream (data, pad, crc, the END record) before anything is allocated for it */
        u32 rem = xw->total - s->pos, tail = ((4u - (s->size & 3u)) & 3u) + 4u + 16u;
        if (s->pos > xw->total || s->size > rem || tail > rem - s->size) return XW_E_STREAM;
    }
    if (s->size >= 0x4000u) {                                                            /* the space floor again for a big file (the job start checked the whole stream) */
        unsigned long long av, tot;
        if (!xw_free(&av, &tot) || av < (unsigned long long)XW_FLOOR + s->size) return XW_E_SPACE;
    }
    dl = xw_dirl(s->fin, s->fl);
    same = s->dirl == dl && s->dirc != 0xFFFFFFFFu && xw_eq(s->dir, s->fin, dl);
    if (!same && dl > 7u) { c = xw_mkdirs(s->fin, dl); if (c) return c; }
    if (same) {                                                                          /* the same folder as the last file of this stream: its count + 1 */
        if (s->dirc >= XW_ENTCAP) return XW_E_FULL;
        s->dirc++;
    } else {
        c = xw_dircount(s->fin, dl);
        if (c != 0xFFFFFFFFu && c >= XW_ENTCAP) return XW_E_FULL;
        s->dirl = dl; s->dirc = c == 0xFFFFFFFFu ? 1u : c + 1u; xl_cpy(s->dir, s->fin, dl);
    }
    xl_cpy(s->tmp, s->fin, s->fl); xl_cpy(s->tmp + s->fl, ".tmp", 5); s->tl = s->fl + 4u;
    r = xw_open(s->tmp, s->tl, &s->h, 0x40110000u, 5 /* FILE_OVERWRITE_IF */, 0x60, 0x80, 0);
    if (r < 0) return (u32)r;
    s->crc = 0xFFFFFFFFu;
    if (s->size >= 0x4000u) { u32 al[2]; al[0] = s->size; al[1] = 0; xw_setinfo(s->h, al, 8, 19); }      /* FileAllocationInformation: the clusters in one go (a refusal is not an error) */
    return 0;
}
XLF static u32 xw_ps_step(struct xw_ps *s)                     /* a small field is complete */
{
    u32 st;
    switch (s->ph) {
    case 0:
        if (*(u32 *)s->hd == XW_MAGE) {
            if (*(u32 *)(s->hd + 4) != s->files) return XW_E_STREAM;
            s->ph = 5; return 0;
        }
        if (*(u32 *)s->hd != XW_MAGF) return XW_E_STREAM;
        s->size = *(u32 *)(s->hd + 4); s->nlen = *(u16 *)(s->hd + 8);
        if (!s->nlen || s->nlen > 120u) return XW_E_STREAM;
        xw_ps_set(s, 1, s->nm, (s->nlen + 3u) & ~3u);
        return 0;
    case 1:
        { u32 t0 = rdtsc32(); st = xw_ps_begin(s); xw_tm[0] += (rdtsc32() - t0) / pf_k(); }
        if (st) return st;
        if (s->size) { xw_ps_set(s, 2, 0, s->size); return 0; }
        xw_ps_set(s, 4, s->cr, 4);
        return 0;
    case 3:
        xw_ps_set(s, 4, s->cr, 4);
        return 0;
    case 4:
        if (*(u32 *)s->cr != ~s->crc) return xw_ps_drop(s, XW_E_CRC);
        { u32 t0 = rdtsc32(), ok = (s->size < 0x40000u && s->files + 1u < s->expect) ? 1u : xw_flush(s->h), t1 = rdtsc32(); s32 r = 0;   /* a flush per file only for big files and the last one (a flush costs ~18 ms) */
          xw_tm[2] += (t1 - t0) / pf_k();
          if (!ok) return xw_ps_drop(s, XW_E_WRITE);
          r = xw_rename_over(s->h, s->fin, s->fl); xw_tm[3] += (rdtsc32() - t1) / pf_k();
          if (r < 0) return xw_ps_drop(s, (u32)r); }
        xw_close(s->h); s->h = 0; s->files++;
        xw_ps_set(s, 0, s->hd, 16);
        return 0;
    }
    return XW_E_STREAM;
}
XLF static u32 xw_feed(const u8 *p, u32 n)
{
    struct xw_ps *s = &xw_ps; u32 m, st;
    while (n) {
        if (s->ph == 5) return 0;                           /* after END: the rest is the block's zero tail */
        if (s->ph == 2) {
            m = s->need - s->got; if (m > n) m = n;
            { u32 t0 = rdtsc32(), ok = xw_io(s->h, 1, (void *)p, m); xw_tm[1] += (rdtsc32() - t0) / pf_k(); if (!ok) return xw_ps_drop(s, XW_E_WRITE); }
            s->crc = xw_crc(s->crc, p, m); s->got += m; p += m; n -= m; s->pos += m;
            if (s->got == s->need) {
                u32 pad = (4u - (s->size & 3u)) & 3u;
                if (pad) xw_ps_set(s, 3, s->pd, pad); else xw_ps_set(s, 4, s->cr, 4);
            }
            continue;
        }
        m = s->need - s->got; if (m > n) m = n;
        xl_cpy(s->dst + s->got, p, m); s->got += m; p += m; n -= m; s->pos += m;
        if (s->got == s->need) { st = xw_ps_step(s); if (st) return st; }
    }
    return 0;
}
XLF static u32 xw_put(struct xw_job *j)
{
    struct xw *w = xw; struct xw_ps *s = &xw_ps; u32 idle = 0, st, i;
    unsigned long long av, tot;
    for (i = 0; i < sizeof *s; i++) ((u8 *)s)[i] = 0;
    s->dirc = 0xFFFFFFFFu; s->expect = j->a1;
    if (!xw_free(&av, &tot)) return XW_E_SPACE;
    if (av < (unsigned long long)XW_FLOOR + w->total) return XW_E_SPACE;
    xw_ps_set(s, 0, s->hd, 16);
    j->rdy = 1;
    for (;;) {
        u32 comm = w->comm, rx = w->rxc, k, slot, bytes;
        if (w->abort) return xw_ps_drop(s, XW_E_ABORT);
        if (comm >= w->nblk) break;
        if (rx <= comm) {
            if (xw_wait(20)) idle = 0; else if ((idle += 20u) >= XW_STALL_MS) return xw_ps_drop(s, XW_E_STALL);
            continue;
        }
        idle = 0;
        if (!xw_gate()) return xw_ps_drop(s, xw_gst());
        k = rx - comm; slot = comm % XW_RB;
        if (k > XW_CH) k = XW_CH;
        if (k > XW_RB - slot) k = XW_RB - slot;
        bytes = k * XW_BS;
        if (comm + k == w->nblk) bytes -= w->nblk * XW_BS - w->total;
        st = xw_feed(w->ring + slot * XW_BS, bytes);
        if (st) return xw_ps_drop(s, st);
        {   /* clearing the slot bits and advancing comm is one step as far as the receive DPC is concerned: at DISPATCH_LEVEL it cannot run in between, so a duplicate of a block
             * being consumed can no longer set a bit that the clear just passed (a stale bit made the next block of that slot look like a duplicate: a stall or a crc failure) */
            u8 irql = K_RAISE(2);
            for (i = 0; i < k; i++) { u32 b = (slot + i); w->bits[b >> 5] &= ~(1u << (b & 31u)); }
            w->comm = comm + k;
            K_LOWER(irql);
        }
        xw_cnt[11]++;
    }
    if (s->ph != 5) return xw_ps_drop(s, XW_E_STREAM);                  /* the stream ended before its END record */
    j->v0 = s->files; j->v1 = w->total;
    return 0;
}

/* ---- get: the stream generator */
struct xw_gs { u32 fi, nf, ph, rem, crc, segn, sego, size; void *h; u8 seg[160]; };
XLD static struct xw_gs xw_gs;
XLF static u32 xw_gen(u8 *d, u32 n)
{
    struct xw_gs *g = &xw_gs; struct xw *w = xw; struct xw_job *j = &w->j; u32 m, i;
    while (n) {
        if (g->sego < g->segn) {
            m = g->segn - g->sego; if (m > n) m = n;
            xl_cpy(d, g->seg + g->sego, m); g->sego += m; d += m; n -= m;
            continue;
        }
        if (g->ph == 1) {
            m = g->rem < n ? g->rem : n;
            { u32 t0 = rdtsc32(), ok = xw_io(g->h, 0, d, m); xw_tm[4] += (rdtsc32() - t0) / pf_k(); if (!ok) return XW_E_READ; }
            g->crc = xw_crc(g->crc, d, m); g->rem -= m; d += m; n -= m;
            if (!g->rem) {
                u32 pad = (4u - (g->size & 3u)) & 3u;
                xw_close(g->h); g->h = 0;
                for (i = 0; i < pad; i++) g->seg[i] = 0;
                *(u32 *)(g->seg + pad) = ~g->crc; g->segn = pad + 4u; g->sego = 0; g->ph = 0; g->fi++;
            }
            continue;
        }
        if (g->ph == 4) { while (n--) *d++ = 0; return 0; }
        if (g->fi >= g->nf) {
            for (i = 0; i < 16u; i++) g->seg[i] = 0;
            *(u32 *)g->seg = XW_MAGE; *(u32 *)(g->seg + 4) = g->nf; g->segn = 16; g->sego = 0; g->ph = 4;
            continue;
        }
        {
            u32 nl, pl; const u8 *nm = xw_arg(j, g->fi, &nl); char p[132]; s32 r;
            pl = xw_path(p, nm, nl);
            if (!pl) return XW_E_NAME;
            g->size = w->gsz[g->fi];
            for (i = 0; i < 16u; i++) g->seg[i] = 0;
            *(u32 *)g->seg = XW_MAGF; *(u32 *)(g->seg + 4) = g->size; *(u16 *)(g->seg + 8) = (u16)nl;
            xl_cpy(g->seg + 16, nm, nl);
            for (i = nl; i & 3u; i++) g->seg[16 + i] = 0;
            g->segn = 16u + i; g->sego = 0;
            if (g->size) {
                (void)pl; (void)r;
                g->h = w->gh[g->fi]; w->gh[g->fi] = 0;
                if (!g->h) return XW_E_READ;
                g->ph = 1; g->rem = g->size; g->crc = 0xFFFFFFFFu;
            } else { *(u32 *)(g->seg + g->segn) = 0; g->segn += 4u; g->ph = 0; g->fi++; }
        }
    }
    return 0;
}
XLF static void xw_gclose(struct xw *w, u32 n)                    /* the handles the prescan kept and the data pass did not take */
{
    u32 i;
    for (i = 0; i < n && i < 64u; i++) if (w->gh[i]) { xw_close(w->gh[i]); w->gh[i] = 0; }
}
XLF static u32 xw_get(struct xw_job *j)
{
    struct xw *w = xw; struct xw_gs *g = &xw_gs; u32 nf = j->a0, i, tot = 16, idle = 0, lastack = 0, st = 0, nl;
    for (i = 0; i < sizeof *g; i++) ((u8 *)g)[i] = 0;
    for (i = 0; i < nf; i++) {
        char p[132]; const u8 *nm = xw_arg(j, i, &nl); void *h; u32 sz, pl; s32 r;
        pl = xw_path(p, nm, nl);
        if (!pl) { j->v0 = i; xw_gclose(w, i); return XW_E_NAME; }
        r = xw_open(p, pl, &h, 0x80100000u, 1, 0x60, 0x80, 3);
        if (r < 0) { j->v0 = i; xw_gclose(w, i); return (u32)r; }
        if (!xw_size(h, &sz)) { xw_close(h); j->v0 = i; j->v1 = xw_nt; xl_cpy(j->res, xw_dbg, 32); j->rl = 32; xw_gclose(w, i); return XW_E_READ; }
        if (sz) w->gh[i] = h; else xw_close(h);                               /* the handle stays open for the data pass */
        w->gsz[i] = sz;
        tot += 16u + ((nl + 3u) & ~3u) + sz + ((4u - (sz & 3u)) & 3u) + 4u;
        if (tot > 0x7FFFF000u) { xw_gclose(w, i + 1u); return XW_E_FULL; }
    }
    g->nf = nf;
    w->total = tot; w->nblk = (tot + XW_BS - 1u) / XW_BS; w->ack = 0; w->prod = 0;
    j->v0 = tot; j->v1 = nf; j->rdy = 1;
    __atomic_store_n(&w->xjob, j->id, __ATOMIC_RELEASE);                     /* the DPC serves from here on */
    for (;;) {
        u32 ack = w->ack, prod = w->prod, k;
        if (w->abort) { st = XW_E_ABORT; break; }
        if (ack >= w->nblk) break;
        if (prod < w->nblk && prod < ack + XW_RB) {
            k = XW_CH;
            if (k > XW_RB - prod % XW_RB) k = XW_RB - prod % XW_RB;
            if (k > ack + XW_RB - prod) k = ack + XW_RB - prod;
            if (k > w->nblk - prod) k = w->nblk - prod;
            if (!xw_gate()) { st = xw_gst(); break; }
            st = xw_gen(w->ring + (prod % XW_RB) * XW_BS, k * XW_BS);
            if (st) break;
            __atomic_store_n(&w->prod, prod + k, __ATOMIC_RELEASE);
            xw_cnt[11]++;
            continue;
        }
        if (ack != lastack) { lastack = ack; idle = 0; }
        if (!xw_wait(5)) { if ((idle += 5u) >= XW_STALL_MS) { st = XW_E_STALL; break; } }
    }
    if (g->h) { xw_close(g->h); g->h = 0; }
    xw_gclose(w, nf);
    return st;
}

#include "xf.c"                                  /* #780: the file-system test and the FAT checksums (jobs 10, 11) */
XLF static void xw_run(void)
{
    struct xw *w = xw; struct xw_job *j = &w->j; u32 st;
    j->state = 2u;
    if (w->abort) st = XW_E_ABORT;
    else if (!xw_gate()) st = xw_gst();
    else switch (j->cmd) {
    case XW_LS: st = xw_ls(j); break;
    case XW_RM: st = xw_rm(j); break;
    case XW_DF: st = xw_df(j); break;
    case XW_HASH: st = xw_hash(j); break;
    case XW_COPY: st = xw_copy(j); break;
    case XW_RENAME: st = xw_rename(j); break;
    case XW_MKDIR: st = xw_mkdir(j); break;
    case XW_FSTEST: st = xw_fstest(j); break;
    case XW_FATSUM: st = xw_fatsum(j); break;
    case XW_PUT: st = xw_put(j); break;
    case XW_GET: st = xw_get(j); break;
    default: st = XW_E_CMD; break;
    }
    j->st = st; xw_cnt[10] = st; w->xjob = 0;
    __atomic_store_n(&j->state, st ? 4u : 3u, __ATOMIC_RELEASE);
}
XLF static void KS xw_sys(void *start, void *ctx)
{
    (void)start; (void)ctx;
    if (((xw_irql_t)kx_export(103))()) ((void (__attribute__((fastcall)) *)(u32))kx_export(161))(0);        /* KfLowerIrql(PASSIVE_LEVEL), as dk_sys */
    xw_prio = ((s32 (KS *)(void *, s32))kx_export(148))(((void *(KS *)(void))kx_export(104))(), 7);   /* KeSetPriorityThread(KeGetCurrentThread(), 7): below normal (8), so file work yields to the game thread */
    for (;;) {
        xw_wait(100);
        if (xw->j.state == 1u) xw_run();
    }
}
/* the game thread (xl_install): the ring memory, the CRC table, the event and the thread */
XLF static void xw_start(void)
{
    u32 i, k, c; void *h = 0; u32 id = 0; s32 st;
    xw = EXALLOC(sizeof *xw);
    if (!xw) { xw_up = 0xE0000001u; return; }
    { u8 *z = (u8 *)xw; for (i = 0; i < sizeof *xw; i++) z[i] = 0; }
    for (i = 0; i < 256u; i++) { c = i; for (k = 0; k < 8u; k++) c = (c >> 1) ^ (0xEDB88320u & (0u - (c & 1u))); xw->crct[i] = c; }
    xw_setev = (xw_setev_t)kx_export(145); xw_waitf = (xw_wait_t)kx_export(159);
    ((xw_evinit_t)kx_export(108))(xw_ev, 1, 0);                              /* SynchronizationEvent */
    st = ((xw_thr_t)kx_export(255))(&h, 0, 0x10000u, 0, &id, (void *)xw_sys, 0, 0, 0, (void *)xw_sys);
    if (st < 0) { xw_up = 0xE0000002u; return; }
    ((k_close_t)kx_export(187))(h);
    xw_up = 1u;
}
