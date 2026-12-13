/* diskmode.c - the DISK SPEED setting: the console's side of the rules in diskmode.h (filesystem module; every flavour; #included by occ.c after fsx.c, before ui_opts.c).
 * #786, D-arch-271 / D-arch-279 / D-arch-282 (owner 12-12: the drive's transfer mode is a mod menu setting kept in the ini like the others; the shipped default stays UDMA 2).
 *
 * What it does, and when (nothing runs per frame; every call below is a boot step, a menu event or a map load):
 *  - ud_boot (kern_boot, right after the ini is loaded and the kernel is known, before Halo's own init and its level cache work): IDENTIFY, then, on OUR kernel
 *    only (g_oxos), the saved mode is put on the drive (a mode proven by an earlier level load: one 128 KB read as a liveness check; the drive is lowered to UDMA 2
 *    when the plan says UDMA 2 and it runs above it). On any other kernel it only reads: the row shows what the drive reports.
 *  - ud_row_init / ud_row / ud_help_off / ud_commit (ui_menu.c): the row shows the mode IN USE (a fresh IDENTIFY when the page opens), skips what the drive does
 *    not list, tells a state in its help line, and a changed value is applied and tested when the page is accepted.
 *  - ud_loaded (ui_inject.c, after every map load): the first level that loads at a raised mode clears the "trying" mark.
 * The only drive writes are SET FEATURES (command 0xEF, features 0x03, count 0x42..0x46 = UDMA 2..6) through the IDE pass-through request of the disk device, and
 * only when the kernel is ours; IDENTIFY (0xEC) and the sample reads are read only (the partition is opened with GENERIC_READ | SYNCHRONIZE). The IDENTIFY answer holds
 * the serial number: only words 88 and 93 are copied out, the 512 bytes are zeroed before anything else runs, and nothing of it is shown or logged.
 * Memory: no allocation. The one buffer is fx_dbuf (fsx.c, 2 KB, static, the directory staging buffer, idle at these moments): IDENTIFY uses its first 512 bytes, the
 * sample is read through it in UD_REQ requests (file data of the disk, not a secret: not wiped). Nothing large on the stack. Integer-only (no SSE / MMX). SIMD: rejected
 * (boot / menu event, the hash is 256 K dword steps once per test). */
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")
#include "diskmode.h"            /* inside the options: the rules are compiled small and integer-only like the rest of this file */

#ifdef DEVBUILD
#define UD_TOP        5u                    /* the list indexes the row offers: UDMA 2..6, in dev builds only until the test of D-arch-282 (ICRC count over 30 minutes of loads, read speed) passes */
#else
#define UD_TOP        4u                    /* UDMA 2..5 */
#endif
#define UD_REQ        2048u                 /* one sample request: 4 sectors, sector aligned (the volume is read raw) */
#define UD_IOCTL_PT   0x4D028u              /* IOCTL_IDE_PASS_THROUGH */
#define UD_ORD_IOCTL  196u                  /* NtDeviceIoControlFile */
#define UD_ORD_STATS  446u                  /* our kernel's data export: the address of H720Stats (the counter block) */

extern u8 set_disk, set_disk_try;           /* ui_opts.c: the saved choice (ini disk_speed) and the "trying" mark (ini disk_try) */

typedef s32 (FX_KS *ud_ioctl_t)(void *, void *, void *, void *, struct fx_iosb *, u32, void *, u32, void *, u32);
struct ud_pt { u8 feat, count, sec, lo, hi, drv, cmd, host; u32 size; void *buf; };   /* the kernel's ATA pass-through block: task file, flag, size, buffer (16 B) */
_Static_assert(sizeof(struct ud_pt) == 16, "ATA_PASS_THROUGH");

u8 ud_wait;                                 /* 1 = a raised mode is in use and no level has loaded at it yet (the ini holds disk_try = 1) */
static struct { u32 offer; const u8 *blk; int sel; u8 ok, ours, fell, prev, part; } ud;   /* the last IDENTIFY, the kernel's counter block (none: null), the sample's partition (none: zero), which kernel, the sticky state, the row's last position */

/* the disk device (partition 0: the commands) or a partition of it (the sample), read only */
static s32 ud_open(u32 part, void **h)
{
    static char nm[] = "\\Device\\Harddisk0\\Partition00";
    u32 n = sizeof nm - 3u;
    if (part > 9u) nm[n++] = (char)('0' + part / 10u);
    nm[n++] = (char)('0' + part % 10u);
    return fx_open(nm, n, h, 0x80100000u, 1, 0x20, 0x80);
}

