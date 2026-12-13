/* xf.c - #780: the file-system test and the FAT checksum job of xbx. #included by xw.c (before xw_run, inside the general-regs-only region), TELEM builds only
 * (the dev flavour; the release and playtest images never contain it). Both jobs run on the worker thread (xw_sys), never in the frame, and use the game's kernel imports
 * through the xw_* wrappers (NtCreateFile 190, NtWriteFile 236, NtReadFile 219, NtSetInformationFile 226, NtQueryDirectoryFile 207, NtClose 187).
 *
 * XW_FSTEST: one scratch folder, given by the PC and checked HERE again (xf_root): only below D:\h720dev\xbx\ or Z:\h720fs\. Nothing else is opened for writing: not saves,
 * not default.xbe, not C or E. a0 flags: 1 expect-refused (the create of the scratch folder must fail and nothing may appear: write level 1), 2 keep two small files for a
 * read back after a restart, 4 clean up (delete the whole scratch folder, for the left-overs of a stopped run). a1 = the seed of the byte pattern.
 * The steps (ids 1..13) are in tools/xbx/cmd_fstest.go; each step is checked by the console itself: every call's NTSTATUS, the size, the bytes against a model (the pattern
 * is a pure function of seed and offset), the directory listing. The first unexpected result stops the run and leaves everything as it is.
 * Result (j->res): records of 16 B {u16 step, u16 kind, u32 nt, u32 ms, u32 det}; kind 0 = pass, 1 call status, 2 size, 3 bytes (det = first bad offset), 4 listing
 * (det = code | count << 8), 5 a call that had to be refused succeeded, 6 something appeared after a refused create, 7 the scratch folder exists, 8 kept file (step 1 or 2,
 * nt = crc32, det = size), 9 skipped, 10 info (step 0: det = bytes per cluster). v0 = steps passed, v1 = the step that failed (0 = none).
 *
 * XW_FATSUM: crc32 per 64 KB block of the FAT region (boot sector, then the FAT) of the partition the game folder D: is on, read through the partition device
 * (\Device\Harddisk0\PartitionN, N from the D: link). a0 = first block, a1 = count (at most 290). Result: 7 u32 {crc of the first 4096 B, region bytes, cluster bytes,
 * clusters, entry bytes, partition, blocks in all} then one crc per block; v0 = blocks returned, v1 = blocks in all. A kernel that does not let the title open the device
 * answers with the NTSTATUS of the open. Read only. */

/* XF_PURE_BEGIN (host-tested: tools/xbx/fstest_test.go cuts this text out and compiles it) */
struct xf_ent { char nm[44]; u32 size, dir, pad; };

XLF static u32 xf_len(const char *s) { u32 n = 0; while (s[n]) n++; return n; }
XLF static u32 xf_lcc(u32 c) { return c >= 'A' && c <= 'Z' ? c | 0x20u : c; }
/* the byte at offset i of the pattern of a seed (a pure function: the model of every file is rebuilt from it) */
XLF static u8 xf_pat(u32 seed, u32 i)
{
    u32 x = (i + 1u) * 2654435761u ^ seed * 0x9E3779B1u;
    x ^= x >> 15; x *= 2246822519u; x ^= x >> 13;
    return (u8)(x >> 11);
}
/* the first offset where a and b differ, or 0xFFFFFFFF */
XLF static u32 xf_cmp(const u8 *a, const u8 *b, u32 n)
{
    u32 i;
    for (i = 0; i < n; i++) if (a[i] != b[i]) return i;
    return 0xFFFFFFFFu;
}
XLF static u32 xf_ceq(const char *a, u32 an, const char *b, u32 bn)
{
    u32 i;
    if (an != bn) return 0;
    for (i = 0; i < an; i++) if (xf_lcc((u8)a[i]) != xf_lcc((u8)b[i])) return 0;
    return 1;
}
/* a listing against a spec "name=size,folder/,..." (any order, names case-insensitive; "" is an empty folder): 0 equal, 1 count, 2 an entry missing, 3 wrong size or kind */
XLF static u32 xf_spec(const struct xf_ent *e, u32 n, const char *s)
{
    u32 cnt = 0, i, k; const char *p = s;
    if (*s) { cnt = 1; for (i = 0; s[i]; i++) if (s[i] == ',') cnt++; }
    if (cnt != n) return 1;
    while (*p) {
        const char *q = p; u32 nl, dir = 0, size = 0;
        while (*q && *q != ',' && *q != '=' && *q != '/') q++;
        nl = (u32)(q - p);
        if (*q == '/') { dir = 1; q++; }
        else if (*q == '=') { q++; while (*q >= '0' && *q <= '9') size = size * 10u + (u32)(*q++ - '0'); }
        for (k = 0; k < n; k++) if (xf_ceq(e[k].nm, xf_len(e[k].nm), p, nl)) break;
        if (k == n) return 2;
        if (e[k].dir != dir || (!dir && e[k].size != size)) return 3;
        if (*q == ',') q++;
        p = q;
    }
    return 0;
}
/* the scratch root: the PC's relative name -> the NT path in o (o has room for 112 B), its length, or 0 = refused. Accepted: "h720dev/xbx/<a>[/<b>[/<c>]]" (the game folder D:)
 * and "z:/h720fs/<a>[/<b>[/<c>]]" (the level 1 rehearsal), either slash, any case in the fixed part; a part is 1 to 38 characters of 0x20..0x7E without : * ? " < > | and
 * does not start with a dot ('..' included); no empty part, no trailing slash. Everything else (saves, default.xbe, C, E, the game folder itself) is refused. */
