/* rl.c - the recovery module's H0 probe harness (#764, child of #763; dev flavour only, release and playtest 0 bytes, D-arch-245). #included by occ.c after dv_mem.c.
 *
 * 1. QUICK RELAUNCH into a named xbe, poke-driven (`xbx relaunch [xbe]`). The request is two cells, not a new xl op: no protocol change, the PC writes them with the ordinary poke
 *    (symbols resolve in the console's own build), the answer is the next hello with a new boot id. rl_name = the xbe path relative to the GAME ROOT, the target of the D: link (empty = our own image; #767), rl_mask / rl_drill are meant for the next boot (see the carry note below), rl_req written LAST: 1 = relaunch, 2 = snapshot now. The game thread (telem_net_tick, once per Present, PASSIVE_LEVEL, interrupts on) calls rl_service; it builds the
 *    LaunchDataPage (the proven shape, #668: u32 0xFFFFFFFF, path "root;rest" at +8 (root = the D: link target, rest = the D:\ path under it), persisted contiguous page, allocated NOW from dv_*, never at boot: #668's 56-60 MB boot arena hung a
 *    quick reboot) then restores HalReturnToFirmware's own six bytes (saved by rl_boot, before install_cold_boot_handler overwrites them: rl_boot runs inside telem_boot) and calls the stock routine 2. All C, no asm (D-arch-129).
 *    It never jumps to the kernel restart (0x8001DF90 locked the console, #668 drill 3b). Refused (rl_st): the trap bytes are not saved, the profiler's IDT hook or the slow-disk hook is in.
 * 2. SNAPSHOT page rl_snap, filled from a register list by group mask (APU, NIC, OHCI x2, AC97, NV2A). Plain loads of registers without read side effects. Only rl_req=2 (snapshot now, from the
 *    game thread, mask = rl_mask) works. At kernel_init rl_boot takes the mask 0 (RL_DEF): a normal boot reads no register (t764dev2 froze with the groups on at boot; the cause was GEAA saved ON, #622, but the opt-in stays).
 *    No PCI config access at all (never 00:00.1 / .2). NV2A only when the mask asks for it, with the GPU known alive.
 *    THE CARRY DOES NOT WORK (hardware 23:47, t764dev3): the kernel's LaunchDataPage pointer reads 0 at kernel_init on the relaunched boot, so the drill, mask and count written at +0x400 never arrive
 *    (rl_boot_ldp = 0, rl_mask_in = 0). The recovery block carrier is the kernel STICKY slack instead: rl_rb_cell (#767), 20/20. xbx relaunch refuses --drill / --snap / --snap-gpu. Memory: static in the dev image (counted in dv_img, 4 KB LaunchDataPage per relaunch from dv_contig_alloc).
 * 3. DRILL selector: rl_drill is written into the LaunchData area at +0x400 with a magic; rl_boot would read it back as rl_drill_in (plumbing only, no drill exists) but see the carry note: it reads 0.
 * LaunchData area (+0x400): magic 'H7RL', drill, mask, relaunch count. A page without the magic (dashboard, other loader) gives defaults.
 * Cost: none until a request; boot: 0 register loads at the default mask (a few memory reads: HalReturnToFirmware's six bytes, the LaunchDataPage pointer). SIMD: n/a (boot-time register reads, a relaunch). */
#if defined(TELEM)
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os,no-tree-vectorize")
#include "ep_wd_gpu.h"
u32 ep_wd_gpu_gate_en = 1u;                     /* #763: default ON — stop petting H7HB on NV2A PFIFO stall */
u32 rl_scanout_wd_en = 1u, rl_scanout_corrupt_rem; /* #763: default ON — per-Present NV2A PCRTC/PGRAPH scanout watchdog */
u32 rl_nic_wd_en = 1u, rl_nic_no_restore;       /* #763: default ON — per-Present NVNet TX/RX stall watchdog (active after net up) */
static struct ep_wd_scanout_state g_rl_scanout_wd;
static struct ep_wd_nic_state g_rl_nic_wd;
static u32 rl_nic_seen_up;
#define RL_MAGIC 0x4C523748u                    /* 'H7RL' */
#define RL_G_APU  1u
#define RL_G_NIC  2u
#define RL_G_OHCI 4u
#define RL_G_AC97 8u
#define RL_G_NV2A 16u
#define RL_DEF    0u                            /* t764dev2 froze at the menu load with the groups on by default: opt-in only, a normal boot reads no register (#764) */
#define RL_ALL4   0x0Fu                         /* every group except the GPU */
#define RL_MAXE   60u
#define RL_CRUMB_BOOT   1u
#define RL_CRUMB_SNAP   2u
#define RL_CRUMB_REQ    3u
#define RL_CRUMB_L4     4u
#define RL_CRUMB_L5     5u
#define RL_CRUMB_KEXEC  6u
#define RL_CRUMB_EPWD   7u
#define RL_CRUMB_FRAME  8u
#define RL_CRUMB_WDHB   9u
#ifndef RL_BUILD_TAG
#define RL_BUILD_TAG "b763hbdev"
#endif
#include "ep_wd.c"
u32 rl_req, rl_mask = RL_DEF, rl_drill;         /* PC pokes: rl_req last */
volatile u32 rl_fault;                          /* #763 TELEM-only one-shot fault injector (1..19), cleared before firing */
volatile u32 rl_io_fail_once;                   /* #763 Row #8: force next h7_crash_boot_flush FATX ops to fail (0 B release) */
char rl_name[48];                               /* PC pokes: the xbe to relaunch ("" = ours; a name is relative to the game root (the D: link target), may hold a subfolder; a name starting with '\\' is an absolute device path) */
static char rl_full[540];
u8 rl_hrtf[8];                                  /* rl_boot: HalReturnToFirmware's first six bytes, saved before install_cold_boot_handler's trap */
u32 rl_st, rl_err, rl_tries;                     /* state (0 idle, 1 asked, 4 relaunching, 5 snapshot done, 7 RB written, 8 L4 recovering, 2 refused: see rl_prepare), last error, requests seen */
u32 rl_shell_mode, rl_shell_ticks;              /* #763 L5: 0 normal, 1 armed at boot (fails >= 3), 2 parked in xbx shell */
u32 rl_drill_in, rl_count_in, rl_mask_in, rl_boot_ldp;   /* what kernel_init read from the LaunchData area; the page pointer it found (0 = none) */
u32 rl_snap[2u * RL_MAXE + 8u];                 /* [0] 'SNAP', [1] version, [2] mask, [3] entries, [4] TSC cycles taken, [5] 0 = kernel_init / 1 = poke, [8..] addr, value pairs */
/* #763 / #1053: OXOS 1 kHz heartbeat watchdog (export 449 oxos_wd_hb, dev-only, 0 B release). */
wd_hb_t wd_hb_prev;                              /* peekable 64 B snapshot of last latched hang */
u32 wd_hb_prev_ring[8];                          /* oldest-first interrupted EIP ring from wd_hb_prev */
u32 wd_hb_prev_valid;                            /* 1 if rl_boot took a latched H7HB record */
u32 wd_hb_armed;                                 /* 1 if ordinal 449 resolved and WD_HB_MODE_RECOVER armed */
volatile u32 wd_hb_drill_ms;                     /* PC poke (>12000): IRQ-enabled hang drill in rl_service */
u32 rl_thermal_ptr;                              /* ordinal 452 oxos_thermal pointer for xbx status --temp */
#ifdef H7_DBG_ANY
u32 g_h7_t2_init_st;                             /* 0=uninit, 1=ready, 2=alloc_fail, 3=arena_fail */
#ifdef H7_DBG_NV2A
struct h7_nv2a_snap g_h7_nv2a_live_snap __attribute__((aligned(4)));
#endif
static const char *rl_build_tag(void);
static void rl_dbg_t2_init(void)
{
    void *buf;
    u32 mask = 0u;
    if (g_h7_t2_init_st) return;
#ifdef H7_DBG_FLIGHT
    mask |= H7_DBG_PROBE_FLIGHT;
#endif
#ifdef H7_DBG_NV2A
    mask |= H7_DBG_PROBE_NV2A;
#endif
    buf = dv_pool_alloc(2u << 20);
    if (!buf) { g_h7_t2_init_st = 2u; return; }
    if (h7_dbg_arena_init(buf, 2u << 20, mask, rl_build_tag()) != 0) {
        g_h7_t2_init_st = 3u;
        return;
    }
#ifdef H7_DBG_FLIGHT
    (void)H7_FLIGHT_INIT(1u << 20);
#endif
#ifdef H7_DBG_NV2A
    (void)H7_NV2A_INIT(512u << 10);
#endif
    h7_dbg_arena_seal();
    g_h7_t2_init_st = 1u;
}
#endif
static volatile wd_hb_t *rl_wd_hb_ptr(void)
{
    return kx_has(WD_HB_ORDINAL) ? (volatile wd_hb_t *)kx_export(WD_HB_ORDINAL) : 0;
}
static u32 rl_cur_thread(void)
{
    u32 t;
    __asm__ volatile("movl %%fs:0x28, %0" : "=r"(t));
    return t;
}
void rl_wd_hb_kick(u8 stage)
{
    volatile wd_hb_t *hb = rl_wd_hb_ptr();
    if (!hb || hb->magic != WD_HB_MAGIC || hb->version != WD_HB_VERSION) return;
    hb->mode = (wd_u8)(hb->mode | WD_HB_MODE_RECOVER);
    WdHbBeat(hb, rl_cur_thread(), (wd_u32)stage);
}
void rl_wd_rb_mark_healthy(void)
{
    if (g_oxos && kx_has(448u))
        wd_rb_mark_healthy((wd_rb_t *)kx_export(448u));
}

