/* disk_sim.c - #254 (#240 slice 1): READ-ONLY hardware probe for the slow-disk simulation. Debug builds only (#included by
 * telem.c, TELEM; release has none). Nothing here touches the I/O path: it only reads kernel objects and times timers.
 *
 * Armed by the poke ds_req = 1 (hw.py poke by symbol, like t163_on); telem_net_tick runs ds_probe once on the game thread
 * (PASSIVE_LEVEL, blocks about 0.1 s for the 100 timers) and clears ds_req. Results are read back with peeks of ds_*.
 *   Devices (ObReferenceObjectByName, kernel ordinal 247, type IoDeviceObjectType = ordinal 70):
 *     ds_r[i] = { NTSTATUS, DeviceObject, DriverObject, driver dword 5 (MajorFunction[IRP_MJ_READ], offset 0x14),
 *                 driver dword 6 (MajorFunction[IRP_MJ_WRITE], offset 0x18), device dword 3 (MountedOrSelfDevice) }
 *     (the Xbox IRP_MJ order is CREATE 0, CLOSE 1, READ 2, WRITE 3: checked against the raw dump on hardware 12-02)
 *     i: 0 \Device\Harddisk0\Partition1, 1 \Device\Harddisk0\Partition0, 2 \Device\CdRom0
 *     ds_dv[i][0..7] raw device object dwords, ds_drv[i][0..11] raw driver object dwords (DriverStartIo, DriverDeleteDevice,
 *     DriverDismountVolume, then MajorFunction[0..8]); the raw dump is what the offsets above were checked against.
 *   ds_same bits: 0 HDD P1 driver == CD driver, 1 P1 driver == P0 driver, 2 P1 device == P0 device, 3 P1 read == P0 read,
 *     4 P1 write == P0 write. (Whether P1 forwards its request to P0 is NOT decided here: a hook of the P0 pointer has to show it.)
 *   Timers: 100 one-shot 1 ms KTIMERs (KeInitializeTimerEx 113, KeSetTimer 149, KeWaitForSingleObject 159, 1 s timeout),
 *     ds_tdelta[k] = KeQueryPerformanceCounter ticks from just before KeSetTimer to the wait's return (0xFFFFFFFF = timed out);
 *     ds_tfreq = KeQueryPerformanceFrequency (127) as u32 (ticks per second); ds_done counts finished probes. */
#define DS_TN 100
typedef unsigned long long ds_u64;
typedef s32 (KS *ds_ref_t)(struct tl_astr *, u32, void *, void *, void **);
typedef void (__attribute__((fastcall)) *ds_deref_t)(void *);
typedef void (KS *ds_tinit_t)(void *, u32);
typedef u8 (KS *ds_tset_t)(void *, u32, s32, void *);
typedef s32 (KS *ds_wait_t)(void *, u32, u32, u8, s32 *);
typedef ds_u64 (KS *ds_q_t)(void);

u32 ds_req, ds_done, ds_same, ds_tfreq, ds_ty;
u32 ds_r[3][6], ds_dv[3][8], ds_drv[3][12];
u32 ds_tdelta[DS_TN];
static u32 ds_tmr[10] __attribute__((aligned(8)));       /* KTIMER (0x28 bytes) */

static const char *const ds_nm[3] = { "\\Device\\Harddisk0\\Partition1", "\\Device\\Harddisk0\\Partition0", "\\Device\\CdRom0" };

