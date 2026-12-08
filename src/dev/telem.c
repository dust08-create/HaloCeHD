/* telem.c - TELEMETRY (debug builds only: build.py --telem -> -DTELEM / %define TELEM). #included by occ.c
 * after gov.c, so it reads the governor's statics directly.
 *
 * Streams one 64-byte record per frame (what the governor saw and decided), one record per
 * governor window (0.5 s: the decision and its inputs) and event records, in 1040-byte batches, over UDP to
 * a PC receiver. Discovery is zero-config: the PC broadcasts 'HTLMH' hellos to port
 * TL_PORT every second; the console answers the first one it hears and streams to that address from then on.
 * The same packets also carry commands (slow-down factor, A/B slot toggles, capture on/off), so A/B tests
 * can be driven from the PC.
 *
 * Fallback: every batch also goes into a ring (TL_RING batches, title heap, lazily allocated). When a capture
 * stops and no PC was ever heard during it, the asm side writes the ring to D:\telemNNNN.bin (same batch
 * format: tools/telem_parse.py reads either).
 *
 * Network: Halo starts XNet + Winsock itself during main init (0x122D80), AFTER our boot hook. The debug
 * build patches its XNET_STARTUP_PARAMS.cfgFlags to XNET_STARTUP_BYPASS_SECURITY (11_patch_table.asm), else
 * the stack only talks to other Xboxes. The socket is created lazily once Halo's 'network up' flag
 * (0x2F93C4) is set. Winsock entry points are the XNET section's stdcall stubs (Hardware: , re/names.tsv).
 *
 * DEV_SCOPE measures dev CPU into the common helpers.h ledger and
 * books it to g_wait_all / g_pw_wait (without duplicating inner scopes or waits). */
#ifdef TELEM
#include "../helpers.h"

#define TL_PORT     7720
#define TL_MAGIC    0x4D4C5448u           /* 'HTLM' little-endian */
#define TL_VER      5                     /* GL_N 8 (+ GL_SEAM): frame lv[8] (target_us is a u16 now, after pb_ema_us), window: SEAM step in probe bits 1-3 */
#define TL_VER_V4   4                     /* TLR_CPU map[4] + observer forward / fov */
#define TL_VER_V3   3                     /* governor GL_N 7 (+ GL_SHD); frame map -> late bits 6-7; window probe_shed | probe_ok << 4 */
#define TL_VER_OLD  2                     /* GL_N 6 (+ GL_RES), frame slow8 dropped (TLR_CPU has it), window res fields */
#define TL_RECN     16                    /* records per batch */
#define TL_RING     256                   /* batches in the ring (266 KB, ~70 s at 60 fps) */
#define TL_HELLO_US 5000000u              /* client forgotten after 5 s without a packet */

/* XNET section stubs (stdcall, WSAAPI). socket core ret 0xC, sendto/recvfrom ret 0x18. */
#define WS_STDCALL __attribute__((stdcall))
typedef s32 (WS_STDCALL *ws_socket_t)(s32, s32, s32);
typedef s32 (WS_STDCALL *ws_bind_t)(s32, const void *, s32);
typedef s32 (WS_STDCALL *ws_sendto_t)(s32, const void *, s32, s32, const void *, s32);
typedef s32 (WS_STDCALL *ws_recvfrom_t)(s32, void *, s32, s32, void *, s32 *);
typedef s32 (WS_STDCALL *ws_ioctl_t)(s32, u32, u32 *);
typedef s32 (WS_STDCALL *ws_close_t)(s32);
#define ws_socket    ((ws_socket_t)0x1B102C)
#define ws_bind      ((ws_bind_t)0x1B0D13)
#define ws_sendto    ((ws_sendto_t)0x1B158C)
#define ws_recvfrom  ((ws_recvfrom_t)0x1B157D)
#define ws_ioctl     ((ws_ioctl_t)0x1B01B9)
#define ws_close     ((ws_close_t)0x1B1572)
typedef u32 (WS_STDCALL *ws_lasterr_t)(void);
#define ws_lasterr   ((ws_lasterr_t)0x1AF688)   /* XNET section's GetLastError = WSAGetLastError */
#define FIONBIO      0x8004667Eu
#define HALO_NET_UP  (*(volatile u8 *)0x2F93C4)
/* everything telem.c / prof.c / disk_sim.c ... allocate is dev memory: counted in dv_mem (dv_mem.c, #466); under mem64 taken out of the wall, not the 64 MB budget */
#define EXALLOC dv_pool_alloc

struct ws_sockaddr_in { u16 family; u16 port; u32 addr; u8 zero[8]; };

/* ---- records (all 64 bytes) ---- */
#define TLR_FRAME 1
#define TLR_WIN   2
#define TLR_EV    3
#define TLR_PH    4                       /* per window: the 25 GPU phase averages (us) the governor saw */
#define TLR_CPU   5                       /* per frame: game tick, CPU busy / burn / PMC of the last frame */
struct tl_frame {                         /* every frame, what gov_frame saw + Present state */
    u8  type, pace_n, late, flags;        /* flags: b0 active, b1 cpu_bound, b2-3 bn (1 CPU 2 GPU), b4 occ_on, b5-6 reserved (zero), b7 gov_en */
    u32 seq;                              /* frame counter since boot */
    u32 frame_us, cpu_us, gpu_wait_us, gpu_us;
    u32 wait_us;                          /* every wait this frame (frame - cpu = waits; here from g_wait_all delta) */
    u32 lim_us;                           /* limiter + vblank waits (g_pw_wait) */
    u16 pb_pm, pb_ema_us;                 /* retired pacing slots, always zero */
    u16 target_us;                        /* TL_VER 5: u16 microseconds (16667 / 33333), leaving room for lv[8] */
    u8  lv[GL_N], allow;                  /* lever levels (GL_RES = steps below the max height; GL_SEAM = SEAM ADAPTIVE step until , the GEAA budget lever band since ), allow mask (low byte of gov_allow; bit 0 = GL_SEAM allowed, GL_OCC's bit is reserved) (map type: late bits 6-7) */
    u8  pad;
    u16 met0, met1;                       /* CPU us of the culler / light clip (gov meters) */
    float cam[3];                         /* observer 0 position */
};
struct tl_win {                           /* each governor window close */
    u8  type, bn, state, lever;           /* state = gov_last_state; lever = gov_last_lever (0xFF none) */
    u32 seq;
    u32 cpu_us, gpu_us, lim_us, target_us;
    u32 se_us, base_us;                   /* standard error; probe base limit (0 if no probe judged) */
    u8  lv[GL_N - 1], probe, under_s, policy; /* lv: GL_SEAM (the last lever) rides in probe bits 1-3 (TL_VER 5). (policy: low nibble gov_policy, high nibble governor CPU stage level) levels AFTER the decision; probe: shed? | judged (kept?) + 1 << 4; UNDER seconds x2; gov_policy */
    u16 met[2];                           /* CPU us of the CPU lever meters (culler, light clip) */
    u16 ph_lgt, ph_dec, ph_spl, ph_all;   /* GPU us of the linked phases, total */
    u16 probes, kept;                     /* probe / kept counters (wrap) */
    u16 res_h, res_f;                     /* render height now (0 = no resolution lever), model F x 1000 */
    u16 res_n;                            /* resolution changes (wrap) */
};
struct tl_ev {
    u8  type, ev, a, b;                   /* ev: 1 capture on, 2 capture off, 3 client, 4 slow set, 5 ab toggle, 6 socket, 7 boot */
    u32 seq;
    u32 v0, v1;
    char text[48];
};
struct tl_ph { u8 type, pad[3]; u32 seq; u16 ph[GPH_N]; u16 pad2[3]; };
struct tl_cpu {
    u8  type, pts, mode, slow8;           /* burn points that burnt, g_slow_mode, slow factor x8 */
    u32 seq, tick;                        /* frame counter (= TLR_FRAME seq), game tick */
    u32 busy_us, burn_us;                 /* last complete frame: native busy CPU time, burnt on top */
    u32 l2, bo;                           /* L2 misses (PMC0 L2_LINES_IN), bus requests outstanding (PMC1, weighted cycles) */
    u32 memcyc, slow_pm, tsc_per_us;
    u32 cost_us;                          /* all dev CPU, previous frame, booked as wait (dev_overhead_us) */
    char map[4];                          /* TL_VER 4: short map name ('b30') */
    float fwd[3], fov;                    /* TL_VER 4: observer 0 forward + fov (bench replays: view drift) */
};
typedef char tl_sz_cpu[sizeof(struct tl_cpu) == 64 ? 1 : -1];
struct tl_batch { u32 magic; u16 ver, n; u32 bseq; u32 tsc_per_us; u8 rec[TL_RECN][64]; };
typedef char tl_sz_frame[sizeof(struct tl_frame) == 64 ? 1 : -1];
typedef char tl_sz_win[sizeof(struct tl_win) == 64 ? 1 : -1];
typedef char tl_sz_ev[sizeof(struct tl_ev) == 64 ? 1 : -1];
typedef char tl_sz_ph[sizeof(struct tl_ph) == 64 ? 1 : -1];
typedef char tl_sz_batch[sizeof(struct tl_batch) == 1040 ? 1 : -1];

/* ---- asm-side sources (addresses written once by telem_boot in the asm) ---- */
struct tl_src {
    u8 *reserved_n, *late, *cpu_bound, *occ_on, *reserved_en, *gov_en;
    u32 *reserved_pm, *reserved_ema, *tsc_per_us, *wait_all, *pw_wait, *slow_pm, *reserved_slk;
    u16 *map_type;
    u8 *ab[4];                            /* A/B slot on/off bytes (0 = none) */
    const char *tag;                      /* BUILD_TAG string (pong) */
    u32 *cpu_last;                        /* last frame busy, burn, L2 misses, bus-outstanding (TSC / counts); u8 pts at +17 */
    u32 *slow_mode, *memcyc;              /* burn model bits, cycles per L2 miss */
    u32 *cost_last;                       /* telemetry's own CPU in the last frame (TSC) */
    u8 **crash_buf;                       /* reuse the allocated asm crash buffer on relaunch */
} tl_src;

/* ---- state (asm reads telem_on, telem_flush_*, telem_stat) ---- */
u8  telem_on;                             /* Capture running (ini, PC command) */
u8  telem_on_last;
u8  telem_flush_req;                      /* 1 -> asm writes the ring to D:\telemNNNN.bin, clears */
u32 telem_ring_ptr, telem_ring_head, telem_ring_n;  /* for the asm file writer */
u32 telem_stat[4];                        /* overlay: batches sent, client (ip), last error (step << 16 | WSA code), socket errors */
u32 telem_net_state;
u32 telem_rx;                             /* datagrams received (any) */
/* network (62_telem.asm tl_ipout / tl_udpin read and write these; network byte order) */
u32 telem_my_ip;                          /* the console's LAN IP (PC hello 'H' + u32), source of our datagrams */
u32 telem_pc_ip;                          /* sender of the last 'HTLM' datagram (tl_udpin) */
u8  telem_pc_mac[8];                      /* its MAC (ethernet source) */
u8  telem_pc_mac_ok;
u32 telem_tx_uni, telem_tx_bc;            /* datagrams sent unicast to the PC / broadcast (tl_ipout) */
u8  telem_reboot_req, telem_shot_req;     /* PC cmd 5 / 6 -> asm telem_file_tick: cold reboot (-> dashboard) / screenshot */
u8  telem_autorecover = 1;                /* PC cmd 15: relaunch ourselves after a crash (telem_relaunch_arm) */
u32 telem_kexec_addr;                     /* asm telem_boot: telem_kexec (restores HalReturnToFirmware, quick reboot) */
u32 telem_relaunches;
u32 telem_relaunch_arm(void);
static u8 tl_crash_test;
/* governor (GPU occluder study): CPU read speed of a 72 KB region (cmd 17 = its VA): [0] plain MOVQ cold, [1] again (warm if
 * cacheable), [2] with PREFETCHNTA 256 B ahead (cold for a WC / UC region), [3] = region bytes, [4] runs. TSC cycles. */
u32 telem_mbench_va, telem_mbench[5];
static u32 tl_mb_read(const u8 *p, u32 n, u32 pf)
{
    u32 t0, t1, hi, i;
    __asm__ volatile("rdtsc" : "=a"(t0), "=d"(hi));
    for (i = 0; i < n; i += 32) {
        if (pf) __asm__ volatile("prefetchnta 256(%0)" :: "r"(p + i));
        __asm__ volatile("movq (%0), %%mm0\n\tmovq 8(%0), %%mm1\n\tmovq 16(%0), %%mm2\n\tmovq 24(%0), %%mm3" :: "r"(p + i) : "memory");
    }
    __asm__ volatile("emms");
    __asm__ volatile("rdtsc" : "=a"(t1), "=d"(hi));
    return t1 - t0;
}
u8  telem_apply_req;                      /* PC cmd 14: re-apply the mod settings (poked set_* bytes) -> res_request_for_map */
u32 telem_applied;                        /* times applied (the PC waits on it) */
u8  telem_launch_req;                     /* LaunchDataPage ready -> asm restores HalReturnToFirmware, quick reboot */
u8  telem_map_go;                         /* asm calls map_name(telem_map_req) on the game thread */
char telem_map_req[64];
u32 telem_presents;                       /* telem_net_tick calls (every Present: menus, loads, game) */
/* (telem only): breadcrumbs a hung game thread leaves behind, read with epeek from XNet's RX DPC (hw.py health
 * when the game thread is stuck). telem_where = the telem step the game thread is in (TW_*; 0 = outside the telem code,
 * i.e. in Halo / D3D / another hook), telem_where_p = telem_presents when it was set. telem_rxlog = the last 8 PC
 * datagrams handled on the game thread: {presents, kind | sub << 8 | length << 16, payload bytes 5..12}. Writes only:
 * nothing reads them on the console. PC cmd 18 val 'HANG' = a deliberate game-thread hang (interrupts on, PASSIVE_LEVEL,
 * DPCs run: eping answers, presents frozen) for the escalation experiment (agent GUARD 'E' 'X' relaunch). */
#define TW_TICK   1u                      /* telem_net_tick, before the PC's datagrams */
#define TW_POLL   2u                      /* tl_poll between datagrams */
#define TW_RX     0x100u                  /* | kind: handling one PC datagram (TW_RX | 'Z' = a directory listing ...) */
#define TW_SEAM   4u
#define TW_BURST  5u
#define TW_HANG   0xDEADu                 /* the deliberate hang (cmd 18) */
u32 telem_where, telem_where_p, telem_rxlog[8][4], telem_rxlog_i;
u8 telem_hang_req;                        /* cmd 18 (global: emu_telem reads it) */
u32 telem_bugcheck_req;                   /* T1 : poke 'BUGC' = KeBugCheckEx, 'IRQL' = bad read at DISPATCH (next Present) */
u32 telem_fatal_n;                        /* cold_boot_handler calls seen in a fatal context (emu tests read it) */
static void tl_at(u32 w) { telem_where = w; telem_where_p = telem_presents; }
u8  telem_rec_on, telem_play_on;          /* PC commands 8 / 9 and hw.py / symbol pokes (the BACK+LEFT / BACK+RIGHT pad toggles went in , the last pad combos in 077) */
u32 telem_rec_n, telem_play_idx, telem_play_n, telem_rec_no = 0xFFFFFFFFu, telem_rec_err;
char telem_play_file[48];                 /* PC 'Y': file to play ('' = the last recording) */
u8  telem_play_req;
/* virtual pads on ports 0-3 (docs/modules/dev.md). mask bit p = a fake pad may fill port p
 * (a real pad in it wins), excl bit p (with mask) = the real pad of p is ignored too, want = asm-side scratch (tl_xgdc
 * -> tl_xopen: the next open of p is the fake). inj[p] = the PC-input mailbox of port p, written with hw.py `poke`
 * (one 20-byte write: the game thread runs both the poke and input_update): this gamepad state for the next n reads. */
struct tl_vp_inj { u16 n; u8 pad[18]; };
struct tl_vp { u8 mask, excl, want, rsv; struct tl_vp_inj inj[4]; };
typedef char tl_sz_vp[sizeof(struct tl_vp) == 84 ? 1 : -1];
struct tl_vp telem_vp;                    /* PC cmd 13: mask = val & 15, excl = val >> 4 & 15 */
u8  telem_norumble = 1;                   /* rumble off in debug builds (PC cmd 12) */

#define HALO_XNADDR_INA (*(volatile u32 *)0x2FA310)   /* Halo's XNADDR from XNetGetTitleXnAddr: in-game IP */                      /* overlay 'NET n': 0 Halo net not up, 1 up but no socket, 2 socket, 3 PC heard */
static s32 tl_sock = -1;                  /* XNet socket handles are pointers (0x8xxxxxxx = 'negative'): only -1 is INVALID_SOCKET */
static struct ws_sockaddr_in tl_client;
static u32 tl_client_age, tl_client_ticks, tl_client_seen_this_capture;
#define TL_VP_WD_US 120000000u            /* no packet from the PC for 120 s -> every virtual pad / press cleared */
static u32 tl_vp_age;
#define TL_RXN 1536
static u8 *tl_rx;                         /* receive buffer (title heap: uploads carry 1 KB chunks) */
static struct tl_batch tl_cur;            /* batch being filled */
static struct tl_batch *tl_ring;
static u32 tl_bseq, tl_fseq, tl_wait_prev, tl_gov_win_prev;
static u32 tl_wait_pending;               /* waits of this frame not yet consumed */

static void tl_zero(void *p, u32 n) { u8 *d = p; while (n--) *d++ = 0; }
static void tl_copy(void *d_, const void *s_, u32 n) { u8 *d = d_; const u8 *s = s_; while (n--) *d++ = *s++; }
static u32 tl_us(u32 tsc) { return pf_to_us(tsc); }              /* (the one measured rate, D-arch-94) */