struct rl_reg { u32 grp, addr; };
static const struct rl_reg rl_regs[] = {
    { RL_G_APU, 0xFE801000u }, { RL_G_APU, 0xFE801004u }, { RL_G_APU, 0xFE801100u }, { RL_G_APU, 0xFE802000u }, { RL_G_APU, 0xFE820010u },
    { RL_G_NIC, 0xFEF00000u }, { RL_G_NIC, 0xFEF00004u }, { RL_G_NIC, 0xFEF00084u }, { RL_G_NIC, 0xFEF00088u }, { RL_G_NIC, 0xFEF00094u }, { RL_G_NIC, 0xFEF00098u },
    { RL_G_NIC, 0xFEF00100u }, { RL_G_NIC, 0xFEF00104u }, { RL_G_NIC, 0xFEF00108u },
    { RL_G_OHCI, 0xFED00000u }, { RL_G_OHCI, 0xFED00004u }, { RL_G_OHCI, 0xFED00008u }, { RL_G_OHCI, 0xFED0000Cu }, { RL_G_OHCI, 0xFED00010u }, { RL_G_OHCI, 0xFED00018u }, { RL_G_OHCI, 0xFED00034u },
    { RL_G_OHCI, 0xFED08000u }, { RL_G_OHCI, 0xFED08004u }, { RL_G_OHCI, 0xFED08008u }, { RL_G_OHCI, 0xFED0800Cu }, { RL_G_OHCI, 0xFED08010u }, { RL_G_OHCI, 0xFED08018u }, { RL_G_OHCI, 0xFED08034u },
    { RL_G_AC97, 0xFEC00100u }, { RL_G_AC97, 0xFEC00104u }, { RL_G_AC97, 0xFEC00108u }, { RL_G_AC97, 0xFEC0010Cu },
    { RL_G_AC97, 0xFEC00110u }, { RL_G_AC97, 0xFEC00114u }, { RL_G_AC97, 0xFEC00118u }, { RL_G_AC97, 0xFEC0011Cu }, { RL_G_AC97, 0xFEC0012Cu }, { RL_G_AC97, 0xFEC00130u },
    { RL_G_NV2A, 0xFD000000u }, { RL_G_NV2A, 0xFD000100u }, { RL_G_NV2A, 0xFD000140u }, { RL_G_NV2A, 0xFD000200u }, { RL_G_NV2A, 0xFD002100u },
    { RL_G_NV2A, 0xFD400100u }, { RL_G_NV2A, 0xFD600100u }, { RL_G_NV2A, 0xFD600140u },
    { RL_G_NV2A, 0xFD600800u }, { RL_G_NV2A, 0xFD680500u }, { RL_G_NV2A, 0xFD680508u },
    { RL_G_NV2A, 0xFD680800u }, { RL_G_NV2A, 0xFD680820u }, { RL_G_NV2A, 0xFD008704u },
    { RL_G_NV2A, 0xFD009400u },
};
/* #1062 dev-only read-only video-state snapshot around rl_req=1/5 (0 MMIO writes). */
u32 rl_vid_pre[8], rl_vid_post[8];
static void rl_vid_snap(u32 out[8])
{
    static const u32 vaddr[8] = {
        0xFD600100u, 0xFD600140u, 0xFD600800u, 0xFD680500u,
        0xFD680508u, 0xFD680800u, 0xFD680820u, 0xFD008704u,
    };
    u32 i;
    for (i = 0u; i < 8u; i++)
        out[i] = *(volatile const u32 *)vaddr[i];
}
static u32 rl_now_ms(void) { return *(const volatile u32 *)kx_export(156u); }   /* KeTickCount (ms) */
static void rl_snap_take(u32 mask, u32 how)
{
    u32 i, n = 0, t0 = rdtsc32();
    for (i = 0; i < sizeof rl_regs / sizeof rl_regs[0] && n < RL_MAXE; i++) {
        if (!(rl_regs[i].grp & mask)) continue;
        rl_snap[8u + 2u * n] = rl_regs[i].addr;
        rl_snap[9u + 2u * n] = *(volatile const u32 *)rl_regs[i].addr;
        n++;
    }
    rl_snap[1] = 1; rl_snap[2] = mask; rl_snap[3] = n; rl_snap[4] = rdtsc32() - t0; rl_snap[5] = how; rl_snap[0] = 0x50414E53u;   /* 'SNAP', the seal last */
    h7_crumb_push(rl_now_ms(), (u16)RL_CRUMB_SNAP, (u16)how, mask, n);
}
static void rl_seal_record(u32 trigger, u32 where, u32 boot_id, u32 flags)
{
    u32 tsc = rdtsc32(), ms = rl_now_ms(), i;
    u8 *p = (u8 *)&g_h7_crash_record;
    for (i = 0; i < (u32)sizeof g_h7_crash_record; i++) p[i] = 0;   /* clear caller-owned fields before sealing */
    g_h7_crash_record.flags = flags;
    g_h7_crash_record.trigger = trigger;
    g_h7_crash_record.boot_id = boot_id;
    g_h7_crash_record.uptime_ms = ms;
    g_h7_crash_record.telem[H7_TELEM_WHERE] = where;
    g_h7_crash_record.telem[H7_TELEM_SEQ] = rl_tries;
    g_h7_crash_record.telem[H7_TELEM_TSC_LO] = tsc;
    h7_crash_seal(&g_h7_crash_record);
}
static u8 *rl_ldp_now(void)                     /* the kernel's LaunchDataPage pointer if it looks like a contiguous kernel page, else 0 */
{
    u8 *p = *(u8 **)kx_export(164);
    return ((u32)p >= 0x80000000u && (u32)p < 0x88000000u && !((u32)p & 0xFFFu)) ? p : 0;
}
/* RB carrier (#767, P7 of #763): the kernel's STICKY section survives the quick reboot (20/20, hardware), and so does the slack between its VirtualSize and its raw size: 28 bytes at 0x80048dc4
 * on Cerbios 3.1.0 Beta, resolved from the PE section header at run time (D-arch-189). Measured: the kernel's LaunchDataPage pointer in that section reads 0 on the relaunched boot while this slack
 * is kept; the cause of the pointer reading 0 is not determined.
 * Layout, 16 bytes: 'H7RB', boot counter, drill id, healthy flag. A cold boot (dashboard, then title launch) leaves it zero: magic absent = no history.
 * WRITE RULE: clear the magic first, write the fields, write the magic LAST (kern_rb_write in kern.c), so a cut-off write reads as no history, never as a valid magic over mixed fields. A wrong magic reads as all zero.
 * rl_rb_cell() fails safe = 0 and callers write nothing: no STICKY section, a section without the PE write flag, VirtualSize 0 or above the raw size, a slack under 16 bytes, arithmetic that wraps, or a page
 * MmIsAddressValid (kernel export 174) refuses. rl_stk_st says why (1 none, 2 bad section or no room, 3 not valid, 4 ok).
 * rl_boot only READS it into rl_stk_in[]; rl_req=4 (poke) writes magic, count+1, rl_drill, 1. Untested: writing at boot, and the drill and healthy fields beyond the value 1. */
