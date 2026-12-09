/* fsx.c - stage B: the shared file layer (every flavour; release ships it), the Z: cache home, the ini and the crash / debug log.
 * docs/modules/filesystem.md stage B; owner decisions O2 / O6 / O7 and D2b / D5 (sections 0.1, 6).
 *
 * #included by occ.c in every flavour BEFORE shotfs.c (which builds its folder logic on fx_*) and before seam.c. Everything here runs
 * only when a file operation is requested (a screenshot, an ini save, a cache read / write at a set change, a crash): zero cost per
 * frame, and never in a DPC (game thread at PASSIVE, synchronous). Kernel calls by ordinal from the PE export table.
 *
 * Layers:
 *  1. fx_*: open / close / checked read + write / flush / rename / delete / free space / directory walk, with the busy flag
 *     fx_busy (nonzero while a mod file call is in flight: the crash filter must not start file I/O of its own then) and a sticky
 *     "the file system reported corruption" note.
 *  2. fz_*: the Z: (Halo's own utility partition, already mounted by XAPI at boot) home Z:\h720\seam\ of ALL the mod's caches: the
 *     SEAM edge cache (*.sm) and the GEAA model cache (*.smm, D-arch-64 / #249; it was D:\aa). One shared budget, one table, one LRU.
 *     Everything there is disposable (D5): missing = the normal case (no folder, no file, Z: not mounted), never an error. Rules
 *     (section 3.3): a budget of FZ_BUDGET bytes of mod files (the size of the stock slot the five-slot patch freed, D-arch-64), the
 *     least recently used file leaves first, EXCEPT the pinned file (the loaded map's .smm, D-arch-63: never evicted, no 6 MiB cap of its
 *     own, only the budget and the floor bound it), a free-space floor of FZ_FLOOR, "never starve
 *     Halo" (its five cache slots + savegame.bin must exist with their exact sizes at the first Z: use of a boot, else the mod deletes
 *     its files and stays off Z: for the boot), no mod Z: I/O while Halo's precache runs (byte 0x2E2CE0), every .sm written as
 *     <name>.s~ and renamed over <name> when complete (the old file survives a failed or cut write; a .smm is appended in place by
 *     its module, whose header slots keep the committed state valid), a corrupt file deleted and rebuilt. D-arch-65: best effort
 *     before the deadline; GEAA does not know the 64 / 128 MB distinction. Dev / playtest builds also do the one-time cleanup of the
 *     old D:\aa (O7): a release build writes nothing to D: but D:\screenshots and D:\halo_hd.ini (D-arch-64).
 *  3. The ini (D:\halo_hd.ini): fx_ini_load / fx_ini_save. In place (FILE_OPEN_IF, never truncated) at a fixed size with a crc32
 *     trailer; a missing, partial, corrupt or unwritable file leaves the safe defaults / the settings in RAM.
 *  4. The crash and debug log (D:\crash.log, D:\debug.log), DEV / PLAYTEST BUILDS ONLY (D-arch-64: the release writes no log):
 *     fx_log_write. Fixed-size slots rewritten in place, marker line first
 *     INCOMPLETE then OK len crc (crash.log = 4 slots, the last 4 crashes; debug.log = 4 slots); no file call at all when the
 *     fault came from inside one. */
#include "helpers.h"

#pragma GCC push_options
#pragma GCC optimize("Os")                 /* cold code: size over speed */
#define FX_KS         __attribute__((stdcall))
#define FZ_BUDGET     0x02F00000u          /* 47 MiB of mod files on Z: in all (.sm + .smm): the size of Halo's cache005.map, the slot the five-slot patch freed (D-arch-64, #249; was 6 MiB, O2) */
#define FZ_SMCAP      0x600000u            /* one SEAM edge cache file stays under 6 MiB (it is not the pinned map file) */
#define FZ_FLOOR      0x400000u            /* a write needs free space >= its growth + 4 MiB (O2) */
#if defined(PLAYTEST) || defined(TELEM)
#define FX_DEV        1                    /* dev / playtest flavours: D:\crash.log, D:\debug.log, the D:\aa cleanup. A release build has no such D: path. */
#endif
#define FZ_NTAB       64u                  /* cache files tracked (more are deleted: disposable) */
#define FZ_LEAF       44u
#define FX_INI_SIZE   4000u                /* the ini file: fixed size, body padded with spaces, then "sum=XXXXXXXX\r\n" */
#define FX_INI_BODY   (FX_INI_SIZE - 14u)
#define ST_CORRUPT1   0xC0000032u          /* STATUS_DISK_CORRUPT_ERROR */
#define ST_CORRUPT2   0xC0000102u          /* STATUS_FILE_CORRUPT_ERROR */
#define ST_DISKFULL   0xC000007Fu
struct fx_astr { u16 len, max; char *buf; };
struct fx_oattr { void *root; struct fx_astr *name; u32 attr; };
struct fx_iosb { u32 status, info; };
typedef s32 (FX_KS *fx_create_t)(void **, u32, struct fx_oattr *, struct fx_iosb *, void *, u32, u32, u32, u32);
typedef s32 (FX_KS *fx_close_t)(void *);
typedef s32 (FX_KS *fx_rw_t)(void *, void *, void *, void *, struct fx_iosb *, void *, u32, void *);
typedef s32 (FX_KS *fx_qdir_t)(void *, void *, void *, void *, struct fx_iosb *, void *, u32, u32, void *, u32);
typedef s32 (FX_KS *fx_qvol_t)(void *, struct fx_iosb *, void *, u32, u32);
typedef s32 (FX_KS *fx_setinfo_t)(void *, struct fx_iosb *, void *, u32, u32);
typedef s32 (FX_KS *fx_flush_t)(void *, struct fx_iosb *);

