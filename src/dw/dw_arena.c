/* dw_arena.c - reserve the fixed 4 MB dw arena and keep its control block (#659 design, #670 S1). TELEM and PLAYTEST builds only (release: none, D-arch-176).
 * #included by occ.c after dw_trace.c (the meter below runs the feeds' raw store sequences). Layout and ids: dw.h.
 *
 * dw_boot runs from kernel_init RIGHT AFTER patch_mem_limit_signature (owner D-arch-192): on a cold boot the kernel refuses any contiguous block above 64 MB until that patch
 * widens its limit, and the arena sits at 76 MB (#668: healthy video across a quick reboot; 65-81 MB survives the SMC reset too; the 56-60 MB band hung a quick reboot).
 * It is the first dev reservation: before mem64's wall (m64_boot), the FB pool and Halo's fixed blocks.
 *
 * A boot that finds the control block intact (magic, version, size, phys, header crc) KEEPS everything: the rings continue and hold the previous run's records below the
 * heads saved in DW_C_BOOT_HEADS (S2 reads them). Otherwise it is a cold init: the control block and the ring area are cleared (rep stosd: one 168 KB clear per cold boot,
 * 0.15 ms either way; MMX / SSE rejected: it is memory-bound and runs once, and there is no shared clear helper to reuse), the ring table written, and the magic stored LAST.
 *
 * Boot cost metering (D-arch-170): after the init the six feeds run N times each with interrupts off, against a SCRATCH copy of the control block and rings that lives in the
 * arena's own unused stash range (dw_base is pointed at it for the loop, so the real rings, which may hold the previous run's records, are never touched). The empty
 * loop is subtracted. DW_C_COST = the full feed call (with its dev-ledger scope), DW_C_COST_RAW = the store sequence alone. dev_total is restored afterwards. */