/* one pass-through command on the disk device: 1 = the request went through and the drive's status has no error bit */
static u32 ud_cmd(u8 cmd, u8 feat, u8 count, void *buf, u32 size)
{
    struct ud_pt p; struct fx_iosb io; void *h; s32 r;
    if (ud_open(0, &h) < 0) return 0;
    p.feat = feat; p.count = count; p.sec = p.lo = p.hi = p.drv = 0; p.cmd = cmd; p.host = 0; p.size = size; p.buf = buf;
    io.status = 0; io.info = 0;
    fx_busy++; r = ((ud_ioctl_t)kx_export(UD_ORD_IOCTL))(h, 0, 0, 0, &io, UD_IOCTL_PT, &p, 16u, &p, 16u); fx_busy--;
    fx_close(h); fx_note(r);
    return r >= 0 && !(p.cmd & 1u);             /* p.cmd = the drive's status register as returned */
}

#ifdef DEVBUILD
/* #786 (D-arch-292), dev builds only: the hardware's own answer, read only. ud_dev (a static in the dev image, address in the build's .map / .syms as ud_dev; xbx peek ud_dev 32):
 * [0] "UDV1" (0x31564455), [1] the IDE controller's PCI config dword 0x60 (UDMA timing: byte 0x63 primary master, 0x62 the DVD drive; ours writes 0xC0 | code),
 * [2] IDENTIFY word 88, [3] IDENTIFY word 93, [4] PCI dword 0 (10DE:01BC when the read is real), [5] reads so far, [6] the reads' last PCI dword 0x60 of the one before (to see a change),
 * [7] the controller's command / status dword 4. HalReadWritePCISpace (kernel ordinal 46, stdcall, 6 args) is called with WritePCISpace = 0 only: never a write. */
u32 ud_dev[8];
typedef void (FX_KS *ud_pci_t)(u32, u32, u32, void *, u32, u8);
static void ud_devread(u32 w88, u32 w93)
{
    ud_pci_t rd = (ud_pci_t)kx_export(46u);
    u32 v;
    ud_dev[0] = 0x31564455u;
    ud_dev[6] = ud_dev[1];
    rd(0, 9u, 0x60u, &v, 4u, 0); ud_dev[1] = v;
    rd(0, 9u, 0x00u, &v, 4u, 0); ud_dev[4] = v;
    rd(0, 9u, 0x04u, &v, 4u, 0); ud_dev[7] = v;
    ud_dev[2] = w88; ud_dev[3] = w93; ud_dev[5]++;
}
#endif

/* IDENTIFY: the selected mode (-1 = no answer, or none selected). Word 88 alone says the answer is real (a drive that lists no UDMA mode is not offered any). */
static int ud_ident(void)
{
    u32 w88 = 0, w93 = 0, *z = (u32 *)fx_dbuf, n = 128u;
    ud.ok = 0;
    if (ud_cmd(0xECu, 0, 0, fx_dbuf, 512u)) {
        w88 = (u32)fx_dbuf[176] | (u32)fx_dbuf[177] << 8;
        w93 = (u32)fx_dbuf[186] | (u32)fx_dbuf[187] << 8;
        ud.ok = w88 != 0;
    }
#ifdef DEVBUILD
    ud_devread(w88, w93);
#endif
    __asm__ volatile("rep stosl" : "+D"(z), "+c"(n) : "a"(0u) : "memory");   /* the serial number and the model are not ours to keep */
    ud.sel = ud.ok ? ud_selected(w88) : -1;
    ud.offer = ud.ok && ud.ours ? ud_offer(w88, w93, UD_TOP, ud.blk && ud.part) : 0u;      /* what the row may move to: nothing on another kernel */
    return ud.sel;
}
static int ud_set(u32 idx)
{
    if (!(ud.ours && idx < UD_N && ud_cmd(0xEFu, 0x03u, (u8)(0x42u + idx), 0, 0))) return -1;
    return ud_ident();
}

/* the kernel's retry / ICRC count (D-arch-282): CmdRetries + IcrcCount of H720Stats, our kernel's data export 446 (found by ud_boot: no block, no faster mode) */
static u32 ud_errs(void) { return ud.blk ? ud_cnt(ud.blk) : 0u; }

/* the sample: the first np of the UD_PLACES places (diskmode.h) of the game's partition (ud.part), UD_PLACE_BYTES each, hashed into h;
 * 0 = it does not open, a request failed, or fewer than ud_need(np) places hold data (all zero proves nothing). Offsets and sizes are sector multiples; the raw volume is
 * read, so no file cache is in the way. */