u32 fx_busy;                               /* a mod file call is in flight (asm f_* wrappers and fx_*): the crash filter skips its own file I/O */
#if defined(TELEM) || defined(PLAYTEST)
#define FOP_IN(op, arg)         dw_fop(op, 1u, (u32)(arg), 0)           /* #670: the dw arena's file-op ring: entry / exit of every kernel file call of the mod (dev / playtest only) */
#define FOP_OUT(op, arg, st)    dw_fop(op, 2u, (u32)(arg), (u32)(st))
#else
#define FOP_IN(op, arg)
#define FOP_OUT(op, arg, st)
#endif
u32 fx_corrupt;                            /* the file system reported a corruption status (sticky for the boot): Z: stays off */
u32 fx_info;                               /* IoStatus.Information of the last open (1 opened, 2 created) */
u32 fx_last;                               /* status of the last file call (tests; the Z: writer classifies a failure by it) */
#ifdef FX_DEV
u32 fx_logs, fx_logfail, fx_logskip;       /* crash / debug log writes: complete, failed, skipped (busy / kernel fault) */
#endif
u32 fx_ini_state;                          /* ini at load: 0 missing, 1 trailer ok, 2 legacy / hand-edited / partial (parsed key by key) */
u32 fx_ini_saves, fx_ini_fail;             /* ini writes done / failed */
u32 fx_ini_status;                         /* NTSTATUS of the ini open at load (0 = opened; 0xC0000034 = no file; anything else = D: itself is unusable) */
u32 fx_dmap_state;                         /* D: check, once per boot: 0 not yet, 1 usable (untouched), 2 remapped to the XBE folder, 3 unusable and the remap failed */
u32 fx_dmap_status;                        /* NTSTATUS of the first failing open of D:\ (0xC0000013 = no media: D: is the empty DVD drive after a direct boot) */
u32 fz_state;                              /* Z: bits: FZ_OFF .. */
u32 fz_total, fz_n;                        /* bytes / files of the mod's cache files as tracked */
u32 fz_evict;                              /* LRU evictions */
#ifdef FX_DEV
u32 fz_aa_del;                             /* D:\aa files deleted by the one-time cleanup (dev / playtest builds) */
#endif
enum { FZ_OFF = 1, FZ_FULL = 2, FZ_INIT = 4, FZ_STARVE = 8 };

static char fx_pb[96];                     /* a path under construction */
static u8 fx_dbuf[2048] __attribute__((aligned(8)));                   /* directory staging buffer */

static void fx_note(s32 st) { fx_last = (u32)st; if ((u32)st == ST_CORRUPT1 || (u32)st == ST_CORRUPT2) fx_corrupt = 1; }
static u32 fx_len(const char *s) { u32 n = 0; while (s[n]) n++; return n; }
static void fx_hex(u8 *d, u32 v) { u32 i; for (i = 0; i < 8u; i++) d[i] = (u8)"0123456789ABCDEF"[v >> (28u - 4u * i) & 15u]; }
static u32 __attribute__((target("no-sse,no-mmx"))) fx_crc(const u8 *p, u32 n)   /* integer only on purpose: the fatal path (dw_fire, also from the clock ISR's hang watchdog, no FPU state saved) calls it (#594, #671) */
{
    u32 c = 0xFFFFFFFFu, i, k;
    for (i = 0; i < n; i++) { c ^= p[i]; for (k = 0; k < 8u; k++) c = (c >> 1) ^ (0xEDB88320u & (0u - (c & 1u))); }
    return ~c;
}
static u32 fx_ieq(const char *a, const char *b)   /* names equal, case-insensitive (FATX) */
{
    for (;; a++, b++) {
        u8 x = (u8)*a, y = (u8)*b;
        if (x >= 'A' && x <= 'Z') x |= 0x20u;
        if (y >= 'A' && y <= 'Z') y |= 0x20u;
        if (x != y) return 0;
        if (!x) return 1;
    }
}
static s32 fx_open(const char *p, u32 n, void **h, u32 access, u32 disp, u32 opts, u32 attr);
static void fx_close(void *h);
/* ====== D: after a direct boot  ================================================================================ */
/* A dashboard launch maps D: to the launching XBE's folder; booting straight into the XBE (the console's autoboot) leaves D: at the DVD
 * drive, so every \??\D:\ path (ini, crash.log, D:\bugs, screenshots, telemetry files) fails with STATUS_NO_MEDIA_IN_DEVICE (0xC0000013).
 * Decision: remap ONLY when D:\ does not open (a dashboard launch keeps its own link untouched; the dashboard's mapping is not
 * provably identical to "the folder of XeImageFileName" for every launch path, e.g. a DVD launch). Then: the folder of the running XBE
 * (XeImageFileName, ordinal 326, minus the file name), IoDeleteSymbolicLink(\??\D:) (ordinal 69), IoCreateSymbolicLink(\??\D:, dir)
 * (ordinal 67), the standard homebrew remap. T: / U: / Z: and Halo's own map paths are not touched. Runs from fx_ini_load (the first
 * D: read of a boot) and, as a safety net, from the first fx_open. */
static char fx_dm_dir[256];
static void fx_dmap(void)
{
    struct fx_astr *img, ln, tg; void *h; s32 r; u32 i, cut = 0;
    static char lnk[] = "\\??\\D:";
    if (fx_dmap_state) return;
    fx_dmap_state = 1;                                                       /* (set first: the probe below goes through fx_open) */
    r = fx_open("\\??\\D:\\", 7u, &h, 0x00100001u, 1, 0x21, 0x10);
    if (r >= 0) { fx_close(h); return; }
    fx_dmap_status = (u32)r; fx_dmap_state = 3;
    img = (struct fx_astr *)kx_export(326);                                      /* XeImageFileName: \Device\Harddisk0\Partition1\...\default.xbe */
    if (!img || !img->buf || !img->len) return;
    for (i = 0; i < img->len; i++) if (img->buf[i] == '\\') cut = i;
    if (!cut || cut >= sizeof fx_dm_dir) return;
    for (i = 0; i < cut; i++) fx_dm_dir[i] = img->buf[i];
    fx_dm_dir[cut] = 0;
    ln.len = 6; ln.max = 7; ln.buf = lnk; tg.len = (u16)cut; tg.max = (u16)(cut + 1u); tg.buf = fx_dm_dir;
    fx_busy++;
    ((s32 (FX_KS *)(struct fx_astr *))kx_export(69))(&ln);                       /* IoDeleteSymbolicLink (a missing link is fine) */
    r = ((s32 (FX_KS *)(struct fx_astr *, struct fx_astr *))kx_export(67))(&ln, &tg);   /* IoCreateSymbolicLink */
    fx_busy--;
    if (r < 0) return;
    r = fx_open("\\??\\D:\\", 7u, &h, 0x00100001u, 1, 0x21, 0x10);
    if (r >= 0) { fx_close(h); fx_dmap_state = 2; }
}
#if defined(PLAYTEST) || defined(TELEM)
/* (dev flavours): the LaunchDataPage for a quick-reboot launch (XLaunchNewImage's recipe): a persistent contiguous page
 * {u32 type 0xFFFFFFFF, u32 title 0, char path[] "<dir>;<name>"} that the caller stores in LaunchDataPage (ordinal 164) before
 * HalReturnToFirmware(2). pg 0 = allocate one; dir 0 = the folder of the running XBE (XeImageFileName); name 0 = the running XBE's own
 * file name. The page, or 0. Shared by telem.c (PC 'X', crash relaunch) and hang.c (boot-guard fallback). */
