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
u32 sv_head;                                 /* the first four characters of the game folder path, or at a patch stop the 4 bytes found at 0x18BFD (P1; P4 = path head) */
u32 sv_len;                                /* length of the game folder path (device part included) */

static void svi_boot_run(u32 n);                                             /* src/sv_imp.c (included after this file): the swap of a staged import, #867 */

/* the stop texts: line 1 is drawn large (<= 24 chars), line 2 <= 45 (OXOS bug-check status lines, kern.c). Plain: what is wrong, what to do.
 * One packed blob in SV_E_* order (aligned(1): no per-string padding); sv_fail walks to the pair it needs. */
#define SV_MSGS(X) \
    X("GAME FOLDER NOT FOUND", "Start the game again from the hard disk.") /* SV_E_ROOT */ \
    X("SAVES NEED THE HARD DISK", "Copy the game folder to the hard disk first.") /* SV_E_HDD */ \
    X("FOLDER PATH TOO LONG", "Shorten the folder names or move it up.") /* SV_E_LONG */ \
    X("CANNOT MAKE SAVES FOLDER", "The disk is full or read-only. Free up space.") /* SV_E_MKDIR */ \
    X("SAVES FOLDER NOT READY", "Restart the console, then start the game.") /* SV_E_LINK */ \
    X("SAVES PATCH MISSING", "Build with this checkout's h7, deploy again.") /* SV_E_PATCH */ \
    X("NAME FILE PATH NOT SET", "Game image is not stock. Reinstall the game.") /* SV_E_NICK */
#define SV_MSG_LEN(a, b) _Static_assert(sizeof(a) <= 25u && sizeof(b) <= 46u, "stop line over 24 / 45 characters");
SV_MSGS(SV_MSG_LEN)
#undef SV_MSG_LEN
#define SV_MSG_TXT(a, b) a "\0" b "\0"
static const char sv_txt[] __attribute__((aligned(1))) = SV_MSGS(SV_MSG_TXT);
#undef SV_MSG_TXT

/* stop the boot: the kernel is detected here because kern_boot runs later in kernel_init (g_oxos picks the readable screen); bug check 0x72000010 + the cause
 * (P1 = the failing status or 0, P2 = the cause, P3 = the length of the game folder path) */
static void __attribute__((noreturn)) sv_fail(u32 err, u32 status)
{
    const char *l1 = sv_txt, *l2;
    u32 i = (err - 1u) * 2u;
    sv_err = err; sv_status = status;
    g_oxos = kx_has(KERN_ORD_OXOS);
    while (i--) { while (*l1) l1++; l1++; }   /* to this cause's line 1; line 2 follows it */
    l2 = l1;
    while (*l2) l2++;
    kern_stop(l1, l2 + 1, 0x72000010u + err, status, err, sv_len, sv_head);
}

/* the target of the link named nm (6 chars, "\??\D:"), written to b (cap bytes); its length, 0 if it cannot be read (the same query as rl.c rl_read_root) */
static u32 sv_qlink(const char *nm, char *b, u32 cap)
{
    struct fx_astr ln, tg; struct fx_oattr oa; void *h = 0; s32 r;
    ln.len = 6; ln.max = 7; ln.buf = (char *)nm; oa.root = 0; oa.name = &ln; oa.attr = 0x40u;
    if (((s32 (FX_KS *)(void **, void *))kx_export(203))(&h, &oa) < 0 || !h) return 0;     /* NtOpenSymbolicLinkObject */
    tg.len = 0; tg.max = (u16)(cap - 1u); tg.buf = b;
    r = ((s32 (FX_KS *)(void *, void *, u32 *))kx_export(215))(h, &tg, 0);                  /* NtQuerySymbolicLinkObject */
    fx_close(h);
    if (r < 0 || tg.len >= cap) return 0;
    b[tg.len] = 0;
    return tg.len;
}

/* the game folder: the target of D:, written to b (cap bytes), trailing backslashes cut; its length, 0 if it cannot be read. A D: that points at another drive letter
 * (\??\E:\Halo) is followed ONE level (that letter's own target, then the rest of the path); what is then not a hard disk path is refused by sv_root_check. */
static u32 sv_dlink(char *b, u32 cap)
{
    char rest[256], nm[7]; u32 n, i;
    n = sv_qlink("\\??\\D:", b, cap);
    if (!n) return 0;
    if (sv_letter(b, n)) {
        for (i = 0; i < 6u; i++) nm[i] = b[i];
        nm[6] = 0;
        for (i = 6u; i <= n; i++) rest[i - 6u] = b[i];                                        /* with the NUL */
        n = sv_qlink(nm, b, cap);
        if (!n) return 0;
        n = sv_trim(b, n);
        if (rest[0] && !(n = sv_add(b, cap, n, rest))) return 0;
    }
    return sv_trim(b, n);
}

/* a status a retry cannot change: name not found, path not found, name collision */
static u32 sv_final(u32 st) { return st == 0xC0000034u || st == 0xC000003Au || st == 0xC0000035u; }
/* one short wait before the single retry (KeDelayExecutionThread, 100 ms): the worst case is one wait per call, 3 folder calls + 2 link calls = 0.5 s; the usual boot waits 0 */
static void sv_wait(void)
{
    struct { u32 lo; s32 hi; } t;
    t.lo = (u32)-1000000; t.hi = -1;
    ((s32 (FX_KS *)(u32, u32, void *))kx_export(99))(0, 0, &t);
}