#if defined(TELEM) || defined(PLAYTEST)
#pragma GCC push_options
#pragma GCC optimize("no-tree-vectorize")
#define DW_METER_N 48u                                      /* at most the smallest ring (DW_FOP_N = 64): the loop never wraps */
#define DW_METER_FAKE DW_OFF_METER                          /* the scratch control block: its own range at the arena's tail (dw.h), never one S4 uses; its rings land at +0x20000 */
static u32 dw_crc(const u32 *w, u32 n) { u32 h = 0x5A17C0DEu, i; for (i = 0; i < n; i++) h = ((h << 7) | (h >> 25)) ^ (w[i] + i); return h; }
static u32 dw_hdrcrc(const u8 *b)                           /* version .. phys, then the ring table without the heads (words 3 of each descriptor): the static part of the control block */
{
    u32 h = dw_crc((const u32 *)(b + DW_C_VERSION), 3u), i;
    for (i = 0; i < DW_NRING_MAX; i++) h = ((h << 3) | (h >> 29)) ^ dw_crc((const u32 *)(b + DW_C_RING_TAB + i * DW_RING_DESC), 3u);
    return h;
}
static void dw_ring_init(u8 *b, u32 r, u32 off, u32 nent, u32 esize)
{
    u32 *d = (u32 *)(b + DW_C_RING_TAB + r * DW_RING_DESC);
    d[0] = off; d[1] = nent; d[2] = esize; d[3] = 0;
}
static void dw_tab_init(u8 *b)                              /* the ring table of a control block (heads 0) */
{
    dw_ring_init(b, DW_R_SCOPE, DW_SCOPE_OFF, DW_SCOPE_N, DW_SCOPE_E);
    dw_ring_init(b, DW_R_GPU,   DW_GPU_OFF,   DW_GPU_N,   DW_GPU_E);
    dw_ring_init(b, DW_R_WAIT,  DW_WAIT_OFF,  DW_WAIT_N,  DW_WAIT_E);
    dw_ring_init(b, DW_R_CRUMB, DW_CRUMB_OFF, DW_CRUMB_N, DW_CRUMB_E);
    dw_ring_init(b, DW_R_FRAME, DW_FRAME_OFF, DW_FRAME_N, DW_FRAME_E);
    dw_ring_init(b, DW_R_FOP,   DW_FOP_OFF,   DW_FOP_N,   DW_FOP_E);
}
static void dw_clear(u8 *b, u32 n)
{
    u32 c = n >> 2;
    __asm__ volatile("cld; rep stosl" : "+D"(b), "+c"(c) : "a"(0) : "memory", "cc");
}
static u32 dw_intact(const u8 *b)
{
    const u32 *w = (const u32 *)b;
    return w[DW_C_MAGIC / 4u] == DW_MAGIC && w[DW_C_VERSION / 4u] == DW_VERSION && w[DW_C_SIZE / 4u] == DW_ARENA_SIZE && w[DW_C_PHYS / 4u] == DW_ARENA_PHYS
        && w[DW_C_HDRCRC / 4u] == dw_hdrcrc(b);
}
static void dw_meter(u8 *real)
{
    u8 *fake = real + DW_METER_FAKE; u32 i, r = 0, t0, base, fl, tot;
    u32 save = dev_total, son = dw_scope_on;
    dw_scope_on = 1u;                                       /* (the full dw_scope call is metered with the feed on) */
    __asm__ volatile("pushfl; popl %0; cli" : "=r"(fl) :: "memory");
    dw_clear(fake, DW_CTL_SIZE); dw_tab_init(fake);
    dw_base = fake;
    t0 = rdtsc32(); for (i = 0; i < DW_METER_N; i++) __asm__ volatile("" ::: "memory"); base = (rdtsc32() - t0) / DW_METER_N;
    (void)r;
/* one ring: clear the scratch rings (warm, steady state), time N of RAW (the store sequence), clear again, time N of FULL (the call as every site makes it, ledger scope included) */
#define DW_TIME(ring, RAW, FULL) do { \
        u32 *cr_ = (u32 *)(real + DW_C_COST_RAW + (ring) * 4u), *ct_ = (u32 *)(real + DW_C_COST + (ring) * 4u); \
        dw_clear(fake + DW_OFF_RINGS, 0xA000u); dw_tab_init(fake); \
        t0 = rdtsc32(); for (i = 0; i < DW_METER_N; i++) { RAW; } tot = (rdtsc32() - t0) / DW_METER_N; *cr_ = tot > base ? tot - base : 0; \
        dw_clear(fake + DW_OFF_RINGS, 0xA000u); dw_tab_init(fake); \
        t0 = rdtsc32(); for (i = 0; i < DW_METER_N; i++) { FULL; } tot = (rdtsc32() - t0) / DW_METER_N; *ct_ = tot > base ? tot - base : 0; } while (0)
    DW_TIME(DW_R_SCOPE, dw_scope_raw(i), dw_scope(i));
    DW_TIME(DW_R_GPU,   dw_gpu_raw(DW_GK_KICK, i, 0, 0, 0, 0, 0), dw_gpu(DW_GK_KICK, i, 0, 0));
    DW_TIME(DW_R_WAIT,  dw_wait_raw(DW_W_BOT, 1u + (i & 1u)), dw_wait(DW_W_BOT, 1u + (i & 1u)));
    DW_TIME(DW_R_CRUMB, dw_crumb_raw(i, 0, 0), dw_crumb(i, 0, 0));
    DW_TIME(DW_R_FRAME, dw_frame_raw(1, 1, 1), dw_frame(1, 1, 1));
    DW_TIME(DW_R_FOP,   dw_fop_raw(DW_F_OTHER, 1, i, 0), dw_fop(DW_F_OTHER, 1, i, 0));
