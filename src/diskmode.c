/* diskmode.c - the DISK SPEED setting: the console's side of the rules in diskmode.h (filesystem module; every flavour; #included by occ.c after fsx.c, before ui_opts.c).
 * #786, D-arch-271 / D-arch-279 (owner 12-12: the drive's transfer mode is a mod menu setting kept in the ini like the others; the shipped default stays UDMA 2).
 *
 * What it does, and when (nothing runs per frame; every call below is a boot step, a menu event or a map load):
 *  - ud_boot (kern_boot, right after the ini is loaded and the kernel is known, before Halo's own init and its level cache work): IDENTIFY, then, on OUR kernel
 *    only (g_oxos), the saved mode is put on the drive and tested (diskmode.h). On any other kernel it only reads: the row shows what the drive reports.
 *  - ud_row_init / ud_row / ud_help_off / ud_commit (ui_menu.c): the row shows the mode IN USE (a fresh IDENTIFY when the page opens), skips what the drive does
 *    not list, tells a state in its help line, and a changed value is applied and tested when the page is accepted.
 *  - ud_loaded (ui_inject.c, after every map load): the first level that loads at a raised mode clears the "trying" mark.
 * The only drive writes are SET FEATURES (command 0xEF, features 0x03, count 0x42..0x45 = UDMA 2..5) through the IDE pass-through request of the disk device;
 * IDENTIFY (0xEC) and the sample reads are read only (the partition is opened with GENERIC_READ | SYNCHRONIZE). The IDENTIFY answer holds the serial number: only
 * words 88 and 93 are copied out, the 512 bytes are zeroed before anything else runs, and nothing of it is shown or logged.
 * Memory: no allocation. The one buffer is fx_dbuf (fsx.c, 2 KB, static, the directory staging buffer, idle at these moments): IDENTIFY uses its first 512 bytes, the
 * sample is read through it in UD_REQ requests; it is zeroed after use. Nothing large on the stack. Integer-only (no SSE / MMX). SIMD: rejected (boot / menu event,
 * the hash is 256 K dword steps once per test). */
#include "diskmode.h"

#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")

#define UD_REQ        2048u                 /* one sample request: 4 sectors, sector aligned (the volume is read raw) */
#define UD_SAMPLE     0x100000u             /* the sample: the first 1 MB of the first partition that opens read only */
#define UD_IOCTL_PT   0x4D028u              /* IOCTL_IDE_PASS_THROUGH */
#define UD_ORD_IOCTL  196u                  /* NtDeviceIoControlFile */

extern u8 set_disk, set_disk_try;           /* ui_opts.c: the saved choice (ini disk_speed) and the "trying" mark (ini disk_try) */

typedef s32 (FX_KS *ud_ioctl_t)(void *, void *, void *, void *, struct fx_iosb *, u32, void *, u32, void *, u32);
typedef u32 __attribute__((may_alias)) ud_w32;
struct ud_pt { u8 feat, count, sec, lo, hi, drv, cmd, host; u32 size; void *buf; };   /* the kernel's ATA pass-through block: task file, flag, size, buffer (16 B) */
_Static_assert(sizeof(struct ud_pt) == 16, "ATA_PASS_THROUGH");

u8 ud_wait;                                 /* 1 = a raised mode is in use and no level has loaded at it yet (the ini holds disk_try = 1) */
static struct { u32 offer; int sel; u8 ok, ours, fell, prev, part; } ud;   /* the last IDENTIFY, which kernel, the sticky state, the row's last position, the sample's partition */

static void ud_wipe(u32 n) { volatile u8 *p = fx_dbuf; u32 i; for (i = 0; i < n; i++) p[i] = 0; }

/* one pass-through command on the disk device: 1 = the request went through and the drive's status has no error bit */
static u32 ud_cmd(u8 cmd, u8 feat, u8 count, void *buf, u32 size)
{
    static const char dev[] = "\\Device\\Harddisk0\\Partition0";
    struct ud_pt p; struct fx_iosb io; void *h; s32 r;
    if (fx_open(dev, sizeof dev - 1u, &h, 0x80100000u, 1, 0x20, 0x80) < 0) return 0;
    p.feat = feat; p.count = count; p.sec = p.lo = p.hi = p.drv = 0; p.cmd = cmd; p.host = 0; p.size = size; p.buf = buf;
    io.status = 0; io.info = 0;
    fx_busy++; r = ((ud_ioctl_t)kx_export(UD_ORD_IOCTL))(h, 0, 0, 0, &io, UD_IOCTL_PT, &p, 16u, &p, 16u); fx_busy--;
    fx_close(h); fx_note(r);
    return r >= 0 && !(p.cmd & 1u);             /* p.cmd = the drive's status register as returned */
}

static u32 ud_ident(void *c)
{
    u32 w88 = 0, w93 = 0, any = 0, i;
    (void)c;
    ud.ok = 0;
    if (ud_cmd(0xECu, 0, 0, fx_dbuf, 512u)) {
        for (i = 0; i < 512u; i++) any |= fx_dbuf[i];
        w88 = (u32)fx_dbuf[176] | (u32)fx_dbuf[177] << 8;
        w93 = (u32)fx_dbuf[186] | (u32)fx_dbuf[187] << 8;
        ud.ok = any != 0;
    }
    ud_wipe(512u);
    ud.sel = ud.ok ? ud_selected(w88) : -1;
    ud.offer = ud.ok ? ud_offer(w88, w93) : 1u;
    return ud.ok;
}
static int ud_sel(void *c) { (void)c; return ud.sel; }
static u32 ud_set(void *c, u32 idx) { (void)c; return idx < UD_MODES && ud_cmd(0xEFu, 0x03u, (u8)(0x42u + idx), 0, 0); }