static void ds_probe(void)
{
    const char *const *nm = ds_nm;
    u32 i, k;
    void *ty = kx_export(70);                             /* IoDeviceObjectType: the export IS the OBJECT_TYPE (hardware 12-02: reading a pointer from it gave STATUS_OBJECT_TYPE_MISMATCH 0xC0000024) */
    ds_q_t qc = (ds_q_t)kx_export(126);
    ds_u64 t0;
    ds_ty = (u32)ty; ds_req = 0;
    for (i = 0; i < 3; i++) {
        struct tl_astr a; void *o = 0; s32 st; u32 *d, *r = ds_r[i];
        for (k = 0; nm[i][k]; k++) {}
        a.len = (u16)k; a.max = (u16)(k + 1); a.buf = (char *)nm[i];
        st = ((ds_ref_t)kx_export(247))(&a, 0, ty, 0, &o);
        r[0] = (u32)st;
        if (st < 0 || !o) continue;
        r[1] = (u32)o;
        if (tl_readable((u32)o, 32)) {
            d = o; for (k = 0; k < 8; k++) ds_dv[i][k] = d[k];
            r[5] = d[3]; r[2] = d[2];
            if (d[2] && tl_readable(d[2], 48)) {
                d = (u32 *)d[2]; for (k = 0; k < 12; k++) ds_drv[i][k] = d[k];
                r[3] = d[5]; r[4] = d[6];
            }
        }
        ((ds_deref_t)kx_export(250))(o);                  /* ObfDereferenceObject */
    }
    ds_same = (ds_r[0][2] == ds_r[2][2]) | (ds_r[0][2] == ds_r[1][2]) << 1 | (ds_r[0][1] == ds_r[1][1]) << 2 |
              (ds_r[0][3] == ds_r[1][3]) << 3 | (ds_r[0][4] == ds_r[1][4]) << 4;
    ds_tfreq = (u32)((ds_q_t)kx_export(127))();
    for (i = 0; i < DS_TN; i++) {
        s32 to[2] = { -10000000, -1 };                    /* 1 s, relative (100 ns units) */
        ((ds_tinit_t)kx_export(113))(ds_tmr, 0);          /* NotificationTimer */
        t0 = qc();
        ((ds_tset_t)kx_export(149))(ds_tmr, (u32)-10000, -1, 0);   /* 1 ms relative, no DPC */
        k = (u32)((ds_wait_t)kx_export(159))(ds_tmr, 0, 0, 0, to);
        ds_tdelta[i] = k == 0 ? (u32)(qc() - t0) : 0xFFFFFFFFu;
    }
    ds_done++;
}

/* ======================================================================================================================================
 * #258 (D-proc-101, D-arch-67/68/69): the SLOW-DISK SIMULATION. Dev / TELEM builds only (this file is only reached from telem.c; a release
 * image has none of it). It makes the HDD as slow as a stock 5400 rpm IDE drive on UDMA 2, for EVERY hard-disk request (Halo's own loads, the
 * Z: cache, FATX metadata, the mod's reads; reads AND writes), so that "resident by the deadline" and the rate-adaptive logic are measured where
 * they are worst.
 *
 * Hook (hardware 12-02, #254; the handler 0x8002A516 read back and disassembled on the console 12-02 for this slice):
 *   the HDD driver 0x80012550 (shared by every Partition device, found through \Device\Harddisk0\Partition1's DriverObject, device dword 2)
 *   holds MajorFunction[READ] (driver dword 5) = MajorFunction[WRITE] (dword 6) = 0x8002A516. A data-pointer swap, no code patch. The
 *   handler (stdcall: device, irp) validates the request, rewrites its own stack location (partition start added, sector numbers), sets
 *   SL_PENDING_RETURNED (stack location byte +3, bit 0), calls the packet start function and returns STATUS_PENDING: every HDD request is
 *   already asynchronous. It contains no IoCallDriver to a lower device, so a request cannot pass it twice (the counters check that).
 *   Xbox IRP: CurrentStackLocation at IRP+0x5C; stack location: byte 0 MajorFunction (READ 2, WRITE 3), +4 Length, +8 Key, +0xC ByteOffset
 *   (u64, relative to the partition); device dword 6 (+0x18) = DeviceExtension: +8 the partition's start byte offset (u64).
 * Wrapper (dk_wrap, any IRQL up to DISPATCH): reads length and absolute byte offset; the model (disk_model.h) gives the due time. Mode 1
 *   (stock): if the queue is empty and the request is due within the timer floor it is forwarded at once (no pending, no queue); else the
 *   wrapper marks the IRP pending (what the handler would do), appends it to a queue of DK_Q = 32 entries (cli region = a spin lock on the single
 *   CPU: a few dozen instructions, no kernel call inside), signals the thread and returns STATUS_PENDING. Queue full: forwarded at once, counted
 *   (qfull). Mode 2 (measure): the model runs, nothing is delayed, the request is forwarded at once. Mode 0: the hook is out.
 * Thread (dk_sys, one system thread, priority 10): waits on an event while the queue is empty, otherwise on a KTIMER armed (due - now - 1 ms) for
 *   the head; the timer fires 0..1 clock tick late, so the head is forwarded when it is due within the 2 ms floor, early by under 2 ms (dm_sleep:
 *   the error is not carried; the next due time comes from the drive clock, not from when the forward happened). The forward calls the original
 *   handler with dk_cur = the IRP, so a re-dispatch of that same IRP from inside it (not expected) passes straight through.
 * Control: ini disk_slow=0|1|2 (off / stock / measure; 60_debug_tools.asm next to cpu_slow, boot only), the poke dk_req = mode + 1 (hw.py poke,
 *   like ds_req), PC command 19 val = mode (telem.c). Any request clears the statistics and the drive clock. The statistics are the structs dk_c
 *   (control: state, err, mode, qpc hz, priority result) and dk_s (counters), dk_dev / dk_devn (calls per device object: Partition1, Partition0, ..),
 *   dk_log (the raw fields of the first DK_LOG requests: device, irp, stack location, its first dword, length, offset lo / hi, partition start).
 * Unhook: dk_stop (asm telem_kexec, before the quick reboot that loads another xbe; the kernel and its driver objects survive that reboot) puts
 *   both pointers back, flushes the queue (a forward needs no delay once quit is set) and waits for the thread to end (its code is in the image
 *   the next xbe overwrites). dk_restore (telem_fatal_trap's ordinary-reboot branch: the PCI reset follows, which reloads the kernel) only puts
 *   the pointers back. Kernel ordinals (nxdk xboxkrnl.exe.def): KeInitializeEvent 108, KeSetEvent 145, KeSetPriorityThread 148,
 *   PsCreateSystemThreadEx 255 (10 arguments; SystemRoutine as Halo's own XAPI call at 0x12C1C passes it), PsTerminateSystemThread 258,
 *   KeDelayExecutionThread 99, NtClose 187, plus the ones of the probe above. */