/* ---- RAW SEND. Every datagram to the PC is built here as a complete ethernet frame and handed
 * straight to XNet's TX queue (0x1B3FE9, pkt flag 0x800 = header built -> TX DPC 0x1B40D4 -> NIC 0x1B376F),
 * bypassing Winsock sendto (Hardware: replies never reached ip_output - sendto refused them) and
 * ip_output. The socket is only used to receive. Slots are freed by XNet's completion call ([pkt+0xC]). */
#define TL_TXN    16                      /* frames in flight */
#define TL_TXSZ   1536
struct tl_pkt { u8 *ip; u16 len, flags; void *next; void *done; };
typedef void (__attribute__((thiscall)) *xn_txq_t)(void *inst, struct tl_pkt *, u32 nexthop);
typedef u8 (__attribute__((fastcall)) *k_raise_t)(u8);
typedef void (__attribute__((fastcall)) *k_lower_t)(u8);
#define XN_INST      (*(u8 **)0x262A78)
#define XN_TXQ       ((xn_txq_t)0x1B3FE9)
#define K_RAISE      (*(k_raise_t *)0x1D66B8)  /* KfRaiseIrql import slot */
#define K_LOWER      (*(k_lower_t *)0x1D66B4)
static u8 *tl_tx;                         /* TL_TXN x TL_TXSZ: [0] busy, [4] struct tl_pkt, [32] frame */
u32 telem_tx_raw, telem_tx_drop;
static void WS_STDCALL tl_tx_done(struct tl_pkt *p) { ((u8 *)p)[-4] = 0; }
static s32 tl_raw_send(const void *b, u32 n)
{
    u8 *inst = XN_INST, *slot = 0, *f, *ip, *udp; struct tl_pkt *p; u32 i, sum; u8 irql;
    if (!inst || n > 1400u) return -1;
    if (!tl_tx) { tl_tx = EXALLOC(TL_TXN * TL_TXSZ); if (!tl_tx) return -1; tl_zero(tl_tx, TL_TXN * TL_TXSZ); }
    irql = K_RAISE(2);                                                       /* slot claim + queueing at DISPATCH_LEVEL: */
    for (i = 0; i < TL_TXN; i++) if (!tl_tx[i * TL_TXSZ]) { slot = tl_tx + i * TL_TXSZ; break; }   /* the RX DPC (emergency */
    if (!slot) { K_LOWER(irql); telem_tx_drop++; return -1; }               /* channel) sends too */
    slot[0] = 1; p = (struct tl_pkt *)(slot + 4); f = slot + 32; ip = f + 14; udp = ip + 20;
    if (telem_pc_mac_ok) { tl_copy(f, telem_pc_mac, 6); } else { for (i = 0; i < 6; i++) f[i] = 0xFF; }
    tl_copy(f + 6, inst + 0x1C0, 6); f[12] = 0x08; f[13] = 0x00;
    tl_zero(ip, 20); ip[0] = 0x45; ip[2] = (u8)((28 + n) >> 8); ip[3] = (u8)(28 + n); ip[4] = (u8)(telem_tx_raw >> 8); ip[5] = (u8)telem_tx_raw;
    ip[8] = 64; ip[9] = 17;
    *(u32 *)(ip + 12) = telem_my_ip ? telem_my_ip : 0x144DFEA9u;            /* 169.254.77.20 until the PC says */
    *(u32 *)(ip + 16) = telem_pc_mac_ok ? telem_pc_ip : 0xFFFFFFFFu;
    for (sum = 0, i = 0; i < 10; i++) sum += *(u16 *)(ip + 2 * i);
    sum = (sum & 0xFFFF) + (sum >> 16); sum += sum >> 16; *(u16 *)(ip + 10) = (u16)~sum;
    udp[0] = udp[2] = (u8)(TL_PORT >> 8); udp[1] = udp[3] = (u8)TL_PORT; udp[4] = (u8)((8 + n) >> 8); udp[5] = (u8)(8 + n); udp[6] = udp[7] = 0;
    tl_copy(udp + 8, b, n);
    p->ip = ip; p->len = (u16)(28 + n); p->flags = 0x0800; p->next = 0; p->done = (void *)tl_tx_done;
    XN_TXQ(inst, p, 0xFFFFFFFFu);
    K_LOWER(irql);
    telem_tx_raw++; if (telem_pc_mac_ok) telem_tx_uni++; else telem_tx_bc++;
    return (s32)n;
}
/* replies (pong, peek, upload acks) */
static void tl_send(const void *b, u32 n, struct ws_sockaddr_in *to)
{
    (void)to;
    if (tl_raw_send(b, n) < 0) { telem_stat[3]++; telem_stat[2] = 0x70000u; }
}
static void tl_flush_batch(void)
{
    if (!tl_cur.n) return;
    tl_cur.magic = TL_MAGIC; tl_cur.ver = TL_VER; tl_cur.bseq = tl_bseq++;
    tl_cur.tsc_per_us = tl_src.tsc_per_us ? *tl_src.tsc_per_us : 0;
    if (tl_ring) {                        /* ring always (file fallback) */
        tl_copy(&tl_ring[telem_ring_head], &tl_cur, sizeof tl_cur);
        telem_ring_head = (telem_ring_head + 1u) % TL_RING;
        if (telem_ring_n < TL_RING) telem_ring_n++;
    }
    if (tl_sock != -1 && tl_client.family) {
        struct ws_sockaddr_in to = tl_client; to.addr = 0xFFFFFFFFu;   /* broadcast: XNet cannot build a unicast frame (no ARP) */
        to.port = (u16)((TL_PORT >> 8) | (TL_PORT << 8));              /* 255.255.255.255:7720 = the PC receiver's socket */
        s32 r = tl_raw_send(&tl_cur, 16 + tl_cur.n * 64); (void)to;
        if (r < 0) { telem_stat[3]++; telem_stat[2] = 0x40000u; } else telem_stat[0]++;
    }
    tl_cur.n = 0;
}
static void *tl_rec(void)
{
    void *r;
    if (tl_cur.n >= TL_RECN) tl_flush_batch();
    r = tl_cur.rec[tl_cur.n++]; tl_zero(r, 64); return r;
}
static void tl_event(u8 ev, u8 a, u8 b, u32 v0, u32 v1, const char *text)
{ DEV_SCOPE();
    struct tl_ev *e;
    if (!telem_on && ev != 2 && ev != 7) return;   /* events only while capturing (plus stop / boot) */
    e = tl_rec(); e->type = TLR_EV; e->ev = ev; e->a = a; e->b = b; e->seq = tl_fseq; e->v0 = v0; e->v1 = v1;
    if (text) { u32 i = 0; while (text[i] && i < 47) { e->text[i] = text[i]; i++; } }
}

static u8 *tl_rep;                        /* peek / poke reply buffer (9 + 1024, title heap, on first use) */
static u32 tl_retry;
/* (no console beacon: XNet refuses broadcast without SO_BROADCAST and setsockopt is not linked into Halo -
 *  Hardware: W5:10013. Discovery is PC -> console by unicast hello.) */
static void tl_socket_open(void)
{
    struct ws_sockaddr_in a; u32 nb = 1; s32 r;
    if (tl_sock != -1 || !HALO_NET_UP) return;
    if (tl_retry) { tl_retry--; return; }     /* after a failure: retry once a second, not every frame */
    tl_retry = 60;
    tl_sock = ws_socket(2, 2, 17);            /* AF_INET, SOCK_DGRAM, IPPROTO_UDP */
    if (tl_sock == -1) { telem_stat[3]++; telem_stat[2] = 0x10000u | (ws_lasterr() & 0xFFFFu); return; }   /* telem_stat[2]: step << 16 | WSA error */
    tl_zero(&a, sizeof a); a.family = 2; a.port = (u16)((TL_PORT >> 8) | (TL_PORT << 8)); a.addr = 0;
    r = ws_bind(tl_sock, &a, sizeof a);
    if (r != 0) { telem_stat[3]++; telem_stat[2] = 0x20000u | (ws_lasterr() & 0xFFFFu); ws_close(tl_sock); tl_sock = -1; return; }
    r = ws_ioctl(tl_sock, FIONBIO, &nb);
    if (r != 0) telem_stat[2] = 0x30000u | (ws_lasterr() & 0xFFFFu);
    tl_event(6, 1, 0, (u32)tl_sock, telem_stat[2], "socket open");
}

/* PC -> console packets: 'HTLM' + kind. H hello. C command: u8 cmd, u8 pad[3], u32 val.
 *   cmd 1 slow factor per mille (1000 = off, 1910 = stock 733 on a 1.4 GHz), 2 toggle A/B slot val (0-3),
 *   3 capture (val 0/1), 4 set A/B slot (val = slot | on << 8). P ping -> console replies 'HTLM' 'p' + telem_stat. */
static void tl_upload(u8 *buf, s32 n, struct ws_sockaddr_in *to);
static void tl_launch_prep(const char *name);
extern u32 dk_req;                         /* disk_sim.c (#258): the slow-disk mode request, mode + 1 */
static void tl_pong(struct ws_sockaddr_in *to);
static void tl_get(u8 *buf, s32 n);
static u32 tl_xfer_open(void);             /* #527: an upload or a 'G' read handle is open */
static void tl_up_ackflush(void);          /* #527: the one coalesced upload ack of this poll */
static void tl_scene(u8 *buf, s32 n, struct ws_sockaddr_in *to);
static void tl_dir(u8 *buf, s32 n, struct ws_sockaddr_in *to);
static void tl_rm(u8 *buf, s32 n, struct ws_sockaddr_in *to);
static u32 tl_readable(u32 addr, u32 len);
static void tl_send(const void *b, u32 n, struct ws_sockaddr_in *to);
/* ---- Code poke. The stock image's code is read-only: .text VA 0x11000..0x180E40 (XBE flags 0x16 = executable, not writable) and
 * XNET..BINK32M 0x1AF3E0..0x1CF4E0 (re/names.tsv xbe_text_section / xbe_xnet_section); a plain store into it faults (CR0.WP is set).
 * So do the read-only data sections .rdata 0x1D6620..0x1F1250 and DOLBY 0x3A5FA0..0x3ACD38 (flags 0x6; xbe_rdata_section /
 * xbe_dolby_section): a plain 'W' refuses all four (tl_ro).
 * Like the mod's own patches (10_core_hooks.asm install_mem_handler_patch, tl_kbc_patch below): interrupts off, CR0.WP (bit 16) cleared
 * around the store, CR0 and EFLAGS back. Never faults: out of range or a page MmIsAddressValid refuses = an error status, nothing written.
 * 'K' u32 addr, u32 len (1..51), bytes -> 'k' u32 addr, u8 status, bytes read back (empty unless the write was made). status 0 ok,
 * 1 outside [TL_CODE_LO, TL_CODE_HI) (the image below .data), 2 page not present, 3 bad length, 4 read-back differs. */
#define TL_CODE_LO 0x10000u
#define TL_CODE_HI 0x1F1260u
#define TL_TEXT_LO 0x11000u
#define TL_TEXT_HI 0x180E40u
#define TL_LIB_LO 0x1AF3E0u                  /* XNET + BINK* sections: executable, not writable either (the PC's CODE_RANGES in tools/hw.py) */
#define TL_LIB_HI 0x1CF4E0u
#define TL_RDATA_LO 0x1D6620u                /* .rdata and DOLBY: read-only data (flags 0x6) */
#define TL_RDATA_HI 0x1F1250u
#define TL_DOLBY_LO 0x3A5FA0u
#define TL_DOLBY_HI 0x3ACD38u
static u32 tl_overlaps(u32 a, u32 l, u32 lo, u32 hi) { return l && a < hi && (a >= lo || l > lo - a); }   /* [a, a + l) meets [lo, hi), no u32 wrap */
static u32 tl_ro(u32 a, u32 l)                /* [a, a + l) touches a read-only section of the image (the PC's CODE_RANGES in tools/hw.py) */
{
    return tl_overlaps(a, l, TL_TEXT_LO, TL_TEXT_HI) || tl_overlaps(a, l, TL_LIB_LO, TL_LIB_HI) ||
           tl_overlaps(a, l, TL_RDATA_LO, TL_RDATA_HI) || tl_overlaps(a, l, TL_DOLBY_LO, TL_DOLBY_HI);
}
static void tl_codepoke(u8 *buf, s32 n, struct ws_sockaddr_in *from)
{
    u32 addr = *(u32 *)(buf + 5), len = *(u32 *)(buf + 9), st = 0, i, cr0, fl;
    volatile u8 *p = (volatile u8 *)addr;
    if (!tl_rep) tl_rep = EXALLOC(9 + 1024 + 16);
    if (!tl_rep) return;
    if (!len || len > 51u || len > (u32)n - 13u) st = 3;
    else if (addr < TL_CODE_LO || addr >= TL_CODE_HI || len > TL_CODE_HI - addr) st = 1;   /* the end is computed without u32 overflow */
    else if (!tl_readable(addr, len)) st = 2;
    if (!st) {
        __asm__ volatile("pushfl; popl %0; cli; movl %%cr0, %1" : "=r"(fl), "=r"(cr0) :: "memory");
        __asm__ volatile("movl %0, %%cr0" :: "r"(cr0 & ~0x10000u) : "memory");
        for (i = 0; i < len; i++) p[i] = buf[13 + i];
        __asm__ volatile("movl %0, %%cr0; pushl %1; popfl" :: "r"(cr0), "r"(fl) : "memory", "cc");
        for (i = 0; i < len; i++) { tl_rep[10 + i] = p[i]; if (p[i] != buf[13 + i]) st = 4; }
    }
    *(u32 *)tl_rep = TL_MAGIC; tl_rep[4] = 'k'; *(u32 *)(tl_rep + 5) = addr; tl_rep[9] = (u8)st;
    tl_send(tl_rep, 10u + ((st == 0 || st == 4) ? len : 0u), from);
}
static u32 tl_txfree(void)                /* #527: a free TX slot exists (a plain read: slots are freed by the TX completion) */
{
    u32 i; if (!tl_tx) return 1;
    for (i = 0; i < TL_TXN; i++) if (!tl_tx[i * TL_TXSZ]) return 1;
    return 0;
}
/* #527: while an upload or a 'G' read is open the link is the bottleneck (XNet's 16 KB receive buffer holds <= 14 chunks of 1034 B), so one call
 * drains up to 32 datagrams (else 8: game-thread time per frame). In a transfer a datagram is left in the socket when no TX slot is free
 * (its reply would be dropped: telem_tx_drop); it is read next call. */
