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
static char dw_pa[160], dw_pb[160];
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
static const char *const dw_dname[] = { "none", "exception, access violation", "KeBugCheckEx", "PASSIVE spin", "DISPATCH spin", "held spin, fx_busy", "double fault", "KeBugCheckEx with a disk DMA in flight", "KeBugCheckEx with the DVD drive selected" };

/* ---- the crash folders: names C<seq>-<xxxx>, rotation ---- */
#define DW_NDIR 64u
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
static char dw_fl[8][96];
static u8 dw_fd[8];
static u32 dw_nfl;
static u32 dw_cb_file(const u8 *e, void *ctx)
{
    const char *nm = FXE_NAME(e); u32 nl = FXE_NLEN(e), k; (void)ctx;
    if (nl >= 96u) return 0;                                                          /* a name the path buffer cannot hold: not deletable here */
    if (dw_nfl < 8u) { for (k = 0; k < nl; k++) dw_fl[dw_nfl][k] = nm[k]; dw_fl[dw_nfl][nl] = 0; dw_fd[dw_nfl] = (FXE_ATTR(e) & 0x10u) != 0; dw_nfl++; }
    return 0;
}
static u32 dw_rmdir(const char *name)                       /* delete a crash folder: its entries (any count, eight per pass), then the folder. 0 = gone, 1 = left (a subfolder with content, a name too long, a file open elsewhere) */
{
    u32 n, i, pass, ok;
    for (pass = 0; pass < 64u; pass++) {
        dw_nfl = 0; n = dw_path(dw_pa, name, 0);
        if (fx_each(dw_pa, n, dw_cb_file, 0, 8u) == 0xFFFFFFFFu || !dw_nfl) break;
        for (i = 0, ok = 0; i < dw_nfl; i++) { n = dw_path(dw_pa, name, dw_fl[i]); if (!fx_rm(dw_pa, n, dw_fd[i])) ok++; }
        if (!ok) return 1;                                                                              /* no entry of this pass went: more passes would find the same ones */
    }
    n = dw_path(dw_pa, name, 0);
    return fx_rm(dw_pa, n, 1);
}
static u32 dw_has(const char *name)                         /* the folder holds a finished report.txt */
{
    void *h; u32 n = dw_path(dw_pa, name, "report.txt");
    if (fx_open(dw_pa, n, &h, 0x00100001u, 1, 0x60, 0x80) < 0) return 0;
    fx_close(h);
    return 1;
}
static u32 dw_scan(void)                                    /* the crash folders that hold a report on D: into dw_dirs (dw_dseq = the highest sequence of any C<n>-xxxx folder); the count, 0xFFFFFFFF = D:\crashes unusable. A folder without a report (a failed write) is removed and not counted */
{
    u32 n, c, i;
    dw_ndir = 0; dw_dseq = 0;
    n = dw_path(dw_pa, 0, 0);
    c = fx_each(dw_pa, n, dw_cb_dir, 0, 200u);
    if (c == 0xFFFFFFFFu) return c;
    for (i = 0; i < dw_ndir; ) {
        if (dw_has(dw_dirs[i].nm)) { i++; continue; }
        dw_rmdir(dw_dirs[i].nm);
        dw_dirs[i] = dw_dirs[--dw_ndir];
    }
    return dw_ndir;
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
    d = dw_ps(d, " drill="); d = dw_pn(d, r->drill); d = dw_ps(d, " ("); d = dw_ps(d, r->drill < 9u ? dw_dname[r->drill] : "?"); d = dw_ps(d, ")");
    d = dw_ph(d, " presents=", r->presents); d = dw_ph(d, " tick=", r->tick);
    d = dw_ph(d, "\neip=", r->regs[7]); d = dw_ph(d, " cs=", r->regs[8]); d = dw_ph(d, " eflags=", r->regs[9]); d = dw_ph(d, " esp=", r->regs[10]);
    if (r->cause == DW_CAUSE_KBCEX || r->cause == DW_CAUSE_KBC || r->cause == DW_CAUSE_HRTF) d = dw_ph(d, " caller=", r->p[5]);
    d = dw_ph(d, "\neax=", r->regs[5]); d = dw_ph(d, " ecx=", r->regs[4]); d = dw_ph(d, " edx=", r->regs[3]); d = dw_ph(d, " ebx=", r->regs[2]);
    d = dw_ph(d, " esi=", r->regs[1]); d = dw_ph(d, " edi=", r->regs[0]); d = dw_ph(d, " ebp=", r->regs[6]); d = dw_ph(d, " ss=", r->regs[11]);
    d = dw_ph(d, "\np0=", r->p[0]); d = dw_ph(d, " p1=", r->p[1]); d = dw_ph(d, " p2=", r->p[2]); d = dw_ph(d, " p3=", r->p[3]); d = dw_ph(d, " p4=", r->p[4]); d = dw_ph(d, " p5=", r->p[5]);
    d = dw_ps(d, "\nkernel="); d = dw_pn(d, r->kver[0] & 0xFFFFu); d = dw_ps(d, "."); d = dw_pn(d, r->kver[0] >> 16); d = dw_ps(d, "."); d = dw_pn(d, r->kver[1] & 0xFFFFu);
    d = dw_ps(d, "."); d = dw_pn(d, r->kver[1] >> 16); d = dw_ph(d, " pe_ts=", r->kts); d = dw_ph(d, " kbc_hook=", r->kbc_state); d = dw_ph(d, " regs_valid=", r->have);
    {   const struct dwk_blk *k = (const struct dwk_blk *)(b + DWK_OFF);                        /* S14 (#683): this boot's kernel patch state (the boot that writes the report is the recovered one: same image, same kernel) */
        if (k->magic == DWK_MAGIC) {
            d = dw_ps(d, "\nkpatch tested="); d = dw_pn(d, k->kid == 0xFFFFFFFFu ? 0u : k->kid + 1u); d = dw_ph(d, " text_hash=", k->hash0); d = dw_ph(d, " applied=", k->applied); d = dw_ph(d, " skipped=", k->skipped);
            d = dw_ph(d, " stale=", k->stale); d = dw_ph(d, " mod=", k->mod); d = dw_ph(d, " prev_restore=", k->p_res); d = dw_ph(d, " prev_hash=", k->p_hash);
            d = dw_ph(d, " scan_cyc=", k->scan_cyc); d = dw_ph(d, " scan_bytes=", k->scan_n); d = dw_ph(d, " selftest=", k->st);
            for (i = 0; i < DWK_N; i++) {                                                       /* #717: every patch: state, where the search found it, the match count, and the section index / window offset */
                d = dw_ps(d, "\nkpatch P"); d = dw_pn(d, i + 1u); d = dw_ph(d, " state=", k->e[i].state); d = dw_ph(d, " site=", k->e[i].va); d = dw_ph(d, " count=", k->e[i].pad & 0xFFFFu); d = dw_ph(d, " via=", k->e[i].pad >> 16);
                if (k->e[i].state != DWK_S_APPLIED && k->e[i].state != DWK_S_VERIFIED) { d = dw_ph(d, " bad_at=", k->e[i].first_bad); d = dw_ph(d, " seen_hash=", k->e[i].seen_hash); }
            }
        }
    }
    d = dw_ph(d, "\nboot=", r->boot); d = dw_ph(d, " fires=", r->fires); d = dw_ph(d, " streak=", r->streak); d = dw_ph(d, " survived=", w[DW_C_SURVIVED / 4u]);
    d = dw_ph(d, " dropped=", w[DW_C_DROPPED / 4u]); d = dw_ph(d, " rfail=", w[DW_C_RFAIL / 4u]); d = dw_ph(d, " stage=", w[DW_C_STAGE / 4u]); d = dw_ph(d, " fire_ms=", w[DW_C_FIRE_MS / 4u]);
    if (w[DWPR_C / 4u] == 0x31305250u) {                                                   /* #684 probe: the shutdown callbacks of the last quick reboot (dw_fire.c pr_wrap) */
        const u32 *p = w + DWPR_C / 4u; u32 k;
        d = dw_ph(d, "\npr act=", p[1]); d = dw_ph(d, " nodes=", p[2]); d = dw_ph(d, " last=", p[3]); d = dw_ph(d, " cut=", p[4]); d = dw_ph(d, " t_wrap=", p[6]); d = dw_ph(d, " t_last=", p[7]);
        for (k = 0; k < DWPR_N && k < p[2]; k++) { d = dw_ps(d, "\n pr"); d = dw_pn(d, k); d = dw_ph(d, " cb=", p[8u + 4u * k]); d = dw_ph(d, " enter=", p[10u + 4u * k] ? p[10u + 4u * k] - p[6] : 0); d = dw_ph(d, " leave=", p[11u + 4u * k] ? p[11u + 4u * k] - p[6] : 0); }
    }
    d = dw_ph(d, "\nquiesce=", w[DW_C_QSTAT / 4u]); d = dw_ph(d, " idle_cyc=", w[DW_C_QIDLE / 4u]); d = dw_ph(d, " flush_cyc=", w[DW_C_QFLUSH / 4u]); d = dw_ph(d, " sel=", w[DW_C_QSEL / 4u]);
    d = dw_ph(d, "\nhg beat=", r->hg[0]); d = dw_ph(d, " idle_s=", r->hg[1]); d = dw_ph(d, " limit_s=", r->hg[2]); d = dw_ph(d, " hold=", r->hg[3]); d = dw_ph(d, " fx_busy=", r->hg[4]);
    d = dw_ph(d, " ints=", r->hg[5]); d = dw_ph(d, " fired=", r->hg[6]); d = dw_ph(d, " mode=", r->hg[7]); d = dw_ph(d, " stage=", r->hg[8]); d = dw_ph(d, " seq=", r->hg[9]);
    d = dw_ph(d, " halo=", r->hg[11]); d = dw_ph(d, " kern=", r->hg[12]); d = dw_ph(d, " exc_n=", r->hg[13]);
    if (hg_ifell) { d = dw_ph(d, "\nini_suspect=1 old_crc=", hg_ifell); d = dw_ph(d, " stable_crc=", hg_iok); d = dw_ps(d, " action=default ini (the old one is ini.txt here; the guard did not strike the image)"); }   /* #635 */
    d = dw_ph(d, "\nbm nic_rx=", r->bm[0]); d = dw_ph(d, " rx_busy=", r->bm[1]); d = dw_ph(d, " nic_tx=", r->bm[2]); d = dw_ph(d, " tx_busy=", r->bm[3]); d = dw_ph(d, " apu_sectl=", r->bm[4]);   /* #718: every report (the boot's start state, also of a crash after the first Present) */
    d = dw_ph(d, "\nbm2 fifo_free_boot=", r->bm[5]); d = dw_ph(d, " fe_stat_boot=", r->bm[6]); d = dw_ph(d, " fifo_free_fire=", r->bmf[0]); d = dw_ph(d, " fe_stat_fire=", r->bmf[1]);
    if (r->presents == 0 || (r->pc.flags & 4u)) {                                                  /* #698: a crash before the first Present: the DSOUND pool canary */
        const struct dwp_res *c = &r->pc;
        d = dw_ph(d, "\npool flags=", c->flags); d = dw_ph(d, " calls=", c->calls); d = dw_ph(d, " obj=", c->obj); d = dw_ph(d, " h4=", c->head[0]); d = dw_ph(d, " hC=", c->head[1]);
        d = dw_ph(d, " h18=", c->head[2]); d = dw_ph(d, " pgfree=", c->pgfree); d = dw_ph(d, " zallocs=", c->nz);
        d = dw_ps(d, " (flags: 1 hook ran, 2 pool found, 4 dirty, 8 bad list pointer, 16 list full, 32 object unreadable, 64 no allocation holds the list heads)");
        d = dw_ph(d, "\npool base=", c->base); d = dw_ph(d, " size=", c->size); d = dw_ph(d, " zeroed_by=", c->zcaller); d = dw_ph(d, " age_ms=", c->age_ms);
        d = dw_ph(d, " dirty_off=", c->doff); d = dw_ph(d, " dirty_words=", c->ndirty); d = dw_ph(d, " at_call=", c->dcall); d = dw_ph(d, " bad_ptr=", c->bad); d = dw_ph(d, " bad_from=", c->prev);
        d = dw_ps(d, "\npool kind="); d = dw_pn(d, c->kind); d = dw_ps(d, c->kind < 6u ? (const char *const[]){ " none", " ethernet frame", " apu physical page list", " our arena or snapshot", " kernel pointers", " other" }[c->kind] : " ?");
        if (c->flags & 4u) { d = dw_ps(d, "\npool dirty"); for (i = 0; i < 16u; i++) d = dw_ph(d, " ", c->data[i]); }
        d = dw_ps(d, "\npool zallocs (base size tick caller)");
        for (i = 0; i < c->nz && i < DWP_NZ; i++) { d = dw_ph(dw_ps(d, "\n"), "", c->z[i].base); d = dw_ph(d, " ", c->z[i].size); d = dw_ph(d, " ", c->z[i].tick); d = dw_ph(d, " ", c->z[i].caller); }
    }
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
    void *h; u32 n, i, stuck = 0; unsigned long long av;
    n = dw_path(dw_pa, 0, 0);
    if (fx_open(dw_pa, n, &h, 0x00100001u, 3, 0x21, 0x10) < 0) return 0;                       /* D:\crashes, created when missing */
    i = fx_avail(h, &av); fx_close(h);
    if (i && av < ((unsigned long long)DW_FLOOR_MB << 20) + 0x1000u) return 0;                 /* the free-space floor: nothing is written below it */
    if (dw_scan() == 0xFFFFFFFFu) return 0;
    while (dw_ndir >= DW_KEEP) {                                                                /* oldest out until there is room for one more (each pass drops one entry: it ends at the cap) */
        u32 o = 0;
        for (i = 1; i < dw_ndir; i++) if (dw_dirs[i].seq < dw_dirs[o].seq) o = i;
        if (dw_rmdir(dw_dirs[o].nm)) stuck++;                                                   /* a folder that cannot be deleted is skipped: the next oldest goes instead */
        dw_dirs[o] = dw_dirs[--dw_ndir];
    }
    if (stuck >= DW_KEEP) return 0;                                                             /* that many undeletable folders: do not grow */
    n = dw_path(dw_pa, id, 0);
    if (fx_open(dw_pa, n, &h, 0x00100001u, 3, 0x21, 0x10) < 0) return 0;                        /* D:\crashes\<id> */
    fx_close(h);
    n = dw_path(dw_pa, id, "report.tmp");
    if (fx_open(dw_pa, n, &h, 0x40110000u, 5, 0x60, 0x80) < 0) { dw_rmdir(id); return 0; }      /* (a failed write leaves no empty folder) */
    if (!fx_io(h, 1, (void *)t, len, 0) || !fx_flush(h)) { fx_unlink(h); fx_close(h); dw_rmdir(id); return 0; }
    n = dw_path(dw_pb, id, "report.txt");
    i = fx_rename(h, dw_pb, n, 0) >= 0;
    if (!i) fx_unlink(h);
    fx_close(h);
    if (!i) dw_rmdir(id);
    return i;
}