#pragma GCC push_options
#pragma GCC optimize("Os")                /* size, like the other cold dev helpers (helpers.h kx_export): a request is ms of disk time */
#include "disk_model.h"
#define DK_Q    32u
#define DK_NDEV 8u
#define DK_LOG  12u
typedef s32 (KS *dk_disp_t)(void *, void *);
typedef s32 (KS *dk_thr_t)(void **, u32, u32, u32, u32 *, void *, void *, u32, u32, void *);
typedef s32 (KS *dk_setev_t)(void *, s32, u32);
typedef void (KS *dk_evinit_t)(void *, u32, u32);
typedef s32 (KS *dk_prio_t)(void *, s32);
typedef s32 (KS *dk_delay_t)(u32, u32, s32 *);
typedef void (KS *dk_term_t)(s32);
typedef u8 (KS *dk_irql_t)(void);

struct dk_ctl {                         /* dk_c: control, kept across mode requests */
    u32 ver, state, err, mode, hz, prio, thr_h, loops;
};  /* state: bit 0 driver resolved, 1 hooked, 2 thread up, 3 hz is 3,375,000, 4 quit asked, 5 thread ended; err: step << 16 | status (1 name, 2 driver, 3 hz, 4 event / timer, 5 thread) */
struct dk_stat {                        /* dk_s: counters, cleared by every mode request */
    u32 n[2], bytes[2], seq[2];         /* requests seen by the wrapper (read, write), bytes, sequential ones */
    u32 passed;                         /* forwarded at once (mode 0 / 2 and requests due within the floor with an empty queue) */
    u32 qfull, dup, redisp;             /* queue full (forwarded at once); the same IRP already queued; the IRP being forwarded came back */
    u32 maxq, fwd;                      /* deepest queue; forwarded by the thread */
    u32 early_n, early_us, late_n, late_us, late_max_us;   /* thread forwards before / after the due time (us summed) */
    u32 svc_us, wait_us;                /* model: sum of service times, sum of (due - arrival) */
    u32 added_us;                       /* applied: sum of (forward time - arrival), stock mode */
    u32 bad;                            /* a request with no stack location */
};
struct dk_ctl dk_c;
struct dk_stat dk_s;
u32 dk_dev[DK_NDEV], dk_devn[DK_NDEV][2], dk_log[DK_LOG][8], dk_logn, dk_req;
struct dk_ent { void *dev, *irp; ds_u64 due, t0; };
static struct dk_ent dk_q[DK_Q];
static volatile u32 dk_qh, dk_qn, dk_quit;
static volatile u32 dk_mode;
static void *volatile dk_cur;
static struct dm_cfg dk_cfg;
static struct dm_st dk_ms;
static u32 dk_drv, dk_orig[2];
static u32 dk_ev[4], dk_done[4] __attribute__((aligned(4)));        /* KEVENTs (0x10 bytes) */
static u32 dk_tm[10] __attribute__((aligned(8)));                   /* KTIMER (0x28 bytes) */
static ds_q_t dk_qc;
static dk_setev_t dk_setev;

