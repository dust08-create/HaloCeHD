/* sv.c - the game's saves live in the game folder (#778 = #772 S1; D-arch-252, D-arch-256..258). Only in a flavour whose C defines hold SAVES_FOLDER
 * (src/recipe/flavours.tsv: dev now; release and playtest only together with the import of the old saves, #772 S3 / S4); every other flavour has not one byte of it.
 *
 * Stock Halo reaches all its title and user data through two drive letters that XapiInitProcess maps before the mod's first code runs: T: to E:\TDATA\4d530004
 * and U: to E:\UDATA\4d530004 (q_map_letter_to_directory 0x18AB7, called at 0x18BFD; it also makes both folders and writes TitleMeta / SaveImage for the dashboard).
 * The build skips that one call in the image (tools/h7/build.go patchSaves; `add esp, 8; xor eax, eax`: the callee's `ret 8` no longer pops the two arguments, and the
 * caller's next test, eax >= 0, passes). This file then does the mapping at boot, from fx_ini_load (fsx.c, right after the ini is read), before Halo opens anything:
 *   <game folder>\saves\UDATA   made, then U: linked to it     (the 12-hex save folders, blam.sav, blam.lst, SaveMeta.xbx, savegame.bin: all through "u:\", one string, 0x1F4C80)
 *   <game folder>\saves\TDATA   made, then T: linked to it     (Halo opens no t:\ path, so it stays empty; the link keeps the drive letter the dashboard-era code expects)
 * and points the system link name file at U:\NICKNAME.XBN (record 0x1D6870, read by 0x13C4A, written by 0x13952; stock: \Device\Harddisk0\partition1\UDATA\NICKNAME.XBN).
 * The game folder is the target of the D: link (fx_dmap has made D: usable already: a dashboard launch keeps its own link, a direct boot gets the XBE's folder, an
 * `xbx relaunch` boots with D: = the game root, #767). So two copies of the mod in two folders have two sets of saves, and every flavour in one folder shares one.
 * Nothing is created on E:. The folder rules (hard disk only, FATX path length) are in sv_path.h, which tools/h7/sv_path_test.go compiles and runs on the PC.
 * If the folder cannot be made or linked there is NO fallback folder (D-arch-257): the boot stops with the readable bug-check screen (kern_stop), saying what is wrong
 * and what to do.
 *
 * Memory: no block. Paths are built in fx_dm_dir (fsx.c, 256 bytes; fx_dmap is done with it): the game folder is read into it and each step appends one name.
 * Time: runs once per boot, a few file calls. Cold code (Os); MMX / SSE would not apply (SIMD: rejected: cold code). */
#ifdef SAVES_FOLDER
#include "sv_path.h"
#pragma GCC push_options
#pragma GCC optimize("Os")

u32 sv_err;                                  /* SV_E_* of the failure that stopped the boot (never seen after a stop: peek it from a build that got past) */
u32 sv_status;                               /* NTSTATUS of the call that failed, 0 when the failure was a rule */
u32 sv_state;                                /* 0 not run, 2 folders made and U: and T: linked, 3 name file repointed, 4 name file left alone (record not as stock) */
u32 sv_len;                                  /* length of the game folder path (device part included) */