static u8 *fx_ldp(u8 *pg, const char *dir, const char *name)
{
    struct fx_astr *img = (struct fx_astr *)kx_export(326); u32 i, cut = 0, k = 8;
    if (!img || !img->buf || !img->len) return 0;
    if (!pg) pg = ((u8 *(FX_KS *)(u32))kx_export(165))(0x1000);                 /* MmAllocateContiguousMemory */
    if (!pg) return 0;
    ((void (FX_KS *)(void *, u32, u32))kx_export(178))(pg, 0x1000, 1);          /* MmPersistContiguousMemory */
    for (i = 0; i < 0x1000u; i++) pg[i] = 0;
    *(u32 *)pg = 0xFFFFFFFFu;
    for (i = 0; i < img->len; i++) if (img->buf[i] == '\\') cut = i;
    if (dir) for (i = 0; dir[i] && k < 508u; i++) pg[k++] = (u8)dir[i];
    else for (i = 0; i < cut && k < 508u; i++) pg[k++] = (u8)img->buf[i];
    pg[k++] = ';';
    if (name) for (i = 0; name[i] && k < 526u; i++) pg[k++] = (u8)name[i];
    else for (i = cut + 1u; i < img->len && k < 526u; i++) pg[k++] = (u8)img->buf[i];
    return pg;
}
#endif
/* p (n chars) opened with the given access / disposition / options / attributes */
static s32 fx_open(const char *p, u32 n, void **h, u32 access, u32 disp, u32 opts, u32 attr)
{
    FR_SCOPE(fx_open);
    struct fx_astr nm; struct fx_oattr oa; struct fx_iosb io; s32 r;
    nm.len = (u16)n; nm.max = (u16)(n + 1u); nm.buf = (char *)p; oa.root = 0; oa.name = &nm; oa.attr = 0x40;
    if (!fx_dmap_state) fx_dmap();
    *h = 0; io.status = 0; io.info = 0;
    FOP_IN(DW_F_OPEN, n);
    fx_busy++;
    r = ((fx_create_t)kx_export(190))(h, access, &oa, &io, 0, attr, 3, disp, opts);
    fx_busy--;
    FOP_OUT(DW_F_OPEN, n, r);
    fx_info = io.info; fx_note(r);
    if (r < 0) *h = 0;
    return r;
}
static void fx_close(void *h) { FOP_IN(DW_F_CLOSE, h); fx_busy++; ((fx_close_t)kx_export(187))(h); fx_busy--; FOP_OUT(DW_F_CLOSE, h, 0); }
static s32 fx_setinfo(void *h, void *info, u32 len, u32 cls)
{
    struct fx_iosb io; s32 r;
    FOP_IN(DW_F_SETINFO, cls);
    fx_busy++; r = ((fx_setinfo_t)kx_export(226))(h, &io, info, len, cls); fx_busy--;
    FOP_OUT(DW_F_SETINFO, cls, r);
    fx_note(r); return r;
}
static void fx_unlink(void *h) { u32 d = 1; fx_setinfo(h, &d, 1, 13); }       /* FileDispositionInformation: delete on close (needs DELETE access) */
/* n bytes at byte offset *at (a LARGE_INTEGER pointer) or the file position (at 0). 1 = all n moved. */
static u32 fx_io(void *h, u32 wr, void *p, u32 n, const u32 *at)
{
    FR_SCOPE(fx_io);
    struct fx_iosb io; s32 r;
    io.status = 0; io.info = 0;
    FOP_IN(wr ? DW_F_WRITE : DW_F_READ, n);
    fx_busy++;
    r = ((fx_rw_t)kx_export(wr ? 236 : 219))(h, 0, 0, 0, &io, p, n, (void *)at);
    fx_busy--;
    FOP_OUT(wr ? DW_F_WRITE : DW_F_READ, n, r);
    fx_note(r);
    return r >= 0 && io.info == n;
}
/* an ASYNCHRONOUS read on h (opened without FILE_SYNCHRONOUS_IO_*; with FILE_NO_INTERMEDIATE_BUFFERING the offset and n are
 * sector multiples): n bytes at *at into p. The status: 0x103 (STATUS_PENDING) = in flight, the kernel writes io->status / io->info when
 * the read completes (poll io->status; io and p must stay valid until then). Any other status: io holds the result now. */