static u32 dk_us(ds_u64 t) { return (u32)((t * 310690u) >> 20); }   /* ticks of 3,375,000 Hz -> us (8 / 27) */
static void dk_clear(void)
{
    u32 *p = (u32 *)&dk_s, i;
    for (i = 0; i < sizeof dk_s / 4; i++) p[i] = 0;
    for (i = 0; i < DK_NDEV; i++) dk_dev[i] = dk_devn[i][0] = dk_devn[i][1] = 0;
    dk_logn = 0; dk_ms.busy = dk_ms.head = 0; dk_ms.have = 0; dm_stock(&dk_cfg);
}

static s32 KS dk_wrap(void *dev, void *irp)
{
    u32 *sl = *(u32 **)((u8 *)irp + 0x5C), *ext = *(u32 **)((u8 *)dev + 0x18);
    u32 major, len, i, f, mode = dk_mode, wr, seq = 0, how = 0;     /* how: 0 forward at once, 1 queued */
    ds_u64 now = 0, off, due;
    dk_disp_t orig;
    if (!sl) { dk_s.bad++; return ((dk_disp_t)dk_orig[0])(dev, irp); }
    major = *(u8 *)sl; wr = major == 3u;
    orig = (dk_disp_t)dk_orig[wr];
    if (!mode || irp == dk_cur) { if (mode) dk_s.redisp++; return orig(dev, irp); }
    len = sl[1];
    if (len > 0x800000u) len = 0x800000u;                    /* the model's input only (a request of more than 8 MiB, or a mis-read field, must not park the disk for minutes) */
    off = *(ds_u64 *)(sl + 3) + ((u32)ext >= 0x80000000u ? *(ds_u64 *)(ext + 2) : 0);
    now = dk_qc();
    f = fr_lock();
    if (dk_logn < DK_LOG) { u32 *r = dk_log[dk_logn++]; r[0] = (u32)dev; r[1] = (u32)irp; r[2] = (u32)sl; r[3] = sl[0]; r[4] = len; r[5] = sl[3]; r[6] = sl[4]; r[7] = (u32)ext >= 0x80000000u ? ext[2] : 0; }
    for (i = 0; i < DK_NDEV && dk_dev[i] && dk_dev[i] != (u32)dev; i++) {}
    if (i < DK_NDEV) { dk_dev[i] = (u32)dev; dk_devn[i][wr]++; }
    seq = dk_ms.have && off == dk_ms.head;
    dk_s.svc_us += dk_us(dm_svc(&dk_cfg, &dk_ms, off, len));
    due = dm_request(&dk_cfg, &dk_ms, now, off, len);
    dk_s.n[wr]++; dk_s.bytes[wr] += len; dk_s.seq[wr] += seq; dk_s.wait_us += dk_us(due - now);
    if (mode == 1u) {
        if (dk_qn >= DK_Q) dk_s.qfull++;
        else if (!dk_qn && !dm_sleep(&dk_cfg, due, now)) dk_s.passed++;
        else {
            for (i = 0; i < dk_qn; i++) if (dk_q[(dk_qh + i) % DK_Q].irp == irp) break;
            if (i < dk_qn) dk_s.dup++;
            else {
                struct dk_ent *e = &dk_q[(dk_qh + dk_qn) % DK_Q];
                *((u8 *)sl + 3) |= 1;                       /* SL_PENDING_RETURNED: as the handler does before it returns STATUS_PENDING */
                e->dev = dev; e->irp = irp; e->due = due; e->t0 = now;
                how = dk_qn ? 2u : 1u; dk_qn++;
                if (dk_qn > dk_s.maxq) dk_s.maxq = dk_qn;
            }
        }
    } else dk_s.passed++;
    fr_unlock(f);
    if (!how) return orig(dev, irp);
    if (how == 1u) dk_setev(dk_ev, 0, 0);                    /* the thread sleeps on the event only while the queue is empty */
    return 0x103;                                            /* STATUS_PENDING */
}