u32 rl_stk_adr, rl_stk_room, rl_stk_st, rl_stk_in[4], rl_stk_sec[4];   /* sec: VA, VirtualSize, raw size, characteristics */
/* The RB cell through kern.c's one walker (kern_rb_find; kern.c is #included before this file), keeping the peekable rl_stk_* diagnostics. RL_RBMAGIC and the
 * write rule (kern_rb_write: magic cleared, compiler barrier, fields, barrier, magic last) come from kern.c too. */
static volatile u32 *rl_rb_cell(void)
{
    volatile u32 *r = kern_rb_find(rl_stk_sec, &rl_stk_st);
    if (rl_stk_st >= 2u) {
        rl_stk_adr = (rl_stk_st == 4u && r) ? (u32)r : kern_rb_addr_check(rl_stk_sec[0], rl_stk_sec[1], rl_stk_sec[2], rl_stk_sec[3]);
        rl_stk_room = rl_stk_adr ? rl_stk_sec[0] + rl_stk_sec[2] - rl_stk_adr : 0;
    }
    return r;
}
/* kernel_init, from pf_pmc_boot (the dev-only call of telem_boot, before install_cold_boot_handler): save HalReturnToFirmware's stock bytes, read the LaunchData area, run the drill selector, take the boot snapshot */
/* #987 PR 3: one-shot deferred boot-time FATX flush state (cleared after first Present). */
u32 rl_pkt_flush_pending;
u32 rl_pkt_flush_rc, rl_pkt_report_id;
#define RL_OXOS_H7PK_ORD 451u /* OXOS XK_PERSIST H720H7Pk[2048] */
static u32 rl_pkt_rb_fallback[4];
static void *rl_pkt_carrier(u8 *pg)
{
    if (kx_has(RL_OXOS_H7PK_ORD))
        return kx_export(RL_OXOS_H7PK_ORD);
    return pg ? (pg + 0x500) : 0;
}
static const char *rl_build_tag(void)
{
    return (tl_src.tag && tl_src.tag[0]) ? tl_src.tag : RL_BUILD_TAG;
}
static void rl_register_game_ctx(void)
{
    u8 *pk;
    wd_game_ctx_t *ctx;
    const char *tag = rl_build_tag();
    u32 i;
    if (!kx_has(RL_OXOS_H7PK_ORD))
        return;
    pk = (u8 *)kx_export(RL_OXOS_H7PK_ORD);
    if (!pk)
        return;
    ctx = (wd_game_ctx_t *)(pk + WD_GAME_CTX_OFF);
    ctx->magic = 0u;
    __asm__ volatile("" ::: "memory");
    for (i = 0u; i < (u32)(sizeof(*ctx) / 4u); i++) ((u32 *)ctx)[i] = 0u;
    ctx->version = WD_GAME_CTX_VER;
    ctx->crumbs_va = (wd_u32)(u32)&g_h7_crumbs[0];
    ctx->crumb_head_va = (wd_u32)(u32)&g_h7_crumb_head;
    ctx->dv_mem_va = (wd_u32)(u32)&dv_mem;
    ctx->frame_va = (wd_u32)(u32)&telem_presents;
#ifdef PLAYTEST
    ctx->pt_ft_va = (wd_u32)(u32)&pt_ft[0][0];
    ctx->pt_ft_n_va = (wd_u32)(u32)&pt_ft_n;
#else
    ctx->pt_ft_va = 0u;
    ctx->pt_ft_n_va = 0u;
#endif
    ctx->map_va = 0x2DE9E4u;
    ctx->bsp_va = 0x1F845Cu;
    ctx->cam_va = 0x271550u;
    for (i = 0u; i < 16u; i++) ctx->build_tag[i] = 0;
    for (i = 0u; i < 15u && tag[i]; i++) ctx->build_tag[i] = tag[i];
    __asm__ volatile("" ::: "memory");
    ctx->magic = WD_GAME_CTX_MAGIC;
}
static void rl_pkt_seal_and_handoff(u8 *pg, u32 cause, u32 stage)
{
    u32 i;
    char map_buf[32];
    const char *map_p = "ui";
    u8 *pb = (u8 *)&g_h7_crash_packet;
    volatile u32 *r = rl_rb_cell();
    u32 live_fails = (r && r[0] == RL_RBMAGIC) ? r[1] : 0u;
    for (i = 0u; i < (u32)sizeof g_h7_crash_packet; i++) pb[i] = 0u;
    g_h7_crash_packet.rec.trigger = cause;
    g_h7_crash_packet.rec.boot_id = rl_stk_in[1];
    g_h7_crash_packet.rec.uptime_ms = rl_now_ms();
    g_h7_crash_packet.rec.telem[H7_TELEM_WHERE] = stage;
    g_h7_crash_packet.rec.telem[H7_TELEM_SEQ] = rl_tries;
    {
        const char *m = (const char *)0x2DE9E4u;
        u32 k = 0u;
        for (; k < 31u && m[k] >= ' ' && m[k] < 127; k++) map_buf[k] = m[k];
        map_buf[k] = 0;
        if (k) map_p = map_buf;
    }
    h7_crash_fill_live_telem(&g_h7_crash_packet.rec, rl_now_ms(), rl_build_tag(), dv_mem, 0u, 0u);
    h7_crash_fill_ext_repro(&g_h7_crash_packet.ext, map_p, stage, rl_mask_in);
    h7_crash_packet_seal(&g_h7_crash_packet);
    { void *dst = rl_pkt_carrier(pg); if (dst) h7_crash_pkt_handoff_write(dst, &g_h7_crash_packet); }
    if (r) h7_crash_rb_set_pending(r, live_fails, (cause & 0xFFFFu) | ((stage & 0xFFFFu) << 16));
}
void rl_boot(void)
{
    u8 *pg = rl_ldp_now(), *h = (u8 *)kx_export(49);
    u32 mask = RL_DEF, i;
    if (!(h[0] == 0x68 && h[5] == 0xC3)) for (i = 0; i < 6u; i++) rl_hrtf[i] = h[i];   /* (not the trap itself) */
    rl_boot_ldp = (u32)pg;
    {   /* #767 (e): read the STICKY slack / OXOS export 450, guarded, read-only */
        volatile u32 *r = rl_rb_cell();
        if (r && r[0] == RL_RBMAGIC) for (i = 0; i < 4u; i++) rl_stk_in[i] = r[i];   /* a wrong magic leaves rl_stk_in zero: garbage is never read as a count */
    }
    if (pg && *(u32 *)(pg + 0x400) == RL_MAGIC) {
        rl_drill_in = *(u32 *)(pg + 0x404); mask = *(u32 *)(pg + 0x408) & 0x1Fu; rl_count_in = *(u32 *)(pg + 0x40C);
    }
    { void *src = rl_pkt_carrier(pg);
      if (src && h7_crash_pkt_handoff_take(src, &g_h7_crash_packet)) {
        g_h7_crash_record = g_h7_crash_packet.rec;
        rl_pkt_flush_pending = 1u;
        rl_pkt_report_id = g_h7_crash_packet.ext.report_id;
      } else if (kx_has(448u)) {
        /* #763/#987: synthesize H7PK from OXOS H720WdRb (export 448) without mutating it.
         * Double-flush guard compares the deterministic synthesized report_id against
         * persist header word pp->reserved (0x00C in oxos_h7pk / pg+0x500). */
        const wd_rb_t *wdrb = (const wd_rb_t *)kx_export(448u);
        struct h7_pkt_persist_page *pp = (struct h7_pkt_persist_page *)src;
        if (wdrb && h7_crash_synthesize_from_rb(wdrb, &g_h7_crash_packet, 0)) {
            u32 syn_id = g_h7_crash_packet.ext.report_id;
            if (!pp || pp->reserved != syn_id) {
                if (pp) pp->reserved = syn_id;
                h7_crash_fill_live_telem(&g_h7_crash_packet.rec, rl_now_ms(), rl_build_tag(), dv_mem, 0u, 0u);
                h7_crash_fill_ext_repro(&g_h7_crash_packet.ext, "ui", (u32)wdrb->stage, wdrb->flags);
                h7_crash_packet_seal(&g_h7_crash_packet);
                { volatile u32 *r = rl_rb_cell();
                  if (r) h7_crash_rb_set_pending(r, (u32)wdrb->fails,
                                                 (u32)wdrb->cause | ((u32)wdrb->stage << 16)); }
                rl_pkt_flush_pending = 1u;
                rl_pkt_report_id = g_h7_crash_packet.ext.report_id;
            }
        }
      }
      if (kx_has(448u)) {
        /* #763 / #1053: auto-arm oxos_wd_rb (448) if not already armed by OXOS TitleThread.
         * Dev omits WD_FLAG_PLAYTEST so fails >= 3 stays warm-recovery-only (no cold reset). */
        wd_rb_t *wdrb_arm = (wd_rb_t *)kx_export(448u);
        if (wdrb_arm && (!wd_rb_valid(wdrb_arm) || !(wdrb_arm->flags & WD_FLAG_ARMED)))
            wd_rb_boot_enter(wdrb_arm, WD_FLAG_ARMED);
      }
    }
    rl_thermal_ptr = kx_has(452u) ? (u32)kx_export(452u) : 0u;
    rl_register_game_ctx();
    rl_mask_in = mask;
    h7_crumb_push(rl_now_ms(), (u16)RL_CRUMB_BOOT, (u16)rl_stk_st, rl_stk_in[1], rl_boot_ldp);
    {   volatile wd_hb_t *hb = rl_wd_hb_ptr();
        wd_hb_prev_valid = 0u;
        wd_hb_armed = 0u;
        if (hb && WdHbTakePrevious(hb, &wd_hb_prev)) {
            wd_hb_prev_valid = 1u;
            WdHbRingOrdered(&wd_hb_prev, wd_hb_prev_ring);
            h7_crumb_push(rl_now_ms(), (u16)RL_CRUMB_WDHB, (u16)wd_hb_prev.flags, wd_hb_prev.hang_ms, wd_hb_prev_ring[7]);
        }
        if (hb && hb->magic == WD_HB_MAGIC && hb->version == WD_HB_VERSION) {
            hb->mode = (wd_u8)(hb->mode | WD_HB_MODE_RECOVER);
            WdHbBeat(hb, rl_cur_thread(), (wd_u32)WD_HB_STAGE_LOAD);
            wd_hb_armed = 1u;
        }
    }
    {   u32 ew_seq = 0u, ew_frame = 0u, ew_stage = 0u, ew_ms = 0u;
        u32 ew_kick_ms = g_h7_epwd_mb.last_kick_ms;
        u32 ew_to_ms = g_h7_epwd_mb.timeout_ms ? g_h7_epwd_mb.timeout_ms : H7_EPWD_TIMEOUT_MS;
        u32 ew_now = rl_now_ms();
        u32 ew_ac3 = ep_wd_ac3_active || ep_wd_probe_ac3_active();
        u32 ew_fired = ep_wd_boot_check(&g_h7_epwd_mb, ew_ac3, ew_now, &ew_seq, &ew_frame, &ew_stage, &ew_ms);
        if (ep_wd_en || ew_ac3)
            (void)ep_wd_arm_with_dsp(&g_h7_epwd_mb, &g_h7_epwd_dsp_stub, ew_ac3, 0u, ew_now);
        if (ep_wd_en && ep_wd_dsp_live_en && !g_h7_epwd_stat.dsp_live_ok &&
            g_h7_epwd_mb.ep_state != EPWD_ST_FIRED && !ew_ac3)
            (void)ep_wd_dsp_upload_and_start(&g_h7_epwd_mb, &g_h7_epwd_dsp_prog, ep_wd_ac3_active, ew_now, 16u);
        ep_wd_stat_sync(&g_h7_epwd_mb);
        if (ew_fired) h7_crumb_push(ew_ms, (u16)RL_CRUMB_EPWD, (u16)EPWD_ST_FIRED, ew_seq, ew_frame);
        rl_snap_take(mask, 0);
        if (mask & RL_G_NV2A) rl_vid_snap(rl_vid_post);
        if (rl_l5_decide(rl_stk_in[0], rl_stk_in[1], 1u, 0u) == RL_L5_SHELL) {
            rl_shell_mode = 1u;
            h7_crumb_push(rl_now_ms(), (u16)RL_CRUMB_L5, 1u, rl_stk_in[1], rl_stk_in[2]);
            rl_seal_record(RL_CRUMB_L5, RL_CRUMB_L5, rl_stk_in[1], rl_shell_mode);
        }
        if (wd_hb_prev_valid) { /* seal after L5 so rl_seal_record cannot wipe H7HB fields */
            u32 per_ms = (wd_hb_prev.stage == WD_HB_STAGE_LOAD || wd_hb_prev.hang_ms >= WD_HB_LOAD_MS) ? WD_HB_LOAD_MS : WD_HB_GAME_MS;
            rl_seal_record(RL_CRUMB_WDHB, (u32)wd_hb_prev.stage, rl_stk_in[1], rl_shell_mode);
            g_h7_crash_record.vector = WD_HB_BUGCHECK;
            g_h7_crash_record.err_code = wd_hb_prev.hang_ms;
            g_h7_crash_record.flags = (u32)wd_hb_prev.flags | ((u32)wd_hb_prev.stage << 8);
            g_h7_crash_record.eip = wd_hb_prev_ring[7];
            g_h7_crash_record.wd_last_kick_ms = wd_hb_prev.beat_tick;
            g_h7_crash_record.wd_deadline_ms = wd_hb_prev.beat_tick + wd_hb_prev.hang_ms;
            g_h7_crash_record.wd_period_ms = per_ms;
            h7_crash_seal(&g_h7_crash_record);
        }
        if (ew_fired) { /* seal after L5 so rl_seal_record cannot wipe EPWD wd_* fields */
            rl_seal_record(RL_CRUMB_EPWD, ew_stage, rl_stk_in[1], rl_shell_mode);
            g_h7_crash_record.telem[H7_TELEM_FRAME] = ew_frame;
            g_h7_crash_record.wd_last_kick_ms = ew_kick_ms;
            g_h7_crash_record.wd_deadline_ms = ew_kick_ms + ew_to_ms;
            g_h7_crash_record.wd_period_ms = ew_to_ms;
            h7_crash_seal(&g_h7_crash_record);
        }
    }
    switch (rl_drill_in) {                      /* numbered drills: none yet (#763 slices add theirs here) */
    default: break;
    }
}
static u32 rl_prepare(void);
static void __attribute__((noreturn)) rl_kexec(void);
static void __attribute__((noreturn)) rl_l4_recover(u32 cause, u32 stage);
/* telem_net_tick, game thread, only when rl_req is set: a snapshot, or the relaunch (never returns) */
/* Dev-only map-load transition hook (#763): pause on start, re-arm (or AC3_SKIP) on end. */
void rl_ep_wd_map_load(u32 start)
{
    rl_wd_hb_kick(start ? (u8)WD_HB_STAGE_LOAD : (u8)WD_HB_STAGE_GAME);
    if (start) ep_wd_pause_load(rl_now_ms());
    else ep_wd_resume_arm(rl_now_ms());
}
/* Unconditional per-Present watchdog tick (#763 PR #1082 R2): poll BEFORE petting
 * and preserve active timeout_ms (PAUSED -> 30 s, ARMED -> 5 s) on self-reset. */