XLF static u32 xf_pfx(const u8 *nm, u32 n, const char *pf, u32 pl)      /* the name starts with pf (case-insensitive, '\' = '/') */
{
    u32 i;
    if (n < pl) return 0;
    for (i = 0; i < pl; i++) { u32 c = nm[i] == '\\' ? '/' : nm[i]; if (xf_lcc(c) != (u32)(u8)pf[i]) return 0; }
    return 1;
}
XLF static u32 xf_root(char *o, const u8 *nm, u32 n)
{
    static const char dp[] = "h720dev/xbx/", zp[] = "z:/h720fs/", dn[] = "\\??\\D:\\h720dev\\xbx\\", zn[] = "\\??\\Z:\\h720fs\\";
    const char *on; u32 pl, ol, i, k = 0, comp = 0, parts = 1;
    if (n < 1u || n > 80u) return 0;
    if (xf_pfx(nm, n, dp, 12)) { pl = 12; on = dn; ol = 19; }
    else if (xf_pfx(nm, n, zp, 10)) { pl = 10; on = zn; ol = 14; }
    else return 0;
    if (n <= pl) return 0;
    for (i = 0; i < ol; i++) o[k++] = on[i];
    for (i = pl; i < n; i++) {
        u8 c = nm[i];
        if (c == '/' || c == '\\') { if (!comp || i + 1u == n || ++parts > 3u) return 0; comp = 0; o[k++] = '\\'; continue; }
        if (c < 0x20u || c > 0x7Eu || c == ':' || c == '*' || c == '?' || c == '"' || c == '<' || c == '>' || c == '|') return 0;
        if (++comp > 38u) return 0;
        if (comp == 1u && c == '.') return 0;
        o[k++] = (char)c;
    }
    o[k] = 0;
    return k;
}
/* a name the test itself creates (the cleanup deletes nothing else): s keep tmp a b c t u k1 k2 fstest.mrk and f + four digits */
XLF static u32 xf_known(const char *nm)
{
    static const char *const k[] = { "s", "keep", "tmp", "a", "b", "c", "t", "u", "k1", "k2", "fstest.mrk", 0 };
    u32 i, n = xf_len(nm);
    for (i = 0; k[i]; i++) if (xf_ceq(nm, n, k[i], xf_len(k[i]))) return 1;
    if (n == 5u && (nm[0] | 0x20) == 'f') { for (i = 1; i < 5u; i++) if (nm[i] < '0' || nm[i] > '9') return 0; return 1; }
    return 0;
}
/* \Device\Harddisk0\PartitionN (N 0..99): the name in o (o has room for 32 B), its length */
XLF static u32 xf_devname(char *o, u32 no)
{
    static const char pf[] = "\\Device\\Harddisk0\\Partition";
    u32 n = (u32)sizeof pf - 1u, i;
    for (i = 0; i < n; i++) o[i] = pf[i];
    if (no >= 10u) o[n++] = (char)('0' + no / 10u % 10u);
    o[n++] = (char)('0' + no % 10u); o[n] = 0;
    return n;
}
/* XF_PURE_END */

#define XF_MAXE   1200u                                      /* listing entries held (the growth step needs bytes per cluster / 64 + 44, 1068 at 64 KB) */
#define XF_E_STEP 0x4Cu                                      /* job result: a step failed (the records say which) */
#define XF_E_PART 0x4Du                                      /* job result: no partition number in the D: link */
#define XF_E_FAT  0x4Eu                                      /* job result: the FAT is not laid out as expected */
#define XF_E_FOREIGN 0x4Fu                                   /* job result: the cleanup found a name the test does not create (xf.fn, appended to the records) or no marker */
#define XF_MODEL  0x10000u                                  /* bytes of each file model */
struct xf_m { u8 *b; u32 sz; };
struct xf_ctx {
    char r[132]; u32 rl;                                     /* the scratch root, NT path */
    u32 ci, m, ms0, fk, fnt, fdet, snt, det, bpu, units;
    struct xf_m a, c;                                        /* the models of file a (b, c...) and of the file that gets replaced */
    u8 *src, *rd; struct xf_ent *ent;
    u32 seed;
    char fn[44];                                             /* the foreign name the cleanup stopped at */
};
XLD static struct xf_ctx xf;