static s32 fx_aread(void *h, struct fx_iosb *io, void *p, u32 n, const u32 *at)
{
    s32 r;
    io->status = 0x103u; io->info = 0;
    FOP_IN(DW_F_READ, n);
    fx_busy++; r = ((fx_rw_t)kx_export(219))(h, 0, 0, 0, io, p, n, (void *)at); fx_busy--;
    FOP_OUT(DW_F_READ, n, r);
    if (r != 0x103) { fx_note(r); if (io->status == 0x103u) io->status = (u32)r; }
    return r;
}
/* read up to n bytes: the count moved (0 on an error / EOF) */
static u32 fx_rd(void *h, void *p, u32 n)
{
    FR_SCOPE(fx_rd);
    struct fx_iosb io; s32 r;
    io.status = 0; io.info = 0;
    FOP_IN(DW_F_READ, n);
    fx_busy++; r = ((fx_rw_t)kx_export(219))(h, 0, 0, 0, &io, p, n, 0); fx_busy--;
    FOP_OUT(DW_F_READ, n, r);
    fx_note(r);
    return r >= 0 && io.info <= n ? io.info : 0u;
}
static u32 fx_flush(void *h)
{
    struct fx_iosb io; s32 r;
    FOP_IN(DW_F_FLUSH, 0);
    fx_busy++; r = ((fx_flush_t)kx_export(198))(h, &io); fx_busy--;
    FOP_OUT(DW_F_FLUSH, 0, r);
    fx_note(r); return r >= 0;
}
/* rename the open file h to the full path p (n chars) over an existing file (replace) or not; the status */
static s32 fx_rename(void *h, const char *p, u32 n, u32 replace)
{
    struct { u32 repl; void *root; struct fx_astr name; } ri;
    ri.repl = replace; ri.root = 0; ri.name.len = (u16)n; ri.name.max = (u16)(n + 1u); ri.name.buf = (char *)p;
    return fx_setinfo(h, &ri, 16, 10);                    /* FileRenameInformation (as telem.c tl_rename) */
}
/* delete p (a file or an empty folder). 0 = gone (deleted or never there), 1 = could not be deleted (open elsewhere, folder not empty) */
static u32 fx_rm(const char *p, u32 n, u32 isdir)
{
    void *h; s32 r = fx_open(p, n, &h, 0x00110000u | (isdir ? 1u : 0u), 1 /* FILE_OPEN */, isdir ? 0x21u : 0x60u, isdir ? 0x10u : 0x80u);
    if (r < 0) return (r == (s32)0xC0000034 || r == (s32)0xC000003A || r == (s32)0xC0000033) ? 0u : 1u;     /* not found: nothing to delete */
    { u32 d = 1; r = fx_setinfo(h, &d, 1, 13); }
    fx_close(h);
    return r < 0 ? 1u : 0u;
}
/* free bytes of the volume of the open handle h: 1 and *av, or 0 when the query is refused */
static u32 fx_avail(void *h, unsigned long long *av)
{
    u32 i[6]; struct fx_iosb io; s32 r; u32 bpu;
    io.status = 0; io.info = 0;
    FOP_IN(DW_F_QVOL, 0);
    fx_busy++; r = ((fx_qvol_t)kx_export(218))(h, &io, i, 24, 3); fx_busy--;      /* FileFsSizeInformation: total (8), available (8), sectors / unit, bytes / sector */
    FOP_OUT(DW_F_QVOL, 0, r);
    fx_note(r);
    if (r < 0) return 0;
    bpu = i[4] * i[5];
    if (!bpu) return 0;
    *av = ((unsigned long long)i[3] << 32 | i[2]) * bpu;
    return 1;
}
/* one NtQueryDirectoryFile call on the open folder h into buf; the bytes returned (0 = no more / error) */
static u32 fx_qdir(void *h, void *buf, u32 blen, u32 first)
{
    struct fx_iosb io; s32 r;
    io.status = 0; io.info = 0;
    FOP_IN(DW_F_QDIR, first);
    fx_busy++; r = ((fx_qdir_t)kx_export(207))(h, 0, 0, 0, &io, buf, blen & ~3u, 1, 0, first); fx_busy--;      /* FileDirectoryInformation */
    FOP_OUT(DW_F_QDIR, first, r);
    fx_note(r);
    return r < 0 ? 0u : io.info;
}
/* entry fields of FILE_DIRECTORY_INFORMATION */
#define FXE_NEXT(e)   (*(u32 *)(e))
#define FXE_TIME(e)   ((unsigned long long)*(u32 *)((e) + 24) | (unsigned long long)*(u32 *)((e) + 28) << 32)    /* LastWriteTime */
#define FXE_SIZE(e)   (*(u32 *)((e) + 40))                                                                       /* EndOfFile (low) */
#define FXE_ATTR(e)   (*(u32 *)((e) + 56))
#define FXE_NLEN(e)   (*(u32 *)((e) + 60))
#define FXE_NAME(e)   ((const char *)((e) + 64))
typedef u32 (*fx_each_t)(const u8 *e, void *ctx);
/* the entries of folder p (n chars), cb for each real entry (not . / ..; cb returns 1 to stop): the count, or 0xFFFFFFFF when the folder cannot be opened */
static u32 fx_each(const char *p, u32 n, fx_each_t cb, void *ctx, u32 maxent)
{
    void *h; u32 first = 1, cnt = 0, got;
    if (fx_open(p, n, &h, 0x00100001u, 1, 0x21, 0x10) < 0) return 0xFFFFFFFFu;
    for (;;) {
        const u8 *e = fx_dbuf;
        got = fx_qdir(h, fx_dbuf, sizeof fx_dbuf, first); first = 0;
        if (!got) break;
        for (;;) {
            u32 nl = FXE_NLEN(e); const char *nm = FXE_NAME(e);
            if (!(nl == 1u && nm[0] == '.') && !(nl == 2u && nm[0] == '.' && nm[1] == '.')) {
                cnt++;
                if (cb(e, ctx) || cnt >= maxent) goto done;
            }
            if (!FXE_NEXT(e)) break;
            e += FXE_NEXT(e);
        }
    }
done:
    fx_close(h);
    return cnt;
}

/* ====== Z: the cache home ================================================================================================= */
struct fz_ent { char name[FZ_LEAF]; u32 size; unsigned long long stamp; };
static struct fz_ent fz_tab[FZ_NTAB];
static unsigned long long fz_clock;
static char fz_pin[FZ_LEAF];                 /* the loaded map's model file (.smm): never evicted (D-arch-63); set by fz_mok */
/* P2b uses these entry points for v4 pages; unused attributes also permit cache-free experimental builds. */
static const char fz_root[] = "\\??\\Z:\\", fz_home[] = "\\??\\Z:\\h720", fz_dir[] = "\\??\\Z:\\h720\\seam";
static u32 fz_dirp(const char *leaf)      /* fx_pb = Z:\h720\seam\<leaf> (or the folder alone: leaf 0) */
{
    u32 k = str_cat(fx_pb, 0, fz_dir);
    if (leaf) { fx_pb[k++] = '\\'; k = str_cat(fx_pb, k, leaf); }
    return k;
}
static u32 fz_find(const char *leaf) { u32 i; for (i = 0; i < fz_n; i++) if (fx_ieq(fz_tab[i].name, leaf)) return i; return 0xFFFFFFFFu; }
static void fz_drop(u32 i) { fz_total -= fz_tab[i].size; fz_tab[i] = fz_tab[--fz_n]; }
static u32 fz_loading(void) { return *(volatile u8 *)0x2E2CE0; }       /* Halo's precache / cache thread decompressing (M): no mod Z: I/O meanwhile */
static u32 fz_busy(void) { return fz_loading(); }

/* the walk of Z:\h720\seam (mode 0: .sm and .smm files into the table, .s~ leftovers and files beyond the table collected for deletion;
 * mode 1: every file collected; mode 2 (D:\aa, dev builds): .sm and .smm files collected) */