static void KS dk_sys(void *start, void *ctx)
{
    void *thr; ds_wait_t wt = (ds_wait_t)kx_export(159); ds_tset_t ts = (ds_tset_t)kx_export(149);
    (void)start; (void)ctx;
    __asm__ volatile("movl %%fs:0x28, %0" : "=r"(thr));      /* KPCR.CurrentThread, as Halo's thread start-up reads it (0x12B5B) */
    dk_c.prio = (u32)((dk_prio_t)kx_export(148))(thr, 10);
    for (;;) {
        void *dev = 0, *irp = 0; ds_u64 due = 0, t0 = 0, n; u32 f, have, sl;
        dk_c.loops++;
        f = fr_lock(); have = dk_qn;
        if (have) { struct dk_ent *e = &dk_q[dk_qh]; dev = e->dev; irp = e->irp; due = e->due; t0 = e->t0; }
        fr_unlock(f);
        if (!have) { if (dk_quit) break; wt(dk_ev, 0, 0, 0, 0); continue; }
        n = dk_qc();
        sl = dk_quit ? 0u : dm_sleep(&dk_cfg, due, n);
        if (sl) {
            s32 rel;
            if (sl > 0x10000000u) sl = 0x10000000u;                 /* (79 s: far past any queue) */
            rel = -(s32)(u32)(((ds_u64)sl * 194181u) >> 16);   /* ticks -> 100 ns units (80 / 27), negative = relative */
            ts(dk_tm, (u32)rel, -1, 0); wt(dk_tm, 0, 0, 0, 0);
            continue;
        }
        f = fr_lock(); dk_qh = (dk_qh + 1u) % DK_Q; dk_qn--; fr_unlock(f);
        if (n < due) { dk_s.early_n++; dk_s.early_us += dk_us(due - n); }
        else { u32 l = dk_us(n - due); dk_s.late_n++; dk_s.late_us += l; if (l > dk_s.late_max_us) dk_s.late_max_us = l; }
        dk_s.added_us += dk_us(n - t0); dk_s.fwd++;
        dk_cur = irp;
        ((dk_disp_t)dk_orig[*(u8 *)(*(u32 **)((u8 *)irp + 0x5C)) == 3u])(dev, irp);
        dk_cur = 0;
    }
    dk_c.state |= 0x20u;
    dk_setev(dk_done, 0, 0);
    ((dk_term_t)kx_export(258))(0);
}