static void tl_poll(void)
{
    u8 sbuf[64], *buf = tl_rx ? tl_rx : sbuf; s32 bufn = tl_rx ? TL_RXN : (s32)sizeof sbuf;
    struct ws_sockaddr_in from; s32 fl = sizeof from, n, guard = tl_xfer_open() ? 32 : 8, xfer = guard > 8;
    if (tl_sock == -1) return;
    while (guard--) {
        if (xfer && guard < 31 && !tl_txfree()) break;   /* the first read of a call always happens: a stuck slot must not starve the commands */
        fl = sizeof from;
        n = ws_recvfrom(tl_sock, buf, bufn, 0, &from, &fl);
        if (n < 0) { u32 e = ws_lasterr() & 0xFFFFu; if (e != 10035u) telem_stat[2] = 0x60000u | e; break; }   /* step 6 = recvfrom (10035 = would block: normal) */
        telem_rx++;
        if (n < 5) break;
        if (*(u32 *)buf != TL_MAGIC) continue;
        {   u32 *rl = telem_rxlog[telem_rxlog_i++ & 7u], i;                 /* the last 8 datagrams (epeek-able) */
            rl[0] = telem_presents; rl[1] = buf[4] | (u32)buf[5] << 8 | (u32)n << 16;
            for (i = 0; i < 8u; i++) ((u8 *)(rl + 2))[i] = (s32)(5 + i) < n ? buf[5 + i] : 0;
            tl_at(TW_RX | buf[4]);
        }
        if (!tl_client.family || tl_client.addr != from.addr || tl_client.port != from.port) {
            tl_client = from; telem_stat[1] = from.addr;
            tl_event(3, 0, 0, from.addr, from.port, "client");
        }
        from.addr = 0xFFFFFFFFu;                  /* XNet has no ARP: only broadcast frames can be sent */
        from.port = (u16)((TL_PORT >> 8) | (TL_PORT << 8));   /* to the PC's fixed receive port (its hello comes from another socket) */
        tl_client_age = 0; tl_client_ticks = 0; tl_client_seen_this_capture = 1; tl_vp_age = 0;
        if (buf[4] == 'H' && n >= 9 && *(u32 *)(buf + 5)) telem_my_ip = *(u32 *)(buf + 5);   /* hello carries our IP */
        if (buf[4] == 'H') tl_pong(&from);       /* answer every hello (1/s), so the PC hears us at once */
        if (buf[4] == 'C' && n >= 12) {
            u8 cmd = buf[5]; u32 val = *(u32 *)(buf + 8);
            if (cmd == 1 && tl_src.slow_pm) { if (val < 1000u) val = 1000u; if (val > 4000u) val = 4000u; *tl_src.slow_pm = val; tl_event(4, 0, 0, val, 0, "slow"); }
            else if (cmd == 2 && val < 4u && tl_src.ab[val]) { *tl_src.ab[val] ^= 1; tl_event(5, (u8)val, *tl_src.ab[val], 0, 0, "ab toggle"); }
            else if (cmd == 3) telem_on = val ? 1 : 0;
            else if (cmd == 10 && tl_src.slow_mode) { *tl_src.slow_mode = val & 7u; tl_event(4, 1, 0, val, 0, "slow mode"); }   /* bit 2 region points */
            else if (cmd == 11 && tl_src.memcyc) { *tl_src.memcyc = val > 2000u ? 2000u : val; tl_event(4, 2, 0, val, 0, "mem cycles"); }
            else if (cmd == 12) telem_norumble = val ? 1 : 0;
            else if (cmd == 13) { telem_vp.mask = (u8)(val & 15u); telem_vp.excl = (u8)(val >> 4 & 15u); }   /* val 1 = port 0 (as before) */
            else if (cmd == 14) telem_apply_req = 1;
            else if (cmd == 15) telem_autorecover = val ? 1 : 0;
            else if (cmd == 16 && val == 0xC0FFEEu) tl_crash_test = 1;
            else if (cmd == 18 && (val == 0x474E4148u || val == 0x32474E48u)) telem_hang_req = val == 0x474E4148u ? 1 : 2;   /* 'HANG' (deliberate game-thread hang, next Present); 'HNG2' (#184): the same at IRQL 2 (DISPATCH), interrupts on */
            else if (cmd == 19 && val < 3u) dk_req = val + 1u;   /* #258: slow-disk simulation mode 0 off / 1 stock / 2 measure (next Present) */
            else if (cmd == 17) telem_mbench_va = val;        /* governor read benchmark (telem_net_tick runs it) */   /* deliberate access violation (tests the relaunch) */
            else if (cmd == 8) telem_rec_on = val ? 1 : 0;     /* record on / off */
            else if (cmd == 9) { telem_play_file[0] = 0; telem_play_on = val ? 1 : 0; }   /* play last recording / stop */
            else if (cmd == 5) telem_reboot_req = 1;   /* reboot: the mod turns it into a cold reset -> dashboard */
            else if (cmd == 6) telem_shot_req = 1;     /* screenshot (D:\\screenshots, as BACK+BLACK) */
            else if (cmd == 4 && (val & 0xFFu) < 4u && tl_src.ab[val & 0xFFu]) { *tl_src.ab[val & 0xFFu] = (val >> 8) & 1u; tl_event(5, (u8)(val & 0xFFu), (u8)((val >> 8) & 1u), 0, 0, "ab set"); }
        } else if (buf[4] == 'P') {
            tl_pong(&from);
        } else if (buf[4] == 'U' && n >= 6) {
            tl_upload(buf, n, &from);
        } else if (buf[4] == 'L' && n >= 6) {    /* load a map ('levels\\a10\\a10'): asm calls Halo's map_name (0xBBDC0) */
            u32 i; for (i = 0; i < 63u && (s32)(5 + i) < n && buf[5 + i]; i++) telem_map_req[i] = (char)buf[5 + i];
            telem_map_req[i] = 0; if (i) telem_map_go = 1;
        } else if (buf[4] == 'Y' && n >= 6) {    /* play D:\\<file> */
            u32 i; for (i = 0; i < 47u && (s32)(5 + i) < n && buf[5 + i]; i++) telem_play_file[i] = (char)buf[5 + i];
            telem_play_file[i] = 0; telem_play_req = 1;
        } else if ((buf[4] == 'O' || buf[4] == 'Q') && n >= 8) {   /* port I/O: 'O' u16 port u8 size u32 val / 'Q' u16 port u8 size */
            u16 port = *(u16 *)(buf + 5); u8 sz = buf[7]; u32 v = n >= 12 ? *(u32 *)(buf + 8) : 0; u8 rep[16];
            if (buf[4] == 'O') {
                if (sz == 1) __asm__ volatile ("outb %b0, %w1" :: "a"(v), "Nd"(port));
                else if (sz == 2) __asm__ volatile ("outw %w0, %w1" :: "a"(v), "Nd"(port));
                else __asm__ volatile ("outl %0, %w1" :: "a"(v), "Nd"(port));
            }
            if (sz == 1) { u8 r; __asm__ volatile ("inb %w1, %b0" : "=a"(r) : "Nd"(port)); v = r; }
            else if (sz == 2) { u16 r; __asm__ volatile ("inw %w1, %w0" : "=a"(r) : "Nd"(port)); v = r; }
            else __asm__ volatile ("inl %w1, %0" : "=a"(v) : "Nd"(port));
            *(u32 *)rep = TL_MAGIC; rep[4] = 'q'; *(u16 *)(rep + 5) = port; rep[7] = sz; *(u32 *)(rep + 8) = v;
            tl_send(rep, 12, &from);
        } else if (buf[4] == 'I' && n >= 25) {    /* 'I' gamepad[18] u16 reads: input from the PC (menus, tests) */
            tl_copy(telem_vp.inj[0].pad, buf + 5, 18); telem_vp.inj[0].n = *(u16 *)(buf + 23);   /* port 0 (other ports use the mailbox) */
        } else if (buf[4] == 'Z' && n >= 6) {    /* 'Z' path -> 'z' u32 status + "name\tsize\tattr\n"... (<= 1000 bytes) */
            if (!tl_rep) tl_rep = EXALLOC(9 + 1024 + 16);
            if (tl_rep) tl_dir(buf, n, &from);
        } else if (buf[4] == 'D' && n >= 6) {    /* 'D' name -> 'd' u32 status, u32 NTSTATUS: delete D:\<name> (#517; tl_rm keeps the boot files) */
            if (!tl_rep) tl_rep = EXALLOC(9 + 1024 + 16);
            if (tl_rep) tl_rm(buf, n, &from);
        } else if (buf[4] == 'G' && n >= 10) {
            if (!tl_rep) tl_rep = EXALLOC(9 + 1024 + 16);
            tl_get(buf, n);
        } else if (buf[4] == 'F' && n >= 7) {    /* 'F' mode name: scene <-> core slot copy -> 'f' */
            tl_scene(buf, n, &from);
        } else if (buf[4] == 'X' && n >= 6) {    /* launch D:\<name> (kexec: LaunchDataPage + quick reboot) */
            char nm[48]; u32 i; for (i = 0; i < 47u && (s32)(5 + i) < n && buf[5 + i]; i++) nm[i] = (char)buf[5 + i];
            nm[i] = 0; if (i) tl_launch_prep(nm);
        } else if (buf[4] == 'K' && n >= 13) {   /* code poke: write game code with CR0.WP cleared -> 'k' */
            tl_codepoke(buf, n, &from);
        } else if ((buf[4] == 'M' || buf[4] == 'W') && n >= 13) {
            /* peek / poke (debug build): 'M' u32 addr, u32 len -> 'm' u32 addr + bytes (<= 1024);
             * 'W' u32 addr, u32 len, bytes (<= 51: the receive buffer is 64 bytes) -> 'w' u32 addr + bytes
             * read back. The PC takes addresses from the build's .map; a bad address faults the console.
             * 'W' is a plain store, so a 'W' into the read-only code or data (tl_ro) would fault in the tl_copy below (hardware 11-23: a poke at
             * 0x71D00 raised C0000005, write, EIP in this loop). Such a 'W' is refused with the empty reply, nothing written;
             * game code goes through 'K' (tl_codepoke). */
            u32 addr = *(u32 *)(buf + 5), len = *(u32 *)(buf + 9);
            u32 wl = len > (u32)n - 13u ? (u32)n - 13u : len;   /* the bytes a 'W' would store */
            u32 ro = buf[4] == 'W' && tl_ro(addr, wl);
            if (!tl_rep) tl_rep = EXALLOC(9 + 1024 + 16);
            if (!ro && addr >= 0x10000u && tl_rep && tl_readable(addr, len > 1024u ? 1024u : len)) {
                if (buf[4] == 'W') { if (len > (u32)n - 13u) len = (u32)n - 13u; tl_copy((void *)addr, buf + 13, len); }
                if (len > 1024u) len = 1024u;
                *(u32 *)tl_rep = TL_MAGIC; tl_rep[4] = buf[4] == 'W' ? 'w' : 'm'; *(u32 *)(tl_rep + 5) = addr; tl_copy(tl_rep + 9, (void *)addr, len);
                tl_send(tl_rep, 9 + len, &from);
            } else if (tl_rep) {                      /* unreadable: an empty reply (the PC zero-fills) */
                *(u32 *)tl_rep = TL_MAGIC; tl_rep[4] = buf[4] == 'W' ? 'w' : 'm'; *(u32 *)(tl_rep + 5) = addr; tl_send(tl_rep, 9, &from);
            }
        }
        tl_at(TW_POLL);
    }
    tl_up_ackflush();
}


/* ---- kernel calls (exports by ordinal from xboxkrnl's PE export table at 0x80010000) ---- */
#define KS WS_STDCALL
/* peek / poke / epeek check every page with MmIsAddressValid (ordinal 174) first - Hardware: a peek of
 * unmapped 0x80049000 faulted the console (exception in tl_poll, game hung) */
typedef u8 (KS *k_valid_t)(void *);
static u32 tl_readable(u32 addr, u32 len)
{
    k_valid_t v = (k_valid_t)kx_export(174); u32 p;
    u32 last;
    if (!len) return 1;
    last = addr + len - 1u;
    if (last < addr) return 0;                             /* the range wraps around 32 bits: not readable */
    for (p = addr & ~0xFFFu; ; p += 0x1000u) {             /* up to the page of the LAST byte, without the page step wrapping at the top of the address space */
        if (!v((void *)p)) return 0;
        if (p >= (last & ~0xFFFu)) break;
    }
    return 1;
}
struct tl_astr { u16 len, max; char *buf; };
struct tl_oattr { void *root; struct tl_astr *name; u32 attr; };
struct tl_iosb { u32 status, info; };
typedef s32 (KS *k_create_t)(void **, u32, struct tl_oattr *, struct tl_iosb *, void *, u32, u32, u32, u32);
typedef s32 (KS *k_write_t)(void *, void *, void *, void *, struct tl_iosb *, const void *, u32, void *);
typedef s32 (KS *k_close_t)(void *);

static u32 tl_crc_upd(u32 c, const u8 *p, u32 n)          /* CRC-32 (zlib), c starts at 0 */
{
    c = ~c;
    while (n--) { u32 k; c ^= *p++; for (k = 0; k < 8; k++) c = (c >> 1) ^ (0xEDB88320u & (0u - (c & 1u))); }
    return ~c;
}

/* ---- upload a file into the game folder (PC 'U' packets, sequential, acked; see xbox_agent.py) ----
 *   'U' 'O' u32 size u32 crc32 name\0   open \??\D:\<name> (overwrite)       -> 'u' 'O' status, 0
 *   'U' 'D' u32 offset data[<=1024]       data at offset (must be the next one) -> 'u' 'D' status, next offset
 *   'U' 'C'                               flush, close, check size + CRC       -> 'u' 'C' status, crc
 * status 0 ok, 1 open failed (value = NTSTATUS), 2 out of order (value = next expected), 3 CRC, 4 size,
 * 5 no transfer, 6 write failed, 7 bad name, 8 no memory. Data is staged in a 64 KB heap buffer. */
#define TL_UPBUF 0x10000u
static struct { void *h; u32 size, crc_want, crc, got, nbuf, err; u8 *buf; } tl_up;
u32 telem_up_got, telem_up_size;          /* overlay / pong */
static u32 tl_up_flush(void)
{
    struct tl_iosb io; s32 r;
    if (!tl_up.nbuf) return 0;
    r = ((k_write_t)kx_export(236))(tl_up.h, 0, 0, 0, &io, tl_up.buf, tl_up.nbuf, 0);
    tl_up.nbuf = 0;
    return r < 0 ? (u32)r : 0;
}
/* #527: 'D' acks are coalesced: the PC takes the highest ack (xbox_agent.py upload), so one reply per tl_poll carries the latest status + offset. Any other op sends the pending ack
 * first, so a late 'D' ack can never follow the next transfer's open reply. An old PC (one chunk, wait for its ack) still works: it gets its ack at the end of the same poll. */
static u32 tl_up_pend, tl_up_pst, tl_up_pval;
static void tl_up_send(u8 op, u32 st, u32 val)
{
    u8 rep[16]; *(u32 *)rep = TL_MAGIC; rep[4] = 'u'; rep[5] = op; rep[6] = rep[7] = 0;
    *(u32 *)(rep + 8) = st; *(u32 *)(rep + 12) = val;
    tl_send(rep, sizeof rep, 0);
}
static void tl_up_ackflush(void)
{
    if (tl_up_pend) { tl_up_pend = 0; tl_up_send('D', tl_up_pst, tl_up_pval); }
}
static void tl_up_reply(struct ws_sockaddr_in *to, u8 op, u32 st, u32 val)
{
    (void)to;
    if (op == 'D') { tl_up_pend = 1; tl_up_pst = st; tl_up_pval = val; return; }
    tl_up_ackflush(); tl_up_send(op, st, val);
}
static void tl_upload(u8 *buf, s32 n, struct ws_sockaddr_in *to)
{
    u8 op = buf[5];
    if (op == 'O' && n >= 15) {
        char path[80] = "\\??\\D:\\"; u32 i, k = 7; struct tl_astr nm; struct tl_oattr oa; struct tl_iosb io; s32 r;
        if (tl_up.h) { tl_up_flush(); ((k_close_t)kx_export(187))(tl_up.h); tl_up.h = 0; }
        for (i = 0; (s32)(14 + i) < n && buf[14 + i] && i < 47u; i++) {
            char c = (char)buf[14 + i];
            if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_' || c == '.' || c == '-')) { tl_up_reply(to, op, 7, 0); return; }
            path[k++] = c;
        }
        path[k] = 0;
        if (!i) { tl_up_reply(to, op, 7, 0); return; }
        if (!tl_up.buf) tl_up.buf = EXALLOC(TL_UPBUF);
        if (!tl_up.buf) { tl_up_reply(to, op, 8, 0); return; }
        nm.len = (u16)k; nm.max = (u16)(k + 1); nm.buf = path; oa.root = 0; oa.name = &nm; oa.attr = 0x40;
        r = ((k_create_t)kx_export(190))(&tl_up.h, 0x40100000u, &oa, &io, 0, 0x80, 0, 5 /* FILE_OVERWRITE_IF */, 0x60);
        if (r < 0) { tl_up.h = 0; tl_up_reply(to, op, 1, (u32)r); return; }
        tl_up.size = *(u32 *)(buf + 6); tl_up.crc_want = *(u32 *)(buf + 10); tl_up.crc = 0; tl_up.got = 0; tl_up.nbuf = 0; tl_up.err = 0;
        telem_up_size = tl_up.size; telem_up_got = 0;
        tl_up_reply(to, op, 0, 0);
    } else if (op == 'D' && n >= 10) {
        u32 off = *(u32 *)(buf + 6), len = (u32)n - 10u;
        if (!tl_up.h) { tl_up_reply(to, op, 5, 0); return; }
        if (off != tl_up.got) { tl_up_reply(to, op, 2, tl_up.got); return; }   /* duplicate / gap: PC resends from got */
        if (tl_up.nbuf + len > TL_UPBUF) { u32 e = tl_up_flush(); if (e) tl_up.err = e; }
        tl_copy(tl_up.buf + tl_up.nbuf, buf + 10, len); tl_up.nbuf += len;
        tl_up.crc = tl_crc_upd(tl_up.crc, buf + 10, len); tl_up.got += len; telem_up_got = tl_up.got;
        tl_up_reply(to, op, tl_up.err ? 6 : 0, tl_up.got);
    } else if (op == 'C') {
        u32 e, st;
        if (!tl_up.h) { tl_up_reply(to, op, 5, 0); return; }
        e = tl_up_flush(); ((k_close_t)kx_export(187))(tl_up.h); tl_up.h = 0;
        st = (e || tl_up.err) ? 6u : tl_up.got != tl_up.size ? 4u : tl_up.crc != tl_up.crc_want ? 3u : 0u;
        tl_up_reply(to, op, st, tl_up.crc);
    }
}

/* ---- kexec. XLaunchNewImage's recipe: LaunchDataPage (kernel variable, ordinal 164) = a persistent
 * contiguous page {u32 type 0xFFFFFFFF, u32 title 0, char path[520] "<dir of this xbe>;<name>", ...}, then
 * HalReturnToFirmware(2 = quick reboot): the kernel boots that xbe instead of the dashboard. The asm side
 * (telem_file_tick) restores HalReturnToFirmware's first bytes (the mod's cold-boot trap) and makes the call. */
static void tl_launch_prep(const char *name)
{
    u8 **ldp = (u8 **)kx_export(164), *p = fx_ldp(*ldp, 0, name);  /* LaunchDataPage; fsx.c builds "<dir of this xbe>;<name>" */
    if (p) { *ldp = p; telem_launch_req = 1; }
}


/* ---- INPUT RECORD / PLAYBACK (controller port 1) -------------------------------------------------
 * 62_telem.asm tl_xin wraps Halo's XInputGetState call (input_update 0xE3991) and hands the XINPUT_STATE of port 0 (every read) and of ports 1-3 (only while their mailbox slot is armed) here after the real read (port 0 = record / playback, every port = PC input, telem_input below).
 * Recording: one 24-byte sample per call {u32 game tick since start, u16 n-th call in
 * that tick, XINPUT_GAMEPAD (buttons u16, analog[8], thumbs 4 x s16)}; BACK is masked out (the hotkeys).
 * Stop -> D:\recNNNN.inp (64-byte header 'HREC' + samples) and kept in memory for playback. Playback replaces the
 * gamepad with the sample for (tick - start, n-th call in the tick), so it follows game time, not frame rate;
 * a live BACK (+ d-pad) passes through (the stats / screenshot hotkeys). Driven by symbol (telem_rec_on / telem_play_on), PC cmd 8 / 9
 * and PC 'Y' <file> (plays a file); no pad combo (/ 077). Game ticks: game time globals
 * [0x2F8CA0] + 0xC (HS game_time). */