XLF static u32 xf_ms(void) { return *(volatile u32 *)kx_export(156); }                          /* KeTickCount (ms) */
XLF static u32 xf_fail(u32 kind, u32 nt, u32 det) { xf.fk = kind; xf.fnt = nt; xf.fdet = det; return 1; }
XLF static u32 xf_st(s32 r) { xf.ci++; return r >= 0 ? 0u : xf_fail(1, (u32)r, xf.ci); }
XLF static u32 xf_p(char *o, const char *sub)                /* the root, or root + "\" + sub ('/' in sub becomes '\') */
{
    u32 n = xf.rl, i;
    xl_cpy(o, xf.r, n);
    if (sub && sub[0]) { o[n++] = '\\'; for (i = 0; sub[i]; i++) o[n++] = sub[i] == '/' ? '\\' : sub[i]; }
    o[n] = 0;
    return n;
}
XLF static s32 xf_open(const char *sub, void **h, u32 access, u32 disp, u32 dir)
{
    char p[160]; u32 n = xf_p(p, sub);
    return xw_open(p, n, h, access, disp, dir ? 0x21u : 0x60u, dir ? 0x10u : 0x80u, 3);
}
XLF static void xf_rec(u32 step, u32 kind, u32 nt, u32 ms, u32 det)
{
    u8 *r = xw->j.res + 16u * xf.m;
    *(u16 *)r = (u16)step; *(u16 *)(r + 2) = (u16)kind; *(u32 *)(r + 4) = nt; *(u32 *)(r + 8) = ms; *(u32 *)(r + 12) = det;
    xf.m++; xw->j.rl = 16u * xf.m;
}
XLF static s32 xf_io(void *h, u32 wr, u32 off, u32 n)        /* at a byte offset: from xf.src / into xf.rd; a short transfer is an error */
{
    struct tl_iosb io; unsigned long long o = off; s32 r;
    io.status = 0; io.info = 0;
    xw_busy(1);
    r = wr ? ((k_write_t)kx_export(236))(h, 0, 0, 0, &io, xf.src, n, &o) : ((k_read_t)kx_export(219))(h, 0, 0, 0, &io, xf.rd, n, &o);
    xw_busy(-1);
    xw_nt = (u32)r;
    if (r >= 0 && io.info != n) r = (s32)0xC0F00001;
    return r;
}
XLF static u32 xf_wr(void *h, struct xf_m *m, u32 off, u32 n, u32 seed)   /* write n pattern bytes at off (the model follows) */
{
    u32 i;
    for (i = 0; i < n; i++) { u8 b = xf_pat(seed, off + i); xf.src[i] = b; m->b[off + i] = b; }
    if (off + n > m->sz) m->sz = off + n;
    return xf_st(xf_io(h, 1, off, n));
}
XLF static u32 xf_trunc(void *h, struct xf_m *m, u32 size)
{
    unsigned long long e = size;
    m->sz = size;
    return xf_st(xw_setinfo(h, &e, 8, 20));                 /* FileEndOfFileInformation */
}
XLF static u32 xf_creat(const char *sub, void **h) { return xf_st(xf_open(sub, h, 0xC0110000u, 2 /* FILE_CREATE */, 0)); }
XLF static u32 xf_opn(const char *sub, void **h) { return xf_st(xf_open(sub, h, 0xC0110000u, 1, 0)); }
XLF static u32 xf_mkd(const char *sub)
{
    void *h;
    if (xf_st(xf_open(sub, &h, 0x00100001u, 2, 1))) return 1;
    xw_close(h);
    return 0;
}
XLF static u32 xf_check(const char *sub, struct xf_m *m)    /* the file: size and every byte against the model */
{
    void *h; u32 sz = 0, i;
    if (xf_st(xf_open(sub, &h, 0x80100000u, 1, 0))) return 1;
    if (!xw_size(h, &sz)) { xw_close(h); return xf_fail(1, xw_nt, 0xFFF0u); }
    if (sz != m->sz) { xw_close(h); return xf_fail(2, 0, sz); }
    if (sz) {
        if (xf_st(xf_io(h, 0, 0, sz))) { xw_close(h); return 1; }
        i = xf_cmp(xf.rd, m->b, sz);
        if (i != 0xFFFFFFFFu) { xw_close(h); return xf_fail(3, 0, i); }
    }
    xw_close(h);
    return 0;
}
/* the entries of a folder into xf.ent (not . or ..): 0 and the count, or 1 with the failure set */
XLF static s32 xf_qdir(void *h, u32 first, u32 *got)         /* one directory call into xw->dbuf: 0 and the bytes (0 = the end), or the NTSTATUS of a failing query (#780: xw_qdir turns that into "no more") */
{
    struct tl_iosb io; s32 r;
    io.status = 0; io.info = 0;
    xw_busy(1); r = ((k_qdir_t)kx_export(207))(h, 0, 0, 0, &io, xw->dbuf, sizeof xw->dbuf, 1, 0, first); xw_busy(-1);
    xw_nt = (u32)r;
    *got = 0;
    if (r == (s32)0x80000006 || r == (s32)0xC000000F) return 0;                  /* STATUS_NO_MORE_FILES, STATUS_NO_SUCH_FILE: the end */
    if (r < 0) return r;
    *got = io.info;
    return 0;
}
/* the entries of a folder into xf.ent (not . or ..): 0 and the count, or 1 with the failure set */
XLF static u32 xf_list(const char *sub, u32 *cnt)
{
    void *h; u32 first = 1, got, n = 0; s32 q;
    if (xf_st(xf_open(sub, &h, 0x00100001u, 1, 1))) return 1;
    for (;;) {
        const u8 *e = xw->dbuf;
        q = xf_qdir(h, first, &got); first = 0;
        if (q < 0) { xw_close(h); return xf_fail(1, (u32)q, 0xB0u); }
        if (!got) break;
        for (;;) {
            u32 nl = *(const u32 *)(e + 60); const char *en = (const char *)(e + 64);
            if (!(nl == 1u && en[0] == '.') && !(nl == 2u && en[0] == '.' && en[1] == '.')) {
                if (n >= XF_MAXE) { xw_close(h); return xf_fail(4, 0, 0xFFu); }
                if (nl > 43u) nl = 43u;
                xl_cpy(xf.ent[n].nm, en, nl); xf.ent[n].nm[nl] = 0;
                xf.ent[n].size = *(const u32 *)(e + 40); xf.ent[n].dir = (*(const u32 *)(e + 56) >> 4) & 1u;
                n++;
            }
            if (!*(const u32 *)e) break;
            e += *(const u32 *)e;
        }
    }
    xw_close(h);
    *cnt = n;
    return 0;
}
XLF static u32 xf_dir(const char *sub, const char *spec)   /* the listing of a folder equals the spec */
{
    u32 n, rc;
    if (xf_list(sub, &n)) return 1;
    rc = xf_spec(xf.ent, n, spec);
    return rc ? xf_fail(4, 0, rc | n << 8) : 0u;
}
XLF static u32 xf_gone(const char *sub)                      /* the name is not there (file or folder) */
{
    void *h; s32 r = xf_open(sub, &h, 0x00100000u, 1, 0), q;
    xf.ci++;
    if (r >= 0) { xw_close(h); return xf_fail(1, 0, 0xFFF1u); }                 /* still there as a file */
    q = xf_open(sub, &h, 0x00100001u, 1, 1);                                     /* a folder? (the file open says "is a directory" for one) */
    if (q >= 0) { xw_close(h); return xf_fail(1, 0, 0xFFF1u); }
    return q == (s32)0xC0000034 || q == (s32)0xC000003A ? 0u : xf_fail(1, (u32)q, 0xFFF2u);
}
XLF static s32 xf_ren(const char *from, const char *to, u32 repl, u32 dir)
{
    struct { u32 repl; void *root; struct tl_astr name; } ri; char p[160]; void *h; u32 n; s32 r;
    r = xf_open(from, &h, 0x00110000u | (dir ? 1u : 0u), 1, dir);
    if (r < 0) return r;
    n = xf_p(p, to);
    ri.repl = repl; ri.root = 0; ri.name.len = (u16)n; ri.name.max = (u16)(n + 1u); ri.name.buf = p;
    r = xw_setinfo(h, &ri, 16, 10);
    xw_close(h);
    return r;
}
XLF static s32 xf_rm(const char *sub, u32 dir)
{
    u32 d = 1; void *h; s32 r = xf_open(sub, &h, 0x00110000u | (dir ? 1u : 0u), 1, dir);
    if (r < 0) return r;
    r = xw_setinfo(h, &d, 1, 13);
    xw_close(h);
    return r;
}
XLF static u32 xf_vol(const char *p, u32 n, u32 *units)      /* bytes per cluster of the volume the folder p is on (0 = unknown), and its cluster count */
{
    void *h; u32 i[6]; struct tl_iosb io; s32 r;
    if (xw_open(p, n, &h, 0x00100001u, 1, 0x21, 0x10, 3) < 0) return 0;
    io.status = 0; io.info = 0;
    xw_busy(1); r = ((k_qinfo_t)kx_export(218))(h, &io, i, 24, 3); xw_busy(-1);                 /* FileFsSizeInformation */
    xw_close(h);
    if (r < 0) return 0;
    *units = i[0];
    return i[4] * i[5];
}
XLF static u32 xf_loopok(void)                               /* between the calls of a long step: Halo's own file work and an abort */
{
    if (xw_gate()) return 0;
    return xf_fail(1, xw_gst(), 0xA0u);
}

