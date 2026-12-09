/* dw_boot.c - the next boot's report (#659 design "Next boot", slice S2 #671; D-arch-181, D-proc-162, D-arch-190). TELEM and PLAYTEST builds only (release: none, D-arch-176).
 * #included by occ.c after dw_fire.c. dw_report runs once per boot at the end of dw_boot (kernel_init: after ini_load, whose fx_ini_load read the ini, mapped D: and ran the boot guard
 * hg_ini, and after the arena reservation, which is why it cannot sit at hg_ini as the design sketched), before the game allocates anything. A boot that the guard sent into the
 * fallback image never gets here: the record waits in the arena for the next boot of this image.
 *
 * A pending record (DW_C_STATE = pending, sealed: magic, bytes, crc-32) flips to DUMPING before any file work, so a report writer that hangs or dies is never repeated (the #661 boot-loop
 * lesson): the next boot finds DUMPING, counts it in DW_C_RFAIL and moves on. The text is built in the arena's own report buffer (no allocation) and written as
 *   D:\crashes\<id>\report.tmp, flushed, renamed to report.txt          id = C<seq>-<crc16 of the record>, the folder name IS the crash id
 * The folder keeps DW_KEEP (9) crash folders: before a new one is made the oldest are deleted (files, then the folder), so the tenth report rotates the first out; the volume keeps
 * DW_FLOOR_MB free (below it nothing is written, the record stays pending for DW_TRIES_MAX boots). D:\crash.log is not written any more. The old D:\crashes\crash000N.txt slots of
 * earlier builds are left alone (xbx gc and the owner delete them).
 * The report is plain text (xbx crash decode symbolizes it against the build's own .nm / .map): header lines first (id, build, cause, drill, eip / caller), then the kernel version, the
 * watchdog and control state, the IDT entries, the newest entries of the crumb / wait / GPU / frame / file-op rings (read from the arena below the heads captured at the fire; the newest
 * record of a ring may be torn, it is printed as found), and the validated stack words last.
 * SIMD: none, one cold pass per crash (text formatting, a few KB). */
#if defined(TELEM) || defined(PLAYTEST)
#pragma GCC push_options
#pragma GCC optimize("Os,no-tree-vectorize")
#define DW_DIR "\\??\\D:\\crashes"
static char dw_pa[56], dw_pb[56];
static u8 *dw_ps(u8 *d, const char *s) { while (*s) *d++ = (u8)*s++; return d; }
static u8 *dw_ph(u8 *d, const char *k, u32 v) { d = dw_ps(d, k); fx_hex(d, v); return d + 8; }       /* key + 8 hex digits */
static u8 *dw_pn(u8 *d, u32 v) { char t[10]; u32 n = 0; do { t[n++] = (char)('0' + v % 10u); v /= 10u; } while (v); while (n) *d++ = (u8)t[--n]; return d; }
static u32 dw_path(char *d, const char *a, const char *b)   /* D:\crashes + \a + \b into d, the length */
{
    u32 n = str_cat(d, 0, DW_DIR);
    if (a && *a) { d[n++] = '\\'; n = str_cat(d, n, a); }
    if (b && *b) { d[n++] = '\\'; n = str_cat(d, n, b); }
    return n;
}
static const char *const dw_cname[] = { "?", "EXC", "KBCEX", "KBC", "HRTF", "HANG", "DRILL" };
static const char *const dw_dname[] = { "none", "exception (access violation)", "KeBugCheckEx", "PASSIVE spin", "DISPATCH spin", "held spin (fx_busy)", "double fault" };