void rl_ep_wd_tick(u32 frame)
{
    static u32 ew_dsp_tried;
    u32 ew_now, ew_ac3, ew_to = 0u, ew_rst = 0u;
    ew_now = rl_now_ms();
#ifdef H7_DBG_ANY
    if (!g_h7_t2_init_st) rl_dbg_t2_init();
#endif
    H7_FLIGHT_LOG(H7_FLIGHT_CAT_FRAME, 1u, frame, ew_now, pf_now());
#if defined(H7_DBG_FLIGHT) || defined(H7_DBG_NV2A)
    {
        u32 t2_put = *(volatile u32 *)EP_WD_PFIFO_DMA_PUT;
        u32 t2_get = *(volatile u32 *)EP_WD_PFIFO_DMA_GET;
        H7_FLIGHT_LOG(H7_FLIGHT_CAT_D3D, 2u, t2_put, t2_get, pf_now());
#ifdef H7_DBG_NV2A
        {
            u32 pg_st = *(volatile u32 *)0xFD400700u;
            u32 pg_in = *(volatile u32 *)0xFD400100u;
            (void)H7_NV2A_LOG_KICK(ew_now, t2_put, t2_get, frame, pg_st, pg_in);
            (void)H7_NV2A_CAPTURE_SNAP(
                &g_h7_nv2a_live_snap, ew_now,
                *(volatile u32 *)0xFD000100u, *(volatile u32 *)0xFD002100u,
                t2_put, t2_get, pg_st, pg_in,
                *(volatile u32 *)0xFD100200u, *(volatile u32 *)0xFD600800u, frame);
        }
#endif
    }
#endif
    /* #763: GPU PFIFO stall check runs unconditionally BEFORE petting H7HB (never gated behind parked DSP). */
    if (ep_wd_gpu_gate_en) {
        u32 gpu_put = *(volatile u32 *)EP_WD_PFIFO_DMA_PUT;
        u32 gpu_get = *(volatile u32 *)EP_WD_PFIFO_DMA_GET;
        if (!ep_wd_gpu_progress_ok(gpu_put, gpu_get, ew_now, EP_WD_GPU_STALL_MS_DEFAULT))
            return;
    }
    rl_wd_hb_kick((u8)WD_HB_STAGE_GAME);
    if (rl_scanout_wd_en && !rl_req) {
        if (rl_scanout_corrupt_rem) {
            *(volatile u32 *)EP_WD_NV_PCRTC_START = 0u; /* null scanout base survives 60 Hz Present flips across debounce */
            rl_scanout_corrupt_rem--;
        }
        u32 pcrtc = *(volatile u32 *)EP_WD_NV_PCRTC_START;
        u32 pgintr = *(volatile u32 *)EP_WD_NV_PGRAPH_INTR;
        u32 pgnsrc = *(volatile u32 *)EP_WD_NV_PGRAPH_NSOURCE;
        u32 pgtrap = *(volatile u32 *)EP_WD_NV_PGRAPH_TRAPPED;
        u32 pgbad = ep_wd_pgraph_fatal(pgintr, pgnsrc, pgtrap);
        if (!ep_wd_scanout_ok_s(&g_rl_scanout_wd, pcrtc, pgbad, EP_WD_SCANOUT_BAD_LIMIT)) {
            rl_scanout_wd_en = 0u;
            ep_wd_scanout_reset(&g_rl_scanout_wd);
            h7_crumb_push(rl_now_ms(), (u16)RL_CRUMB_L4, 0x5CA0u, pcrtc, pgintr);
            rl_drill = 15u | (RL_CRUMB_L4 << 16);
            rl_req = 5u;
            return;
        }
    }
    if (rl_nic_wd_en && !rl_req) {
        u32 tx_c = *(volatile u32 *)EP_WD_NVNET_TX_CTL;
        u32 rx_c = *(volatile u32 *)EP_WD_NVNET_RX_CTL;
        if ((tx_c & 1u) && (rx_c & 1u))
            rl_nic_seen_up = 1u;
        if ((HALO_NET_UP && rl_nic_seen_up) || rl_nic_no_restore) {
        u32 act = ep_wd_nic_step_s(&g_rl_nic_wd, tx_c, rx_c, rl_nic_no_restore, EP_WD_NIC_BAD_LIMIT);
        if (act == 1u) {
            *(volatile u32 *)EP_WD_NVNET_TX_CTL = tx_c | 1u;
            *(volatile u32 *)EP_WD_NVNET_RX_CTL = rx_c | 1u;
        } else if (act == 2u) {
            rl_nic_wd_en = 0u;
            rl_nic_no_restore = 0u;
            ep_wd_nic_reset(&g_rl_nic_wd);
            h7_crumb_push(rl_now_ms(), (u16)RL_CRUMB_L4, 0x4E1Cu, tx_c, rx_c);
            rl_drill = 16u | (RL_CRUMB_L4 << 16);
            rl_req = 5u;
            return;
        }
        }
    }
    if (!ep_wd_en) { ew_dsp_tried = 0u; return; }
    if (!ep_wd_dsp_live_en) ew_dsp_tried = 0u;
    ew_ac3 = (ep_wd_ac3_active || ep_wd_probe_ac3_active()) ? 1u : 0u;
    if (ep_wd_dsp_live_en && !ew_dsp_tried && !g_h7_epwd_stat.dsp_live_ok &&
        g_h7_epwd_mb.ep_state != EPWD_ST_FIRED && !ew_ac3) {
        ew_dsp_tried = 1u;
        (void)ep_wd_dsp_upload_and_start(&g_h7_epwd_mb, &g_h7_epwd_dsp_prog, ep_wd_ac3_active, ew_now, 16u);
    }
    if (ep_wd_service_tick(&g_h7_epwd_mb, frame, RL_CRUMB_FRAME, ew_ac3, ew_now, &ew_to, &ew_rst) && ew_rst) {
        h7_crumb_push(ew_now, (u16)RL_CRUMB_EPWD, (u16)EPWD_ST_FIRED, g_h7_epwd_mb.fired_seq, g_h7_epwd_mb.fired_frame);
        rl_seal_record(RL_CRUMB_EPWD, g_h7_epwd_mb.fired_stage, rl_stk_in[1], rl_shell_mode);
        g_h7_crash_record.telem[H7_TELEM_FRAME] = g_h7_epwd_mb.fired_frame;
        g_h7_crash_record.wd_last_kick_ms = g_h7_epwd_mb.last_kick_ms;
        g_h7_crash_record.wd_deadline_ms = g_h7_epwd_mb.last_kick_ms + ew_to;
        g_h7_crash_record.wd_period_ms = ew_to;
        h7_crash_seal(&g_h7_crash_record);
        rl_kexec();
    }
}
/* #763 TELEM-only one-shot fault injector (0 B release/playtest).
 * Consumed once at the next Present (rl_service), always cleared to 0 BEFORE
 * firing so no case can re-trigger itself on a surviving or re-entered frame. */