/* ---- the steps: 0 = passed, 1 = failed (xf.fk / fnt / fdet say how) */
XLF static u32 xf_noroot(void)                                /* the scratch root is not there: only "file not found" / "path not found" count (kind 7 if it exists, kind 1 for any other status) */
{
    void *h; char p[160]; u32 n = xf_p(p, 0); s32 r = xw_open(p, n, &h, 0x00100001u, 1, 0x21, 0x10, 3);
    xf.ci++;
    if (r >= 0) { xw_close(h); return xf_fail(7, 0, 0); }
    if (r != (s32)0xC0000034 && r != (s32)0xC000003A) return xf_fail(1, (u32)r, xf.ci);
    return 0;
}
#define XF_MRK 0x31545346u                                    /* 'FST1': the marker file's first word, then the seed */
XLF static u32 xf_s1(void)                                    /* the folders, the marker and an empty file */
{
    void *h; u32 n; char p[160];
    if (xf_noroot()) return 1;
    n = xf_p(p, 0);
    n = xw_mkdirs(p, n);
    if (n) return xf_fail(1, n, xf.ci);
    xf.bpu = xf_vol(p, xf.rl, &xf.units);
    if (xf_creat("fstest.mrk", &h)) return 1;                 /* the marker: only a folder with it may be cleaned up */
    ((u32 *)xf.src)[0] = XF_MRK; ((u32 *)xf.src)[1] = xf.seed;
    if (xf_st(xf_io(h, 1, 0, 8))) { xw_close(h); return 1; }
    xw_close(h);
    if (xf_mkd("s") || xf_creat("s/a", &h)) return 1;
    xw_close(h);
    if (xf_dir("", "s/,fstest.mrk=8") || xf_dir("s", "a=0")) return 1;
    xf.a.sz = 0;
    return xf_check("s/a", &xf.a);
}
XLF static u32 xf_s2(void)                                    /* 5000 bytes, read back */
{
    void *h;
    if (xf_opn("s/a", &h)) return 1;
    if (xf_wr(h, &xf.a, 0, 5000, xf.seed + 1u)) { xw_close(h); return 1; }
    xw_close(h);
    return xf_check("s/a", &xf.a) || xf_dir("s", "a=5000");
}
XLF static u32 xf_s3(void)                                    /* append 40000 */
{
    void *h;
    if (xf_opn("s/a", &h)) return 1;
    if (xf_wr(h, &xf.a, 5000, 40000, xf.seed + 2u)) { xw_close(h); return 1; }
    xw_close(h);
    return xf_check("s/a", &xf.a) || xf_dir("s", "a=45000");
}
XLF static u32 xf_s4(void)                                    /* overwrite at odd offsets across a cluster border, no growth (16 KB and 32 KB clusters) */
{
    void *h;
    if (xf_opn("s/a", &h)) return 1;
    if (xf_wr(h, &xf.a, 15001, 3000, xf.seed + 3u) || xf_wr(h, &xf.a, 32001, 3000, xf.seed + 4u)) { xw_close(h); return 1; }
    xw_close(h);
    return xf_check("s/a", &xf.a) || xf_dir("s", "a=45000");
}
XLF static u32 xf_s5(void)                                    /* truncate to one cluster, to 0, rewrite */
{
    void *h; u32 t = xf.bpu;
    if (!t || t >= xf.a.sz) t = xf.a.sz / 2u;
    if (xf_opn("s/a", &h)) return 1;
    if (xf_trunc(h, &xf.a, t)) { xw_close(h); return 1; }
    xw_close(h);
    if (xf_check("s/a", &xf.a)) return 1;
    if (xf_opn("s/a", &h)) return 1;
    if (xf_trunc(h, &xf.a, 0)) { xw_close(h); return 1; }
    xw_close(h);
    if (xf_check("s/a", &xf.a) || xf_dir("s", "a=0")) return 1;
    if (xf_opn("s/a", &h)) return 1;
    if (xf_wr(h, &xf.a, 0, 100, xf.seed + 5u)) { xw_close(h); return 1; }
    xw_close(h);
    return xf_check("s/a", &xf.a) || xf_dir("s", "a=100");
}
XLF static u32 xf_s6(void)                                    /* rename in place */
{
    s32 r = xf_ren("s/a", "s/b", 0, 0);
    xf.snt = (u32)r;
    if (xf_st(r)) return 1;
    return xf_dir("s", "b=100") || xf_check("s/b", &xf.a) || xf_gone("s/a");
}
XLF static u32 xf_s7(void)                                    /* replace-rename: b over c */
{
    void *h; s32 r;
    if (xf_creat("s/c", &h)) return 1;
    if (xf_wr(h, &xf.c, 0, 20, xf.seed + 6u)) { xw_close(h); return 1; }
    xw_close(h);
    if (xf_check("s/c", &xf.c) || xf_dir("s", "b=100,c=20")) return 1;
    r = xf_ren("s/b", "s/c", 1, 0);
    xf.snt = (u32)r;
    if (xf_st(r)) return 1;
    return xf_dir("s", "c=100") || xf_check("s/c", &xf.a) || xf_gone("s/b");
}
XLF static u32 xf_s8(void)                                    /* a file moves to another folder */
{
    s32 r;
    if (xf_mkd("s/t")) return 1;
    r = xf_ren("s/c", "s/t/c", 0, 0);
    xf.snt = (u32)r;
    if (xf_st(r)) return 1;
    return xf_dir("s", "t/") || xf_dir("s/t", "c=100") || xf_check("s/t/c", &xf.a) || xf_gone("s/c");
}
XLF static u32 xf_s9(void)                                    /* a folder is renamed in place */
{
    s32 r = xf_ren("s/t", "s/u", 0, 1);
    xf.snt = (u32)r;
    if (xf_st(r)) return 1;
    return xf_dir("s", "u/") || xf_dir("s/u", "c=100") || xf_check("s/u/c", &xf.a) || xf_gone("s/t");
}
XLF static u32 xf_s10(void)                                   /* a folder moves to another parent: refused with 0xC00000D4 on our kernel, success is right on another kernel */
{
    s32 r = xf_ren("s/u", "u", 0, 1);
    xf.snt = (u32)r; xf.ci++;
    if (r == (s32)0xC00000D4) {                               /* STATUS_NOT_SAME_DEVICE: nothing may have changed */
        xf.det = 0;
        return xf_dir("", "s/,fstest.mrk=8") || xf_dir("s", "u/") || xf_dir("s/u", "c=100") || xf_check("s/u/c", &xf.a) || xf_gone("u");
    }
    if (r < 0) return xf_fail(1, (u32)r, xf.ci);
    xf.det = 1;                                               /* it moved: look, then put it back for the next steps */
    if (xf_dir("", "s/,u/,fstest.mrk=8") || xf_dir("s", "") || xf_dir("u", "c=100") || xf_check("u/c", &xf.a)) return 1;
    return xf_st(xf_ren("u", "s/u", 0, 1)) || xf_dir("", "s/,fstest.mrk=8") || xf_dir("s", "u/") || xf_check("s/u/c", &xf.a);
}
XLF static void xf_name(char *o, const char *pre, u32 i)    /* "s/u/f0042" */
{
    u32 n = xf_len(pre), k;
    xl_cpy(o, pre, n); o[n++] = 'f';
    for (k = 4; k; k--) { o[n + k - 1u] = (char)('0' + i % 10u); i /= 10u; }
    o[n + 4] = 0;
}
XLF static u32 xf_s11(void)                                   /* a folder grows past its first cluster of entries (64 B each): N empty files, listed, deleted */
{
    u32 n = xf.bpu / 64u + 44u, i, c; char p[48]; void *h;
    if (!xf.bpu || n > 1100u) { xf.det = 0; xf.fk = 9; return 0; }
    xf.det = n;
    for (i = 0; i < n; i++) {
        if (!(i & 15u) && xf_loopok()) return 1;
        xf_name(p, "s/u/", i);
        if (xf_creat(p, &h)) return 1;
        xw_close(h);
    }
    if (xf_list("s/u", &c)) return 1;
    if (c != n + 1u) return xf_fail(4, 0, 1u | c << 8);
    for (i = 0, c = 0; i < n + 1u; i++) if (!xf.ent[i].dir && xf.ent[i].size == 0 && xf.ent[i].nm[0] == 'f') c++;
    if (c != n) return xf_fail(4, 0, 3u | c << 8);
    if (xf_check("s/u/c", &xf.a)) return 1;
    for (i = 0; i < n; i++) {
        if (!(i & 15u) && xf_loopok()) return 1;
        xf_name(p, "s/u/", i);
        if (xf_st(xf_rm(p, 0))) return 1;
    }
    return xf_dir("s/u", "c=100") || xf_check("s/u/c", &xf.a);
}
XLF static u32 xf_crc(const struct xf_m *m) { return ~xw_crc(0xFFFFFFFFu, m->b, m->sz); }
XLF static u32 xf_s12(void)                                   /* two small files stay (read back after a restart, and on the host kernel) */
{
    void *h; struct xf_m k1 = xf.a, k2 = xf.c; u32 c1, c2;
    k1.sz = 0; k2.sz = 0;
    if (xf_mkd("keep") || xf_creat("keep/k1", &h)) return 1;
    if (xf_wr(h, &k1, 0, 5000, xf.seed + 7u) || xf_wr(h, &k1, 5000, 1000, xf.seed + 8u)) { xw_close(h); return 1; }
    xw_close(h);
    if (xf_creat("keep/tmp", &h)) return 1;
    if (xf_wr(h, &k2, 0, 700, xf.seed + 9u)) { xw_close(h); return 1; }
    xw_close(h);
    if (xf_st(xf_ren("keep/tmp", "keep/k2", 0, 0))) return 1;
    if (xf_check("keep/k1", &k1) || xf_check("keep/k2", &k2) || xf_dir("keep", "k1=6000,k2=700")) return 1;
    c1 = xf_crc(&k1); c2 = xf_crc(&k2);
    xf_rec(1, 8, c1, 0, k1.sz); xf_rec(2, 8, c2, 0, k2.sz);
    return 0;
}
XLF static u32 xf_s13(u32 keep)                               /* delete everything the run made */
{
    if (xf_st(xf_rm("s/u/c", 0)) || xf_st(xf_rm("s/u", 1)) || xf_st(xf_rm("s", 1))) return 1;
    if (xf_dir("", keep ? "keep/,fstest.mrk=8" : "fstest.mrk=8")) return 1;
    if (!keep) { if (xf_st(xf_rm("fstest.mrk", 0)) || xf_dir("", "") || xf_st(xf_rm(0, 1)) || xf_gone(0)) return 1; }
    return 0;
}
/* cleanup, part 1 (deletes nothing): every name in the tree is one the test creates; the first other name stops it (xf.fn names it). Depth at most 4. */
XLF static u32 xf_scan(char *p, u32 n, u32 depth)
{
    char dn[8][44]; u32 nd = 0, k, got, first = 1; void *h; s32 r, q;
    if (depth > 4u || n + 46u > 160u) return XW_E_NAME;
    r = xw_open(p, n, &h, 0x00100001u, 1, 0x21, 0x10, 3);
    if (r < 0) return (u32)r;
    for (;;) {
        const u8 *en = xw->dbuf;
        q = xf_qdir(h, first, &got); first = 0;
        if (q < 0) { xw_close(h); return (u32)q; }
        if (!got) break;
        for (;;) {
            u32 nl = *(const u32 *)(en + 60); const char *nm = (const char *)(en + 64);
            if (!(nl == 1u && nm[0] == '.') && !(nl == 2u && nm[0] == '.' && nm[1] == '.')) {
                char t[44];
                if (nl > 43u) nl = 43u;
                xl_cpy(t, nm, nl); t[nl] = 0;
                if (!xf_known(t) || ((*(const u32 *)(en + 56) >> 4) & 1u && nd >= 8u)) { xl_cpy(xf.fn, t, nl + 1u); xw_close(h); return XF_E_FOREIGN; }
                if ((*(const u32 *)(en + 56) >> 4) & 1u) xl_cpy(dn[nd++], t, nl + 1u);
            }
            if (!*(const u32 *)en) break;
            en += *(const u32 *)en;
        }
    }
    xw_close(h);
    for (k = 0; k < nd; k++) {
        u32 nl = xf_len(dn[k]), st; char *w = p + n;
        *w++ = '\\'; xl_cpy(w, dn[k], nl + 1u);
        st = xf_scan(p, n + 1u + nl, depth + 1u); p[n] = 0;
        if (st) return st;
    }
    return 0;
}
/* cleanup, part 2: delete the tree below p (after xf_scan said every name is the test's own); a name that is not (it changed meanwhile) stops it, nothing more is deleted */
XLF static u32 xf_wipe(char *p, u32 n, u32 depth)
{
    struct { char nm[44]; u32 dir; } e[12]; u32 k, cnt, pass;
    if (depth > 4u || n + 46u > 160u) return XW_E_NAME;
    for (pass = 0; pass < 200u; pass++) {
        void *h; u32 got; s32 r, q; cnt = 0;
        if (!xw_gate()) return xw_gst();
        r = xw_open(p, n, &h, 0x00100001u, 1, 0x21, 0x10, 3);
        if (r < 0) return (u32)r;
        q = xf_qdir(h, 1, &got);
        while (q >= 0 && got && cnt < 12u) {
            const u8 *en = xw->dbuf;
            for (;;) {
                u32 nl = *(const u32 *)(en + 60); const char *nm = (const char *)(en + 64);
                if (!(nl == 1u && nm[0] == '.') && !(nl == 2u && nm[0] == '.' && nm[1] == '.') && cnt < 12u) {
                    if (nl > 43u) nl = 43u;
                    xl_cpy(e[cnt].nm, nm, nl); e[cnt].nm[nl] = 0; e[cnt].dir = (*(const u32 *)(en + 56) >> 4) & 1u;
                    if (!xf_known(e[cnt].nm)) { xl_cpy(xf.fn, e[cnt].nm, nl + 1u); xw_close(h); return XF_E_FOREIGN; }
                    cnt++;
                }
                if (!*(const u32 *)en) break;
                en += *(const u32 *)en;
            }
            q = cnt < 12u ? xf_qdir(h, 0, &got) : 0;
        }
        xw_close(h);
        if (q < 0) return (u32)q;
        if (!cnt) return 0;
        for (k = 0; k < cnt; k++) {
            u32 nl = xf_len(e[k].nm), d = 1, st; void *hh; char *w = p + n;
            *w++ = '\\'; xl_cpy(w, e[k].nm, nl + 1u);
            if (e[k].dir) { st = xf_wipe(p, n + 1u + nl, depth + 1u); if (st) { p[n] = 0; return st; } }
            r = xw_open(p, n + 1u + nl, &hh, 0x00110000u | (e[k].dir ? 1u : 0u), 1, e[k].dir ? 0x21u : 0x60u, e[k].dir ? 0x10u : 0x80u, 3);
            if (r >= 0) { r = xw_setinfo(hh, &d, 1, 13); xw_close(hh); }
            p[n] = 0;
            if (r < 0) return (u32)r;
        }
    }
    return XW_E_FULL;
}
XLF static u32 xf_step(u32 id, u32 keep)
{
    xf.snt = 0; xf.det = 0; xf.ci = 0;
    switch (id) {
    case 1: return xf_s1(); case 2: return xf_s2(); case 3: return xf_s3(); case 4: return xf_s4(); case 5: return xf_s5();
    case 6: return xf_s6(); case 7: return xf_s7(); case 8: return xf_s8(); case 9: return xf_s9(); case 10: return xf_s10();
    case 11: return xf_s11(); case 12: return xf_s12(); default: return xf_s13(keep);
    }
}
XLF static u32 xw_fstest(struct xw_job *j)
{
    u32 n, flags = j->a0, id, passed = 0, t0, last; const u8 *nm = xw_arg(j, 0, &n);
    xf.m = 0; xf.seed = j->a1; xf.fk = 0;
    xf.rl = xf_root(xf.r, nm, n);
    if (!xf.rl) return XW_E_NAME;
    xf.src = xw->ring; xf.rd = xw->ring + 0x10000u; xf.a.b = xw->ring + 0x20000u; xf.c.b = xw->ring + 0x30000u; xf.ent = (struct xf_ent *)(xw->ring + 0x40000u);
    xf.a.sz = 0; xf.c.sz = 0;
    xf.fn[0] = 0;
    if (flags & 4u) {                                         /* cleanup of a stopped run: only a folder with this test's marker, only names the test creates */
        char p[160]; u32 st, k = 0; void *h;
        t0 = xf_ms(); xl_cpy(p, xf.r, xf.rl + 1u);
        st = XF_E_FOREIGN;
        if (xf_open("fstest.mrk", &h, 0x80100000u, 1, 0) >= 0) {
            xf.src = xw->ring; xf.rd = xw->ring + 0x10000u;
            if (xf_io(h, 0, 0, 8) >= 0 && ((u32 *)xf.rd)[0] == XF_MRK) { st = 0; k = ((u32 *)xf.rd)[1]; }
            xw_close(h);
        }
        if (st) { xl_cpy(xf.fn, "(no fstest.mrk marker)", 23); }
        else st = xf_scan(p, xf.rl, 0);
        if (!st) st = xf_wipe(p, xf.rl, 0);
        if (!st) { s32 r = xf_rm(0, 1); st = r < 0 ? (u32)r : 0u; }
        xf_rec(14, st == XF_E_FOREIGN ? 11u : st ? 1u : 0u, st, xf_ms() - t0, k);          /* det = the seed the marker carries */
        if (st == XF_E_FOREIGN) { u32 nl = xf_len(xf.fn) + 1u; xl_cpy(j->res + j->rl, xf.fn, nl); j->rl += nl; }
        j->v0 = !st; j->v1 = st ? 14u : 0u;
        return st ? XF_E_STEP : 0u;
    }
    if (flags & 1u) {                                         /* the create must fail (write level 1 on the game partition) and nothing may appear */
        char p[160]; void *h; u32 pn = xf_p(p, 0), st; s32 r;
        t0 = xf_ms(); xf.ci = 0;
        if (xf_noroot()) { xf_rec(1, xf.fk, xf.fnt, xf_ms() - t0, xf.fdet); j->v1 = 1; return XF_E_STEP; }
        st = xw_mkdirs(p, pn);
        if (!st) {                                            /* it worked: remove only the folder just made (it was not there a moment ago; parents stay) */
            r = xf_rm(0, 1);
            xf_rec(1, 5, 0, xf_ms() - t0, r < 0 ? 2u : 1u); j->v1 = 1; return XF_E_STEP;
        }
        r = xw_open(p, pn, &h, 0x00100001u, 1, 0x21, 0x10, 3);
        if (r >= 0) { xw_close(h); xf_rec(1, 6, st, xf_ms() - t0, 0); j->v1 = 1; return XF_E_STEP; }
        if (r != (s32)0xC0000034 && r != (s32)0xC000003A) { xf_rec(1, 1, (u32)r, xf_ms() - t0, 0xF1u); j->v1 = 1; return XF_E_STEP; }
        xf_rec(1, 0, st, xf_ms() - t0, (u32)r);                                            /* det = the status of the look afterwards (not found) */
        j->v0 = 1;
        return 0;
    }
    for (id = 1; id <= 13u; id++) {
        if (id == 12u && !(flags & 2u)) { xf_rec(12, 9, 0, 0, 0); passed++; continue; }
        if (!xw_gate()) { xf.fk = 1; xf.fnt = xw_gst(); xf.fdet = 0xA1u; goto bad; }
        t0 = xf_ms();
        last = xf_step(id, (flags & 2u) != 0);
        if (last) goto bad;
        xf_rec(id, xf.fk == 9u ? 9u : 0u, xf.snt, xf_ms() - t0, xf.det);
        xf.fk = 0; passed++;
        if (id == 1u) xf_rec(0, 10, 0, 0, xf.bpu);
        if (xw->abort) { j->v0 = passed; j->v1 = id + 1u; return XW_E_ABORT; }
        continue;
    bad:
        xf_rec(id, xf.fk, xf.fnt, xf_ms() - t0, xf.fdet);
        j->v0 = passed; j->v1 = id;
        return XF_E_STEP;
    }
    j->v0 = passed; j->v1 = 0;
    return 0;
}

