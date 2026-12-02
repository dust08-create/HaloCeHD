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