#define TL_RECMAX 43690u                  /* 1 MB of samples: ~12 min at 60 fps */
struct tl_smp { u32 tick; u16 sub; u8 pad[18]; };
typedef char tl_sz_smp[sizeof(struct tl_smp) == 24 ? 1 : -1];
struct tl_rechdr { u32 magic, ver, n, smp_size, start_tick, tsc_per_us; char map[32]; u32 rsv[2]; };
typedef char tl_sz_rechdr[sizeof(struct tl_rechdr) == 64 ? 1 : -1];
static u8 tl_rec_was, tl_play_was, tl_play_abs;   /* abs ('Y' '@file'): start at the recording's own game tick */
static struct tl_smp *tl_recb, *tl_playb;   /* recording buffer; playback buffer (= tl_recb or a loaded file) */
static u32 tl_rec_start, tl_rec_last, tl_rec_sub, tl_play_start, tl_play_last, tl_play_sub, tl_play_cap;
static struct tl_rechdr tl_hdr;
typedef s32 (KS *k_read_t)(void *, void *, void *, void *, struct tl_iosb *, void *, u32, void *);
typedef s32 (KS *k_qinfo_t)(void *, struct tl_iosb *, void *, u32, u32);
static u32 tl_ticks(void) { u8 *g = *(u8 **)0x2F8CA0; return g ? *(u32 *)(g + 0xC) : 0; }
static s32 tl_fopen2(const char *name, void **h, u32 access, u32 disp, u32 opts);
static s32 tl_fopen(const char *name, void **h, u32 access, u32 disp) { return tl_fopen2(name, h, access, disp, 0x60); }
static s32 tl_fopen2(const char *name, void **h, u32 access, u32 disp, u32 opts)
{
    char path[128] = "\\??\\D:\\"; u32 k = 7, i; struct tl_astr nm; struct tl_oattr oa; struct tl_iosb io;
    if (name[0] == '\\') k = 0;                 /* an absolute NT path (read-only users: get / dir) */
    for (i = 0; name[i] && i < 110u; i++) path[k++] = name[i];
    path[k] = 0; nm.len = (u16)k; nm.max = (u16)(k + 1); nm.buf = path; oa.root = 0; oa.name = &nm; oa.attr = 0x40;
    return ((k_create_t)kx_export(190))(h, access, &oa, &io, 0, 0x80, 1, disp, opts);
}
static void tl_rec_save(void)
{
    void *h = 0; char nm[16] = "rec0000.inp"; u32 no; s32 r = -1; struct tl_iosb io;
    for (no = telem_rec_no + 1u; no < 10000u; no++) {
        nm[3] = (char)('0' + no / 1000); nm[4] = (char)('0' + no / 100 % 10); nm[5] = (char)('0' + no / 10 % 10); nm[6] = (char)('0' + no % 10);
        r = tl_fopen(nm, &h, 0x40100000u, 2 /* FILE_CREATE */);
        if (r != (s32)0xC0000035) break;                          /* name collision: next number */
    }
    if (r < 0) { telem_rec_err = (u32)r; return; }
    telem_rec_no = no;
    tl_zero(&tl_hdr, sizeof tl_hdr); tl_hdr.magic = 0x43455248u; tl_hdr.ver = 1; tl_hdr.n = telem_rec_n; tl_hdr.smp_size = 24;
    tl_hdr.start_tick = tl_rec_start; tl_hdr.tsc_per_us = tl_src.tsc_per_us ? *tl_src.tsc_per_us : 0;
    tl_copy(tl_hdr.map, (void *)0x2DE9E4, 31);
    ((k_write_t)kx_export(236))(h, 0, 0, 0, &io, &tl_hdr, 64, 0);
    if (telem_rec_n) ((k_write_t)kx_export(236))(h, 0, 0, 0, &io, tl_recb, telem_rec_n * 24u, 0);
    ((k_close_t)kx_export(187))(h);
    tl_event(8, 0, 0, no, telem_rec_n, "rec saved");
}
static void tl_play_load(void)
{
    void *h = 0; struct tl_iosb io; u32 n;
    tl_playb = tl_recb; telem_play_n = telem_rec_n;
    tl_play_abs = 0;
    if (!telem_play_file[0]) return;
    if (telem_play_file[0] == '@') { u32 i = 0; tl_play_abs = 1; do { telem_play_file[i] = telem_play_file[i + 1]; } while (telem_play_file[i++]); }
    if (tl_fopen(telem_play_file, &h, 0x80100000u, 1 /* FILE_OPEN */) < 0) { telem_play_n = 0; return; }
    tl_zero(&tl_hdr, 64); ((k_read_t)kx_export(219))(h, 0, 0, 0, &io, &tl_hdr, 64, 0);
    n = tl_hdr.magic == 0x43455248u && tl_hdr.smp_size == 24u ? tl_hdr.n : 0u; if (n > TL_RECMAX) n = TL_RECMAX;
    { static struct tl_smp *buf; if (!buf) buf = EXALLOC(TL_RECMAX * 24u); tl_playb = buf; }
    if (!tl_playb) n = 0;
    if (n) ((k_read_t)kx_export(219))(h, 0, 0, 0, &io, tl_playb, n * 24u, 0);
    ((k_close_t)kx_export(187))(h);
    telem_play_n = n;
}
static void tl_recplay_update(u32 tick)
{
    if (telem_rec_on != tl_rec_was) {
        tl_rec_was = telem_rec_on;
        if (telem_rec_on) {
            if (!tl_recb) tl_recb = EXALLOC(TL_RECMAX * 24u);
            if (!tl_recb) { telem_rec_on = tl_rec_was = 0; telem_rec_err = 8; }
            else { telem_rec_n = 0; tl_rec_start = tick; tl_rec_last = 0xFFFFFFFFu; tl_event(8, 1, 0, tick, 0, "rec on"); }
        } else tl_rec_save();
    }
    if (telem_play_req) { telem_play_req = 0; telem_play_on = 1; tl_play_was = 0; }
    if (telem_play_on != tl_play_was) {
        tl_play_was = telem_play_on;
        if (telem_play_on) {
            if (telem_rec_on) { telem_rec_on = tl_rec_was = 0; tl_rec_save(); }   /* play stops a recording */
            tl_play_load();
            if (!tl_playb || !telem_play_n) { telem_play_on = tl_play_was = 0; }
            else { telem_play_idx = 0; tl_play_start = tl_play_abs ? tl_hdr.start_tick : tick; tl_play_last = 0xFFFFFFFFu; tl_event(9, 1, 0, tick, telem_play_n, "play on"); }
        } else tl_event(9, 0, 0, telem_play_idx, telem_play_n, "play off");
        telem_play_file[0] = 0;
    }
}
static void tl_input0(u8 *st)
{
    u32 tick = tl_ticks(); u16 live = *(u16 *)(st + 4);
    tl_recplay_update(tick);
    if (telem_rec_on && tl_recb) {
        struct tl_smp *m;
        if (telem_rec_n >= TL_RECMAX) { telem_rec_on = 0; return; }
        tl_rec_sub = (tick == tl_rec_last) ? tl_rec_sub + 1u : 0u; tl_rec_last = tick;
        m = &tl_recb[telem_rec_n++]; m->tick = tick - tl_rec_start; m->sub = (u16)tl_rec_sub;
        tl_copy(m->pad, st + 4, 18); *(u16 *)m->pad &= (u16)~0x20u;
    }
    if (telem_play_on && tl_playb && (s32)(tick - tl_play_start) >= 0) {   /* abs mode: live input until the start tick */
        u32 rel = tick - tl_play_start, i = telem_play_idx, j;
        tl_play_sub = (tick == tl_play_last) ? tl_play_sub + 1u : 0u; tl_play_last = tick;
        while (i < telem_play_n && tl_playb[i].tick < rel) i++;
        if (i >= telem_play_n) { telem_play_on = 0; telem_play_idx = i; return; }
        telem_play_idx = i;
        if (tl_playb[i].tick > rel) j = i ? i - 1u : 0u;           /* no sample this tick: hold the previous one */
        else { j = i; while (j + 1u < telem_play_n && tl_playb[j + 1u].tick == rel && tl_playb[j].sub < tl_play_sub) j++; }
        tl_copy(st + 4, tl_playb[j].pad, 18);
        if (live & 0x20u) *(u16 *)(st + 4) |= (u16)(live & 0x2Fu);   /* live BACK + d-pad: the hotkeys */
        (*(u32 *)st)++;                                           /* packet number: 'changed' */
    }
}
/* tl_xin (62_telem.asm): port 0 on every read, ports 1-3 only with a mailbox press in flight. The PC's input wins over the
 * real or fake pad for the n reads of a press; after that the pad is as it was (neutral for a fake). */
void telem_input(u8 *st, u32 port)
{ DEV_SCOPE();
    struct tl_vp_inj *j = &telem_vp.inj[port & 3u];
    if (port == 0) tl_input0(st);
    if (j->n) { j->n--; tl_copy(st + 4, j->pad, 18); (*(u32 *)st)++; }
}

/* PC 'G' <u32 offset> <name>: read up to 1024 bytes of D:\<name> -> 'g' u32 offset, u32 size, s32 status, data */
typedef s32 (KS *k_qdir_t)(void *, void *, void *, void *, struct tl_iosb *, void *, u32, u32, void *, u32);
static void tl_dir(u8 *buf, s32 n, struct ws_sockaddr_in *to)
{   /* #517: 'Z' path\0 [u32 skip]: the entries from number `skip` on, whole entries only (a cut entry would break the paging). status 0 = more may follow (the reply was full), 0x80000006 = the end */
    char nm[112]; u32 i, k = 9, first = 1, idx = 0, skip = 0, full = 0; void *h = 0; s32 r; struct tl_iosb io; u8 *rep = tl_rep;
    static u8 dbuf[1024];
    for (i = 0; i < 110u && (s32)(5 + i) < n && buf[5 + i]; i++) nm[i] = (char)buf[5 + i];
    nm[i] = 0;
    if ((s32)(5 + i + 5) <= n) skip = *(u32 *)(buf + 6 + i);
    r = tl_fopen2(nm, &h, 0x00100001u, 1, 0x21);              /* FILE_LIST_DIRECTORY | SYNCHRONIZE, open, directory + sync */
    while (r >= 0 && !full) {
        u8 *e = dbuf; u32 nl;
        r = ((k_qdir_t)kx_export(207))(h, 0, 0, 0, &io, dbuf, sizeof dbuf, 1, 0, first);   /* FileDirectoryInformation */
        first = 0;
        if (r < 0) break;
        for (;;) {
            nl = *(u32 *)(e + 60);
            if (idx >= skip) {
                u32 sz, at, d, m = 0; char t[12];
                if (k + nl + 16u > 1020u) { full = 1; break; }       /* this one does not fit whole: the PC asks again from here */
                for (i = 0; i < nl; i++) rep[k++] = e[64 + i];
                sz = *(u32 *)(e + 40); at = *(u32 *)(e + 56);
                rep[k++] = '\t';
                d = sz; do { t[m++] = (char)('0' + d % 10u); d /= 10u; } while (d && m < 11u); while (m) rep[k++] = (u8)t[--m];
                rep[k++] = '\t'; rep[k++] = (at & 0x10u) ? 'd' : 'f'; rep[k++] = '\n';
            }
            idx++;
            if (!*(u32 *)e) break;
            e += *(u32 *)e;
        }
    }
    if (h) ((k_close_t)kx_export(187))(h);
    *(u32 *)rep = TL_MAGIC; rep[4] = 'z'; *(u32 *)(rep + 5) = (u32)r;
    tl_send(rep, k, to);
}
static void *tl_gh; static char tl_gcur[112]; static u32 tl_gsize;   /* file scope: the scene copy closes the handle */
static u32 tl_xfer_open(void) { return tl_up.h || tl_gh; }
static void tl_get(u8 *buf, s32 n)
{
    u8 *rep = tl_rep; char nm[112]; u32 i, off = *(u32 *)(buf + 5); struct tl_iosb io; s32 r = 0; u32 got = 0;
    if (!rep) return;
    for (i = 0; i < 110u && (s32)(9 + i) < n && buf[9 + i]; i++) nm[i] = (char)buf[9 + i];
    nm[i] = 0;
    for (i = 0; nm[i] == tl_gcur[i] && nm[i]; i++) ;
    if (!tl_gh || nm[i] != tl_gcur[i]) {
        u32 info[6];
        if (tl_gh) { ((k_close_t)kx_export(187))(tl_gh); tl_gh = 0; }
        r = tl_fopen(nm, &tl_gh, 0x80100000u, 1);
        if (r < 0) tl_gh = 0;
        else { tl_zero(info, sizeof info); tl_gsize = ((k_qinfo_t)kx_export(211))(tl_gh, &io, info, sizeof info, 5) >= 0 && info[2] ? info[2] : 0xFFFFFFFFu; tl_copy(tl_gcur, nm, 112); }
        /* Hardware: the size query came back 0 -> size 0xFFFFFFFF = unknown: the PC reads until a short chunk */
    }
    if (tl_gh) {
        u32 lo[2]; lo[0] = off; lo[1] = 0;
        if (off < tl_gsize) { u32 want = tl_gsize - off > 1024u ? 1024u : tl_gsize - off; io.info = 0;
            r = ((k_read_t)kx_export(219))(tl_gh, 0, 0, 0, &io, rep + 17, want, lo); got = r < 0 ? 0 : io.info;
            if (r == (s32)0xC0000011) r = 0; }                   /* end of file: 0 bytes, not an error */
    }
    *(u32 *)rep = TL_MAGIC; rep[4] = 'g'; *(u32 *)(rep + 5) = off; *(u32 *)(rep + 9) = tl_gh ? tl_gsize : 0; *(u32 *)(rep + 13) = (u32)r;
    if (tl_gh && got < 1024u) { ((k_close_t)kx_export(187))(tl_gh); tl_gh = 0; tl_gcur[0] = 0; }   /* the last chunk (short / EOF / error): do not hold the file share-read (it blocks Halo's own core_save write-open); a resend reopens */
    tl_send(rep, 17 + got, 0);
}

/* ---- DEV SCENES. PC 'F' <mode> <name>\0 copies between the console's ONE core slot (d:\core\core.bin) and a
 * scene fixture D:\scene_<name>.bin (name [A-Za-z0-9_-]{1,32}); tools/hw.py scene-load / scene-save drive it.
 *   mode 'L' (load): scene -> core slot (hw.py then pokes core_load)      mode 'S' (save): core slot -> scene
 * Reply 'f' (16 B): mode, via, pad, u32 status, u32 value. status 0 ok (value = bytes), 1 bad request, 2 busy (a core
 * request byte pending), 3 source open failed (value = NTSTATUS), 4 source is not exactly
 * TL_CORE_SIZE bytes (value = bytes seen), 5 temp create failed, 6 read / write / flush failed, 7 rename failed,
 * 8 no memory. (An upload left open by a dead PC is closed first: the agent does one command at a time.)
 * Safe by construction: the source is copied into a TEMP file next to the destination, the bytes are
 * COUNTED (the size query is not trusted, Hardware: ), flushed, and only then renamed over the destination
 * (ReplaceIfExists). The destination is therefore the old file or the complete new one. If the kernel refuses the
 * replace with a NAME COLLISION (0xC0000035, only that), once: delete the destination and rename without replace (via = 1); if that rename fails too (status 7)
 * the temp file is KEPT (the only complete copy); any other rename error is status 7 with the destination untouched, and in every other failure the temp is deleted and the destination was
 * never touched. Runs on the game thread (tl_poll is called from Present) like Halo's own core_save / core_load,
 * so the two cannot overlap; the frame stalls for the 3.4 MB copy (dev builds only). */
#define TL_CORE_SIZE 0x345000u
typedef s32 (KS *k_setinfo_t)(void *, struct tl_iosb *, void *, u32, u32);
typedef s32 (KS *k_flush_t)(void *, struct tl_iosb *);
static s32 tl_rename(void *h, const char *to, u32 replace)
{
    struct tl_iosb io; char p[64]; u32 k = 0;
    struct { u32 repl; void *root; struct tl_astr name; } ri;       /* Xbox FILE_RENAME_INFORMATION {BOOLEAN, HANDLE, OBJECT_STRING EMBEDDED} = 16 B (nxdk xboxkrnl.h); layout UNVERIFIED on HW */
    while (to[k] && k < 62u) { p[k] = to[k]; k++; }
    p[k] = 0; ri.name.len = (u16)k; ri.name.max = (u16)(k + 1); ri.name.buf = p;
    ri.repl = replace; ri.root = 0;
    return ((k_setinfo_t)kx_export(226))(h, &io, &ri, 16, 10);  /* NtSetInformationFile, FileRenameInformation */
}
static void tl_unlink(void *h) { struct tl_iosb io; u32 del = 1; ((k_setinfo_t)kx_export(226))(h, &io, &del, 1, 13); }   /* FileDispositionInformation: delete on close */
/* #517: 'D' name\0 -> 'd' u32 st, u32 NTSTATUS. Deletes the FILE D:\<name> (delete on close): a bare name only, never the boot chain, config or the game's own files or folders (the PC checks the same list: tools/hw.py
 * FTP_KEEP_*). st 0 ok, 1 bad name, 2 kept, 3 open failed (not there / a directory / in use), 4 delete refused. A file tl_get holds open is closed first. */