/* ---- the crash folders: names C<seq>-<xxxx>, rotation ---- */
#define DW_NDIR 24u
static struct { u32 seq; char nm[16]; } dw_dirs[DW_NDIR];
static u32 dw_ndir, dw_dseq;
static u32 dw_cb_dir(const u8 *e, void *ctx)
{
    const char *nm = FXE_NAME(e); u32 nl = FXE_NLEN(e), i = 1, s = 0; (void)ctx;
    if (!(FXE_ATTR(e) & 0x10u) || nl < 8u || nl > 15u || nm[0] != 'C') return 0;
    while (i < nl && nm[i] >= '0' && nm[i] <= '9') s = s * 10u + (u32)(nm[i++] - '0');
    if (i < 2u || i >= nl || nm[i] != '-' || nl - i != 5u) return 0;                                    /* C<digits>-<4 chars> */
    if (dw_ndir < DW_NDIR) { u32 k; dw_dirs[dw_ndir].seq = s; for (k = 0; k < nl; k++) dw_dirs[dw_ndir].nm[k] = nm[k]; dw_dirs[dw_ndir].nm[nl] = 0; dw_ndir++; }
    if (s > dw_dseq) dw_dseq = s;
    return 0;
}
static char dw_fl[8][16];
static u32 dw_nfl;
static u32 dw_cb_file(const u8 *e, void *ctx)
{
    const char *nm = FXE_NAME(e); u32 nl = FXE_NLEN(e), k; (void)ctx;
    if (nl < 15u && dw_nfl < 8u) { for (k = 0; k < nl; k++) dw_fl[dw_nfl][k] = nm[k]; dw_fl[dw_nfl][nl] = 0; dw_nfl++; }
    return 0;
}
static u32 dw_rmdir(const char *name)                       /* delete a crash folder: its files, then the folder. 0 = gone */
{
    u32 n, i, bad = 0;
    dw_nfl = 0; n = dw_path(dw_pa, name, 0);
    fx_each(dw_pa, n, dw_cb_file, 0, 8u);
    for (i = 0; i < dw_nfl; i++) { n = dw_path(dw_pa, name, dw_fl[i]); bad |= fx_rm(dw_pa, n, 0); }
    n = dw_path(dw_pa, name, 0);
    return bad | fx_rm(dw_pa, n, 1);
}
static u32 dw_scan(void)                                    /* the crash folders on D: into dw_dirs (dw_dseq = the highest sequence); the count, 0xFFFFFFFF = D:\crashes unusable */
{
    u32 n, c;
    dw_ndir = 0; dw_dseq = 0;
    n = dw_path(dw_pa, 0, 0);
    c = fx_each(dw_pa, n, dw_cb_dir, 0, 64u);
    return c == 0xFFFFFFFFu ? c : dw_ndir;
}

