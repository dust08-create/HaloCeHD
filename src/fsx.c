/* fsx.c - stage B: the shared file layer (every flavour; release ships it), the Z: cache home, and the ini.
 * docs/modules/filesystem.md stage B; owner decisions O2 / O6 / O7 and D2b / D5 (sections 0.1, 6).
 *
 * #included by occ.c in every flavour BEFORE shotfs.c (which builds its folder logic on fx_*) and before seam.c. Everything here runs
 * only when a file operation is requested (a screenshot, an ini save, a cache read / write at a set change): zero cost per
 * frame, and never in a DPC (game thread at PASSIVE, synchronous). Kernel calls by ordinal from the PE export table.
 *
 * Layers:
 *  1. fx_*: open / close / checked read + write / flush / rename / delete / free space / directory walk, with the busy flag
 *     fx_busy (nonzero while a mod file call is in flight) and a sticky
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
 *     trailer; a missing, partial, corrupt or unwritable file leaves the safe defaults / the settings in RAM. #692: what reaches the asm
 *     parser is only well-formed `key=<digits>` lines, each registry key in its list's range and once (fx_ini_text, fx_ini_clean). */
#include "helpers.h"

#pragma GCC push_options
#pragma GCC optimize("Os")                 /* cold code: size over speed */
#define FX_KS         __attribute__((stdcall))
#if defined(TELEM)
#define BS_API                             /* #900, #889 S5e: the boot section's kread.c (src/dev/boot_sec.c, its own object; dev only) calls these three: external in a dev build, static in release and playtest */
#else
#define BS_API        static
#endif
#define FZ_BUDGET     0x02F00000u          /* 47 MiB of mod files on Z: in all (.sm + .smm): the size of Halo's cache005.map, the slot the five-slot patch freed (D-arch-64, #249; was 6 MiB, O2) */
#define FZ_SMCAP      0x600000u            /* one SEAM edge cache file stays under 6 MiB (it is not the pinned map file) */
#define FZ_FLOOR      0x400000u            /* a write needs free space >= its growth + 4 MiB (O2) */
#if defined(PLAYTEST) || defined(TELEM)
#define FX_DEV        1                    /* dev / playtest flavours: the D:\aa cleanup. A release build has no such D: path. */
#endif
#define FZ_NTAB       64u                  /* cache files tracked (more are deleted: disposable) */
#define FZ_NPINS      8u                   /* multi-client active pin slots (#238/#1206 S6: 0=.smm, 1=.occ, 2..7 future) */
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
typedef s32 (FX_KS *fx_qinfo_t)(void *, struct fx_iosb *, void *, u32, u32);
typedef s32 (FX_KS *fx_setinfo_t)(void *, struct fx_iosb *, void *, u32, u32);
typedef s32 (FX_KS *fx_flush_t)(void *, struct fx_iosb *);