static __attribute__((noinline)) u32 rl_stack_burn(u32 depth)
{
    volatile u8 buf[256];
    buf[0] = (u8)depth;
    buf[255] = (u8)(depth ^ 0xA5u);
    if (!depth) return (u32)buf[0] + (u32)buf[255];
    return rl_stack_burn(depth - 1u) + (u32)buf[0];
}
static void rl_fault_run_once(void)
{
    u32 f = rl_fault;
    if (!f) return;
    rl_fault = 0u;
    __asm__ volatile("" ::: "memory");
    h7_crumb_push(rl_now_ms(), (u16)RL_CRUMB_REQ, 0xFA17u, f, rl_stk_in[1]);
    switch (f) {
    case 1u:                                    /* #PF: null-pointer write */
        *(volatile u32 *)0u = 0xDEADBEEFu;
        break;
    case 2u:                                    /* #UD: undefined opcode */
        __asm__ volatile("ud2" ::: "memory");
        break;
    case 3u:                                    /* #GP: invalid GS selector load (preserves CS/SS/DS/ES/FS) */
        __asm__ volatile("movl $0x0000FFF8, %%eax; movw %%ax, %%gs" ::: "eax", "memory");
        break;
    case 4u: {                                  /* #763 Row #10: GPU-progress self-check + real NV2A PFIFO DMA/puller halt */
        struct ep_wd_gpu_state st;
        u32 ok0, ok1;
        ep_wd_gpu_reset(&st);
        ok0 = ep_wd_gpu_progress_ok_s(&st, 0x100u, 0x080u, 1000u, EP_WD_GPU_STALL_MS_DEFAULT);
        ok1 = ep_wd_gpu_progress_ok_s(&st, 0x100u, 0x080u, 1000u + EP_WD_GPU_STALL_MS_DEFAULT, EP_WD_GPU_STALL_MS_DEFAULT);
        rl_err = (ok0 << 1) | ok1;
        if (ok0 != 1u || ok1 != 0u) { rl_st = 2u; break; }
        ep_wd_gpu_gate_en = 1u;
        *(volatile u32 *)0xFD003220u = 0u;      /* PFIFO_CACHE1_DMA_PUSH off -> next D3D push/Present stalls */
        *(volatile u32 *)0xFD003250u = 0u;      /* PFIFO_CACHE1_PULL0 off */
        rl_st = 9u;
        break;
    }
    case 5u:                                    /* L4 warm self-recovery */
        rl_drill = 5u | (RL_CRUMB_L4 << 16);
        rl_req = 5u;
        break;
    case 6u: {                                  /* L5 repeated-crash loop test (arms fails >= 3) */
        volatile u32 *r = rl_rb_cell();
        kern_rb_write(r, 3u, 6u | (RL_CRUMB_L5 << 16), 0u);
        rl_drill = 6u | (RL_CRUMB_L5 << 16);
        rl_req = 5u;
        break;
    }
    case 7u: {                                  /* H7PK + H7RB synthetic crash-packet drill: seal + persist + warm reboot */
        rl_pkt_seal_and_handoff(0, 7u, RL_CRUMB_REQ);
        rl_drill = 7u | (RL_CRUMB_REQ << 16);
        rl_req = 5u;
        rl_st = 10u;
        break;
    }
    case 8u: {                                  /* Direct in-boot FATX flush + keep-5 + TV banner proof (no reboot) */
        rl_pkt_seal_and_handoff(0, 8u, RL_CRUMB_SNAP);
        rl_pkt_flush_pending = 1u;
        rl_pkt_report_id = g_h7_crash_packet.ext.report_id;
        rl_st = 11u;
        break;
    }
    case 9u:                                    /* #763 / #1053: live 449 H7HB hang drill (>12 s, IRQs enabled) */
        wd_hb_drill_ms = 12500u;
        rl_st = 12u;
        break;
    case 10u:                                   /* #763 Row #2: KeBugCheckEx (export 96) */
        ((void (WS_STDCALL *)(u32, u32, u32, u32, u32))kx_export(96u))(0x48374243u, 0x763u, 10u, rl_stk_in[1], 0u);
        break;
    case 11u:                                   /* #763 Row #2: controlled stack-exhaustion probe */
        rl_err = rl_stack_burn(4096u);
        break;
    case 12u:                                   /* #763: #DE divide-by-zero (inline divl prevents -O2/-Os elision) */
        __asm__ volatile("xorl %%edx, %%edx; movl $1, %%eax; xorl %%ecx, %%ecx; divl %%ecx"
                         ::: "eax", "ecx", "edx", "cc", "memory");
        break;
    case 13u:                                   /* #763 Row #15: one-shot FATX I/O fail injection (no stall/deadlock) */
        rl_io_fail_once = 1u;
        rl_pkt_seal_and_handoff(0, 13u, RL_CRUMB_SNAP);
        rl_pkt_flush_pending = 1u;
        rl_pkt_report_id = g_h7_crash_packet.ext.report_id;
        rl_st = 13u;
        break;
    case 14u: {                                 /* #763 Row #5: real DISPATCH_LEVEL DPC livelock (IF=1 -> IRQ0 H7HB preempts) */
        u32 t0, old_irql;
        if (!kx_has(129u)) { rl_st = 2u; rl_err = 14u; break; }
        rl_st = 14u;
        old_irql = (u32)((u8 (WS_STDCALL *)(void))kx_export(129u))(); /* KeRaiseIrqlToDpcLevel */
        t0 = rl_now_ms();
        while ((u32)(rl_now_ms() - t0) < 15000u)
            __asm__ volatile("pause" ::: "memory");
        if (kx_has(161u))
            ((void (__attribute__((fastcall)) *)(u32))kx_export(161u))(old_irql); /* KfLowerIrql fallback */
        break;
    }
    case 15u:                                   /* #763 Row #12: real corrupted NV_PCRTC_START -> scanout watchdog L4 recovery */
        ep_wd_scanout_reset(&g_rl_scanout_wd);
        rl_scanout_wd_en = 1u;
        rl_scanout_corrupt_rem = EP_WD_SCANOUT_BAD_LIMIT;
        *(volatile u32 *)EP_WD_NV_PCRTC_START = 0u; /* null/sub-1MB scanout base (immune to NV2A high-bit masking) */
        rl_st = 15u;
        break;
    case 16u:                                   /* #763 Row #9: real NVNet TX (0x084) + RX (0x094) disable -> NIC watchdog L4 */
        ep_wd_nic_reset(&g_rl_nic_wd);
        rl_nic_wd_en = 1u;
        rl_nic_no_restore = 1u;                 /* skip soft-restore so real 0x084/0x094==0 read path reaches 3-Present L4 */
        *(volatile u32 *)EP_WD_NVNET_TX_CTL = 0u;
        *(volatile u32 *)EP_WD_NVNET_RX_CTL = 0u;
        rl_st = 16u;
        break;
    case 17u: {                                 /* #763 Row #13: active-low NV_PAPU_EPRST=0 (H7_EPWD_EPRST_HALT: EP+DSP held in reset; IF=1 -> H7HB) */
        u32 t0 = rl_now_ms();
        u32 old_ep = *(volatile u32 *)0xFE85FFFCu;
        rl_st = 17u;
        *(volatile u32 *)0xFE85FFFCu = H7_EPWD_EPRST_HALT; /* active-low 0u: EP + DSP56300 held in reset (ep_wd_dsp.h:84,101) */
        while (((*(volatile u32 *)0xFE85FFFCu) & H7_EPWD_EPRST_DSPRST) == 0u && (u32)(rl_now_ms() - t0) < 15000u)
            __asm__ volatile("pause" ::: "memory");
        /* Fallback only if H7HB is disarmed: 0->3 re-runs EP boot ROM over P-RAM, so EP state is sacrificed until reboot. */
        *(volatile u32 *)0xFE85FFFCu = old_ep;
        break;
    }
    case 18u: {                                 /* #763 Row #11: NV2A PCRTC VBLANK (60 Hz) + PFIFO IRQs enabled while polling PFIFO/PCRTC_INTR (IF=1 -> H7HB) */
        u32 t0 = rl_now_ms();
        u32 old_pfifo_en = *(volatile u32 *)0xFD002140u;
        u32 old_pcrtc_en = *(volatile u32 *)0xFD600140u;
        rl_st = 18u;
        *(volatile u32 *)0xFD002140u = 0x00011111u; /* PFIFO error/cache/runout/semaphore sources enabled */
        *(volatile u32 *)0xFD600140u = old_pcrtc_en | 1u; /* PCRTC VBLANK enabled (asserts at 60 Hz on live NV2A) */
        while ((u32)(rl_now_ms() - t0) < 15000u) {
            (void)*(volatile u32 *)0xFD002100u;     /* poll PFIFO_INTR_0 */
            (void)*(volatile u32 *)0xFD600100u;     /* poll PCRTC_INTR_0 */
            __asm__ volatile("pause" ::: "memory");
        }
        /* Fallback only if H7HB is disarmed: ACK pending sources BEFORE restoring enables. */
        *(volatile u32 *)0xFD002100u = 0xFFFFFFFFu;
        *(volatile u32 *)0xFD600100u = 1u;
        *(volatile u32 *)0xFD002140u = old_pfifo_en;
        *(volatile u32 *)0xFD600140u = old_pcrtc_en;
        break;
    }
    case 19u: {                                 /* #763 Row #16: ATA alternate-status (0x3F6, preserves INTRQ) wait hang (IF=1 -> H7HB) */
        u32 t0 = rl_now_ms();
        rl_st = 19u;
        while ((kio_in8(0x3F6u) & 0x88u) != 0x08u && (u32)(rl_now_ms() - t0) < 15000u)
            __asm__ volatile("pause" ::: "memory");
        break;
    }
    case 20u:                                   /* #763: HalReturnToFirmware(1) cold-reset trap -> OXOS WdHandoff warm recovery */
        rl_st = 20u;
        ((void (WS_STDCALL *)(u32))kx_export(49u))(1u);
        break;
    case 21u:                                   /* #763: HalReturnToFirmware(4) fatal-reset trap -> OXOS WdHandoff warm recovery */
        rl_st = 21u;
        ((void (WS_STDCALL *)(u32))kx_export(49u))(4u);
        break;
    case 22u:                                   /* #763: OOM attribution + #PF full-context H7PK drill */
        rl_st = 22u;
        (void)dv_contig_alloc(0x20000000u, 0u, 0xFFFFFFFFu, 0x1000u, 4u);
        *(volatile u32 *)4u = 0xDEAD0022u;
        break;
    case 23u:                                   /* #1499: fail-closed cli + NMI vector-2 (KGDT_NMI_TSS) drill */
        if (!wd_hb_armed) {
            rl_st = 2u;
            rl_err = 23u;
            break;
        }
        rl_st = 23u;
        h7_crumb_push(rl_now_ms(), (u16)RL_CRUMB_REQ, 23u, wd_hb_armed, ep_wd_en);
        __asm__ volatile("cli\n\tint $2" ::: "memory"); /* cli-bounded: #1499 NMI vector-2 dev drill */
        __asm__ volatile("sti" ::: "memory"); /* unreachable: closes static cli-loops window */
        break;
    case 24u: {                                 /* #1499: IRQL=2 (DISPATCH_LEVEL) + KeStallExecutionProcessor hang drill */
        void (__attribute__((fastcall)) *raise_irql)(u32) = (void (__attribute__((fastcall)) *)(u32))kx_export(160u);
        void (__attribute__((stdcall)) *stall_us)(u32) = (void (__attribute__((stdcall)) *)(u32))kx_export(151u);
        if (!wd_hb_armed || !raise_irql || !stall_us) {
            rl_st = 2u;
            rl_err = 24u;
            break;
        }
        rl_st = 24u;
        h7_crumb_push(rl_now_ms(), (u16)RL_CRUMB_REQ, 24u, wd_hb_armed, ep_wd_en);
        raise_irql(2u);
        for (;;) stall_us(100000u);             /* 100 ms slices at DISPATCH_LEVEL until IRQ0 WatchdogIsrRecoverPending fires */
    }
    default:
        rl_st = 2u;
        rl_err = 12u;
        break;
    }
}
static int rl_fatx_mkdir_fail(void) { return -1; }
static int rl_fatx_write_fail(const char *f, const void *b, u32 l) { (void)f; (void)b; (void)l; return -1; }
static int rl_fatx_prune_fail(u32 k) { (void)k; return -1; }
static const struct h7_crash_fs_ops rl_fatx_fail_ops = {
    rl_fatx_mkdir_fail,
    rl_fatx_write_fail,
    rl_fatx_prune_fail,
};
void rl_service(void)
{
    if (rl_pkt_flush_pending) {
        volatile u32 *r = rl_rb_cell();
        const struct h7_crash_fs_ops *fops = &g_h7_crash_fatx_ops;
        rl_pkt_flush_pending = 0u;
        if (rl_io_fail_once) {
            rl_io_fail_once = 0u;
            fops = &rl_fatx_fail_ops;
        }
        if (!r || !(r[3] & H7_RB_FLAG_PKT_PEND)) {
            rl_pkt_rb_fallback[0] = H7_PKT_RB_MAGIC;
            rl_pkt_rb_fallback[1] = rl_stk_in[1] + 1u;
            rl_pkt_rb_fallback[2] = g_h7_crash_packet.rec.trigger;
            rl_pkt_rb_fallback[3] = H7_RB_FLAG_PKT_PEND;
            r = rl_pkt_rb_fallback;
        }
        rl_pkt_flush_rc = (u32)h7_crash_boot_flush(r, &g_h7_crash_packet, fops, &g_h7_crash_ui);
        rl_pkt_report_id = g_h7_crash_ui.report_id;
    }
    rl_fault_run_once();
    if (wd_hb_drill_ms) {
        u32 dur = wd_hb_drill_ms;
        u32 t0 = rl_now_ms();
        wd_hb_drill_ms = 0u;
        h7_crumb_push(t0, (u16)RL_CRUMB_WDHB, 0xD111u, dur, wd_hb_armed);
        /* Spin with IRQs ENABLED (no cli) so 1 kHz WatchdogTick fires and latches H7HB. */
        while ((u32)(rl_now_ms() - t0) < dur)
            __asm__ volatile("pause" ::: "memory");
    }
    if (rl_prepare()) rl_kexec();
}
static void __attribute__((noreturn)) rl_kexec(void)
{
    u8 *h = (u8 *)kx_export(49); u32 cr0, i;
    __asm__ volatile("cli; movl %%cr0, %0" : "=r"(cr0) :: "memory");
    __asm__ volatile("movl %0, %%cr0" :: "r"(cr0 & 0xFFFEFFFFu) : "memory");           /* WP off: the kernel's code pages are read-only */
    if (rl_hrtf[0] && !(rl_hrtf[0] == 0x68 && rl_hrtf[5] == 0xC3)) for (i = 0; i < 6u; i++) h[i] = rl_hrtf[i];                                        /* the stock bytes back (else the trap turns routine 2 into a cold boot) */
    __asm__ volatile("movl %0, %%cr0; wbinvd; sti" :: "r"(cr0) : "memory");
    ((void (WS_STDCALL *)(u32))h)(2u);                                                 /* HalReturnToFirmware(ReturnFirmwareQuickReboot) */
    for (;;) __asm__ volatile("" ::: "memory");                                         /* not reached */
}
/* #763 Slice 3 L4: H7RB fails++, clean hardware quiesce, quick relaunch (bypasses D3D 0x18B498 / DSOUND 0x19AE4B). Only rl_prepare calls it (rl_req=5), AFTER the
 * relaunch refusals of rl_req=1 passed and the LaunchDataPage for our own image is in export 164: never call it from anywhere else. */