/* ---- the report text ---- */
static u8 *dw_ring(u8 *d, u8 *e, const u8 *b, u32 ring, u32 head, u32 show, const char *title)
{
    u32 *t = (u32 *)(b + DW_C_RING_TAB + ring * DW_RING_DESC), off = t[0], nent = t[1], esz = t[2], i, n = head < show ? head : show, k;
    d = dw_ps(d, title);
    for (i = 0; i < n && d < e; i++) {
        const u32 *r = (const u32 *)(b + off + (((head - n + i) & (nent - 1u)) * esz));
        d = dw_ps(d, "\n");
        for (k = 0; k < esz / 4u; k++) d = dw_ph(d, k ? " " : "", r[k]);
    }
    return dw_ps(d, "\n");
}
static u8 *dw_text(u8 *d, u8 *e, const struct dw_rec *r, const char *id, const u8 *b)
{
    const u32 *w = (const u32 *)b; u32 i;
    d = dw_ps(d, "H7 CRASH REPORT v1 id="); d = dw_ps(d, id); d = dw_ps(d, " build=");
    for (i = 0; i < 23u && r->tag[i]; i++) *d++ = (u8)r->tag[i];
    d = dw_ps(d, "\ncause="); d = dw_ps(d, r->cause < 7u ? dw_cname[r->cause] : "?"); d = dw_ph(d, " code=", r->p[0]); d = dw_ph(d, " irql=", r->irql);
    d = dw_ps(d, " drill="); d = dw_pn(d, r->drill); d = dw_ps(d, " ("); d = dw_ps(d, r->drill < 7u ? dw_dname[r->drill] : "?"); d = dw_ps(d, ")");
    d = dw_ph(d, " presents=", r->presents); d = dw_ph(d, " tick=", r->tick);
    d = dw_ph(d, "\neip=", r->regs[7]); d = dw_ph(d, " cs=", r->regs[8]); d = dw_ph(d, " eflags=", r->regs[9]); d = dw_ph(d, " esp=", r->regs[10]);
    if (r->cause == DW_CAUSE_KBCEX || r->cause == DW_CAUSE_KBC || r->cause == DW_CAUSE_HRTF) d = dw_ph(d, " caller=", r->p[5]);
    d = dw_ph(d, "\neax=", r->regs[5]); d = dw_ph(d, " ecx=", r->regs[4]); d = dw_ph(d, " edx=", r->regs[3]); d = dw_ph(d, " ebx=", r->regs[2]);
    d = dw_ph(d, " esi=", r->regs[1]); d = dw_ph(d, " edi=", r->regs[0]); d = dw_ph(d, " ebp=", r->regs[6]); d = dw_ph(d, " ss=", r->regs[11]);
    d = dw_ph(d, "\np0=", r->p[0]); d = dw_ph(d, " p1=", r->p[1]); d = dw_ph(d, " p2=", r->p[2]); d = dw_ph(d, " p3=", r->p[3]); d = dw_ph(d, " p4=", r->p[4]); d = dw_ph(d, " p5=", r->p[5]);
    d = dw_ps(d, "\nkernel="); d = dw_pn(d, r->kver[0] & 0xFFFFu); d = dw_ps(d, "."); d = dw_pn(d, r->kver[0] >> 16); d = dw_ps(d, "."); d = dw_pn(d, r->kver[1] & 0xFFFFu);
    d = dw_ps(d, "."); d = dw_pn(d, r->kver[1] >> 16); d = dw_ph(d, " pe_ts=", r->kts); d = dw_ph(d, " kbc_hook=", r->kbc_state); d = dw_ph(d, " regs_valid=", r->have);
    d = dw_ph(d, "\nboot=", r->boot); d = dw_ph(d, " fires=", r->fires); d = dw_ph(d, " streak=", r->streak); d = dw_ph(d, " survived=", w[DW_C_SURVIVED / 4u]);
    d = dw_ph(d, " dropped=", w[DW_C_DROPPED / 4u]); d = dw_ph(d, " rfail=", w[DW_C_RFAIL / 4u]); d = dw_ph(d, " stage=", w[DW_C_STAGE / 4u]); d = dw_ph(d, " fire_ms=", w[DW_C_FIRE_MS / 4u]);
    d = dw_ph(d, "\nhg beat=", r->hg[0]); d = dw_ph(d, " idle_s=", r->hg[1]); d = dw_ph(d, " limit_s=", r->hg[2]); d = dw_ph(d, " hold=", r->hg[3]); d = dw_ph(d, " fx_busy=", r->hg[4]);
    d = dw_ph(d, " ints=", r->hg[5]); d = dw_ph(d, " fired=", r->hg[6]); d = dw_ph(d, " mode=", r->hg[7]); d = dw_ph(d, " stage=", r->hg[8]); d = dw_ph(d, " seq=", r->hg[9]);
    d = dw_ph(d, " halo=", r->hg[11]); d = dw_ph(d, " kern=", r->hg[12]); d = dw_ph(d, " exc_n=", r->hg[13]);
    d = dw_ph(d, "\nidt6=", r->idt[0]); d = dw_ph(d, ":", r->idt[1]); d = dw_ph(d, " idt8=", r->idt[2]); d = dw_ph(d, ":", r->idt[3]); d = dw_ph(d, " idt30=", r->idt[4]); d = dw_ph(d, ":", r->idt[5]);
    d = dw_ph(d, "\ncr0=", r->cr0); d = dw_ph(d, " cr2=", r->cr2); d = dw_ph(d, " cr3=", r->cr3); d = dw_ph(d, " wait_cur=", r->wait_cur); d = dw_ph(d, " wait_t0=", r->wait_t0);
    d = dw_ps(d, "\nheads");
    for (i = 0; i < DW_NRING; i++) d = dw_ph(d, " ", r->heads[i]);
    d = dw_ps(d, "\ngown fatal-candidate");
    for (i = 0; i < 24u; i++) d = dw_ph(d, " ", r->gown_fatal[i]);
    d = dw_ps(d, "\ngown dpc");
    for (i = 0; i < 24u; i++) d = dw_ph(d, " ", r->gown_dpc[i]);
    d = dw_ps(d, "\n");
    d = dw_ring(d, e, b, DW_R_CRUMB, r->heads[DW_R_CRUMB], 24u, "crumbs (oldest to newest: tsc frame code v1 v2 eflags irql 0)");
    d = dw_ring(d, e, b, DW_R_WAIT, r->heads[DW_R_WAIT], 16u, "waits (tsc site dir cycles)");
    d = dw_ring(d, e, b, DW_R_GPU, r->heads[DW_R_GPU], 16u, "gpu (tsc kind presents flips push a b c)");
    d = dw_ring(d, e, b, DW_R_FRAME, r->heads[DW_R_FRAME], 8u, "frames (tsc presents frame_us cpu_us gpu_us hb flags 0)");
    d = dw_ring(d, e, b, DW_R_FOP, r->heads[DW_R_FOP], 16u, "file ops (tsc op dir arg status fx_busy frame 0)");
    d = dw_ph(dw_ps(d, "stack n="), "", r->nst);
    for (i = 0; i < r->nst && i < DW_STACK_WORDS && d < e; i++) d = dw_ph(dw_ps(d, i & 7u ? " " : "\n"), "", r->st[i]);
    return dw_ps(d, "\n");
}