static u32 ud_read(u32 *h, u32 np)
{
    u32 k, r, nz, good = 0, ok = 1, at[2];
    void *f;
    if (ud_open(ud.part, &f) < 0) return 0;
    for (k = 0; ok && k < np; k++) {
        for (nz = r = 0; ok && r < UD_PLACE_BYTES; r += UD_REQ) {
            at[0] = ud_place(k) + r; at[1] = 0;
            ok = fx_io(f, 0, fx_dbuf, UD_REQ, at);
            if (ok) *h = ud_hash(*h, fx_dbuf, UD_REQ, &nz);
        }
        good += nz != 0;
    }
    fx_close(f);
    return ok && good >= ud_need(np);
}

static const struct ud_io ud_io = { ud_set, ud_read, ud_errs };

/* what the row's help line tells besides the value */
static u32 ud_state(void)
{
    if (!ud.ok) return UD_ST_UNAVAIL;
    if (!ud.ours) return UD_ST_LOCK;
    if (ud.fell) return ud.fell;
    return ud.offer == 1u ? (u32)UD_ST_UNAVAIL : (u32)UD_ST_OK;
}

/* IDENTIFY, the plan (diskmode.h ud_plan), then what it says: put the mode on the drive (tested; the start's proven mode gets the liveness read only) when there is one,
 * and keep the result in the settings, the row's state and the "trying" flag. Writes happen only on the changes the plan marks (g_ini_dirty makes the menu's ini save run at
 * the first frame). menu = 0: the start; menu = 1: the page was accepted with the spinner on choice (the stub's ini save follows: set_disk / set_disk_try are what it writes). */
static void ud_go(u32 menu, u32 choice)
{
    struct ud_plan p;
    ud_ident();
    ud_plan(&p, menu, choice, set_disk, set_disk_try, ud_index(ud.sel), ud.ours, ud.ok, ud.offer);
    if (p.apply != UD_NONE) {
        ud_settle(&p, ud_run(&ud_io, ud_index(ud.sel), p.apply, !menu), p.apply, menu);
        if (menu) ud_wait = p.try;                   /* a raised mode now in use: the first level that loads clears the mark (ud_loaded) */
    }
    set_disk = p.saved; set_disk_try = p.try; ud.fell = p.fell;
    if (p.dirty) g_ini_dirty = 1;
}

/* kern_boot (kern.c): the saved mode, applied once at the start. A mode that was raised and never got through a level load (disk_try still 1) is not applied again:
 * UDMA 2 (the drive is lowered if a quick restart left it up), saved, and the row says so. A start whose mode is proven writes nothing. */
void ud_boot(void)
{
    ud.ours = g_oxos ? 1u : 0u;
    if (ud.ours) {
        const u32 *b = kx_has(UD_ORD_STATS) ? (const u32 *)kx_export(UD_ORD_STATS) : 0;
        struct fx_astr *img = (struct fx_astr *)kx_export(326);          /* XeImageFileName: the game's own path */
        u32 c[2], i;
        void *f;
        if (b && ud_blk_ok(b[0], b[1])) ud.blk = (const u8 *)b;
        c[0] = img && img->buf ? ud_part(img->buf, img->len) : 0u; c[1] = 1u;      /* the game's partition, else partition 1; neither opens raw: no sample, no faster mode */
        for (i = 0; i < 2u && !ud.part; i++) if (c[i] && ud_open(c[i], &f) >= 0) { fx_close(f); ud.part = (u8)c[i]; }
    }
    ud_go(0, 0);
}

/* ui_opts_init: the page with the row opens: a fresh IDENTIFY, the row starts on the mode in use */
u32 ud_row_init(void)
{
    ud_ident();
    ud.prev = 0xFFu;
    return ud_index(ud.sel);
}

/* the help line's offset of the value the row shows (the value's own string, or the state's) */
u32 ud_help_off(u32 v) { return ud_help(v, ud_state()); }

/* the spinner's value each frame the row is focused: only what can be chosen (the mode in use always; with the drive's listing on our kernel, the rest of its modes) */
u32 ud_row(u32 cur)
{
    cur = ud_pick(cur, ud.prev, 1u << ud_index(ud.sel) | ud.offer);
    ud.prev = (u8)cur;
    return cur;
}

/* ui_opts_save: the page is accepted with the spinner on choice: a change is applied and tested */
void ud_commit(u32 choice) { ud_go(1, choice); }

/* ui_inject (after every map load that is not ui.map): the first level that loaded since a raised mode was applied. One ini write. */
void ud_loaded(void)
{
    ud_wait = 0;
    set_disk_try = 0;
    g_ini_dirty = 1;
}

#pragma GCC pop_options