u32 fx_busy;                               /* a mod file call is in flight (asm f_* wrappers and fx_*) */
#ifdef TELEM
u32 fx_disk_slow = 3u;                     /* #258: ini disk_slow=0|1|2 (3 = no key), read once by fx_ini_load; disk_sim.c dk_tick takes it as the boot mode request */
/* key=<digits> at a line start of the (cleaned) ini text; def when absent */
static u32 fx_ini_key(const u8 *b, const char *key, u32 def)
{
    u32 i, v;
    while (*b) {
        for (i = 0; key[i] && b[i] == (u8)key[i]; i++) ;
        if (!key[i]) { for (v = 0, b += i; *b >= '0' && *b <= '9'; b++) v = v * 10u + (*b - '0'); return v; }
        while (*b && *b++ != 0x0A) ;
    }
    return def;
}
#endif
u32 fx_corrupt;                            /* the file system reported a corruption status (sticky for the boot): Z: stays off */
u32 fx_info;                               /* IoStatus.Information of the last open (1 opened, 2 created) */
u32 fx_last;                               /* status of the last file call (tests; the Z: writer classifies a failure by it) */
u32 fx_ini_state;                          /* ini at load: 0 missing, 1 trailer ok, 2 legacy / hand-edited / partial (parsed key by key), 3 trailer with a wrong crc32 (nothing read: defaults, #692) */
u32 fx_ini_saves, fx_ini_fail;             /* ini writes done / failed */
u32 g_ini_dirty;                           /* 1 = the settings changed: the next present hook (60_debug_tools.asm) writes the ini and clears it (#786: C sets it too; was an asm dword) */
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
static u32 __attribute__((target("no-sse,no-mmx"))) fx_crc(const u8 *p, u32 n)   /* integer only on purpose */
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
BS_API s32 fx_open(const char *p, u32 n, void **h, u32 access, u32 disp, u32 opts, u32 attr);
BS_API void fx_close(void *h);
/* ====== D: after a direct boot  ================================================================================ */
/* A dashboard launch maps D: to the launching XBE's folder; booting straight into the XBE (the console's autoboot) leaves D: at the DVD
 * drive, so every \??\D:\ path (ini, D:\bugs, screenshots, telemetry files) fails with STATUS_NO_MEDIA_IN_DEVICE (0xC0000013).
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
/* p (n chars) opened with the given access / disposition / options / attributes */
BS_API s32 fx_open(const char *p, u32 n, void **h, u32 access, u32 disp, u32 opts, u32 attr)
{
    struct fx_astr nm; struct fx_oattr oa; struct fx_iosb io; s32 r;
    nm.len = (u16)n; nm.max = (u16)(n + 1u); nm.buf = (char *)p; oa.root = 0; oa.name = &nm; oa.attr = 0x40;
    if (!fx_dmap_state) fx_dmap();
    *h = 0; io.status = 0; io.info = 0;
    fx_busy++;
    r = ((fx_create_t)kx_export(190))(h, access, &oa, &io, 0, attr, 3, disp, opts);
    fx_busy--;
    fx_info = io.info; fx_note(r);
    if (r < 0) *h = 0;
    return r;
}
BS_API void fx_close(void *h) { fx_busy++; ((fx_close_t)kx_export(187))(h); fx_busy--; }
static s32 fx_setinfo(void *h, void *info, u32 len, u32 cls)
{
    struct fx_iosb io; s32 r;
    fx_busy++; r = ((fx_setinfo_t)kx_export(226))(h, &io, info, len, cls); fx_busy--;
    fx_note(r); return r;
}
static void fx_unlink(void *h) { u32 d = 1; fx_setinfo(h, &d, 1, 13); }       /* FileDispositionInformation: delete on close (needs DELETE access) */
/* n bytes at byte offset *at (a LARGE_INTEGER pointer) or the file position (at 0). 1 = all n moved. */
BS_API u32 fx_io(void *h, u32 wr, void *p, u32 n, const u32 *at)
{
    struct fx_iosb io; s32 r;
    io.status = 0; io.info = 0;
    fx_busy++;
    r = ((fx_rw_t)kx_export(wr ? 236 : 219))(h, 0, 0, 0, &io, p, n, (void *)at);
    fx_busy--;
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
    fx_busy++; r = ((fx_rw_t)kx_export(219))(h, 0, 0, 0, io, p, n, (void *)at); fx_busy--;
    if (r != 0x103) { fx_note(r); if (io->status == 0x103u) io->status = (u32)r; }
    return r;
}
/* read up to n bytes: the count moved (0 on an error / EOF) */
static u32 fx_rd(void *h, void *p, u32 n)
{
    struct fx_iosb io; s32 r;
    io.status = 0; io.info = 0;
    fx_busy++; r = ((fx_rw_t)kx_export(219))(h, 0, 0, 0, &io, p, n, 0); fx_busy--;
    fx_note(r);
    return r >= 0 && io.info <= n ? io.info : 0u;
}
static u32 fx_flush(void *h)
{
    struct fx_iosb io; s32 r;
    fx_busy++; r = ((fx_flush_t)kx_export(198))(h, &io); fx_busy--;
    fx_note(r); return r >= 0;
}
/* exact file size via NtQueryInformationFile(FileStandardInformation=5, ordinal 211): 1 and *out, or 0 on error / >=4 GiB (#1330) */
static u32 fx_fsize(void *h, u32 *out)
{
    struct fx_iosb io; u32 info[6]; s32 r;
    io.status = 0; io.info = 0;
    fx_busy++; r = ((fx_qinfo_t)kx_export(211))(h, &io, info, sizeof(info), 5u); fx_busy--;
    fx_note(r);
    *out = info[2];
    return (u32)((r >= 0) & (info[3] == 0u));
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
    fx_busy++; r = ((fx_qvol_t)kx_export(218))(h, &io, i, 24, 3); fx_busy--;      /* FileFsSizeInformation: total (8), available (8), sectors / unit, bytes / sector */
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
    fx_busy++; r = ((fx_qdir_t)kx_export(207))(h, 0, 0, 0, &io, buf, blen & ~3u, 1, 0, first); fx_busy--;      /* FileDirectoryInformation */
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

/* the walk of Z:\h720\seam (mode 0: .sm/.smm/.occ files into the table, .s~/.o~ leftovers and files beyond the table collected for deletion;
 * mode 1: every file collected; mode 2 (D:\aa, dev builds): .sm/.smm/.occ files collected) */
struct fz_scanctx { char del[FZ_NTAB][FZ_LEAF]; u32 ndel, mode; };
static struct fz_scanctx fz_c;
static u32 fz_sfx(const char *s, u32 n, const char *x)       /* the name (n chars) ends with x (case-insensitive) */
{
    u32 k = fx_len(x);
    return n > k && fx_ieq(s + n - k, x);
}

/* FZ_MULTIPIN_BEGIN (tools/hosttest/fsx_multipin_test.go compiles this block directly) */
/* #238/#1206 S6: Multi-client Z:\h720\ pin table (fz_pins[8]) & tracked-extension classifier.
 * Keeps active map's GEAA (.smm, slot 0) and culler (.occ, slot 1) pinned simultaneously under
 * shared FZ_BUDGET (47 MiB) and FZ_FLOOR (4 MiB) without clobbering each other on fz_mok(). */
static char fz_pins[FZ_NPINS][FZ_LEAF];

static u32 fz_is_tracked(const char *leaf, u32 nl)
{
    return fz_sfx(leaf, nl, ".sm") || fz_sfx(leaf, nl, ".smm") || fz_sfx(leaf, nl, ".occ");
}

static u32 fz_is_temp(const char *leaf, u32 nl)
{
    return fz_sfx(leaf, nl, ".s~") | fz_sfx(leaf, nl, ".o~");
}

static u32 fz_slot_for_leaf(const char *leaf)
{
    u32 nl = fx_len(leaf);
    if (fz_sfx(leaf, nl, ".occ")) return 1u;
    if (fz_sfx(leaf, nl, ".sm")) return 2u; /* #238: .sm distinct from .smm (slot 0) */
    return 0u; /* slot 0: GEAA .smm (and default fallback) */
}

/* same map stem (name before the last '.'), case-insensitive: a30.smm and a30.occ belong to one map */
static u32 fz_stem_eq(const char *a, const char *b)
{
    u32 na = fx_len(a), nb = fx_len(b), i;
    while (na && a[na - 1u] != '.') na--;
    while (nb && b[nb - 1u] != '.') nb--;
    if (na != nb) return 0u;
    for (i = 0u; i < na; i++) {
        char ca = a[i], cb = b[i];
        ca = (char)(ca + (char)((u8)((u8)(ca - 'A') < 26u) << 5));
        cb = (char)(cb + (char)((u8)((u8)(cb - 'A') < 26u) << 5));
        if (ca != cb) return 0u;
    }
    return 1u;
}

/* map switch: drop every pin that belongs to another map, so the previous map's .occ cannot stay pinned forever */
static void fz_unpin_stale(const char *leaf)
{
    u32 s;
    for (s = 0u; s < FZ_NPINS; s++)
        if (fz_pins[s][0] && !fz_stem_eq(fz_pins[s], leaf)) fz_pins[s][0] = 0;
}

static void fz_pin_set(u32 slot, const char *leaf)
{
    u32 i = 0u;
    if (slot >= FZ_NPINS) return;
    if (!leaf) { fz_pins[slot][0] = 0; return; }
    while (i + 1u < FZ_LEAF && leaf[i]) { fz_pins[slot][i] = leaf[i]; i++; }
    fz_pins[slot][i] = 0;
}

static u32 fz_is_pinned(const char *leaf)
{
    u32 s;
    for (s = 0u; s < FZ_NPINS; s++)
        if (fz_pins[s][0] && fx_ieq(fz_pins[s], leaf)) return 1u;
    return 0u;
}
/* FZ_MULTIPIN_END */

static u32 fz_scan_cb(const u8 *e, void *ctx)
{
    struct fz_scanctx *c = (struct fz_scanctx *)ctx; u32 nl = FXE_NLEN(e), i; const char *nm = FXE_NAME(e);
    char leaf[FZ_LEAF];
    if (nl >= FZ_LEAF || (FXE_ATTR(e) & 0x10u)) return 0;
    for (i = 0; i < nl; i++) leaf[i] = nm[i];
    leaf[nl] = 0;
    {
        u32 sm = fz_is_tracked(leaf, nl);
        if (c->mode == 0u) {
            if (sm && fz_n < FZ_NTAB) {
                struct fz_ent *t = &fz_tab[fz_n++];
                for (i = 0; i <= nl; i++) t->name[i] = leaf[i];
                t->size = FXE_SIZE(e); t->stamp = FXE_TIME(e); fz_total += t->size;
                if (t->stamp > fz_clock) fz_clock = t->stamp;
                return 0;
            }
            if (!sm && !fz_is_temp(leaf, nl)) return 0;      /* a foreign name: left alone */
        } else if (c->mode == 2u && !sm) return 0;
    }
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
        if (!(keep && fx_ieq(fz_tab[i].name, keep)) && !fz_is_pinned(fz_tab[i].name) && (b == 0xFFFFFFFFu || fz_tab[i].stamp < fz_tab[b].stamp)) b = i;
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
#ifdef TELEM
/* #238: poke-driven dev-only eviction/multipin branch-coverage exercise (0 B release).
 * Arm with `xbx poke fz_evict_test_req 1`; runs once on Present/tick, leaves Z: clean. */
u32 fz_evict_test_req, fz_evict_test_done;
static void fz_evict_test_touch(const char *leaf)
{
    void *h;
    u32 k = fz_dirp(leaf);
    if (fx_open(fx_pb, k, &h, 0x40110000u, 5 /* FILE_OVERWRITE_IF */, 0x60, 0x80) >= 0) {
        fx_close(h);
        fz_note(leaf, 4u);
    }
}
void fz_evict_test_tick(void)
{
    if (!fz_evict_test_req) return;
    fz_evict_test_req = 0u;
    if (!fz_init() || (fz_state & (FZ_OFF | FZ_FULL)) || !fz_mkdirs()) return;
    (void)fz_slot_for_leaf("_t0.occ");
    (void)fz_slot_for_leaf("_t0.sm");
    (void)fz_slot_for_leaf("_t0.smm");
    fz_pin_set(FZ_NPINS, "_t0.smm");
    fz_pin_set(3u, "_t0.smm");
    fz_pin_set(4u, "_t0.occ");
    fz_unpin_stale("_t0.sm");
    fz_unpin_stale("_t1.sm");
    fz_pin_set(3u, "_t1.occ");
    fz_evict_test_touch("_t1.sm");
    fz_evict_test_touch("_t1.occ");
    (void)fz_evict_one("_t1.occ");
    (void)fz_evict_one("_t1.occ");
    fz_pin_set(3u, 0);
    (void)fz_evict_one(0);
    fz_evict_test_done++;
}
#endif
/* the model cache (.smm, the GEAA module; one file per map, appended in place by the module) of the map whose file is leaf: Z: is usable (the first use of a boot runs fz_init)
 * and the file is the PINNED one from here on, marked used now. 1 = go on (the path is fz_dirp(leaf)) */
static __attribute__((unused, noinline, noclone)) u32 fz_mok(const char *leaf)
{
    u32 i;
    if (fz_loading() || fx_corrupt || !fz_init()) return 0;
    fz_unpin_stale(leaf);
    fz_pin_set(fz_slot_for_leaf(leaf), leaf);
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
static void fx_ini_vs3(u8 *b, u32 s, u32 j, u32 d, u32 *vp)
{
    u32 i, v = *vp;
    for (i = 0; i < 6u; i++) if (b[s + i] != (u8)"vsync_"[i]) return;
    b[s + 4u] = '3';
    if (v) v--;
    *vp = v;
    for (i = d; i > j; i--) { b[i - 1u] = (u8)('0' + v % 10u); v /= 10u; }
}
/* #1217: 480P and 480P ANA are pruned from MOD OPTIONS; the RESOLUTION rows count 480P WIDE 0 / 720P 1 / 1080I 2 under rm3_*.
 * An older ini's `res_*=v` (0..4) is rewritten in place, same length, as `rm3_*=v'` with v' = v >= 2 ? v - 2 : 0. */
static void fx_ini_res3(u8 *b, u32 s, u32 j, u32 d, u32 *vp)
{
    u32 i, v = *vp;
    for (i = 0; i < 4u; i++) if (b[s + i] != (u8)"res_"[i]) return;
    b[s + 1u] = 'm'; b[s + 2u] = '3';
    v = v >= 2u ? v - 2u : 0u;
    *vp = v;
    for (i = d; i > j; i--) { b[i - 1u] = (u8)('0' + v % 10u); v /= 10u; }
}
static u32 ui_ini_cap(const u8 *k, u32 n);  /* src/ui_opts.c (included after this file): the value count of a registry key, 0 = not one (#692) */
static u32 fx_ini_kc(u8 c) { u8 l = c | 0x20u; return (l >= 'a' && l <= 'z') || (c >= '0' && c <= '9') || c == '_'; }   /* a key byte: letter, digit, '_' */
/* make the text safe for the asm parser (b[n] is the NUL): a lone CR ends a line like LF; a line stays only as `key=<1..9 digits>` (key: letters,
 * digits, '_'; then end of line, space or ';') or as a comment / blank; anything else becomes a comment (so `res=abc` is not read as `res=0`, a
 * number cannot wrap, a space or a binary byte cannot start a key). #692 (D-arch-205): a registry key whose value is past its list becomes a
 * comment too (the setting keeps its default: no table is indexed out of range), and a key seen again turns its earlier line into a comment
 * (the LAST line wins, whatever order the asm reads in). Lines are bounded by n: no line length can overrun, every loop ends. */
static void fx_ini_clean(u8 *b, u32 n)
{
    u32 i, s, e, j, d, t, k, v, kl, ok;
    for (i = 0; i < n; i++) {
        s = i;
        while (i < n && b[i] != 0x0A) {
            if (b[i] == 0x0D && b[i + 1u] != 0x0A) { b[i] = 0x0A; break; }
            i++;
        }
        e = i;
        if (s == e || b[s] == ';' || b[s] == 0x0D) continue;
        for (j = s; j < e && fx_ini_kc(b[j]); j++) ;
        ok = 0;
        if (j > s && j < e && b[j] == '=') {
            d = ++j; while (d < e && b[d] >= '0' && b[d] <= '9') d++;
            ok = d > j && d - j <= 9u && (d == e || b[d] == 0x0D || b[d] == ' ' || b[d] == ';');
        }
        if (!ok) { b[s] = ';'; continue; }
        for (v = 0, t = j; t < d; t++) v = v * 10u + (u32)(b[t] - '0');
        fx_ini_vs3(b, s, j, d, &v);
        fx_ini_res3(b, s, j, d, &v);
        kl = j - s;
        if ((k = ui_ini_cap(b + s, kl - 1u)) != 0 && v >= k) { b[s] = ';'; continue; }
        for (t = 0; t < s; ) {                                   /* earlier lines (each ends in LF: line s starts past one) */
            for (k = 0; k < kl && b[t + k] == b[s + k]; k++) ;
            if (k == kl) b[t] = ';';
            while (b[t++] != 0x0A) ;
        }
    }
}
/* #692: the bytes read (n, buf[n] free) -> the text the asm parser reads (its length), cut at the first NUL. A whole mod-written file
 * (FX_INI_SIZE bytes or more, "sum=" trailer) counts only up to its trailer and only with a matching crc32 (state 1); a trailer with a wrong
 * crc32 is a damaged file: none of it is read (state 3, the defaults stay). A file without the trailer (an older mod, a hand edit without the
 * trailer, a cut write) is read key by key (state 2). Every line then goes through fx_ini_clean. */
static u32 fx_ini_text(u8 *buf, u32 n)
{
    u32 i, k, sum = 0;
    for (i = 0; i < n && buf[i]; i++) ;
    n = i; buf[n] = 0;
    fx_ini_state = 2;
    if (n >= FX_INI_SIZE) {
        for (k = 0; k < 4u && buf[FX_INI_BODY + k] == (u8)"sum="[k]; k++) ;
        if (k == 4u) {
            for (k = 0; k < 8u; k++) { u8 c = buf[FX_INI_BODY + 4u + k] | 0x20u; sum = sum << 4 | (u32)(c <= '9' ? c - '0' : c - 'a' + 10); }
            if (sum != fx_crc(buf, FX_INI_BODY)) { fx_ini_state = 3; buf[0] = 0; return 0; }
            fx_ini_state = 1; n = FX_INI_SIZE; buf[n] = 0;       /* the saved text ends here: stale bytes of an older, longer file never count */
        }
    }
    fx_ini_clean(buf, n);
    return n;
}
#ifdef SAVES_FOLDER
static void sv_boot(void);                  /* src/sv.c (included after this file): the saves folder, #778 */
#define SV_BOOT()     sv_boot()
#else
#define SV_BOOT()     ((void)0)
#endif
void ks_first(void);                                 /* src/dev/bootsec.c (included after this file): #806 S1, S4d, #891, #889 S5e: the kernel switch, every flavour */
#define KS_FIRST()    ks_first()
/* read D:\halo_hd.ini into buf (cap bytes, NUL terminated, cleaned). The length; 0 when missing. fx_ini_state tells how clean it was. */
u32 fx_ini_load(u8 *buf, u32 cap)
{
    void *h; u32 n;
    fx_ini_state = 0; buf[0] = 0;
    KS_FIRST();                                                              /* #891: the switch to our kernel is the first thing kernel_init's ini step does: no ini read, saves import or disk-speed write happens on the host kernel; does not return when it swaps */
    fx_dmap();                                                            /* D: usable before anything reads it */
    fx_ini_status = (u32)fx_open(fx_ini_path, sizeof fx_ini_path - 1u, &h, 0x80100000u, 1, 0x60, 0x80);
    if ((s32)fx_ini_status < 0) { SV_BOOT(); return 0; }
    { u32 sz = 0, lim = cap - 1u, m = (u32)(fx_fsize(h, &sz) & (u32)(sz < lim));
      n = fx_ini_text(buf, fx_rd(h, buf, lim + ((sz - lim) & (0u - m)))); }            /* fx_fsize + fx_rd: exact file size bounded by cap - 1 */
    fx_close(h);
#ifdef TELEM
    fx_disk_slow = fx_ini_key(buf, "disk_slow=", 3u);                         /* #258: read once here (dev builds only: the key's feature is) */
#endif
    SV_BOOT();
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
        if (fx_open(fx_ini_path, sizeof fx_ini_path - 1u, &h, 0x40110000u, 3 /* FILE_OPEN_IF: no truncate */, 0x60, 0x80) >= 0) {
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

#pragma GCC pop_options