/* make the folder b (n chars), or open it when it is there; 0 = there, else the status (a file by that name, a full or read-only disk); one retry for a transient status */
static u32 sv_mkdir(const char *b, u32 n)
{
    void *h; s32 r; u32 k;
    for (k = 0; k < 2u; k++) {
        r = fx_open(b, n, &h, 0x00100001u, 3 /* FILE_OPEN_IF */, 0x21, 0x10);
        if (r >= 0) { fx_close(h); return 0; }
        if (sv_final((u32)r)) break;
        if (!k) sv_wait();
    }
    return (u32)r;
}

/* \??\<letter>: becomes a link to the folder b (n chars): an old link of that name (a stock mapping, a rerun) goes first. 0 = made, else the status; one retry for a transient status */
static u32 sv_link(char letter, char *b, u32 n)
{
    struct fx_astr ln, tg; s32 r; u32 k;
    char nm[7];
    nm[0] = '\\'; nm[1] = '?'; nm[2] = '?'; nm[3] = '\\'; nm[4] = letter; nm[5] = ':'; nm[6] = 0;
    ln.len = 6; ln.max = 7; ln.buf = nm; tg.len = (u16)n; tg.max = (u16)(n + 1u); tg.buf = b;
    for (k = 0; k < 2u; k++) {
        fx_busy++;
        ((s32 (FX_KS *)(struct fx_astr *))kx_export(69))(&ln);                               /* IoDeleteSymbolicLink (a missing link is fine) */
        r = ((s32 (FX_KS *)(struct fx_astr *, struct fx_astr *))kx_export(67))(&ln, &tg);    /* IoCreateSymbolicLink */
        fx_busy--;
        if (r >= 0) return 0;
        if (sv_final((u32)r)) break;
        if (!k) sv_wait();
    }
    return (u32)r;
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
    if (*len != sizeof old - 1u || *max != sizeof old || *buf != 0x1D6878u) { sv_state = 4; sv_fail(SV_E_NICK, 0); }   /* else the game would write NICKNAME.XBN to E: */
    for (i = 0; i < sizeof old; i++) if (s[i] != old[i]) { sv_state = 4; sv_fail(SV_E_NICK, 0); }
    __asm__ volatile("pushfl; popl %0; cli; movl %%cr0, %1" : "=r"(fl), "=r"(cr0) :: "memory");
    __asm__ volatile("movl %0, %%cr0" :: "r"(cr0 & ~0x10000u) : "memory");
    for (i = 0; i < sizeof old; i++) s[i] = i < sizeof neu ? neu[i] : 0;
    *len = (u16)(sizeof neu - 1u);
    __asm__ volatile("movl %0, %%cr0; pushl %1; popfl" :: "r"(cr0), "r"(fl) : "memory", "cc");
    sv_state = 3;
}

/* append name to b (n chars, cap bytes) and make that folder; the new length. Any failure stops the boot. */
static u32 sv_add_mkdir(char *b, u32 cap, u32 n, const char *name)
{
    u32 st;
    n = sv_add(b, cap, n, name);
    if (!n) sv_fail(SV_E_LONG, 0);
    st = sv_mkdir(b, n);
    if (st) sv_fail(SV_E_MKDIR, st);
    return n;
}
/* link letter to the folder b (n chars); a failure stops the boot */
static void sv_link_or_fail(char letter, char *b, u32 n)
{
    u32 st = sv_link(letter, b, n);
    if (st) sv_fail(SV_E_LINK, st);
}

/* the boot step: from fx_ini_load. Any failure stops the boot (sv_fail). */
static void sv_boot(void)
{
    char *b = fx_dm_dir; u32 cap = sizeof fx_dm_dir, n, root, e;
    static const u8 want[5] = { 0x83, 0xC4, 0x08, 0x31, 0xC0 };                               /* image.tsv saves_new */
    u32 i;
    if (sv_state) return;                                                                     /* once per boot: a second run would drop the links under an open save */
    for (i = 0; i < 5u; i++)                                                                  /* the build must have skipped the stock mapping: else E: gets its folders again */
        if (*(volatile u8 *)(0x18BFDu + i) != want[i]) sv_fail(SV_E_PATCH, *(volatile u32 *)0x18BFDu);
    n = sv_dlink(b, cap);
    sv_len = n;
    if (n) sv_head = *(u32 *)b;
    if (!n) sv_fail(SV_E_ROOT, 0);
    e = sv_root_check(b, n);
    if (e) sv_fail(e, 0);
    root = n;
    n = sv_add_mkdir(b, cap, root, "\\saves");
    n = sv_add_mkdir(b, cap, n, "\\UDATA");
    sv_link_or_fail('U', b, n);
    b[root + 6u] = 0;                                                                         /* back to <game folder>\saves */
    n = sv_add_mkdir(b, cap, root + 6u, "\\TDATA");
    sv_link_or_fail('T', b, n);
    sv_state = 2;
    sv_nick();
    svi_boot_run(root + 6u);                                                                  /* #867: a committed import is swapped in now, before Halo opens a save (sv_imp.c reads <game folder>\saves from the start of fx_dm_dir, which stays as it is now) */
}

#pragma GCC pop_options
#endif