struct fz_scanctx { char del[FZ_NTAB][FZ_LEAF]; u32 ndel, mode; };
static struct fz_scanctx fz_c;
static u32 fz_sfx(const char *s, u32 n, const char *x)       /* the name (n chars) ends with x (case-insensitive) */
{
    u32 k = fx_len(x);
    return n > k && fx_ieq(s + n - k, x);
}
static u32 fz_scan_cb(const u8 *e, void *ctx)
{
    struct fz_scanctx *c = (struct fz_scanctx *)ctx; u32 nl = FXE_NLEN(e), i; const char *nm = FXE_NAME(e);
    char leaf[FZ_LEAF];
    if (nl >= FZ_LEAF || (FXE_ATTR(e) & 0x10u)) return 0;
    for (i = 0; i < nl; i++) leaf[i] = nm[i];
    leaf[nl] = 0;
    if (c->mode == 0u && (fz_sfx(leaf, nl, ".sm") || fz_sfx(leaf, nl, ".smm")) && fz_n < FZ_NTAB) {
        struct fz_ent *t = &fz_tab[fz_n++];
        for (i = 0; i <= nl; i++) t->name[i] = leaf[i];
        t->size = FXE_SIZE(e); t->stamp = FXE_TIME(e); fz_total += t->size;
        if (t->stamp > fz_clock) fz_clock = t->stamp;
        return 0;
    }
    if (c->mode == 0u && !fz_sfx(leaf, nl, ".sm") && !fz_sfx(leaf, nl, ".smm") && !fz_sfx(leaf, nl, ".s~")) return 0;      /* a foreign name: left alone */
    if (c->mode == 2u && !fz_sfx(leaf, nl, ".sm") && !fz_sfx(leaf, nl, ".smm")) return 0;
    if (c->ndel < FZ_NTAB) { for (i = 0; i <= nl; i++) c->del[c->ndel][i] = leaf[i]; c->ndel++; }
    return 0;
}
/* delete the collected names of folder dir (n chars): each one that goes counts into *cnt */
static void fz_del_list(const char *dir, u32 *cnt)
{
    u32 i, k;
    for (i = 0; i < fz_c.ndel; i++) {
        k = str_cat(fx_pb, 0, dir); fx_pb[k++] = '\\'; k = str_cat(fx_pb, k, fz_c.del[i]);
        if (!fx_rm(fx_pb, k, 0) && cnt) (*cnt)++;
    }
}
/* every file of a folder in passes of <= FZ_NTAB names (a bounded number of passes), then the folder itself when it is empty */
static void fz_clear_dir(const char *dir, u32 mode, u32 *cnt)
{
    u32 pass;
    for (pass = 0; pass < 4u; pass++) {
        fz_c.ndel = 0; fz_c.mode = mode;
        if (fx_each(dir, fx_len(dir), fz_scan_cb, &fz_c, 256u) == 0xFFFFFFFFu || !fz_c.ndel) break;
        fz_del_list(dir, cnt);
    }
    fx_rm(dir, fx_len(dir), 1);
}
/* slots Halo pre-allocates at boot on its partition: name, exact size (proposal section 3.2). Five cache slots: the patched boot loop
 * (D-arch-64, #244) creates cache000..004 only and deletes cache005; a cache005.map that is still there (an unpatched boot made it) is
 * not required and not touched: the mod never deletes Halo's files. */
#define FZ_NSLOT 6u
#define FZ_SLOTALL ((1u << FZ_NSLOT) - 1u)
static const struct { const char *n; u32 sz; } fz_slots[FZ_NSLOT] = {
    { "cache000.map", 0x11600000u }, { "cache001.map", 0x11600000u }, { "cache002.map", 0x02300000u }, { "cache003.map", 0x02F00000u },
    { "cache004.map", 0x02F00000u }, { "savegame.bin", 0x00380000u } };
static u32 fz_root_cb(const u8 *e, void *ctx)
{
    u32 *ok = (u32 *)ctx, i, nl = FXE_NLEN(e); char leaf[FZ_LEAF];
    if (nl >= FZ_LEAF || (FXE_ATTR(e) & 0x10u)) return 0;
    for (i = 0; i < nl; i++) leaf[i] = FXE_NAME(e)[i];
    leaf[nl] = 0;
    for (i = 0; i < FZ_NSLOT; i++) if (fx_ieq(leaf, fz_slots[i].n) && FXE_SIZE(e) == fz_slots[i].sz) *ok |= 1u << i;
    return *ok == FZ_SLOTALL;
}
/* the first Z: use of a boot: the old D:\aa cleanup (O7), is Z: there, Halo's slots intact (else the mod's files go and Z: stays off),
 * the cache files already there (table, leftovers deleted). 1 = Z: usable. A missing Z: / folder is the normal case, never an error. */
static u32 fz_init(void)
{
    u32 ok = 0, n;
    if (fz_loading() || fx_corrupt) return 0;
    if (fz_state & FZ_INIT) return !(fz_state & FZ_OFF);
    fz_state |= FZ_INIT;
#ifdef FX_DEV
    fz_clear_dir("\\??\\D:\\aa", 2u, &fz_aa_del);                  /* O7 (dev / playtest builds only): the mod's own old caches, once (a missing folder costs one refused open) */
#endif
    if (fx_corrupt) { fz_state |= FZ_OFF; return 0; }
    n = fx_each(fz_root, fx_len(fz_root), fz_root_cb, &ok, 512u);
    if (n == 0xFFFFFFFFu) { fz_state |= FZ_OFF; return 0; }       /* Z: not mounted */
    if (ok != FZ_SLOTALL) { fz_state |= FZ_OFF | FZ_STARVE; fz_clear_dir(fz_dir, 1u, 0); fx_rm(fz_home, fx_len(fz_home), 1); fz_n = 0; fz_total = 0; return 0; }
    fz_c.ndel = 0; fz_c.mode = 0;
    fx_each(fz_dir, fx_len(fz_dir), fz_scan_cb, &fz_c, 512u);       /* (no folder yet: the normal case) */
    fz_del_list(fz_dir, 0);
    return 1;
}
/* the least recently used file other than keep: deleted and dropped from the table. 0 = none left */
static u32 fz_evict_one(const char *keep)
{
    u32 i, b = 0xFFFFFFFFu, k;
    for (i = 0; i < fz_n; i++)
        if (!(keep && fx_ieq(fz_tab[i].name, keep)) && !(fz_pin[0] && fx_ieq(fz_tab[i].name, fz_pin)) && (b == 0xFFFFFFFFu || fz_tab[i].stamp < fz_tab[b].stamp)) b = i;
    if (b == 0xFFFFFFFFu) return 0;
    k = fz_dirp(fz_tab[b].name);
    if (fx_rm(fx_pb, k, 0)) return 0;
    fz_drop(b); fz_evict++;
    return 1;
}
/* open the cache file leaf for reading. 0 = miss; *why 1: not tried (Halo's precache is running, or Halo's slots were missing) */
static __attribute__((unused)) void *fz_ropen(const char *leaf, u32 *why)
{
    void *h; u32 k, i;
    *why = 0;
    if (fz_loading() || fx_corrupt || (fz_state & FZ_OFF)) { *why = 1; return 0; }
    if (!fz_init()) { if (fz_state & FZ_STARVE) *why = 1; return 0; }
    k = fz_dirp(leaf);
    if (fx_open(fx_pb, k, &h, 0x80100000u, 1, 0x60, 0x80) < 0) return 0;
    i = fz_find(leaf); if (i != 0xFFFFFFFFu) fz_tab[i].stamp = ++fz_clock;
    return h;
}
/* a cache file that failed validation: deleted, dropped from the table */
static __attribute__((unused)) void fz_rbad(const char *leaf)
{
    u32 k = fz_dirp(leaf), i = fz_find(leaf);
    fx_rm(fx_pb, k, 0);
    if (i != 0xFFFFFFFFu) fz_drop(i);
}
/* every cache file of the mod (two bad files in a boot: the file system is not to be trusted) */
static __attribute__((unused)) void fz_wipe(void) { fz_n = 0; fz_total = 0; fz_clear_dir(fz_dir, 1u, 0); }
/* leaf is bytes long now (0 = gone): the table's size and use time follow (a new file takes a free entry; none free: not tracked, the next boot's scan finds it) */
static __attribute__((noinline, noclone)) void fz_note(const char *leaf, u32 bytes)
{
    u32 i = fz_find(leaf), k;
    if (i == 0xFFFFFFFFu) {
        if (!bytes || fz_n >= FZ_NTAB) return;
        i = fz_n++; fz_tab[i].size = 0;
        for (k = 0; (fz_tab[i].name[k] = leaf[k]) != 0; k++) ;
    }
    fz_total = fz_total - fz_tab[i].size + bytes; fz_tab[i].size = bytes; fz_tab[i].stamp = ++fz_clock;
    if (!bytes) fz_drop(i);
}
/* the folders Z:\h720 and Z:\h720\seam exist. 0 = could not be made (a full volume sets FZ_FULL) */
static u32 fz_mkdirs(void)
{
    void *h;
    if (fx_open(fz_home, fx_len(fz_home), &h, 0x00100001u, 3 /* FILE_OPEN_IF */, 0x21, 0x10) < 0
        || (fx_close(h), fx_open(fz_dir, fx_len(fz_dir), &h, 0x00100001u, 3, 0x21, 0x10)) < 0) { if (fx_last == ST_DISKFULL) fz_state |= FZ_FULL; return 0; }
    fx_close(h);
    return 1;
}
/* room for leaf to be bytes long on the volume, grow of them new: the SHARED budget (the other files go, least recently used first; never leaf, never the pinned map's
 * file: when only those are left and they exceed the budget it is refused), then the free-space floor (the mod's own oldest files go back first).
 * 0 = room; 1 = over the budget; 2 = the floor / volume full (FZ_FULL: no retry this boot); 3 = Z:\ does not open (FZ_OFF) */