static void __attribute__((noreturn)) rl_l4_recover(u32 cause, u32 stage)
{
    volatile u32 *r = rl_rb_cell();
    u32 fails = (r && r[0] == RL_RBMAGIC) ? r[1] + 1u : 1u;
    h7_crumb_push(rl_now_ms(), (u16)RL_CRUMB_L4, (u16)rl_stk_st, cause, stage);
    rl_pkt_seal_and_handoff(0, cause, stage);
    kern_rb_write(r, fails, (cause & 0xFFFFu) | ((stage & 0xFFFFu) << 16), H7_RB_FLAG_PKT_PEND); /* preserve fails++ & PKT_PEND */
    if (!g_oxos) rl_quiesce_hw();   /* OXOS _KiQuickReboot handles quiesce safely */
    rl_kexec();
}
/* The launch path is "root;rest" (XLaunchNewImageA, q_launch_data_page_init): root = the target of the \??\D: link (the game folder), rest = the D:\ path under it, subfolders included. The kernel makes the
 * root the next boot's D:. The old split at the LAST backslash made h720dev\xbx the next boot's D: (#768 hardware: levels failed with the dirty disc screen), so a relative name is always relative to the
 * game root, never to the running image's folder. Errors (rl_err): 8 D: link unreadable, 9 no name and the running image is not under the root, 10 empty or bad name, 11 path too long. */