#undef DW_TIME
    dw_base = real;
    dw_wd = 0; dw_scope_on = son;
    dev_total = save;
    *(u32 *)(real + DW_C_COST_N) = DW_METER_N; *(u32 *)(real + DW_C_COST_BASE) = base;
    dw_clear(fake, DW_CTL_SIZE); dw_clear(fake + DW_OFF_RINGS, 0xA000u);   /* leave the scratch range clean for S4 */
    __asm__ volatile("pushl %0; popfl" :: "r"(fl) : "memory", "cc");
}
void dw_boot(const u8 *ini)
{
    u32 t0 = rdtsc32(), va, i, *w;
    u8 *b;
    dw_base = 0;
    for (i = 0; i < 8u; i++) dw_st[i] = 0;
    if (!bg_key(ini, "dw=", 1u)) { dw_st[0] = DW_ST_OFF; return; }
    va = dv_fixed_alloc(DW_ARENA_SIZE, DW_ARENA_PHYS);
    dw_st[1] = va;
    if (!va) { dw_st[0] = DW_ST_REFUSED; return; }
    b = (u8 *)va; w = (u32 *)b;
    if (dw_intact(b)) {
        w[DW_C_BOOTSEQ / 4u]++; w[DW_C_SURVIVED / 4u]++; w[DW_C_FLAGS / 4u] = 1u;
        dw_st[0] = DW_ST_KEPT;
    } else {
        dw_clear(b, DW_CLEAR_SIZE);
        w[DW_C_VERSION / 4u] = DW_VERSION; w[DW_C_SIZE / 4u] = DW_ARENA_SIZE; w[DW_C_PHYS / 4u] = DW_ARENA_PHYS;
        w[DW_C_BOOTSEQ / 4u] = 1u; w[DW_C_FLAGS / 4u] = 2u;
        dw_tab_init(b);
        w[DW_C_HDRCRC / 4u] = dw_hdrcrc(b);
        __asm__ volatile("" ::: "memory");
        dw_st[0] = DW_ST_FRESH;
        w[DW_C_MAGIC / 4u] = DW_MAGIC;                     /* the seal, last: an init cut short leaves no magic */
    }
    w[DW_C_ARENA_VA / 4u] = va;
    w[DW_C_BOOT_TSC / 4u] = t0;
    w[DW_C_BOOT_TICK / 4u] = *(volatile u32 *)kx_export(156);
    w[DW_C_WAIT_CUR / 4u] = 0; w[DW_C_WAIT_T0 / 4u] = 0;
    for (i = 0; i < DW_NRING; i++) w[DW_C_BOOT_HEADS / 4u + i] = ((u32 *)(b + DW_C_RING_TAB))[i * 4u + 3u];
    dw_irql_fn = (u32)kx_export(103);
    if (dw_irql_fn == 0x80010000u) dw_irql_fn = 0;
    dw_base = b;
    if (dw_st[0] == DW_ST_FRESH) dw_meter(b);              /* a kept arena keeps the previous boot's metered cost (the meter only ever writes its own tail range, but skipping it also keeps the boot short) */
    dw_st[2] = w[DW_C_SURVIVED / 4u]; dw_st[3] = w[DW_C_BOOTSEQ / 4u];
    dw_drill_ini(bg_key(ini, "dwd=", 0), bg_key(ini, "dwd_at=", 300));
#ifdef TELEM
    dw_hold_s = bg_key(ini, "dwhold=", 0);                 /* S9 (#678): crash hold seconds for a Tier A crash, 0 = off (default); dev builds only */
#endif
    dwsn_period = bg_key(ini, "snap=", 0);                 /* S12 (#681): seconds between rolling snapshots on Z:, 0 = off */
    dw_kp_mod = bg_key(ini, "kpmod=", 0);                  /* S14 (#683): the mismatch drill, a mask of patch indices whose signature is perturbed so the real compare fails (0 = none) */
    dw_detect_arm();                                    /* S2: the KeBugCheckEx / KeBugCheck patch, armed from boot (it needs the arena, so it follows the reservation) */
#ifdef TELEM
    tl_self_prep();                                        /* S2: the launch page for dw_fire's quick reboot, now (hardware t671pta4: a hang before Present 60 had no page and took the 5 s SMC reset); telem.c repeats it at Present 60 (a no-op then) */
#endif
    dw_dump_init(ini);                                     /* S4 (#673): ini dwdump=, RAM size, SSE flag, a dead dump writer of the last boot */
    dw_report();                                           /* S2: the previous boot's sealed record -> D:\crashes\<id>\report.txt (the ini is read and D: is mapped by now: ini_load runs first; the boot guard has decided) */
    dw_tick();                                             /* S2: an ini drill with dwd_at=0 fires here, in kernel_init before the first Present (the early-boot classes; every other frame number fires from dw_frame) */
    dw_st[4] = rdtsc32() - t0;
}
#pragma GCC pop_options
#endif