static __attribute__((noinline, noclone)) u32 fz_admit(const char *leaf, u32 bytes, u32 grow)
{
    void *hr; u32 i, j, k, ok = 1; unsigned long long av;
    if (fz_find(leaf) == 0xFFFFFFFFu && fz_n >= FZ_NTAB && !fz_evict_one(leaf)) return 1;
    for (i = 0; i < FZ_NTAB; i++) {                              /* the budget: the file replaced counts as gone */
        j = fz_find(leaf);
        if (fz_total - (j != 0xFFFFFFFFu ? fz_tab[j].size : 0u) + bytes <= FZ_BUDGET || !fz_evict_one(leaf)) break;
    }
    j = fz_find(leaf);
    if (fz_total - (j != 0xFFFFFFFFu ? fz_tab[j].size : 0u) + bytes > FZ_BUDGET) return 1;
    k = str_cat(fx_pb, 0, fz_root);
    if (fx_open(fx_pb, k, &hr, 0x00100001u, 1, 0x21, 0x10) < 0) { fz_state |= FZ_OFF; return 3; }
    for (i = 0; i <= FZ_NTAB; i++) {                             /* the floor: free space >= the growth + 4 MiB */
        if (!fx_avail(hr, &av)) { ok = 0; break; }
        if (av >= (unsigned long long)grow + FZ_FLOOR) break;
        if (!fz_evict_one(leaf)) { ok = 0; break; }
    }
    fx_close(hr);
    if (!ok) { fz_state |= FZ_FULL; return 2; }
    return 0;
}
/* the model cache (.smm, the GEAA module; one file per map, appended in place by the module) of the map whose file is leaf: Z: is usable (the first use of a boot runs fz_init)
 * and the file is the PINNED one from here on, marked used now. 1 = go on (the path is fz_dirp(leaf)) */
static __attribute__((unused, noinline, noclone)) u32 fz_mok(const char *leaf)
{
    u32 i;
    if (fz_loading() || fx_corrupt || !fz_init()) return 0;
    for (i = 0; (fz_pin[i] = leaf[i]) != 0; i++) ;
    i = fz_find(leaf);
    if (i != 0xFFFFFFFFu) fz_tab[i].stamp = ++fz_clock;
    return 1;
}
/* the model file leaf is to grow to bytes (grow of them new): 1 = go on, the budget / floor / folders are in place and the table counts bytes for it. The pinned file may take the
 * whole budget (the others leave); a file larger than the budget, or a volume that is full, is refused. */
static __attribute__((unused, noinline, noclone)) u32 fz_mbegin(const char *leaf, u32 bytes, u32 grow)
{
    if (!fz_mok(leaf) || (fz_state & (FZ_OFF | FZ_FULL)) || bytes > FZ_BUDGET || fz_admit(leaf, bytes, grow) || !fz_mkdirs()) return 0;
    fz_note(leaf, bytes);
    return 1;
}
/* begin the cache file leaf of est bytes: a handle on <leaf minus .sm>.s~ (write + delete access) or 0 with *why:
 * 1 Z: not there / off (quiet), 2 Halo's precache is running (try again later), 3 refused: budget / floor / full, 4 create failed,
 * 5 Halo's slots were missing (the mod's files are gone, Z: stays off: counted as a yield) */
static __attribute__((unused)) void *fz_wbegin(const char *leaf, u32 est, u32 *why)
{
    void *h; u32 k, i;
    *why = 1;
    if (fz_loading()) { *why = 2; return 0; }
    if (fx_corrupt) return 0;
    if (!fz_init() || (fz_state & (FZ_OFF | FZ_FULL))) { *why = (fz_state & FZ_STARVE) ? 5u : 1u; return 0; }          /* (full / off after the first refusal: quiet, no retry) */
    *why = 3;
    if (est > FZ_SMCAP) return 0;
    i = fz_admit(leaf, est, est);
    if (i) { if (i == 3u) *why = 1; return 0; }
    *why = 4;
    if (!fz_mkdirs()) return 0;
    k = fz_dirp(leaf); fx_pb[k - 1u] = '~';                    /* <base>.sm -> <base>.s~ (same length: FATX allows 42 characters) */
    if (fx_open(fx_pb, k, &h, 0x40110000u, 5 /* FILE_OVERWRITE_IF */, 0x60, 0x80) < 0) { if (fx_last == ST_DISKFULL) fz_state |= FZ_FULL; if (fx_corrupt) fz_state |= FZ_OFF; return 0; }
    return h;
}
/* finish the write: ok = every byte went (the flush and the rename over the real file decide); else the .s~ is deleted and the old file stays.
 * bytes = the file size. Closes h. 1 = the cache file is in place. */