static void tl_rm(u8 *buf, s32 n, struct ws_sockaddr_in *to)
{
    static const char *const keep[] = { "dev.xbe", "good.xbe", "test.xbe", "halo_hd.ini", "h720boot.flg", "crash.log", "fanart.jpg", "icon.png", "maps", "bink", "xdemos", "_resources", 0 };
    char nm[48], lc[48]; u32 i, j, st = 0; s32 r = 0; void *h = 0; u8 *rep = tl_rep; struct tl_iosb io;
    for (i = 0; i < 46u && (s32)(5 + i) < n && buf[5 + i]; i++) {
        char c = (char)buf[5 + i];
        if (c < 0x20 || c > 0x7e || c == '/' || c == '\\' || c == ':' || c == '*' || c == '?' || c == '"' || c == '<' || c == '>' || c == '|') st = 1;
        nm[i] = c; lc[i] = (c >= 'A' && c <= 'Z') ? (char)(c + 32) : c;
    }
    nm[i] = 0; lc[i] = 0;
    if (!i || nm[0] == '.' || ((s32)(5 + i) < n && buf[5 + i])) st = 1;          /* empty, a leading dot, or longer than 45 */
    if (i && (nm[i - 1] == '.' || nm[i - 1] == ' ')) st = 1;                       /* a trailing dot or space: the file system may fold "dev.xbe." onto "dev.xbe" */
    { u32 e = i; while (e && (lc[e - 1] == '.' || lc[e - 1] == ' ')) e--; lc[e] = 0; }   /* the keep list compares without them anyway */
    if (!st) {
        static const char dflt[] = "default";
        for (j = 0; j < 7u && lc[j] == dflt[j]; j++) ;
        if (j == 7u) st = 2;                                                       /* default.xbe, default.tbn and anything else starting with "default" */
        for (j = 0; !st && keep[j]; j++) { const char *q = keep[j]; for (i = 0; lc[i] && lc[i] == q[i]; i++) ; if (!lc[i] && !q[i]) st = 2; }
    }
    if (!st) {
        if (tl_gh) { ((k_close_t)kx_export(187))(tl_gh); tl_gh = 0; tl_gcur[0] = 0; }
        r = tl_fopen(nm, &h, 0x00110000u, 1);                                      /* DELETE | SYNCHRONIZE, open existing, non-directory file */
        if (r < 0) st = 3;
        else { u32 del = 1; r = ((k_setinfo_t)kx_export(226))(h, &io, &del, 1, 13); if (r < 0) st = 4; ((k_close_t)kx_export(187))(h); }
    }
    *(u32 *)rep = TL_MAGIC; rep[4] = 'd'; *(u32 *)(rep + 5) = st; *(u32 *)(rep + 9) = (u32)r;
    tl_send(rep, 13, to);
}
/* rename the open file h over dst (replace). If the kernel refuses the replace with a NAME COLLISION (0xC0000035, only that): delete
 * the destination and rename without replace (*via = 1). The status (of the retry when there was one). */