/* ---- FAT checksums */
XLF static u32 xf_partno(u32 *no)                             /* N of \Device\Harddisk0\PartitionN from the D: link */
{
    static char ln[] = "\\??\\D:"; char tb[260]; struct tl_astr a, t; struct tl_oattr oa; void *h = 0; s32 r; u32 i, v = 0, d = 0;
    a.len = 6; a.max = 7; a.buf = ln; oa.root = 0; oa.name = &a; oa.attr = 0x40u;
    if (((s32 (KS *)(void **, void *))kx_export(203))(&h, &oa) < 0 || !h) return 0;                       /* NtOpenSymbolicLinkObject */
    t.len = 0; t.max = sizeof tb - 1u; t.buf = tb;
    r = ((s32 (KS *)(void *, void *, u32 *))kx_export(215))(h, &t, 0);                                    /* NtQuerySymbolicLinkObject */
    xw_close(h);
    if (r < 0) return 0;
    for (i = 0; i + 9u < t.len; i++) {
        static const char pt[] = "Partition"; u32 k;
        for (k = 0; k < 9u && tb[i + k] == pt[k]; k++) ;
        if (k != 9u) continue;
        for (i += 9u; i < t.len && tb[i] >= '0' && tb[i] <= '9'; i++) { v = v * 10u + (u32)(tb[i] - '0'); d++; }
        if (!d || d > 2u) return 0;
        *no = v;
        return 1;
    }
    return 0;
}
XLF static s32 xf_rawrd(void *h, u32 lo, u32 hi, u8 *b, u32 n)
{
    struct tl_iosb io; unsigned long long o = (unsigned long long)hi << 32 | lo; s32 r;
    io.status = 0; io.info = 0;
    xw_busy(1); r = ((k_read_t)kx_export(219))(h, 0, 0, 0, &io, b, n, &o); xw_busy(-1);
    xw_nt = (u32)r;
    return r >= 0 && io.info != n ? (s32)0xC0F00001 : r;
}
XLF static u32 xw_fatsum(struct xw_job *j)
{
    char dv[40]; u32 no = 0, n, units = 0, bpu, ent, fat, region, blocks, a0 = j->a0, cnt = j->a1, k, bc, rows;
    u8 *buf; void *h; s32 r; u32 *o = (u32 *)j->res;
    if (!xf_partno(&no)) return XF_E_PART;
    n = xf_devname(dv, no);
    bpu = xf_vol("\\??\\D:\\", 7, &units);
    if (!bpu || !units) return XW_E_READ;
    ent = units < 0xFFF0u ? 2u : 4u;
    fat = ((units + 1u) * ent + 4095u) & ~4095u;
    region = 0x1000u + fat; blocks = (region + 0xFFFFu) >> 16;
    buf = (u8 *)(((u32)(xw->ring + 0x60000u) + 4095u) & ~4095u);
    r = xw_open(dv, n, &h, 0x80100000u, 1, 0x20, 0, 3);
    if (r < 0) return (u32)r;
    if (xf_rawrd(h, 0, 0, buf, 4096)) { xw_close(h); return (u32)xw_nt; }
    o[0] = ~xw_crc(0xFFFFFFFFu, buf, 4096);
    if (*(u32 *)buf != 0x58544146u) { xw_close(h); return XF_E_FAT; }                                    /* 'FATX' */
    if (xf_rawrd(h, 0x1000, 0, buf, 4096)) { xw_close(h); return (u32)xw_nt; }
    if (ent == 4u ? *(u32 *)buf != 0xFFFFFFF8u : *(u16 *)buf != 0xFFF8u) { xw_close(h); return XF_E_FAT; }   /* the media entry of the FAT */
    o[1] = region; o[2] = bpu; o[3] = units; o[4] = ent; o[5] = no; o[6] = blocks;
    rows = (sizeof j->res - 28u) / 4u;
    if (cnt > rows) cnt = rows;
    if (a0 > blocks) a0 = blocks;
    if (cnt > blocks - a0) cnt = blocks - a0;
    for (k = 0; k < cnt; k++) {
        u32 off = (a0 + k) << 16;
        bc = region - off; if (bc > 0x10000u) bc = 0x10000u;
        if (!xw_gate()) { xw_close(h); return xw_gst(); }
        if (xf_rawrd(h, off, 0, buf, bc)) { xw_close(h); return (u32)xw_nt; }
        o[7u + k] = ~xw_crc(0xFFFFFFFFu, buf, bc);
    }
    xw_close(h);
    j->rl = 28u + 4u * cnt; j->v0 = cnt; j->v1 = blocks;
    return 0;
}