static __attribute__((unused)) u32 fz_wend(void *h, const char *leaf, u32 ok, u32 bytes)
{
    u32 k;
    if (!ok && fx_last == ST_DISKFULL) fz_state |= FZ_FULL;
    if (ok) ok = fx_flush(h);
    if (ok) { k = fz_dirp(leaf); ok = fx_rename(h, fx_pb, k, 1) >= 0; }
    if (!ok) { if (fx_last == ST_DISKFULL) fz_state |= FZ_FULL; fx_unlink(h); }
    fx_close(h);
    if (fx_corrupt) fz_state |= FZ_OFF;
    if (ok) fz_note(leaf, bytes);
    return ok;
}

/* ====== the ini =========================================================================================================== */
static const char fx_ini_path[] = "\\??\\D:\\halo_hd.ini";
/* D-arch-77 (#288): V-sync OFF (uncapped) is gone, so the VSYNC rows count ON 0 / SOFT 1 / ADAPTIVE 2 (the list position) under the keys
 * vsyn3_menu / vsyn3_sp / vsyn3_mp. An older ini's `vsync_*=v` (0 OFF 1 ON 2 SOFT 3 ADAPTIVE) is rewritten in place, same length, as
 * `vsyn3_*=v'` with v' = v ? v - 1 : 0, so OFF loads as ON and SOFT / ADAPTIVE keep their choice. b = the line start, j = the first
 * digit, d = past the last digit. Values past ADAPTIVE end up past the list: the asm ini_load drops them (the row stays ON). */
static void fx_ini_vs3(u8 *b, u32 s, u32 j, u32 d)
{
    u32 i, v = 0;
    for (i = 0; i < 6u; i++) if (b[s + i] != (u8)"vsync_"[i]) return;
    b[s + 4u] = '3';
    for (i = j; i < d; i++) v = v * 10u + (u32)(b[i] - '0');
    if (v) v--;
    for (i = d; i > j; i--) { b[i - 1u] = (u8)('0' + v % 10u); v /= 10u; }
}
/* make the text safe for the asm parser: cut at the first NUL; a line stays only as `key=<1..9 digits>` (then end of line, space or ';')
 * or as a comment / blank; anything else becomes a comment (so `res=abc` is not read as `res=0`, a number cannot wrap) */
static void fx_ini_clean(u8 *b, u32 n)
{
    u32 i = 0, s, e, j, d, ok;
    while (i < n) {
        s = i; while (i < n && b[i] != 0x0A) i++;
        e = i;
        if (s < e && b[s] != ';' && b[s] != ' ' && b[s] != 0x0D) {
            for (j = s; j < e && b[j] != '='; j++) ;
            ok = 0;
            if (j < e) {
                d = ++j; while (d < e && b[d] >= '0' && b[d] <= '9') d++;
                ok = d > j && d - j <= 9u && (d == e || b[d] == 0x0D || b[d] == ' ' || b[d] == ';');
            }
            if (!ok) b[s] = ';';
            else fx_ini_vs3(b, s, j, d);
        }
        i++;
    }
}
/* read D:\halo_hd.ini into buf (cap bytes, NUL terminated, cleaned). The length; 0 when missing. fx_ini_state tells how clean it was. */
#if defined(PLAYTEST) || defined(TELEM)
void hg_ini(const u8 *ini);                                                  /* hang.c (#192): the ini's hang_s and the boot guard, once the ini is read */
static u32 fx_ini_load0(u8 *buf, u32 cap);
u32 fx_ini_load(u8 *buf, u32 cap) { u32 n = fx_ini_load0(buf, cap); hg_ini(buf); return n; }
static u32 fx_ini_load0(u8 *buf, u32 cap)
#else
static u32 fx_ini_load0(u8 *buf, u32 cap);
u32 fx_ini_load(u8 *buf, u32 cap) { u32 n = fx_ini_load0(buf, cap); rc_arm(); return n; }   /* release (#290, D-arch-78): once per boot, arms the kernel-stop reset (crash_rel.c) */
static u32 fx_ini_load0(u8 *buf, u32 cap)
#endif
{
    void *h; u32 n, i, k, sum = 0;
    fx_ini_state = 0; buf[0] = 0;
    fx_dmap();                                                               /* D: usable before anything reads it */
    fx_ini_status = (u32)fx_open(fx_ini_path, fx_len(fx_ini_path), &h, 0x80100000u, 1, 0x60, 0x80);
    if ((s32)fx_ini_status < 0) return 0;
    n = fx_rd(h, buf, cap - 1u);
    fx_close(h);
    for (i = 0; i < n && buf[i]; i++) ;
    n = i; buf[n] = 0;
    fx_ini_state = 2;
    if (n >= FX_INI_SIZE && buf[FX_INI_BODY] == 's' && buf[FX_INI_BODY + 1u] == 'u' && buf[FX_INI_BODY + 2u] == 'm' && buf[FX_INI_BODY + 3u] == '=') {
        for (k = 0; k < 8u; k++) { u8 c = buf[FX_INI_BODY + 4u + k] | 0x20u; sum = sum << 4 | (u32)(c <= '9' ? c - '0' : c - 'a' + 10); }
        if (sum == fx_crc(buf, FX_INI_BODY)) { fx_ini_state = 1; n = FX_INI_SIZE; buf[n] = 0; }   /* the saved text ends here: stale bytes of an older, longer file never count */
    }
    fx_ini_clean(buf, n);
    return n;
}
/* write the ini text (len bytes in buf, which has 4096 bytes) in place: fixed FX_INI_SIZE, padded, crc32 trailer; never truncated first.
 * 1 = saved; 0 = not (full / read-only / refused: the settings stay in RAM; a file this call created is deleted again) */
u32 fx_ini_save(u8 *buf, u32 len)
{
    void *h; u32 i, ok = 0;
    if (len <= FX_INI_BODY) {
        for (i = len; i < FX_INI_BODY; i++) buf[i] = ' ';
        buf[FX_INI_BODY] = 's'; buf[FX_INI_BODY + 1u] = 'u'; buf[FX_INI_BODY + 2u] = 'm'; buf[FX_INI_BODY + 3u] = '=';
        fx_hex(buf + FX_INI_BODY + 4u, fx_crc(buf, FX_INI_BODY));
        buf[FX_INI_SIZE - 2u] = 0x0D; buf[FX_INI_SIZE - 1u] = 0x0A;
        if (fx_open(fx_ini_path, fx_len(fx_ini_path), &h, 0x40110000u, 3 /* FILE_OPEN_IF: no truncate */, 0x60, 0x80) >= 0) {
            u32 created = fx_info == 2u;
            ok = fx_io(h, 1, buf, FX_INI_SIZE, 0);
            if (ok) fx_flush(h);
            else if (created) fx_unlink(h);
            fx_close(h);
        }
    }
    if (ok) fx_ini_saves++; else fx_ini_fail++;
    return ok;
}