static s32 tl_rename_over(void *h, const char *dst, u32 *via)
{
    void *hx = 0; s32 r = tl_rename(h, dst, 1);
    if (r == (s32)0xC0000035 && tl_fopen(dst, &hx, 0x00110000u, 1) >= 0) {   /* any other error leaves the destination alone */
        tl_unlink(hx); ((k_close_t)kx_export(187))(hx); *via = 1;
        r = tl_rename(h, dst, 0);
    }
    return r;
}
static u32 tl_scene_copy(const char *src, const char *tmp, const char *dst, u32 mkdir, u32 *val, u32 *via)
{
    void *hs = 0, *hd = 0, *hx = 0; struct tl_iosb io; s32 r; u32 total = 0, st = 0, keep = 0, n; u8 *b = tl_up.buf;
    *val = 0; *via = 0;
    r = tl_fopen(src, &hs, 0x80100000u, 1 /* FILE_OPEN */);
    if (r < 0) { *val = (u32)r; return 3; }
    if (mkdir && tl_fopen2("\\??\\D:\\core", &hx, 0x00100001u, 3 /* FILE_OPEN_IF */, 0x21 /* directory + sync */) >= 0) ((k_close_t)kx_export(187))(hx);
    hx = 0;
    r = tl_fopen(tmp, &hd, 0x40110000u, 5 /* FILE_OVERWRITE_IF; write + DELETE for rename / cleanup */);
    if (r < 0) { ((k_close_t)kx_export(187))(hs); *val = (u32)r; return 5; }
    for (;;) {
        io.status = 0; io.info = 0;
        r = ((k_read_t)kx_export(219))(hs, 0, 0, 0, &io, b, TL_UPBUF, 0);
        if (r == (s32)0xC0000011 || (r >= 0 && !io.info)) break;   /* end of file */
        if (r < 0) { st = 6; *val = (u32)r; break; }
        n = io.info; total += n;
        if (total > TL_CORE_SIZE) break;                            /* too long: no need to copy on */
        r = ((k_write_t)kx_export(236))(hd, 0, 0, 0, &io, b, n, 0);
        if (r < 0) { st = 6; *val = (u32)r; break; }
    }
    if (!st && total != TL_CORE_SIZE) { st = 4; *val = total; }
    if (!st) { r = ((k_flush_t)kx_export(198))(hd, &io); if (r < 0) { st = 6; *val = (u32)r; } }
    if (!st) { r = tl_rename_over(hd, dst, via); if (r < 0) { st = 7; *val = (u32)r; keep = *via; } }
    if (st && !keep) tl_unlink(hd);
    ((k_close_t)kx_export(187))(hd); ((k_close_t)kx_export(187))(hs);
    if (!st) *val = total;
    return st;
}
static void tl_scene(u8 *buf, s32 n, struct ws_sockaddr_in *to)
{
    char nm[33], sc[64], src[64], tmp[64], dst[64]; u32 i, st, val = 0, via = 0, mode = buf[5]; u8 rep[16];
    st = (mode == 'L' || mode == 'S' || mode == 'G') ? 0u : 1u;
    for (i = 0; (s32)(6 + i) < n && buf[6 + i]; i++) {
        char c = (char)buf[6 + i];
        if (i >= 32u || !((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_' || c == '-' || (c == '.' && mode == 'G'))) { st = 1; break; }
        nm[i] = c;
    }
    nm[i < 32u ? i : 32u] = 0;
    if (!i) st = 1;
    if (!st && (*(volatile u8 *)0x2E36B5 || *(volatile u8 *)0x2E36B6)) st = 2;               /* core_save / core_load pending */
    if (!st && !tl_up.buf) { tl_up.buf = EXALLOC(TL_UPBUF); if (!tl_up.buf) st = 8; }
    if (!st && tl_up.h) { ((k_close_t)kx_export(187))(tl_up.h); tl_up.h = 0; tl_up.nbuf = 0; }   /* the agent runs one command at a time: an open upload is an abandoned one; the buffer is ours now */
    if (!st) {
        if (tl_gh) { ((k_close_t)kx_export(187))(tl_gh); tl_gh = 0; tl_gcur[0] = 0; }   /* tl_get keeps its last file open (share-read): it would block the rename / delete */
        hg_hold++;                                                                     /* the copy stalls the frame (watchdog: long limit) */
        str_cat(sc, str_cat(sc, 0, "\\??\\D:\\scene_"), nm);                         /* \??\D:\scene_<name> */
        if (mode == 'G') {                                                             /* promote: D:\<name> -> D:\good.xbe (the boot-guard fallback) */
            void *hs = 0; s32 r;
            str_cat(src, str_cat(src, 0, "\\??\\D:\\"), nm);
            r = tl_fopen(src, &hs, 0x00110000u, 1);
            if (r < 0) { st = 3; val = (u32)r; }
            else { r = tl_rename_over(hs, "\\??\\D:\\good.xbe", &via); ((k_close_t)kx_export(187))(hs); if (r < 0) { st = 7; val = (u32)r; } }
        } else if (mode == 'L') {
            str_cat(src, str_cat(src, 0, sc), ".bin"); str_cat(tmp, 0, "\\??\\D:\\core\\core.tmp"); str_cat(dst, 0, "\\??\\D:\\core\\core.bin");
        } else {
            str_cat(src, 0, "\\??\\D:\\core\\core.bin"); str_cat(tmp, str_cat(tmp, 0, sc), ".tmp"); str_cat(dst, str_cat(dst, 0, sc), ".bin");
        }
        if (mode != 'G') st = tl_scene_copy(src, tmp, dst, mode == 'L', &val, &via);
        hg_hold--;
    }
    *(u32 *)rep = TL_MAGIC; rep[4] = 'f'; rep[5] = (u8)mode; rep[6] = (u8)via; rep[7] = 0;
    *(u32 *)(rep + 8) = st; *(u32 *)(rep + 12) = val;
    tl_send(rep, sizeof rep, to);
}

/* pong: 'p' + telem_stat[4] + flags (25 bytes, +), adds: map name[32] (cache header copy),
 * u16 map type, u16 net state, build tag[24], u32 presents, u32 upload got, u32 upload size, u32 rx, u32 tx;
 * u8 rec on, u8 play on, u16 last rec no, u32 rec samples, u32 play idx, u32 play n, u32 game ticks, u32 rec err */
static void tl_pong(struct ws_sockaddr_in *to)
{
    u8 rep[129]; u32 i;
    tl_zero(rep, sizeof rep);
    *(u32 *)rep = TL_MAGIC; rep[4] = 'p'; tl_copy(rep + 5, telem_stat, 16);
    *(u32 *)(rep + 21) = telem_on | (tl_src.slow_pm ? *tl_src.slow_pm << 8 : 0);
    tl_copy(rep + 25, (void *)0x2DE9E4, 31);
    *(u16 *)(rep + 57) = *(u16 *)0x2DEA24; *(u16 *)(rep + 59) = (u16)telem_net_state;
    if (tl_src.tag) for (i = 0; i < 23u && tl_src.tag[i]; i++) rep[61 + i] = (u8)tl_src.tag[i];
    *(u32 *)(rep + 85) = telem_presents; *(u32 *)(rep + 89) = telem_up_got; *(u32 *)(rep + 93) = telem_up_size;
    *(u32 *)(rep + 97) = telem_rx; *(u32 *)(rep + 101) = telem_tx_uni + telem_tx_bc;
    rep[105] = telem_rec_on; rep[106] = telem_play_on; *(u16 *)(rep + 107) = (u16)telem_rec_no;
    *(u32 *)(rep + 109) = telem_rec_n; *(u32 *)(rep + 113) = telem_play_idx; *(u32 *)(rep + 117) = telem_play_n;
    *(u32 *)(rep + 121) = tl_ticks(); *(u32 *)(rep + 125) = telem_rec_err;
    tl_send(rep, sizeof rep, to);
}

/* EMERGENCY channel: runs in XNet's receive DPC (asm tl_udpin -> telem_dpc_cmd, xmm saved on the stack),
 * so it answers even when the game thread is hung (Hardware: a level -> level map_name froze the game).
 *   'HTLM' 'E' 'M' u32 addr u32 len  -> 'e' 'M' u32 addr + bytes (<= 1024): peek
 *   'HTLM' 'E' 'B'                   -> PCI reset (0xCF9 = 0x0E): cold reboot, at any IRQL
 *   'HTLM' 'E' 'P'                   -> 'e' 'P' + u32 presents, u32 net ticks... (liveness: is the game thread moving?) */
static u8 tl_erep[10 + 1024];
void telem_dpc_cmd(u8 *p, u32 n)
{ DEV_SCOPE();
    if (n < 6) return;
    if (p[5] == 'M' && n >= 14) {
        u32 addr = *(u32 *)(p + 6), len = *(u32 *)(p + 10);
        if (addr < 0x10000u || !tl_readable(addr, len > 1024u ? 1024u : len)) return;
        if (len > 1024u) len = 1024u;
        *(u32 *)tl_erep = TL_MAGIC; tl_erep[4] = 'e'; tl_erep[5] = 'M'; *(u32 *)(tl_erep + 6) = addr; tl_copy(tl_erep + 10, (void *)addr, len);
        tl_raw_send(tl_erep, 10 + len);
    } else if (p[5] == 'P') {
        *(u32 *)tl_erep = TL_MAGIC; tl_erep[4] = 'e'; tl_erep[5] = 'P';
        *(u32 *)(tl_erep + 6) = telem_presents; *(u32 *)(tl_erep + 10) = tl_ticks(); *(u32 *)(tl_erep + 14) = *(u32 *)0x1F8C70;   /* Present count, game ticks, Halo's frame counter */
        tl_copy(tl_erep + 18, (void *)0x2DE9E4, 32);
        tl_raw_send(tl_erep, 50);
    } else if (p[5] == 'X') {                 /* hung game -> quick reboot into this .xbe (forced: no 1200 check) */
        u8 ar = telem_autorecover; u32 pr = telem_presents;
        telem_autorecover = 1; if (telem_presents < 1200u) telem_presents = 1200u;
        if (telem_relaunch_arm()) ((void (*)(void))telem_kexec_addr)();
        telem_autorecover = ar; telem_presents = pr;
    } else if (p[5] == 'B') {
        __asm__ volatile ("movw $0xCF9, %%dx\n\tmovb $0x0E, %%al\n\toutb %%al, %%dx" ::: "eax", "edx");
    }
}

/* the crash report (70_crash.asm crash_filter's text) goes to the PC too, before the file write (Hardware:
 * a level -> level switch left a 0-byte D:\crash.log and a dead console). 'HTLM' 'K' u16 part, u16 parts, text <= 1000.
 * The TX DPC may never run again (exception at DISPATCH_LEVEL), so the queue is drained here by calling it. */
typedef void (__attribute__((thiscall)) *xn_txdpc_t)(void *inst);
void telem_crash_send(const u8 *buf, u32 len)
{
    u8 rep[8 + 1000]; u32 parts = (len + 999u) / 1000u, i, k, n; u8 *inst = XN_INST;
    if (!inst || !telem_pc_mac_ok) return;
    if (parts > 60u) parts = 60u;
    for (k = 0; k < 3; k++)                                       /* three times: UDP, no acks */
        for (i = 0; i < parts; i++) {
            n = len - i * 1000u; if (n > 1000u) n = 1000u;
            *(u32 *)rep = TL_MAGIC; rep[4] = 'K'; rep[5] = 0; *(u16 *)(rep + 6) = (u16)i; tl_copy(rep + 8, buf + i * 1000u, n);
            rep[5] = (u8)parts;
            if (tl_raw_send(rep, 8 + n) < 0) { ((xn_txdpc_t)0x1B40D4)(inst); tl_raw_send(rep, 8 + n); }
            ((xn_txdpc_t)0x1B40D4)(inst);                         /* drain to the NIC now */
            { volatile u32 t = 0; while (t < 2000000u) t++; }            /* ~ms: let the NIC take it */
        }
}

/* ---- : FATAL TRAP REPORT. Every flavour traps HalReturnToFirmware (10_core_hooks.asm cold_boot_handler:
 * SMBus LED, then PCI reset). A kernel bugcheck ends in HalReturnToFirmware(HalFatalErrorRebootRoutine) with interrupts off /
 * IRQL HIGH, where the SMBus write can never complete: a silent hard lock with the last image on screen (the signature).
 * In telem the trap now calls this first: in a fatal context (routine not 1 / 2, IF clear or IRQL >= DISPATCH) it sends a text
 * report to the PC as a crash report ('K', saved as telemetry/crash_*.txt) and returns 1 = skip the SMBus write, so the asm does
 * the PCI reset at once (cold boot to the dashboard instead of a lock). Nothing here raises IRQL, waits, allocates or uses
 * SSE / MMX (CR0.TS / the FPU state are unknown in a bugcheck); the TX queue is drained by calling XNet's TX DPC directly. */
/* #261 (#166 slice 3): this block (the bugcheck record, the KeBugCheckEx / KeBugCheck patch, the fatal trap report) is in EVERY telem-set build
 * (telem, study, ptagent), not only the flight-recorder ones: without it a kernel stop in ptagent halted the CPU with IF=0, where the clock-ISR watchdog
 * cannot run (12-01 hard lock, #258). The few flight-recorder inputs it reads have inert stand-ins below. */
#ifndef FLIGHTREC
volatile u32 fr_current, fr_depth, fr_ring_i, fr_ids[16];
u32 fr_game_ticks;
static void *fr_kimport(u32 ordinal) { void *p = kx_export(ordinal); return (u32)p == 0x80010000u ? 0 : p; }   /* (fr.c's range-checked resolver is FLIGHTREC only; the ordinals used here, 95 96 166 181, are in range; an absent export has RVA 0) */
#endif
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("no-tree-vectorize")
#ifdef FLIGHTREC
extern volatile u32 fr_current, fr_depth, fr_ring_i, fr_ids[16];
extern u32 fr_game_ticks;
static void *fr_kimport(u32 ordinal);   /* fr.c: range / absent-export checked */
#endif
static u8 tl_fatal_buf[3584];
u32 telem_fatal_spin = 2000000u;           /* delay per datagram (~ms on HW: let the NIC take it); emu tests set 1 */
static u32 tl_fhex(u8 *d, u32 cap, u32 k, const char *tag, u32 v)
{
    u32 i;
    while (*tag && k < cap - 10u) d[k++] = (u8)*tag++;
    if (k >= cap - 10u) return k;
    for (i = 0; i < 8u; i++) { u32 x = (v >> (28u - 4u * i)) & 15u; d[k++] = (u8)(x < 10u ? '0' + x : 'a' + x - 10u); }
    return k;
}
static u32 tl_fstr(u8 *d, u32 cap, u32 k, const char *s) { while (*s && k < cap - 2u) d[k++] = (u8)*s++; return k; }
/* one datagram, no IRQL change (fatal context only): claim a free slot, else drain the TX DPC once and retry */
static s32 tl_fatal_send(const u8 *b, u32 n)
{
    u8 *inst = XN_INST, *slot = 0, *f, *ip, *udp; struct tl_pkt *p; u32 i, k, sum;
    if (!inst || !tl_tx || n > 1400u) return -1;
    for (k = 0; k < 2u && !slot; k++) {
        for (i = 0; i < TL_TXN; i++) if (!tl_tx[i * TL_TXSZ]) { slot = tl_tx + i * TL_TXSZ; break; }
        if (!slot && !k) ((xn_txdpc_t)0x1B40D4)(inst);
    }
    if (!slot) return -1;
    slot[0] = 1; p = (struct tl_pkt *)(slot + 4); f = slot + 32; ip = f + 14; udp = ip + 20;
    for (i = 0; i < 6u; i++) { f[i] = telem_pc_mac[i]; f[6 + i] = inst[0x1C0 + i]; }
    f[12] = 0x08; f[13] = 0x00;
    for (i = 0; i < 20u; i++) ip[i] = 0;
    ip[0] = 0x45; ip[2] = (u8)((28 + n) >> 8); ip[3] = (u8)(28 + n); ip[4] = (u8)(telem_tx_raw >> 8); ip[5] = (u8)telem_tx_raw; ip[8] = 64; ip[9] = 17;
    *(u32 *)(ip + 12) = telem_my_ip ? telem_my_ip : 0x144DFEA9u; *(u32 *)(ip + 16) = telem_pc_ip;
    for (sum = 0, i = 0; i < 10u; i++) sum += *(u16 *)(ip + 2 * i);
    sum = (sum & 0xFFFF) + (sum >> 16); sum += sum >> 16; *(u16 *)(ip + 10) = (u16)~sum;
    udp[0] = udp[2] = (u8)(TL_PORT >> 8); udp[1] = udp[3] = (u8)TL_PORT; udp[4] = (u8)((8 + n) >> 8); udp[5] = (u8)(8 + n); udp[6] = udp[7] = 0;
    for (i = 0; i < n; i++) udp[8 + i] = b[i];
    p->ip = ip; p->len = (u16)(28 + n); p->flags = 0x0800; p->next = 0; p->done = (void *)tl_tx_done;
    XN_TXQ(inst, p, 0xFFFFFFFFu);
    telem_tx_raw++;
    return (s32)n;
}
/* bounds shared by text, binary capture and the CONTEXT search. No p4 dereference.
 * Validate the first page and every page crossed; reject alignment / wrap and respect plausible fs:[4]. */
static u32 tl_stack_lim(const u32 *sp, u32 lim, u32 *base)
{
    u32 i, a = (u32)sp; k_valid_t valid = (k_valid_t)kx_export(174);
    __asm__ volatile("movl %%fs:4, %0" : "=r"(*base));
    if (!valid || (a & 3u) || !a || a > 0xFFFFFFFFu - 4u * lim) return 0;
    if (*base > a && *base - a < 0x100000u && (*base - a) / 4u < lim) lim = (*base - a) / 4u;
    for (i = 0; i < lim; i++) if ((!i || !((a + 4u * i) & 0xFFFu)) && !valid((void *)(sp + i))) return i;
    return lim;
}
/* 256-byte binary prefix, covered by the existing persistent length/CRC. tools/crashlog.py renders it.
 * 0..15 magic; u32[4..11] recorder sp/base/readable words, candidate address/flags/count, saved-stack sp/count;
 * [12..23] EDI..SS (@ Xbox CONTEXT +0x208); [24..39] recorder stack; [40..55] saved-ESP stack; remainder zero.
 * Search at most 256 validated dwords for a plausible Xbox CONTEXT. It remains a candidate, never an unwind. */
#define TL_CAPTURE 256u
static void tl_fcapture(u8 *d, const u32 *sp, u32 nsp)
{
    u32 *b = (u32 *)d, i, j, base, lim = tl_stack_lim(sp, nsp, &base);
    for (i = 0; i < TL_CAPTURE; i++) d[i] = 0;
    tl_copy(d, (const u8 *)"BUG040 CAPTURE1\n", 16u);
    b[4] = (u32)sp; b[5] = base; b[6] = lim;
    for (i = 0; i < lim && i < 16u; i++) b[24 + i] = sp[i];
    for (i = 0; i + 0x238u / 4u <= lim; i++) {
        const u32 *c = sp + i;
        if ((c[0] & 0xFFFFFFC3u) != 0x00010003u || c[0x228u / 4u] != 8u || c[0x234u / 4u] != 0x10u
            || !(c[0x22Cu / 4u] & 2u)) continue;
        b[9]++;
        if (b[7]) continue;
        b[7] = (u32)c; b[8] = c[0];
        for (j = 0; j < 12u; j++) b[12 + j] = c[0x208u / 4u + j];
    }
    if (b[7]) {
        const u32 *saved = (const u32 *)b[22];
        b[10] = (u32)saved; b[11] = tl_stack_lim(saved, 16u, &base);
        for (i = 0; i < b[11]; i++) b[40 + i] = saved[i];
    }
}
/* The text follows the reserved binary prefix. Common report: title + tag, the caller's values (vals[0..nv), names in vn, ' '-separated), IRQL, CR0, CR2, the telem /
 * flight-recorder state and nsp stack dwords from sp. Returns the length (always < cap). */
static u32 tl_freport(u8 *d, u32 cap, const char *title, const char *vn, const u32 *vals, u32 nv, const u32 *sp, u32 nsp, u32 eflags)
{
    u32 k = 0, i, irql, cr0, cr2; char nm[16];
    irql = ((u8 (*)(void))kx_export(103))();                               /* KeGetCurrentIrql */
    __asm__ volatile("movl %%cr0, %0; movl %%cr2, %1" : "=r"(cr0), "=r"(cr2));
    k = tl_fstr(d, cap, k, title); k = tl_fstr(d, cap, k, " build ");
    if (tl_src.tag) for (i = 0; i < 23u && tl_src.tag[i] && k < cap - 2u; i++) d[k++] = (u8)tl_src.tag[i];
    for (i = 0; i < nv; i++) {                                          /* names: "a b c" */
        u32 j = 0; nm[j++] = ' ';
        while (*vn == ' ') vn++;
        while (*vn && *vn != ' ' && j < 13u) nm[j++] = *vn++;
        nm[j++] = '='; nm[j] = 0;
        k = tl_fhex(d, cap, k, nm, vals[i]);
    }
    k = tl_fhex(d, cap, k, " eflags=", eflags); k = tl_fhex(d, cap, k, " irql=", irql);
    k = tl_fhex(d, cap, k, " cr0=", cr0); k = tl_fhex(d, cap, k, " cr2=", cr2);
    k = tl_fhex(d, cap, k, "\npresents=", telem_presents); k = tl_fhex(d, cap, k, " ticks=", fr_game_ticks);
    k = tl_fhex(d, cap, k, " where=", telem_where); k = tl_fhex(d, cap, k, " where_p=", telem_where_p);
    k = tl_fhex(d, cap, k, " tx_raw=", telem_tx_raw); k = tl_fhex(d, cap, k, " tx_drop=", telem_tx_drop);
    k = tl_fhex(d, cap, k, "\nfr current=", fr_current); k = tl_fhex(d, cap, k, " depth=", fr_depth); k = tl_fhex(d, cap, k, " ring_i=", fr_ring_i);
    k = tl_fstr(d, cap, k, " ring:");
    for (i = 0; i < 16u; i++) k = tl_fhex(d, cap, k, " ", fr_ids[(fr_ring_i + i) & 15u]);   /* oldest -> newest */
    {   /* Hardware: (first caught lock): D3D's PGRAPH error DPC int3 (bugcheck 0x1E, 0x80000003). The NV2A error registers name the
         * failing method / data / class: PGRAPH INTR, NSOURCE, TRAPPED_ADDR (channel / subchannel / method), TRAPPED_DATA lo / hi,
         * CTX_SWITCH1 (class), the 0x401A88 D3D reads, PFIFO INTR / CACHE1 PUT / GET / DMA PUT / GET. MMIO reads only (any IRQL). */
        static const u16 gr[] = { 0x0100, 0x0108, 0x0704, 0x0708, 0x070C, 0x014C, 0x1A88, 0x0720 };
        static const u16 ff[] = { 0x2100, 0x3210, 0x3270, 0x3240, 0x3244, 0x2400, 0x2410, 0x2420 };   /* #280: + RUNOUT status / put / get (INTR bit 4 is never acked by D3D's PFIFO service: the DPC then loops) */
        volatile u32 *nv = (volatile u32 *)0xFD000000u;
        k = tl_fstr(d, cap, k, "\nnv2a pgraph");
        for (i = 0; i < sizeof gr / sizeof gr[0]; i++) k = tl_fhex(d, cap, k, " ", nv[(0x400000u + gr[i]) >> 2]);
        k = tl_fstr(d, cap, k, " pfifo");
        for (i = 0; i < sizeof ff / sizeof ff[0]; i++) k = tl_fhex(d, cap, k, " ", nv[ff[i] >> 2]);
    }
    {   /* the PGRAPH error snapshot taken at the entry of D3D's error path (before it clears INTR / NSOURCE): 'GNWO' INTR
         * NSOURCE TRAPPED_ADDR DATA_LO DATA_HI CTX_SWITCH1 SURFACE 0x720 0x1A88 INTR_EN | DMA_PUT DMA_GET CACHE1_PUT CACHE1_GET 0x324C |
         * Put region ring_i frame | region at DMA_GET | RT Z | count; then CHECK counters, the first violation and the region ring */
        k = tl_fstr(d, cap, k, "\ngown fatal-candidate");
        for (i = 0; i < 24u; i++) k = tl_fhex(d, cap, k, " ", gown_fatal[i]);
        k = tl_fstr(d, cap, k, "\ngown dpc");
        for (i = 0; i < 24u; i++) k = tl_fhex(d, cap, k, " ", gown_dpc[i]);
        k = tl_fhex(d, cap, k, "\ngown chk=", gown_chk); k = tl_fstr(d, cap, k, " ck");
        for (i = 0; i < GOK_N; i++) k = tl_fhex(d, cap, k, " ", gown_ck[i]);
        k = tl_fstr(d, cap, k, " first");
        for (i = 0; i < 8u; i++) k = tl_fhex(d, cap, k, " ", gown_first[i]);
        k = tl_fhex(d, cap, k, " gen=", gown_gen_all); k = tl_fhex(d, cap, k, " cur=", gown_cur);
        k = tl_fhex(d, cap, k, " unb=", gown_unbound);                 /* stages the mode switch unbound, census, last pointers */
        for (i = 0; i < 4u; i++) k = tl_fhex(d, cap, k, i ? " " : " tcen=", gown_tcen[i]);
        for (i = 0; i < 4u; i++) k = tl_fhex(d, cap, k, i ? " " : " tlast=", gown_tlast[i]);
        k = tl_fstr(d, cap, k, gown_fatal[0] ? "\ngown fatal ring" : "\ngown ring");
        k = tl_fstr(d, cap, k, " (oldest -> newest: region | classes << 16, put0 put1 frame):");
        for (i = 0; i < 32u; i++) { const u32 *e = gown_fatal[0] ? gown_fatal_ring[(gown_fatal[18] + i) & 31u] : gown_ring[(gown_ri + i) & 31u]; if (e[0]) { k = tl_fhex(d, cap, k, " ", e[0]); k = tl_fhex(d, cap, k, ":", e[1]); k = tl_fhex(d, cap, k, "-", e[2]); k = tl_fhex(d, cap, k, "@", e[3]); } }
    }
    {   /* Hardware: b40d: 256 dwords from a thread stack 0x4F4 below its base read past the top -> a nested #PF (bugcheck 0x0A).
         * Stop at the thread's StackBase (KPCR NT_TIB fs:[4], used only when plausible) and at the first page MmIsAddressValid refuses. */
        u32 base, lim = tl_stack_lim(sp, nsp, &base);
        k = tl_fhex(d, cap, k, "\nstack base ", base); k = tl_fhex(d, cap, k, " dwords ", lim);
        nsp = lim;
    }
    k = tl_fhex(d, cap, k, "\nstack from ", (u32)sp); k = tl_fstr(d, cap, k, " (dwords; the bugcheck's caller chain and the original trap frame are in here):");
    for (i = 0; i < nsp && k < cap - 16u; i++) {
        if (!(i & 7u)) d[k++] = '\n';
        k = tl_fhex(d, cap, k, " ", sp[i]);
    }
    d[k++] = '\n';
    return k;
}
/* the report as 'K' crash-report parts, 3 times, no IRQL change (fatal context; XNet's TX DPC drained by hand) */
static void tl_fsend(const u8 *d, u32 k)
{
    u8 pkt[8 + 1000]; u8 *inst = XN_INST; u32 parts, part, n, i, rep;
    if (!inst || !telem_pc_mac_ok || !tl_tx) return;
    parts = (k + 999u) / 1000u;
    for (rep = 0; rep < 3u; rep++)                                      /* UDP, no acks: three times (as telem_crash_send) */
        for (part = 0; part < parts; part++) {
            n = k - part * 1000u; if (n > 1000u) n = 1000u;
            *(u32 *)pkt = TL_MAGIC; pkt[4] = 'K'; pkt[5] = (u8)parts; *(u16 *)(pkt + 6) = (u16)part;
            for (i = 0; i < n; i++) pkt[8 + i] = d[part * 1000u + i];
            (void)tl_fatal_send(pkt, 8 + n);
            ((xn_txdpc_t)0x1B40D4)(inst);                               /* hand it to the NIC now */
            { volatile u32 t = 0; while (t < telem_fatal_spin) t++; }
        }
}
static void tl_fsave(const u8 *, u32);
static void dk_restore(void);              /* disk_sim.c (#258): the HDD driver's dispatch pointers back before the reset */
/* sp = HalReturnToFirmware's entry ESP ([0] caller's return address, [1] routine), eflags = at the trap. 1 = fatal: skip SMBus */
u32 telem_fatal_trap(const u32 *sp, u32 eflags)
{
    u32 irql = ((u8 (*)(void))kx_export(103))(), v[2], k;
    if ((sp[1] == 1u || sp[1] == 2u) && (eflags & 0x200u) && irql < 2u) { dk_restore(); return 0; }   /* an ordinary reboot request: as before (+ #258: the disk simulation's hook out) */
    telem_fatal_n++;
    v[0] = sp[1]; v[1] = sp[0];
    tl_fcapture(tl_fatal_buf, sp, 192u);
    k = TL_CAPTURE + tl_freport(tl_fatal_buf + TL_CAPTURE, sizeof tl_fatal_buf - TL_CAPTURE, "BUG040 HRTF TRAP (task 076)", "routine ret", v, 2, sp, 192, eflags);
    tl_fsave(tl_fatal_buf, k);
    tl_fsend(tl_fatal_buf, k);
    return 1;
}

/* ---- T1 follow-up: the retail KeBugCheckEx halts without calling HalReturnToFirmware (Hardware: BUGC poke ->
 * frozen, no report). So KeBugCheckEx (export 96) and KeBugCheck (95) are patched at boot (6 bytes: push kbc_entry*; ret; saved and put
 * back by telem_kexec, because the kernel survives a quick reboot) and the hook records the stop:
 *   1. the binary capture + text report (code, p1..p4, caller, IRQL, CR2, breadcrumbs, bounded stack) into a PERSISTENT page at the fixed
 *      physical address KBC_PHYS (reserved at boot with MmAllocateContiguousMemoryEx(lo = hi = that page), uncached), magic + CRC-32;
 *   2. only if telem_kbc_mode bit 0: the same text to the PC as a 'K' crash report (XNet code: cannot be bounded if XNet itself is
 *      the corrupted part, so OFF by default);
 *   3. the asm does WBINVD + the 0xCF9 full reset (cold: no kernel patch survives).
 * Next boot of a telem build: telem_kbc_boot reserves the same page before Halo runs; a valid record is written to
 * D:\crash.log history and sent as a 'K' report once the PC is heard, then cleared. A canary word block (+0xF00: magic, boot TSC, last
 * presents / ticks, updated every 30 Presents) says whether the page survived the reset at all and how far the dead session got.
 * telem_kbc_state: 1 page reserved, 2 hooks in, 4 previous record valid, 8 previous canary found, 0x10 record written to D:,
 * 0x20 record sent, 0x100 a hook was already present (stale; not installed), 0x200 page alloc failed, 0x400 bad record (CRC). */
#define KBC_PHYS   0x06000000u            /* 96 MB: the upper 64 MB (only titles that lift the 64 MB limit use it), away from the
                                           * top-down contiguous allocations (SEAM / burst / render targets start at 0x07FFAFFF) */
#define KBC_MAGIC  0x4B303442u            /* 'B40K' record */
#define KBC_ALIVE  0x41303442u            /* 'B40A' canary */
#define KBC_TEXT   0xEF0u                 /* payload bytes: 256-byte binary prefix + text (header 16 at +0); canary still +0xF00 */
u8 *telem_kbc_page;
u32 telem_kbc_state, telem_kbc_mode, telem_kbc_prev[8], telem_kbc_n;
static u32 tl_kbc_nosend;                  /* #184: the hang record comes from the clock ISR, possibly over an XNet send at IRQL 2: copy to the page only, no tl_fsend */
u8 telem_kbc_orig[2][8];                  /* KeBugCheckEx / KeBugCheck first 6 bytes (telem_kexec puts them back) */
u32 telem_kbc_fn[2];
static u32 tl_crc(const u8 *p, u32 n)
{
    u32 c = 0xFFFFFFFFu, k;
    while (n--) { c ^= *p++; for (k = 0; k < 8; k++) c = (c >> 1) ^ (0xEDB88320u & (0u - (c & 1u))); }
    return ~c;
}
/* from the asm entries (interrupts off): which 0 = KeBugCheckEx (sp[1..5] code, p1..p4), 1 = KeBugCheck (sp[1] code) */
u32 telem_kbc_nest;                       /* entries of telem_kbc: a second one (a stop inside the report) goes straight to the reset */
/* the record (shared by the bugcheck hook and the hang watchdog): text report into the persistent page, magic last; to the PC too
 * when telem_kbc_mode bit 0 or there is no page. The caller resets the box. */
/* Fatal contexts only write the existing persistent page; disk I/O waits for relaunch. */
static void tl_fsave(const u8 *d, u32 k)
{
    if (telem_kbc_page) {
        u32 *h = (u32 *)telem_kbc_page;
        /* A fatal reboot after a KBC must retain the original stop report. */
        if (h[0] == KBC_MAGIC && d != telem_kbc_page + 16u) return;
        h[0] = 0;
        tl_copy(telem_kbc_page + 16u, d, k);
        h[1] = k; h[2] = tl_crc(d, k); h[3] = telem_kbc_n; h[0] = KBC_MAGIC;
    }
}
static void tl_kbc_rec(const char *title, const char *vn, const u32 *v, u32 nv, const u32 *sp, u32 eflags)
{
    u32 k; u8 *d;
    if (telem_kbc_nest++) return;
    telem_kbc_n++;
    d = telem_kbc_page ? telem_kbc_page + 16u : tl_fatal_buf;
    tl_fcapture(d, sp, 256u);
    k = TL_CAPTURE + tl_freport(d + TL_CAPTURE, (telem_kbc_page ? KBC_TEXT : sizeof tl_fatal_buf) - TL_CAPTURE, title, vn, v, nv, sp, 256, eflags);
    if (telem_kbc_page) {
        k = tl_fhex(d, KBC_TEXT, k, "caller=", sp[0]); d[k++] = '\n';
        tl_fsave(d, k);
    }
    if (!tl_kbc_nosend && ((telem_kbc_mode & 1u) || !telem_kbc_page)) tl_fsend(d, k);   /* (no page: the network is the only copy; #184: never from the clock ISR, IF=0 over a possible XNet send: no page = the record is lost, the reset still happens) */
}
void telem_kbc(const u32 *sp, u32 which, u32 eflags)
{
    u32 v[6];
    v[0] = which ? 95u : 96u; v[1] = sp[1]; v[2] = which ? 0 : sp[2]; v[3] = which ? 0 : sp[3]; v[4] = which ? 0 : sp[4]; v[5] = which ? 0 : sp[5];
    tl_kbc_rec("BUG040 KBC (task 076)", "export code p1 p2 p3 p4", v, 6, sp, eflags);
}
/* the heartbeat watchdog fired (hang.c hg_sec from the clock ISR, interrupts off, no SSE): the same record, code 'HANG'; the stack dump is the
 * interrupted stack (the ISR runs on it: the interrupted thread's frames). Next boot reports it like a bugcheck (D:\crash.log history + 'K').
 * No send (#184): the interrupt may sit on top of an XNet send at IRQL 2 (the HNG2 plant) and runs with IF=0; the persistent page is the only copy (no page: the record is lost, the reset still happens).
 * tl_kbc_nosend is set only around this one call and cleared after it, so the KeBugCheck hook path (telem_kbc) never inherits it. */
void telem_hang_rec(u32 beat, u32 idle)
{
    u32 v[4], sp, fl;
    tl_kbc_nosend = 1;
    __asm__ volatile("movl %%esp, %0; pushfl; popl %1" : "=r"(sp), "=r"(fl));
    v[0] = 0x474E4148u; v[1] = beat; v[2] = idle; v[3] = hg_limit;
    tl_kbc_rec("HANG WATCHDOG (task 093)", "code beat idle_s limit_s", v, 4, (const u32 *)sp, fl);
    tl_kbc_nosend = 0;
}
static void tl_kbc_patch(u32 i, u32 fn, u32 target)
{
    u8 *f = (u8 *)fn; u32 j, cr0, fl;
    if (f[0] == 0x68u) { telem_kbc_state |= 0x100u; return; }           /* someone's push / ret already (a stale hook): leave it */
    for (j = 0; j < 6u; j++) telem_kbc_orig[i][j] = f[j];
    __asm__ volatile("pushfl; popl %0; cli; movl %%cr0, %1" : "=r"(fl), "=r"(cr0) :: "memory");
    __asm__ volatile("movl %0, %%cr0" :: "r"(cr0 & ~0x10000u) : "memory");
    f[1] = (u8)target; f[2] = (u8)(target >> 8); f[3] = (u8)(target >> 16); f[4] = (u8)(target >> 24); f[5] = 0xC3u; f[0] = 0x68u;
    __asm__ volatile("movl %0, %%cr0; pushl %1; popfl" :: "r"(cr0), "r"(fl) : "memory", "cc");
    telem_kbc_fn[i] = fn;
}
/* asm telem_kexec (before the quick reboot): the original bytes back */
void dk_stop(void);                       /* disk_sim.c (#258) */
void telem_kbc_unhook(void)
{
    u32 i, j, cr0, fl; u8 *f;
    dk_stop();                                /* #258: the slow-disk hook and thread out first (no asm line: telem_kexec already calls this before the quick reboot) */
    __asm__ volatile("pushfl; popl %0; cli; movl %%cr0, %1" : "=r"(fl), "=r"(cr0) :: "memory");
    __asm__ volatile("movl %0, %%cr0" :: "r"(cr0 & ~0x10000u) : "memory");
    for (i = 0; i < 2u; i++) if (telem_kbc_fn[i]) { f = (u8 *)telem_kbc_fn[i]; for (j = 0; j < 6u; j++) f[j] = telem_kbc_orig[i][j]; telem_kbc_fn[i] = 0; }
    __asm__ volatile("movl %0, %%cr0; pushl %1; popfl" :: "r"(cr0), "r"(fl) : "memory", "cc");
}
/* asm telem_boot (kernel_init, before Halo's main): reserve the page, read what the last session left, hook the bugcheck exports */
/* b40d: armed from tl_kbc_tick at Present 600 (menus / game up), never at kernel_init (Hardware: the b40b -> b40c quick reboot came
 * up with no video; the boot-time version is gone). Hooks FIRST, so a stop inside the reservation is caught and reset. The page:
 * the first candidate of kbc_phys[] the kernel gives us (cached RW, 4 KB aligned; b40c's NOCACHE + alignment 0 request at the
 * fixed 0x06000000 failed on HW: state 0x202). telem_kbc_prev[5] = MmQueryStatistics TotalPhysicalPages, [6] = the candidate index
 * + 1, [7] = its VA. telem_kbc_mode bit 2: do not arm at all. */
static const u32 kbc_phys[4] = { 0x06000000u, 0x07000000u, 0x05000000u, 0x03F00000u };
static void tl_kbc_arm(u32 entry_ex, u32 entry)
{
    u32 *h, n, i, mm[9];
    void *query = fr_kimport(181);
    telem_kbc_state |= 0x800u;                                          /* armed (once) */
    if (!telem_kbc_fn[0] && !telem_kbc_fn[1]) {
        u32 ex = (u32)fr_kimport(96), bc = (u32)fr_kimport(95);
        if (ex && bc) { tl_kbc_patch(0, ex, entry_ex); if (!(telem_kbc_state & 0x100u)) tl_kbc_patch(1, bc, entry); }
        if (telem_kbc_fn[0] && telem_kbc_fn[1]) telem_kbc_state |= 2u;
    }
    if (query) { for (i = 0; i < 9u; i++) mm[i] = 0; mm[0] = sizeof mm; if (((s32 (KS *)(u32 *))query)(mm) >= 0) telem_kbc_prev[5] = mm[1]; }
    for (i = 0; !telem_kbc_page && i < 4u; i++) {
        if (telem_kbc_prev[5] && kbc_phys[i] + 0x1000u > telem_kbc_prev[5] * 0x1000u) continue;   /* not on this console */
#ifdef FLIGHTREC
        m64_kbc(kbc_phys[i]);             /* under mem64 the page may sit in the wall: that chunk is handed back */
#endif
        telem_kbc_page = (u8 *)dv_page_alloc(kbc_phys[i]);              /* cached RW, 4 KB aligned; counted in dv_mem */
#ifdef FLIGHTREC
        m64_kbc_done(telem_kbc_page != 0);  /* (the 4 KB page is dev memory; the wall rebalances) */
#endif
        if (telem_kbc_page) { telem_kbc_prev[6] = i + 1u; telem_kbc_prev[7] = (u32)telem_kbc_page; }
    }
    if (!telem_kbc_page) { telem_kbc_state |= 0x200u; return; }
    telem_kbc_state |= 1u; h = (u32 *)telem_kbc_page;
    if (h[0x3C0] == KBC_ALIVE) { telem_kbc_state |= 8u; telem_kbc_prev[0] = h[0x3C1]; telem_kbc_prev[1] = h[0x3C2]; telem_kbc_prev[2] = h[0x3C3]; }
    if (h[0] == KBC_MAGIC) {
        n = h[1];
        if (n && n <= KBC_TEXT && tl_crc(telem_kbc_page + 16u, n) == h[2]) { telem_kbc_state |= 4u; telem_kbc_prev[3] = n; telem_kbc_prev[4] = h[3]; }
        else { telem_kbc_state |= 0x400u; h[0] = 0; }
    }
    h[0x3C0] = KBC_ALIVE; h[0x3C1] = (u32)__builtin_ia32_rdtsc(); h[0x3C2] = 0; h[0x3C3] = 0;
}
u32 telem_kbc_entry[2];                   /* asm telem_boot: kbc_entry_ex, kbc_entry (no kernel call at boot) */
#pragma GCC pop_options
/* every Present: the canary (every 30), then a previous record: D:\crash.log history (from Present 300: the file system is up), and
 * a 'K' report once the PC is heard; the record is cleared when both are done */
static void tl_kbc_tick(void)
{
    u32 *h, n;
    if (!(telem_kbc_state & 0x800u) && telem_presents >= 600u && !(telem_kbc_mode & 4u) && telem_kbc_entry[0]) tl_kbc_arm(telem_kbc_entry[0], telem_kbc_entry[1]);
    h = (u32 *)telem_kbc_page;
    if (!h) return;
    if (!(telem_presents % 30u)) { h[0x3C2] = telem_presents; h[0x3C3] = fr_game_ticks; }
    if (!(telem_kbc_state & 4u) || telem_presents < 300u) return;
    n = telem_kbc_prev[3];
    if (!(telem_kbc_state & 0x10u)) {
        u8 *buf = tl_src.crash_buf ? *tl_src.crash_buf : 0;
        if (buf) {
            tl_copy(buf, telem_kbc_page + 16u, n);
            fx_log_write("\\??\\D:\\crash.log", buf, n, 0x4000u, 0);
        }
        telem_kbc_state |= 0x10u;                                     /* (one attempt: never loop on a full disk) */
    }
    if (!(telem_kbc_state & 0x20u) && tl_client.family && telem_pc_mac_ok && tl_tx) {
        u8 pkt[8 + 1000]; u32 parts = (n + 999u) / 1000u, part, m, i;
        for (part = 0; part < parts; part++) {
            m = n - part * 1000u; if (m > 1000u) m = 1000u;
            *(u32 *)pkt = TL_MAGIC; pkt[4] = 'K'; pkt[5] = (u8)parts; *(u16 *)(pkt + 6) = (u16)part;
            for (i = 0; i < m; i++) pkt[8 + i] = telem_kbc_page[16u + part * 1000u + i];
            tl_send(pkt, 8 + m, 0);
        }
        telem_kbc_state |= 0x20u;
    }
    if ((telem_kbc_state & 0x30u) == 0x30u) { h[0] = 0; telem_kbc_state &= ~4u; }
}

/* every Present (asm telem_file_tick): the network runs in menus and loads too, not only in a level */
/* SURVIVABILITY: relaunch this same .xbe without anyone at the console.
 *  - crash (70_crash.asm): after the report went to the PC -> quick reboot into ourselves (no dashboard);
 *  - hang (game thread stuck, XNet's DPC alive): PC 'E' 'X' -> the same from the DPC.
 * The launch page (LaunchDataPage format: u32 type, path 'dir;name' at +8) is built once ahead of time (persistent
 * contiguous page): at crash / DPC time only the kernel pointer is set (no allocation at a bad moment).
 * Not after < 1200 Presents since boot (no reboot loop when it crashes right away). */
static u8 *tl_self_ldp;
static void tl_self_prep(void)
{
    if (!tl_self_ldp) tl_self_ldp = fx_ldp(0, 0, 0);               /* fsx.c: "<dir>;<own name>" */
}
/* 1 = armed (the caller jumps to telem_kexec), 0 = do not (too early / no page / off) */
u32 telem_relaunch_arm(void)
{
    if (!telem_autorecover || !tl_self_ldp || telem_presents < 1200u || !telem_kexec_addr) return 0;
    *(u8 **)kx_export(164) = tl_self_ldp;
    telem_relaunches++;
    hg_crashed();                                                    /* #150: the boot guard's crash mark (only at PASSIVE: the crash catcher; the 'E' 'X' DPC cannot write a file) */
    return 1;
}

/* governor COLLISION SELF-TEST (PC poke cbsp_req = number of rays): random segments around the camera through
 * collision_bsp_test_vector (0x88E90, the call site in 0x1721B0 as template) with the stock x87 node test and the
 * SSE one (cbsp_sse 0 / 1); every result byte compared, TSC per call summed for both. */
u32 cbsp_req, cbsp_flags = 0x1F, cbsp_n, cbsp_bad_ret, cbsp_bad_frac, cbsp_bad_other, cbsp_cyc[2], cbsp_first[8], cbsp_err;
static u8 cbsp_res[2][0x440], cbsp_sres[2][0x1010];
u32 cbsp_sph_n, cbsp_sph_bad, cbsp_sph_cyc[2];
u32 cbsp_a_fl, cbsp_a_bsp, cbsp_a_bf, cbsp_a_p, cbsp_a_v, cbsp_rng = 12345;   /* (globals: referenced from asm) */
static u32 cbsp_call(u8 *res)
{
    u32 r, c = (u32)res, d = cbsp_a_bsp;                 /* (EAX / ECX / EDX are the callee's: outputs, not inputs) */
    __asm__ volatile("pushl $0x7F7FFFFF\n\tpushl cbsp_a_v\n\tpushl cbsp_a_p\n\tpushl cbsp_a_bf\n\tpushl $0x100\n\t"
                     "movl $0x88E90, %%ebx\n\tcall *%%ebx"
                     : "=a"(r), "+c"(c), "+d"(d) : "0"(cbsp_a_fl) : "ebx", "memory", "cc");
    return r & 0xFFu;
}
u32 cbsp_fn_s = 0x88110u;
static u32 cbsp_scall(u8 *res, const float *c, float r)          /* collision_bsp_test_sphere 0x88110 (template 0x171F8A) */
{   /* crash fix: no esp-relative operands after a push - every input in a register (ESI / EDI / EBX are
     * callee-saved in the game's code), the target through an absolute memory operand */
    u32 a, cx = 0x100, d = cbsp_a_bf, rb = *(u32 *)&r;
    __asm__ volatile("pushl %%ebx\n\tpushl %%edi\n\tcall *cbsp_fn_s"
                     : "=a"(a), "+c"(cx), "+d"(d) : "0"(cbsp_a_bsp), "S"(res), "D"(c), "b"(rb) : "memory", "cc");
    return a & 0xFFu;
}
static float cbsp_rnd(float lo, float hi) { cbsp_rng = cbsp_rng * 1664525u + 1013904223u; return lo + (hi - lo) * (float)(cbsp_rng >> 8) * (1.0f / 16777216.0f); }
void cbsp_selftest(u32 n)
{
    const float *cam = (const float *)0x2FC6C8;
    float p[3], v[3];
    u32 i, k, save = cbsp_sse;
    const u8 *gt = *(const u8 * const *)0x2F8CA0;
    if (!gt || !gt[0] || !gt[1]) { cbsp_err = 2; return; }          /* only with a game running (not the menu) */
    cbsp_a_bsp = *(const u32 *)0x39BE54;
    if (!cbsp_a_bsp || !*(const u32 *)0x27824C) { cbsp_err = 1; return; }
    cbsp_a_bf = *(const u32 *)0x27824C + (u32)((s32)*(const s16 *)0x1F845C * 32) + 1u;
    cbsp_a_fl = cbsp_flags; cbsp_a_p = (u32)p; cbsp_a_v = (u32)v;
    { u16 cw; __asm__ volatile("fnstcw %0" : "=m"(cw)); cbsp_first[7] = cw; }   /* x87 precision control (0x7F = 24 bit: SSE exact) */
    for (i = 0; i < n; i++) {
        u32 r[2], t;
        p[0] = cam[0] + cbsp_rnd(-15.0f, 15.0f); p[1] = cam[1] + cbsp_rnd(-15.0f, 15.0f); p[2] = cam[2] + cbsp_rnd(-3.0f, 3.0f);
        v[0] = cbsp_rnd(-40.0f, 40.0f); v[1] = cbsp_rnd(-40.0f, 40.0f); v[2] = cbsp_rnd(-10.0f, 10.0f);
        for (k = 0; k < 2; k++) {
            u32 j; for (j = 0; j < sizeof cbsp_res[k] / 4; j++) ((u32 *)cbsp_res[k])[j] = 0xA5A5A5A5u;
            cbsp_sse = k;
            t = rdtsc32(); r[k] = cbsp_call(cbsp_res[k]); cbsp_cyc[k] += rdtsc32() - t;
        }
        cbsp_n++;
        if (((u32 *)cbsp_res[0])[0] == 0xA5A5A5A5u || ((u32 *)cbsp_res[1])[0] == 0xA5A5A5A5u) cbsp_err = 4;   /* (the wrapper always sets the fraction) */
        if (r[0] != r[1]) cbsp_bad_ret++;
        else if (*(u32 *)cbsp_res[0] != *(u32 *)cbsp_res[1]) cbsp_bad_frac++;
        else { for (k = 0; k < sizeof cbsp_res[0]; k++) if (cbsp_res[0][k] != cbsp_res[1][k]) break;
               if (k < sizeof cbsp_res[0]) { cbsp_bad_other++; if (!cbsp_first[0]) { cbsp_first[0] = k; cbsp_first[1] = cbsp_res[0][k]; cbsp_first[2] = cbsp_res[1][k]; } } }
        {   float rad = cbsp_rnd(0.0f, 3.0f);                      /* the same centre as a sphere */
            u32 rs[2], cnt;
            for (k = 0; k < 2; k++) {
                u32 j; for (j = 0; j < sizeof cbsp_sres[k] / 4; j++) ((u32 *)cbsp_sres[k])[j] = 0x5A5A5A5Au;
                cbsp_sse = k;
                t = rdtsc32(); rs[k] = cbsp_scall(cbsp_sres[k], p, rad); cbsp_sph_cyc[k] += rdtsc32() - t;
            }
            cbsp_sph_n++;
            if (*(u32 *)(cbsp_sres[0] + 0xC0C) == 0x5A5A5A5Au || *(u32 *)(cbsp_sres[1] + 0xC0C) == 0x5A5A5A5Au) cbsp_err = 3;   /* result never written */
            cnt = *(u32 *)(cbsp_sres[0] + 0xC0C); if (cnt > 0x100u) cnt = 0x100u;
            if (rs[0] != rs[1] || *(u32 *)(cbsp_sres[0] + 0xC0C) != *(u32 *)(cbsp_sres[1] + 0xC0C)) cbsp_sph_bad++;
            else { for (k = 0; k < 0xC10u + 4u * cnt; k++) if (cbsp_sres[0][k] != cbsp_sres[1][k]) { cbsp_sph_bad++; break; } }
        }
        if ((r[0] != r[1] || *(u32 *)cbsp_res[0] != *(u32 *)cbsp_res[1]) && !cbsp_first[3]) {
            cbsp_first[3] = 1; cbsp_first[4] = r[0] | r[1] << 8; cbsp_first[5] = *(u32 *)cbsp_res[0]; cbsp_first[6] = *(u32 *)cbsp_res[1];
        }
    }
    cbsp_sse = save;
}
#include "prof.c"                       /* governor sampling profiler */
#include "disk_sim.c"                   /* #254: read-only HDD / DVD driver + timer probe behind the ds_req poke; #258: the slow-disk simulation (dk_*) */
#include "psub.c"                       /* #268: half-step player biped measurement behind the psub_cmd poke (run-time patches) */
#include "i303.c"                       /* #303: interpolation stage rows, written beside the #291 row (s291.c calls it) */
#include "s291.c"                       /* #291: per-frame inventory of the node-matrix consumers behind the s291_cmd / s291_run pokes */
#ifdef HLPROF
#include "hl315.c"                      /* #315: hot-loop regions + rotating P6 event pairs of the culler and the GEAA passes (hl_cmd / hl_run pokes) */
#endif
void burst_frame(void);                   /* burst.c : frame burst, after every Present */
void ss_poll(void);                       /* shotfs.c : hw.py `shots prune` mailbox, after every Present */
void seam_frame(void);                    /* seam.c : SEAM's telem part: span readback, probe / sweep polling */
#ifdef FLIGHTREC
void t163_tick(void);                     /* trap163.c */
#endif
void telem_net_tick(void)
{ DEV_SCOPE();
    FR_SCOPE(telem_net_tick);
    telem_presents++;
#ifdef FLIGHTREC
    fr_frame();
#endif
    tl_at(TW_TICK);
    if (telem_hang_req) { tl_at(TW_HANG); if (telem_hang_req == 2) K_RAISE(2); for (;;) __asm__ volatile("" ::: "memory"); }   /* experiment only (cmd 18; no PAUSE: check_isa) */
    prof_service();
    if (cbsp_req) { u32 n = cbsp_req; cbsp_req = 0; cbsp_selftest(n > 4096u ? 4096u : n); }
    if (telem_presents == 300u) tl_self_prep();
    tl_kbc_tick();                                /* the persistent bugcheck record / canary (#261: every telem-set build) */
#ifdef FLIGHTREC
    t163_tick();                                  /* the trap's captures -> D:\debug.log */
#endif
    gown_frame();                                 /* CHECK mode frame scan / counters */
    if (tl_crash_test) { tl_crash_test = 0; *(volatile u32 *)0x10u = 0xDEADu; }
    if (telem_bugcheck_req == 0x43475542u) {      /* T1 'BUGC': a kernel bugcheck from the game thread (mechanism test) */
        telem_bugcheck_req = 0; tl_at(TW_HANG);
        ((void (KS *)(u32, u32, u32, u32, u32))kx_export(96))(0xB0400076u, telem_presents, 0x43475542u, 0, 0);   /* KeBugCheckEx */
    } else if (telem_bugcheck_req == 0x4C515249u) {   /* 'IRQL': an unmapped read at DISPATCH_LEVEL (IRQL_NOT_LESS_OR_EQUAL path) */
        telem_bugcheck_req = 0; tl_at(TW_HANG); K_RAISE(2);
        (void)*(volatile u32 *)0x10u;
    }
    if (ds_req) ds_probe();                       /* #254: one read-only probe on the game thread */
    dk_tick();                                    /* #258: a pending disk_slow mode request (ini, poke dk_req, PC command 19) */
    if (psub_cmd) psub_service();                 /* #268: arm / disarm the half-step patches (game thread, between ticks) */
    s291_frame();                                 /* #291: arm / disarm the 0x7E530 timing patches, close the frame's row */
#ifdef HLPROF
    hl_frame();                                   /* #315: arm / disarm the event pairs, close the hot-loop row, rotate the pair */
#endif
    if (sc_cmd) sc_service();                     /* #286: scall.c, one script-command call asked by the PC */
    if (telem_mbench_va) {
        u32 va = telem_mbench_va & ~31u, n = 73728u;
        telem_mbench_va = 0;
        if (va >= 0x10000u && tl_readable(va, 2u * n)) {
            telem_mbench[0] = tl_mb_read((const u8 *)va, n, 0);
            telem_mbench[1] = tl_mb_read((const u8 *)va, n, 0);
            telem_mbench[2] = tl_mb_read((const u8 *)(va + n), n, 1) ;   /* the next 72 KB: cold */
            telem_mbench[3] = n; telem_mbench[4]++;
        } else telem_mbench[3] = 0xFFFFFFFFu;
    }
    if (!tl_rx && HALO_NET_UP) tl_rx = EXALLOC(TL_RXN);
    tl_socket_open();
    tl_poll();
    if (tl_client.family && ++tl_client_ticks > 600u) { tl_client.family = 0; telem_stat[1] = 0; }   /* ~10 s of Presents */
    telem_net_state = tl_client.family ? 3u : tl_sock != -1 ? 2u : HALO_NET_UP ? 1u : 0u;
    tl_recplay_update(tl_ticks());                /* toggles also take effect with no controller read */
    tl_at(TW_SEAM); seam_frame();                 /* before burst_frame (SEAM skips while the burst owns gspan_frame) */
    tl_at(TW_BURST); burst_frame();               /* after the PC's pokes of this Present (tl_poll) */
    ss_poll();                                    /* one compare while idle */
    telem_where = 0;                              /* back in Halo's code */
}
/* per frame, from gov_frame (same arguments) */
static void telem_frame(u32 frame_us, u32 cpu_us, u32 gpu_wait_us, u32 gpu_us, u32 target_us, u32 active)
{ DEV_SCOPE();
    u32 i, wa;
    tl_fseq++;
    tl_socket_open();
    tl_poll();
    if (telem_vp.mask | telem_vp.excl | telem_vp.inj[0].n | telem_vp.inj[1].n | telem_vp.inj[2].n | telem_vp.inj[3].n) {
        tl_vp_age += frame_us;               /* watchdog: the PC is gone -> nothing stays taken over */
        if (tl_vp_age > TL_VP_WD_US) { tl_zero(&telem_vp.mask, 2); tl_zero(telem_vp.inj, sizeof telem_vp.inj); }
    }
    if (tl_client.family) { tl_client_age += frame_us; if (tl_client_age > TL_HELLO_US) { tl_client.family = 0; telem_stat[1] = 0; } }
    wa = tl_src.wait_all ? *tl_src.wait_all : 0; tl_wait_pending = wa - tl_wait_prev; tl_wait_prev = wa;
    telem_net_state = tl_client.family ? 3u : tl_sock != -1 ? 2u : HALO_NET_UP ? 1u : 0u;
    if (telem_on != telem_on_last) {
        telem_on_last = telem_on;
        if (telem_on) {
            if (!tl_ring) { tl_ring = EXALLOC(sizeof(struct tl_batch) * TL_RING); if (tl_ring) tl_zero(tl_ring, sizeof(struct tl_batch) * TL_RING); telem_ring_ptr = (u32)tl_ring; }
            telem_ring_head = telem_ring_n = 0; tl_client_seen_this_capture = tl_client.family ? 1u : 0u;
            { char t[48] = "capture on net=? sock=? err=?"; t[14] = (char)('0' + (HALO_NET_UP ? 1 : 0)); t[21] = (char)('0' + (tl_sock != -1 ? 1 : 0)); t[27] = (char)('0' + (telem_stat[3] > 9 ? 9 : telem_stat[3]));
              tl_event(1, (u8)(tl_sock != -1), HALO_NET_UP, tl_src.slow_pm ? *tl_src.slow_pm : 0, tl_src.tsc_per_us ? *tl_src.tsc_per_us : 0, t); }
        } else {
            tl_event(2, 0, 0, tl_bseq, telem_ring_n, "capture off");
            tl_flush_batch();
            if (!tl_client_seen_this_capture && tl_ring && telem_ring_n) telem_flush_req = 1;   /* asm: ring -> D:\telemNNNN.bin */
        }
    }
    if (!telem_on) return;
    {
        struct tl_frame *f = tl_rec();
        f->type = TLR_FRAME; f->seq = tl_fseq;
        f->pace_n = 0; /* retired cadence slot, TL_VER 5 layout preserved */ f->late = tl_src.late ? *tl_src.late : 0;
        f->flags = (active ? 1u : 0u) | ((tl_src.cpu_bound && *tl_src.cpu_bound) ? 2u : 0u) | ((gov_last_bn & 3u) << 2)
                 | ((tl_src.occ_on && *tl_src.occ_on) ? 16u : 0u) | ((tl_src.gov_en && *tl_src.gov_en) ? 128u : 0u);
        f->frame_us = frame_us; f->cpu_us = cpu_us; f->gpu_wait_us = gpu_wait_us; f->gpu_us = gpu_us; f->target_us = (u16)target_us;
        f->wait_us = tl_us(tl_wait_pending);
        f->lim_us = tl_src.pw_wait ? tl_us(*tl_src.pw_wait) : 0;
        f->pb_pm = f->pb_ema_us = 0; /* retired pacing fields */
        for (i = 0; i < GL_N; i++) f->lv[i] = (u8)gov_lv[i];
        f->allow = (u8)((gov_allow & 0xFEu) | ((gov_allow >> 8) & 1u)); f->pad = 0;   /* (bit 0: GL_SEAM's allow bit 0x100) */
        f->late = (u8)((f->late & 0x3Fu) | ((tl_src.map_type ? (u8)*tl_src.map_type & 3u : 0u) << 6));
        f->met0 = (u16)pf_us[PQ_CULL]; f->met1 = (u16)gov_meter[1];
        f->cam[0] = IP_OBS[0]; f->cam[1] = IP_OBS[1]; f->cam[2] = IP_OBS[2];
    }
    if (tl_src.cpu_last) {
        struct tl_cpu *c = tl_rec(); u32 *cl = tl_src.cpu_last; u32 k = pf_k();
        c->type = TLR_CPU; c->seq = tl_fseq; c->tick = tl_ticks(); c->pts = ((u8 *)cl)[17];
        c->mode = tl_src.slow_mode ? (u8)*tl_src.slow_mode : 0; c->slow8 = tl_src.slow_pm ? (u8)((*tl_src.slow_pm * 8u + 500u) / 1000u) : 8;
        c->busy_us = k ? cl[0] / k : 0; c->burn_us = k ? cl[1] / k : 0; c->l2 = cl[2]; c->bo = cl[3];
        c->memcyc = tl_src.memcyc ? *tl_src.memcyc : 0; c->slow_pm = tl_src.slow_pm ? *tl_src.slow_pm : 0; c->tsc_per_us = k;
        c->cost_us = (tl_src.cost_last && k) ? *tl_src.cost_last / k : 0;
        {   /* TL_VER 4: short map name = after the last backslash of 0x2DE9E4 ('levels\\b30\\b30') */
            const char *m = (const char *)0x2DE9E4, *b = m; u32 i;
            for (i = 0; i < 40u && m[i]; i++) if (m[i] == '\\') b = m + i + 1;
            for (i = 0; i < 3u && b[i]; i++) c->map[i] = b[i];
            for (; i < 4u; i++) c->map[i] = 0;
            c->fwd[0] = IP_OBS[8]; c->fwd[1] = IP_OBS[9]; c->fwd[2] = IP_OBS[10]; c->fov = IP_OBS[14];
        }
    }
}

/* at a window close, after gov_frame decided (called from the gov_frame wrapper) */
static void telem_window(u32 judged, u32 ok, u32 shed, u32 base)
{ DEV_SCOPE();
    struct tl_win *w; u32 i;
    if (!telem_on) return;
    w = tl_rec(); w->type = TLR_WIN; w->seq = tl_fseq;
    w->bn = (u8)gov_last_bn; w->state = (u8)gov_last_state; w->lever = (u8)gov_last_lever;
    w->cpu_us = gov_last_cpu; w->gpu_us = gov_last_gpu; w->lim_us = gov_last_lim; w->target_us = gov_last_target;
    w->se_us = gov_last_se; w->base_us = judged ? base : 0;
    for (i = 0; i < GL_N - 1; i++) w->lv[i] = (u8)gov_lv[i];
    w->met[0] = (u16)gov_last_met[0]; w->met[1] = (u16)gov_last_met[1]; w->policy = (u8)((gov_policy & 15u) | (gov_cs_lv << 4));   /* governor CPU stage level in the high nibble */
    w->res_h = gov_res_steps ? (u16)(gov_res_maxH - gov_lv[GL_RES] * GR_STEP) : 0; w->res_f = (u16)gov_res_F; w->res_n = (u16)gov_res_changes;
    w->probe = (u8)((shed ? 1u : 0u) | ((gov_lv[GL_SEAM] & 7u) << 1) | (judged ? (ok + 1u) << 4 : 0u));   /* (bits 1-3: the GL_SEAM step, ; the GEAA lever since , max 7) */
    w->under_s = (u8)(gw_under / 500000u);
    w->ph_lgt = (u16)gph_avg[GM_LGT_]; w->ph_dec = (u16)(gph_avg[GM_DC1_] + gph_avg[GM_DC2_]); w->ph_spl = (u16)gph_avg[GM_SPL_];
    { u32 s = 0; for (i = 0; i < GPH_N; i++) s += gph_avg[i]; w->ph_all = s > 65535u ? 65535u : (u16)s; }
    w->probes = (u16)gov_probes; w->kept = (u16)gov_kept;
    { struct tl_ph *p = tl_rec(); p->type = TLR_PH; p->seq = tl_fseq;
      p->pad2[0] = (u16)(gov_gpu_span_last > 65535u ? 65535u : gov_gpu_span_last); p->pad2[1] = (u16)(gov_gpu_busy_last > 65535u ? 65535u : gov_gpu_busy_last); p->pad2[2] = (u16)gov_gpu_meas; p->pad[0] = (u8)(gov_hy_us / 100u > 255u ? 255u : gov_hy_us / 100u); p->pad[1] = (u8)(gov_pp_us / 100u > 255u ? 255u : gov_pp_us / 100u);
      for (i = 0; i < GPH_N; i++) p->ph[i] = gph_avg[i] > 65535u ? 65535u : (u16)gph_avg[i]; }
}
/* governor TICK STUDY (dynamic per-object tick): cycles of object_update's node-matrix call
 * (0x8DDF0 @0x8FC07: animation + node hierarchy) and map reconnect (0x8D760 @0x8FC46), bucketed by
 * [drawn in the last 2 frames][distance from camera 0: < 5 / < 15 / < 40 / >= 40 world units] and object type. */
u32 nm_n[2][4], nm_cyc[2][4], nm_tn[12], nm_tc[12], nm_rn[2][4], nm_rc[2][4];
static int nm_bucket(u32 handle, u32 *seen, u32 *type)
{
    u32 arr = *(const u32 *)0x2FC6AC, hdr, max, i;
    const u8 *h, *o;
    float d[3], dd;
    if (!arr) return -1;
    hdr = *(const u32 *)(arr + 0x34); max = *(const u16 *)(arr + 0x20); i = handle & 0xFFFF;
    if (!hdr || i >= max) return -1;
    h = (const u8 *)(hdr + i * 12); o = *(const u8 * const *)(h + 8);
    if (!o) return -1;
    *type = o[0x64] < 12u ? o[0x64] : 11u;
    *seen = ip_seen ? (u32)ip_was_seen(o, hdr, max) : 0u;
    d[0] = ((const float *)o)[0x50 / 4] - IP_OBS[0]; d[1] = ((const float *)o)[0x54 / 4] - IP_OBS[1]; d[2] = ((const float *)o)[0x58 / 4] - IP_OBS[2];
    dd = d[0] * d[0] + d[1] * d[1] + d[2] * d[2];
    return dd < 25.0f ? 0 : dd < 225.0f ? 1 : dd < 1600.0f ? 2 : 3;
}
void nm_acc(u32 handle, u32 cyc)
{ DEV_SCOPE();
    u32 seen = 0, type = 0; int b = nm_bucket(handle, &seen, &type);
    if (b < 0) return;
    nm_n[seen][b]++; nm_cyc[seen][b] += cyc; nm_tn[type]++; nm_tc[type] += cyc;
}
void nm_racc(u32 handle, u32 cyc)
{ DEV_SCOPE();
    u32 seen = 0, type = 0; int b = nm_bucket(handle, &seen, &type);
    if (b < 0) return;
    nm_rn[seen][b]++; nm_rc[seen][b] += cyc;
}
/* governor type-update study: 0x90950 cycles per object type x [drawn] x [far >= 15 units] */
u32 tu_cyc[12][4], tu_n[12][4];
void tu_acc(u32 handle, u32 cyc)
{ DEV_SCOPE();
    u32 seen = 0, type = 0; int b = nm_bucket(handle, &seen, &type);
    if (b < 0) return;
    b = (int)(seen * 2u + (b >= 2 ? 1u : 0u));
    tu_cyc[type][b] += cyc; tu_n[type][b]++;
}
#endif