/* the stop texts: line 1 is drawn large (<= 24 chars), line 2 <= 45 (OXOS bug-check status lines, kern.c). Plain: what is wrong, what to do. */
struct sv_msg { const char *l1, *l2; };
static const char sv_a1[] = "GAME FOLDER NOT FOUND",   sv_a2[] = "Start the game again from the hard disk.";
static const char sv_b1[] = "SAVES NEED THE HARD DISK", sv_b2[] = "Copy the game folder to the hard disk first.";
static const char sv_c1[] = "FOLDER PATH TOO LONG",    sv_c2[] = "Shorten the folder names or move it up.";
static const char sv_d1[] = "CANNOT MAKE SAVES FOLDER", sv_d2[] = "The disk is full or read-only. Free up space.";
static const char sv_e1[] = "SAVES FOLDER NOT READY",  sv_e2[] = "Restart the console, then start the game.";
_Static_assert(sizeof sv_a1 <= 25u && sizeof sv_b1 <= 25u && sizeof sv_c1 <= 25u && sizeof sv_d1 <= 25u && sizeof sv_e1 <= 25u, "stop line 1 over 24 characters");
_Static_assert(sizeof sv_a2 <= 46u && sizeof sv_b2 <= 46u && sizeof sv_c2 <= 46u && sizeof sv_d2 <= 46u && sizeof sv_e2 <= 46u, "stop line 2 over 45 characters");
static const struct sv_msg sv_msgs[5] = { { sv_a1, sv_a2 }, { sv_b1, sv_b2 }, { sv_c1, sv_c2 }, { sv_d1, sv_d2 }, { sv_e1, sv_e2 } };

/* stop the boot: the kernel is detected here because kern_boot runs later in kernel_init (g_oxos picks the readable screen); bug check 0x72000010 + the cause
 * (P1 = the failing status or 0, P2 = the cause, P3 = the length of the game folder path) */
static void __attribute__((noreturn)) sv_fail(u32 err, u32 status)
{
    sv_err = err; sv_status = status;
    g_oxos = kx_has(KERN_ORD_OXOS);
    kern_stop(sv_msgs[err - 1u].l1, sv_msgs[err - 1u].l2, 0x72000010u + err, status, err, sv_len, 0);
}

/* the target of the D: link, written to b (cap bytes), trailing backslashes cut; its length, 0 if it cannot be read (the same query as rl.c rl_read_root) */
static u32 sv_dlink(char *b, u32 cap)
{
    struct fx_astr ln, tg; struct fx_oattr oa; void *h = 0; s32 r;
    static char nm[] = "\\??\\D:";
    ln.len = 6; ln.max = 7; ln.buf = nm; oa.root = 0; oa.name = &ln; oa.attr = 0x40u;
    if (((s32 (FX_KS *)(void **, void *))kx_export(203))(&h, &oa) < 0 || !h) return 0;     /* NtOpenSymbolicLinkObject */
    tg.len = 0; tg.max = (u16)(cap - 1u); tg.buf = b;
    r = ((s32 (FX_KS *)(void *, void *, u32 *))kx_export(215))(h, &tg, 0);                  /* NtQuerySymbolicLinkObject */
    fx_close(h);
    if (r < 0 || tg.len >= cap) return 0;
    b[tg.len] = 0;
    return sv_trim(b, tg.len);
}

/* make the folder b (n chars), or open it when it is there; 0 = it is not there and cannot be made (a file by that name, a full or read-only disk) */
static u32 sv_mkdir(const char *b, u32 n)
{
    void *h;
    if (fx_open(b, n, &h, 0x00100001u, 3 /* FILE_OPEN_IF */, 0x21, 0x10) < 0) return 0;
    fx_close(h);
    return 1;
}

/* \??\<letter>: becomes a link to the folder b (n chars): an old link of that name (a stock mapping, a rerun) goes first. 0 = not made. */
static u32 sv_link(char letter, char *b, u32 n)
{
    struct fx_astr ln, tg; s32 r;
    char nm[7];
    nm[0] = '\\'; nm[1] = '?'; nm[2] = '?'; nm[3] = '\\'; nm[4] = letter; nm[5] = ':'; nm[6] = 0;
    ln.len = 6; ln.max = 7; ln.buf = nm; tg.len = (u16)n; tg.max = (u16)(n + 1u); tg.buf = b;
    fx_busy++;
    ((s32 (FX_KS *)(struct fx_astr *))kx_export(69))(&ln);                                   /* IoDeleteSymbolicLink (a missing link is fine) */
    r = ((s32 (FX_KS *)(struct fx_astr *, struct fx_astr *))kx_export(67))(&ln, &tg);        /* IoCreateSymbolicLink */
    fx_busy--;
    sv_status = (u32)r;
    return r >= 0;
}