static u32 dk_resolve(void)
{
    struct tl_astr a; void *o = 0, *ty = kx_export(70); u32 *d, k; s32 st;
    const char *nm = ds_nm[0];
    for (k = 0; nm[k]; k++) {}
    a.len = (u16)k; a.max = (u16)(k + 1); a.buf = (char *)nm;
    st = ((ds_ref_t)kx_export(247))(&a, 0, ty, 0, &o);
    if (st < 0 || !o) { dk_c.err = 0x10000u | ((u32)st & 0xFFFFu); return 0; }
    d = o; k = tl_readable((u32)o, 32) ? d[2] : 0;
    ((ds_deref_t)kx_export(250))(o);
    if (!k || !tl_readable(k, 0x20)) { dk_c.err = 0x20000u; return 0; }
    d = (u32 *)k;
    if (d[5] < 0x80010000u || d[5] > 0x80100000u || d[6] < 0x80010000u || d[6] > 0x80100000u) { dk_c.err = 0x20001u; return 0; }   /* not a kernel handler: already hooked, or not what #254 read */
    dk_drv = k; dk_orig[0] = d[5]; dk_orig[1] = d[6];
    dk_c.state |= 1u;
    return 1;
}
static u32 dk_install(void)
{
    u32 f, *d;
    if (dk_c.state & 2u) return 1;
    if (!(dk_c.state & 1u) && !dk_resolve()) return 0;
    if (!(dk_c.state & 8u)) {
        dk_qc = (ds_q_t)kx_export(126);
        if ((u32)((ds_q_t)kx_export(127))() != DM_HZ) { dk_c.err = 0x30000u; return 0; }
        dk_c.hz = DM_HZ; dk_c.state |= 8u;
    }
    if (!(dk_c.state & 4u)) {
        void *h = 0; u32 id = 0; s32 st;
        dk_setev = (dk_setev_t)kx_export(145);
        ((dk_evinit_t)kx_export(108))(dk_ev, 1, 0);          /* SynchronizationEvent: auto-reset */
        ((dk_evinit_t)kx_export(108))(dk_done, 0, 0);        /* NotificationEvent */
        ((ds_tinit_t)kx_export(113))(dk_tm, 1);              /* SynchronizationTimer: auto-reset */
        dk_quit = 0; dk_qh = dk_qn = 0;
        st = ((dk_thr_t)kx_export(255))(&h, 0, 0x10000u, 0, &id, (void *)dk_sys, 0, 0, 0, (void *)dk_sys);
        if (st < 0) { dk_c.err = 0x50000u | ((u32)st & 0xFFFFu); return 0; }
        dk_c.thr_h = (u32)h; ((k_close_t)kx_export(187))(h);
        dk_c.state |= 4u;
    }
    d = (u32 *)dk_drv;
    f = fr_lock();
    if (d[5] == dk_orig[0] && d[6] == dk_orig[1]) { d[5] = (u32)dk_wrap; d[6] = (u32)dk_wrap; dk_c.state |= 2u; }
    fr_unlock(f);
    return (dk_c.state & 2u) ? 1u : 0u;
}
/* the two pointers back (data stores, any context) */
static void dk_restore(void)
{
    u32 f, *d = (u32 *)dk_drv;
    if (!(dk_c.state & 2u)) return;
    f = fr_lock();
    if (d[5] == (u32)dk_wrap) d[5] = dk_orig[0];
    if (d[6] == (u32)dk_wrap) d[6] = dk_orig[1];
    dk_c.state &= ~2u;
    fr_unlock(f);
}
static void dk_set_mode(u32 m)
{
    u32 f;
    if (m > 2u) return;
    if (m && !dk_install()) m = 0;
    f = fr_lock(); dk_mode = 0; dk_clear(); dk_mode = m; dk_c.mode = m; dk_c.ver = 0x444B0001u; fr_unlock(f);
    if (!m) dk_restore();
}
/* from the asm telem_kexec (before the quick reboot): hook out, queue flushed, thread ended */
void dk_stop(void)
{
    s32 to[2] = { -20000000, -1 }, dl[2] = { -50000, -1 };
    dk_mode = 0; dk_restore();
    if (!(dk_c.state & 4u) || (dk_c.state & 0x20u)) return;
    dk_quit = 1; dk_c.state |= 0x10u;
    if (((dk_irql_t)kx_export(103))() != 0) return;            /* cannot wait above PASSIVE_LEVEL: the thread still drains */
    dk_setev(dk_ev, 0, 0);
    ((ds_tset_t)kx_export(149))(dk_tm, (u32)-10000, -1, 0);   /* wake it from a timer sleep */
    ((ds_wait_t)kx_export(159))(dk_done, 0, 0, 0, to);
    ((dk_delay_t)kx_export(99))(0, 0, dl);                     /* it is past the event; let it reach PsTerminateSystemThread */
}
/* once per Present, from telem_net_tick: the mode request (ini at boot, poke dk_req, PC command 19) is carried out on the game thread */
static void dk_tick(void)
{
    u32 r = dk_req;
    if (r) { dk_req = 0; dk_set_mode(r - 1u); }
}
#pragma GCC pop_options