/* ====== the crash / debug log (dev / playtest builds only: a release build writes no log, D-arch-64) ===================== */
/* The asm crash filter (70_crash.asm) names its two files by these and calls fx_log_write in EVERY flavour. A release build has empty
 * names and a fx_log_write that opens nothing: no D: path is in the image, the filter still runs, still returns, still keeps its crumbs. */
#ifdef FX_DEV
const char fx_crash_path[] = "\\??\\D:\\crash.log", fx_debug_path[] = "\\??\\D:\\debug.log";
#else
const char fx_crash_path[1], fx_debug_path[1];
#endif
#ifdef FX_DEV
/* crash.log and debug.log share the in-place history: four 16 KB slots, a 64-byte
 * marker per slot and a newest-slot header in slot 0's last 64 bytes. No truncation or
 * allocation after preallocation. Commit order: INCOMPLETE, body, flush, OK, flush, header,
 * flush. Readers scan OK markers if the header is torn/stale. Failed writes never retry in
 * another slot: in particular slot 0 may hold the previous newest crash. Legacy single-slot
 * markers have seq 0; missing slots are preallocated best-effort after the first report.
 * buf has size bytes (the existing crash buffer); padding/preallocation reuses it.
 * 2 = skipped (file I/O in flight), 1 = committed slot, 0 = failed. */
static void fx_log_mark(u8 *mk, const char *txt, u32 dbg, u32 seq)
{
    u32 i;
    for (i = 0; i < 64u; i++) mk[i] = ' ';
    for (i = 0; txt[i]; i++) mk[i] = (u8)txt[i];
    if (dbg) mk[5] = 'D', mk[6] = 'E', mk[7] = 'B', mk[8] = 'U', mk[9] = 'G';
    mk[40] = 's'; mk[41] = 'e'; mk[42] = 'q'; mk[43] = '='; fx_hex(mk + 44, seq);
    mk[62] = 0x0D; mk[63] = 0x0A;
}
static u32 fx_slot_write(void *h, u32 slot, u8 *buf, u32 len, u32 size, u32 seq, u32 dbg)
{
    u8 mk[64]; u32 i, c, ok, base = slot * size, pend = slot ? size : size - 64u, at0[2], at[2];
    at0[0] = base; at0[1] = 0; at[0] = base + 64u; at[1] = 0;
    fx_log_mark(mk, "H720 CRASH INCOMPLETE", dbg, seq);
    ok = fx_io(h, 1, mk, 64, at0) && fx_io(h, 1, buf, len, at);
    if (ok) {
        c = fx_crc(buf, len);
        for (i = len; i < pend - 64u; i++) buf[i] = ' ';          /* pad to the slot end (its failure is harmless: the marker says how long the log is) */
        at[0] = base + 64u + len;
        if (pend - 64u > len) fx_io(h, 1, buf + len, pend - 64u - len, at);
        if (!fx_flush(h)) return 0;
        fx_log_mark(mk, "H720 CRASH OK len=", dbg, seq);
        fx_hex(mk + 18, len); mk[26] = ' '; mk[27] = 'c'; mk[28] = 'r'; mk[29] = 'c'; mk[30] = '='; fx_hex(mk + 31, c);
        ok = fx_io(h, 1, mk, 64, at0) && fx_flush(h);
    }
    return ok;
}
#endif
u32 fx_log_write(const char *path, u8 *buf, u32 len, u32 size, u32 eip)
{
#ifndef FX_DEV
    (void)path; (void)buf; (void)len; (void)size; (void)eip;
    return 0;
}
#else
    void *h; u32 i, k, v, ok, dbg = (u8)(path[7] | 0x20u) == 'd', slot = 0, seq = 1, best = 0, have = 0, miss = 0, at[2];
    if (fx_busy) { fx_logskip++; return 2; }
    if (len > size - 128u) len = size - 128u;   /* both logs reserve the last 64 bytes of slot 0 for the header */
    if (fx_open(path, fx_len(path), &h, 0xC0100000u, 3 /* FILE_OPEN_IF */, 0x60, 0x80) < 0) { fx_logfail++; return 0; }
    {
        u8 mk[64];
        for (k = 0; k < 4u; k++) {                            /* committed markers only; sequence comparison also handles counter wrap */
            at[0] = k * size; at[1] = 0;
            if (!fx_io(h, 0, mk, 64, at)) { miss |= 1u << k; continue; }
            if (mk[0] != 'H' || mk[1] != '7' || mk[2] != '2' || mk[3] != '0' || mk[4] != ' ' || mk[5] != (dbg ? 'D' : 'C') || mk[11] != 'O' || mk[12] != 'K') continue;
            for (i = 0, v = 0; mk[40] == 's' && i < 8u; i++) { u8 d = mk[44 + i] | 0x20u; v = v << 4 | (u32)(d <= '9' ? d - '0' : d - 'a' + 10); }
            if (!have || (s32)(v - best) > 0) { best = v; slot = k; have = 1; }
        }
        if (have) { slot = (slot + 1u) & 3u; seq = best + 1u; }
    }
    ok = fx_slot_write(h, slot, buf, len, size, seq, dbg);
    if (ok) {
        u8 hd[64]; static const char hm[] = "H720 CRASH LOG v2 newest=";
        for (i = 0; i < 64u; i++) hd[i] = ' ';
        for (i = 0; hm[i]; i++) hd[i] = (u8)hm[i];
        if (dbg) { hd[5] = 'D'; hd[6] = 'E'; hd[7] = 'B'; hd[8] = 'U'; hd[9] = 'G'; }
        hd[25] = (u8)('0' + slot); hd[27] = 's'; hd[28] = 'e'; hd[29] = 'q'; hd[30] = '='; fx_hex(hd + 31, seq);
        hd[62] = 0x0D; hd[63] = 0x0A;
        at[0] = size - 64u; at[1] = 0;
        if (fx_io(h, 1, hd, 64, at)) fx_flush(h);
        if (miss) {                                           /* preallocate the slots the file lacks (they are at its end, in order) */
            for (i = 0; i < size; i++) buf[i] = ' ';
            for (k = 0; k < 4u; k++) if ((miss >> k & 1u) && k != slot) { at[0] = k * size; if (!fx_io(h, 1, buf, size, at)) break; }
            fx_flush(h);
        }
    }
    fx_close(h);
    if (ok) fx_logs++; else fx_logfail++;
    return ok;
}
#endif
#pragma GCC pop_options