/* The system link name file: Halo reads (0x13C4A) and writes (0x13952) NICKNAME.XBN by the ANSI_STRING record at 0x1D6870 = { len 0x2F, max 0x30, buf 0x1D6878 },
 * buf = "\Device\Harddisk0\partition1\UDATA\NICKNAME.XBN" (47 chars + NUL fill the 48 bytes). It becomes "\??\U:\NICKNAME.XBN" (U: is the saves folder's UDATA). Only a
 * record that is exactly stock is touched (anything else: sv_state 4, the file stays where it was). The image's data pages are read-only to the kernel mapping:
 * CR0.WP off around the stores, interrupts off, both back (as kern.c and the patch table do). */
static void sv_nick(void)
{
    static const char old[] = "\\Device\\Harddisk0\\partition1\\UDATA\\NICKNAME.XBN", neu[] = "\\??\\U:\\NICKNAME.XBN";
    volatile u16 *len = (volatile u16 *)0x1D6870u; volatile u16 *max = (volatile u16 *)0x1D6872u;
    volatile u32 *buf = (volatile u32 *)0x1D6874u; volatile char *s = (volatile char *)0x1D6878u;
    u32 i, fl, cr0;
    if (*len == sizeof neu - 1u && *buf == 0x1D6878u) { sv_state = 3; return; }               /* already done (a second call) */
    if (*len != sizeof old - 1u || *max != sizeof old || *buf != 0x1D6878u) { sv_state = 4; return; }
    for (i = 0; i < sizeof old; i++) if (s[i] != old[i]) { sv_state = 4; return; }
    __asm__ volatile("pushfl; popl %0; cli; movl %%cr0, %1" : "=r"(fl), "=r"(cr0) :: "memory");
    __asm__ volatile("movl %0, %%cr0" :: "r"(cr0 & ~0x10000u) : "memory");
    for (i = 0; i < sizeof old; i++) s[i] = i < sizeof neu ? neu[i] : 0;
    *len = (u16)(sizeof neu - 1u);
    __asm__ volatile("movl %0, %%cr0; pushl %1; popfl" :: "r"(cr0), "r"(fl) : "memory", "cc");
    sv_state = 3;
}

/* the boot step: from fx_ini_load. Any failure stops the boot (sv_fail). */
static void sv_boot(void)
{
    char *b = fx_dm_dir; u32 cap = sizeof fx_dm_dir, n, root, e;
    if (sv_state) return;                                                                     /* once per boot: a second run would drop the links under an open save */
    n = sv_dlink(b, cap);
    sv_len = n;
    if (!n) sv_fail(SV_E_ROOT, 0);
    e = sv_root_check(b, n);
    if (e) sv_fail(e, 0);
    root = n;
    n = sv_add(b, cap, root, "\\saves");
    if (!n) sv_fail(SV_E_LONG, 0);
    if (!sv_mkdir(b, n)) sv_fail(SV_E_MKDIR, fx_last);
    n = sv_add(b, cap, n, "\\UDATA");
    if (!n) sv_fail(SV_E_LONG, 0);
    if (!sv_mkdir(b, n)) sv_fail(SV_E_MKDIR, fx_last);
    if (!sv_link('U', b, n)) sv_fail(SV_E_LINK, sv_status);
    b[root + 6u] = 0;                                                                         /* back to <game folder>\saves */
    n = sv_add(b, cap, root + 6u, "\\TDATA");
    if (!n) sv_fail(SV_E_LONG, 0);
    if (!sv_mkdir(b, n)) sv_fail(SV_E_MKDIR, fx_last);
    if (!sv_link('T', b, n)) sv_fail(SV_E_LINK, sv_status);
    sv_state = 2;
    sv_nick();
}

#pragma GCC pop_options
#endif