/* the sample: UD_SAMPLE bytes from offset 0 of the first of partitions 1..5 that opens, hashed into h; 0 = a request failed, or the sample is all zero (it proves nothing).
 * The same partition is used by every read of a boot (ud.part). Offsets and sizes are sector multiples; the raw volume is read, so no file cache is in the way. */
static u32 ud_read(void *c, u32 *h)
{
    static char nm[] = "\\Device\\Harddisk0\\Partition1";
    u32 p, off, any = 0, ok = 1, at[2], last = ud.part ? ud.part : 5u;
    void *f = 0;
    (void)c;
    for (p = ud.part ? ud.part : 1u; p <= last; p++) {
        nm[sizeof nm - 2u] = (char)('0' + p);
        if (fx_open(nm, sizeof nm - 1u, &f, 0x80100000u, 1, 0x20, 0x80) >= 0) break;
        f = 0;
    }
    if (!f) return 0;
    ud.part = (u8)p;
    for (off = 0; ok && off < UD_SAMPLE; off += UD_REQ) {
        at[0] = off; at[1] = 0;
        ok = fx_io(f, 0, fx_dbuf, UD_REQ, at);
        if (!ok) break;
        *h = ud_hash(*h, fx_dbuf, UD_REQ);
        any |= *(ud_w32 *)fx_dbuf;                    /* the first dword of each request: a formatted volume does not read as all zero (the FATX signature, the FAT) */
    }
    fx_close(f);
    ud_wipe(UD_REQ);
    return ok && any;
}

static const struct ud_io ud_io = { ud_ident, ud_sel, ud_set, ud_read };

static u32 ud_cur(void) { return ud_index(ud.ok ? ud.sel : -1); }          /* the list index of the mode in use */

/* what the row's help line tells besides the value */
static u32 ud_state(void)
{
    if (!ud.ok) return UD_ST_UNAVAIL;
    if (!ud.ours) return UD_ST_LOCK;
    if (ud.fell) return ud.fell;
    return ud.offer == 1u ? (u32)UD_ST_UNAVAIL : (u32)UD_ST_OK;
}

/* kern_boot (kern.c): the saved mode, applied once at the start. A mode that was raised and never got through a level load (disk_try still 1) is not applied again:
 * UDMA 2, saved, and the row says so. A start whose mode is proven writes nothing; writes happen only on the changes in diskmode.h's ud_plan (g_ini_dirty makes the
 * menu's ini save run at the first frame). */
/* what a plan says: put the mode on the drive (tested) when there is one, then keep the result in the settings, the row's state and the "trying" flag */
static void ud_put(struct ud_plan *p, u32 menu)
{
    if (p->apply != UD_NONE) {
        ud_settle(p, ud_run(&ud_io, 0, ud_cur(), p->apply), p->apply, menu);
        ud_ident(0);
        if (menu) ud_wait = p->try;                  /* a raised mode now in use: the first level that loads clears the mark (ud_loaded) */
    }
    set_disk = p->saved; set_disk_try = p->try; ud.fell = p->fell;
    if (p->dirty) g_ini_dirty = 1;
}

void ud_boot(void)
{
    struct ud_plan p;
    ud.ours = g_oxos ? 1u : 0u;
    ud_ident(0);
    ud_plan_start(&p, set_disk, set_disk_try, ud.ours, ud.ok, ud.offer);
    ud_put(&p, 0);
}

/* ui_opts_init: the page with the row opens: a fresh IDENTIFY, the row starts on the mode in use */
u32 ud_row_init(void)
{
    ud_ident(0);
    ud.prev = 0xFFu;
    return ud_cur();
}

/* the help line's offset of the value the row shows (the value's own string, or the state's) */
u32 ud_help_off(u32 v) { return ud_help(v, ud_state()); }

/* the spinner's value each frame the row is focused: only what can be chosen (the mode in use always; with the drive's listing on our kernel, the rest of its modes) */
u32 ud_row(u32 cur)
{
    u32 off = 1u << ud_cur();
    if (ud.ok && ud.ours) off |= ud.offer;
    cur = ud_pick(cur, ud.prev, off);
    ud.prev = (u8)cur;
    return cur;
}

/* ui_opts_save: the page is accepted with the spinner on choice. A change is applied and tested; the stub's ini save follows (set_disk / set_disk_try are what it writes). */
void ud_commit(u32 choice)
{
    struct ud_plan p;
    ud_ident(0);
    ud_plan_menu(&p, choice, set_disk, set_disk_try, ud_cur(), ud.ours, ud.ok, ud.offer);
    ud_put(&p, 1);
}

/* ui_inject (after every map load that is not ui.map): the first level that loaded since a raised mode was applied. One ini write. */
void ud_loaded(void)
{
    ud_wait = 0;
    set_disk_try = 0;
    g_ini_dirty = 1;
}

#pragma GCC pop_options