static char rl_root[272];
static u32 rl_read_root(void)                   /* length of the D: link target without a trailing backslash, 0 if it cannot be read */
{
    struct { u16 len, max; char *buf; } ln, tg;
    struct { void *root; void *name; u32 attr; } oa;
    static char nm[] = "\\??\\D:";
    void *h = 0; s32 r; u32 n;
    ln.len = 6; ln.max = 7; ln.buf = nm; oa.root = 0; oa.name = &ln; oa.attr = 0x40u;
    if (((s32 (WS_STDCALL *)(void **, void *))kx_export(203))(&h, &oa) < 0 || !h) return 0;              /* NtOpenSymbolicLinkObject */
    tg.len = 0; tg.max = (u16)(sizeof rl_root - 1u); tg.buf = rl_root;
    r = ((s32 (WS_STDCALL *)(void *, void *, u32 *))kx_export(215))(h, &tg, 0);                          /* NtQuerySymbolicLinkObject */
    ((s32 (WS_STDCALL *)(void *))kx_export(187))(h);                                                    /* NtClose */
    if (r < 0) return 0;
    n = tg.len;
    while (n && rl_root[n - 1u] == '\\') n--;
    rl_root[n] = 0;
    return n;
}
static u32 rl_fold(u32 c) { return (c >= 'A' && c <= 'Z') ? c + 32u : c; }
static u32 rl_under(const char *s, u32 n, const char *root, u32 rn)    /* s = root + '\\' + something (device paths, case-insensitive) */
{
    u32 i;
    if (n <= rn + 1u || s[rn] != '\\') return 0;
    for (i = 0; i < rn; i++) if (rl_fold((u8)s[i]) != rl_fold((u8)root[i])) return 0;
    return 1;
}
/* pure: "root;rest" into out (cap bytes with the NUL); returns its length, or 0 with *err. Nothing is touched. A name outside the root keeps the old split at the last backslash. */
static u32 rl_mkpath(char *out, u32 cap, const char *root, u32 rn, const char *img, u32 in, const char *nm, u32 nn, u32 *err)
{
    const char *rest; u32 rl, i, k = 0;
    if (!rn) { *err = 8; return 0; }
    if (!nn) {
        if (!rl_under(img, in, root, rn)) { *err = 9; return 0; }
        rest = img + rn + 1u; rl = in - rn - 1u;
    } else if (nm[0] == '\\') {
        if (rl_under(nm, nn, root, rn)) { rest = nm + rn + 1u; rl = nn - rn - 1u; }
        else {
            for (i = 0, rn = 0; i < nn; i++) if (nm[i] == '\\') rn = i;
            if (!rn || rn + 1u >= nn) { *err = 10; return 0; }
            root = nm; rest = nm + rn + 1u; rl = nn - rn - 1u;
        }
    } else { rest = nm; rl = nn; }
    if (!rl) { *err = 10; return 0; }
    if (rn + 1u + rl + 1u > cap) { *err = 11; return 0; }
    for (i = 0; i < rn; i++) out[k++] = root[i];
    out[k++] = ';';
    for (i = 0; i < rl; i++) out[k++] = rest[i];
    out[k] = 0;
    return k;
}
static u32 rl_prepare(void)
{
    u32 req = rl_req, i, k = 8, nl = 0, n = 0, l4, cause;
    u8 *pg;
    const struct { u16 len, max; const char *buf; } *img = kx_export(326);   /* XeImageFileName */
    if (!req) return 0;
    rl_req = 0; rl_tries++;
    h7_crumb_push(rl_now_ms(), (u16)RL_CRUMB_REQ, (u16)rl_shell_mode, req, rl_tries);
    if (req == 2u) { ep_wd_pause_load(rl_now_ms()); rl_snap_take(rl_mask & 0x1Fu, 1); rl_seal_record(RL_CRUMB_SNAP, RL_CRUMB_SNAP, rl_stk_in[1], rl_shell_mode); ep_wd_resume_arm(rl_now_ms()); rl_st = 5; return 0; }
    if (req == 4u) {                                                                                         /* write the RB into the STICKY slack (nothing if no carrier) */
        volatile u32 *r = rl_rb_cell();
        if (!r) { rl_st = 2; rl_err = 7; return 0; }
        kern_rb_write(r, (r[0] == RL_RBMAGIC ? r[1] : 0u) + 1u, rl_drill, 1u);
        rl_st = 7; return 0;
    }
    if (req != 1u && req != 5u) { rl_st = 2; rl_err = 1; return 0; }
    l4 = (req == 5u);                                                                                        /* 5 = L4: same refusals and page as 1, our own image, then fails++ / quiesce */
    rl_st = 1;
    if (!rl_hrtf[0] || (rl_hrtf[0] == 0x68 && rl_hrtf[5] == 0xC3)) { rl_st = 2; rl_err = 2; return 0; }   /* the trap bytes were not saved (or are the trap itself) */
    if (prof_installed) { rl_st = 2; rl_err = 3; return 0; }                                               /* the profiler's clock-ISR hook would survive in the IDT: prof_req=2 first */
    if (dk_mode) { rl_st = 2; rl_err = 4; return 0; }                                                       /* the slow-disk hook would survive in the driver object: ds_req off first */
    if (!img || !img->buf || !img->len) { rl_st = 2; rl_err = 5; return 0; }
    rl_name[sizeof rl_name - 1u] = 0;
    while (rl_name[nl]) nl++;                                                                                /* L4 honors poked rl_name (empty = own image via XeImageFileName) */
    { u32 rn = rl_read_root(), e = 8u;                                                                       /* every check before anything is allocated or the launch page pointer is touched */
      n = rl_mkpath(rl_full, 0x207u, rl_root, rn, img->buf, img->len, rl_name, nl, &e);
      if (!n) { rl_st = 2; rl_err = e; return 0; } }
    pg = (u8 *)dv_contig_alloc(0x1000u, 0, 0x03FFFFFFu, 0x1000u, 4u);                                              /* dev memory; PAGE_READWRITE */
    if (!pg) { rl_st = 2; rl_err = 6; return 0; }
    ((void (WS_STDCALL *)(void *, u32, u32))kx_export(178))(pg, 0x1000u, 1u);                               /* MmPersistContiguousMemory: the page survives the quick reboot */
    for (i = 0; i < 0x1000u; i++) pg[i] = 0;
    *(u32 *)pg = 0xFFFFFFFFu;
    for (i = 0; i <= n; i++) pg[k + i] = (u8)rl_full[i];                                                    /* "root;rest" at +8, NUL included */
    cause = rl_drill;                                                                                        /* L4: cause | stage << 16, not a drill */
    *(u32 *)(pg + 0x400) = RL_MAGIC; *(u32 *)(pg + 0x404) = l4 ? 0u : rl_drill; *(u32 *)(pg + 0x408) = rl_mask & 0x1Fu; *(u32 *)(pg + 0x40C) = rl_count_in + 1u;
    rl_drill = 0;
    *(u8 **)kx_export(164) = pg;
    if (rl_mask & RL_G_NV2A) rl_vid_snap(rl_vid_pre);
    if (g_h7_epwd_mb.ep_state != EPWD_ST_FIRED) {
        ep_wd_disarm_mb(&g_h7_epwd_mb);
        ep_wd_stat_sync(&g_h7_epwd_mb);
    }
    if (l4) { rl_st = 8; rl_l4_recover(cause & 0xFFFFu, (cause >> 16) & 0xFFFFu); }                          /* never returns */
    if (rl_shell_mode) { kern_rb_write(rl_rb_cell(), 0u, 0u, 1u); rl_wd_rb_mark_healthy(); }
    h7_crumb_push(rl_now_ms(), (u16)RL_CRUMB_KEXEC, (u16)rl_shell_mode, rl_count_in + 1u, rl_mask & 0x1Fu);
    rl_st = 4;
    return 1;
}
#pragma GCC pop_options
#endif