/* ---- the writer: rotate, make the folder, temp + rename ---- */
static u32 dw_write(const char *id, const u8 *t, u32 len)
{
    void *h; u32 n, i, lim = 0; unsigned long long av;
    n = dw_path(dw_pa, 0, 0);
    if (fx_open(dw_pa, n, &h, 0x00100001u, 3, 0x21, 0x10) < 0) return 0;                       /* D:\crashes, created when missing */
    i = fx_avail(h, &av); fx_close(h);
    if (i && av < ((unsigned long long)DW_FLOOR_MB << 20) + 0x1000u) return 0;                 /* the free-space floor: nothing is written below it */
    if (dw_scan() == 0xFFFFFFFFu) return 0;
    while (dw_ndir >= DW_KEEP && lim++ < 8u) {                                                  /* oldest out until there is room for one more */
        u32 o = 0;
        for (i = 1; i < dw_ndir; i++) if (dw_dirs[i].seq < dw_dirs[o].seq) o = i;
        if (dw_rmdir(dw_dirs[o].nm)) return 0;                                                  /* a folder that cannot be deleted: do not grow past the cap */
        dw_dirs[o] = dw_dirs[--dw_ndir];
    }
    n = dw_path(dw_pa, id, 0);
    if (fx_open(dw_pa, n, &h, 0x00100001u, 3, 0x21, 0x10) < 0) return 0;                        /* D:\crashes\<id> */
    fx_close(h);
    n = dw_path(dw_pa, id, "report.tmp");
    if (fx_open(dw_pa, n, &h, 0x40110000u, 5, 0x60, 0x80) < 0) return 0;
    if (!fx_io(h, 1, (void *)t, len, 0) || !fx_flush(h)) { fx_unlink(h); fx_close(h); return 0; }
    n = dw_path(dw_pb, id, "report.txt");
    i = fx_rename(h, dw_pb, n, 0) >= 0;
    if (!i) fx_unlink(h);
    fx_close(h);
    return i;
}

void dw_report(void)
{
    u8 *b = dw_base, *d, *e; u32 *w, *hd, st, t0, ok;
    const struct dw_rec *r; char id[16];
    if (!b) return;
    w = (u32 *)b; hd = (u32 *)(b + DW_OFF_RECORD); r = (const struct dw_rec *)(b + DW_OFF_RECORD + DW_REC_HDR);
    t0 = *(volatile u32 *)kx_export(156);
    st = w[DW_C_STATE / 4u];
    if (st == DW_RS_DUMPING) { w[DW_C_RFAIL / 4u]++; w[DW_C_STATE / 4u] = DW_RS_DONE; w[DW_C_RESULT / 4u] = DW_RR_WRITER_DIED; return; }   /* the writer of the last boot never finished: never repeated */
    if (st != DW_RS_PENDING) return;
    if (hd[0] != DW_REC_MAGIC || hd[1] != sizeof *r || hd[2] != fx_crc((const u8 *)r, sizeof *r)) { w[DW_C_RFAIL / 4u]++; w[DW_C_STATE / 4u] = DW_RS_DONE; w[DW_C_RESULT / 4u] = DW_RR_GAVE_UP; return; }
    w[DW_C_STATE / 4u] = DW_RS_DUMPING;                                                          /* before any file work */
    if (dw_scan() == 0xFFFFFFFFu) dw_dseq = 0;
    if (w[DW_C_CSEQ / 4u] > dw_dseq) dw_dseq = w[DW_C_CSEQ / 4u];
    {   u8 *p = (u8 *)id; u32 c = hd[2] & 0xFFFFu, k;
        *p++ = 'C'; if (dw_dseq + 1u < 1000u) { if (dw_dseq + 1u < 100u) *p++ = '0'; if (dw_dseq + 1u < 10u) *p++ = '0'; *p++ = '0'; } p = dw_pn(p, dw_dseq + 1u);   /* C0001 style: at least 4 digits */
        *p++ = '-'; for (k = 0; k < 4u; k++) *p++ = (u8)"0123456789ABCDEF"[(c >> (12u - 4u * k)) & 15u]; *p = 0;
    }
    d = b + DW_OFF_REPORT; e = d + DW_REPORT_SIZE - 512u;
    d = dw_text(d, e, r, id, b);
    w[DW_C_STAGE / 4u] = 0;                                                                      /* (the report carries the fatal path's last stage; this boot starts at 0) */
    ok =dw_write(id, b + DW_OFF_REPORT, (u32)(d - (b + DW_OFF_REPORT)));
    if (ok) {
        u32 k; char *q = (char *)(w + DW_C_LASTID / 4u);
        w[DW_C_CSEQ / 4u] = dw_dseq + 1u; w[DW_C_REPORTED / 4u]++; w[DW_C_STATE / 4u] = DW_RS_DONE; w[DW_C_RESULT / 4u] = DW_RR_OK;
        for (k = 0; k < 16u; k++) q[k] = id[k] ? id[k] : 0;
    } else if (++w[DW_C_TRIES / 4u] < DW_TRIES_MAX) { w[DW_C_STATE / 4u] = DW_RS_PENDING; w[DW_C_RESULT / 4u] = DW_RR_RETRY; }
    else { w[DW_C_RFAIL / 4u]++; w[DW_C_STATE / 4u] = DW_RS_DONE; w[DW_C_RESULT / 4u] = DW_RR_GAVE_UP; }
    w[DW_C_RESULT_MS / 4u] = *(volatile u32 *)kx_export(156) - t0;
}
#pragma GCC pop_options
#endif