#ifdef TELEM
#define DW_HOLD_CLR(w) ((w)[DW_C_HOLD_DUMP / 4u] = 0)   /* S9 (#678): a `recover dump` request dies with a report that is not written (writer died, bad record, gave up) */
#else
#define DW_HOLD_CLR(w) ((void)0)
#endif
void dw_report(void)
{
    u8 *b = dw_base, *d, *e; u32 *w, *hd, st, t0, ok;
    const struct dw_rec *r; char id[16];
    if (!b) return;
    w = (u32 *)b; hd = (u32 *)(b + DW_OFF_RECORD); r = (const struct dw_rec *)(b + DW_OFF_RECORD + DW_REC_HDR);
    t0 = *(volatile u32 *)kx_export(156);
    st = w[DW_C_STATE / 4u];
    if (st == DW_RS_DUMPING) { w[DW_C_RFAIL / 4u]++; w[DW_C_STATE / 4u] = DW_RS_DONE; w[DW_C_RESULT / 4u] = DW_RR_WRITER_DIED; DW_HOLD_CLR(w); return; }   /* the writer of the last boot never finished: never repeated */
    if (st != DW_RS_PENDING) return;
    if (hd[0] != DW_REC_MAGIC || hd[1] != sizeof *r || hd[2] != fx_crc((const u8 *)r, sizeof *r)) { w[DW_C_RFAIL / 4u]++; w[DW_C_STATE / 4u] = DW_RS_DONE; w[DW_C_RESULT / 4u] = DW_RR_GAVE_UP; DW_HOLD_CLR(w); return; }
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
    if (ok && hg_ifell) {                                                                        /* #635: the ini the guard took out (h720ini.bad) is filed with the report as ini.txt; best effort, never a restore source */
        void *h; static const char ib[] = "\\??\\D:\\h720ini.bad";
        if (fx_open(ib, sizeof ib - 1u, &h, 0x00110000u, 1, 0x60, 0x80) >= 0) { fx_rename(h, dw_pb, dw_path(dw_pb, id, "ini.txt"), 1); fx_close(h); }
    }
    if (ok) {
        u32 k, z; char *q = (char *)(w + DW_C_LASTID / 4u);
        w[DW_C_CSEQ / 4u] = dw_dseq + 1u; w[DW_C_REPORTED / 4u]++; w[DW_C_STATE / 4u] = DW_RS_DONE; w[DW_C_RESULT / 4u] = DW_RR_OK;
        for (k = 0, z = 0; k < 16u; k++) { if (!id[k]) z = 1; q[k] = z ? 0 : id[k]; }              /* the id up to its NUL, zeros after (no stack garbage) */
        dw_dump_arm(id, r->fires);                                                                /* S4 (#673): arm the full dump of this record (mode 2 runs it here) */
    } else if (++w[DW_C_TRIES / 4u] < DW_TRIES_MAX) { w[DW_C_STATE / 4u] = DW_RS_PENDING; w[DW_C_RESULT / 4u] = DW_RR_RETRY; }
    else { w[DW_C_RFAIL / 4u]++; w[DW_C_STATE / 4u] = DW_RS_DONE; w[DW_C_RESULT / 4u] = DW_RR_GAVE_UP; DW_HOLD_CLR(w); }
    w[DW_C_RESULT_MS / 4u] = *(volatile u32 *)kx_export(156) - t0;
    dw_notice_arm(ok ? id : 0, r->cause);                                                        /* #674 S5: "crashed, recovered, ID" in the overlay once the game is up (a retry boot: "no report") */
}
#pragma GCC pop_options
#endif
