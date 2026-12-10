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
 * stops and no PC was ever heard during it, the asm side writes the ring to D:\h720dev\telem\telemNNNN.bin (same batch
 * format: the old tools/telem_parse.py read either, archived in #634 S9).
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
u8  telem_flush_req;                      /* 1 -> asm writes the ring to D:\h720dev\telem\telemNNNN.bin, clears */
u32 telem_ring_ptr, telem_ring_head, telem_ring_n;  /* for the asm file writer */
u32 telem_stat[4];                        /* overlay: batches sent, client (ip), last error (step << 16 | WSA code), socket errors */
u32 telem_rx;                             /* datagrams received (any) */
/* network (62_telem.asm tl_ipout / tl_udpin read and write these; network byte order) */
u32 telem_my_ip;                          /* the console's LAN IP (PC hello 'H' + u32), source of our datagrams */
u32 telem_pc_ip;                          /* sender of the last 'HTLM' datagram (tl_udpin) */
u8  telem_pc_mac[8];                      /* its MAC (ethernet source) */
u8  telem_pc_mac_ok;
u32 telem_tx_uni, telem_tx_bc;            /* datagrams sent unicast to the PC / broadcast (tl_ipout) */
u8  telem_reboot_req, telem_shot_req;     /* PC cmd 5 / 6 -> asm telem_file_tick: cold reboot (-> dashboard) / screenshot */
u8  telem_autorecover = 1;                /* PC cmd 15: relaunch ourselves after a crash (dw_leave, dw_fire.c) */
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
/* (telem only): breadcrumbs a hung game thread leaves behind, read with epeek from XNet's RX DPC (xbx status now
 * when the game thread is stuck). telem_where = the telem step the game thread is in (TW_*; 0 = outside the telem code,
 * i.e. in Halo / D3D / another hook), telem_where_p = telem_presents when it was set. telem_rxlog = the last 8 PC
 * datagrams handled on the game thread: {presents, kind | sub << 8 | length << 16, payload bytes 5..12}. Writes only:
 * nothing reads them on the console. PC cmd 18 val 'HANG' = a deliberate game-thread hang (interrupts on, PASSIVE_LEVEL,
 * DPCs run: eping answers, presents frozen) for the escalation experiment (it was the agent GUARD 'E' 'X' relaunch, removed in #634 S9). */
#define TW_TICK   1u                      /* telem_net_tick, before the PC's datagrams */
#define TW_POLL   2u                      /* tl_poll between datagrams */
#define TW_RX     0x100u                  /* | kind: handling one PC datagram (TW_RX | 'Z' = a directory listing ...) */
#define TW_SEAM   4u
#define TW_BURST  5u
#define TW_HANG   0xDEADu                 /* the deliberate hang (cmd 18) */
u32 telem_where, telem_where_p, telem_rxlog[8][4], telem_rxlog_i;
u8 telem_hang_req;                        /* the old PC cmd 18 (global: xbx sets it by symbol) */
u32 telem_bugcheck_req;                   /* T1 : poke 'BUGC' = KeBugCheckEx, 'IRQL' = bad read at DISPATCH (next Present) */
static void tl_at(u32 w) { telem_where = w; telem_where_p = telem_presents; }
u8  telem_rec_on, telem_play_on;          /* symbol pokes (xbx poke; the old PC commands 8 / 9 went in #634 S9) (the BACK+LEFT / BACK+RIGHT pad toggles went in , the last pad combos in 077) */
u32 telem_rec_n, telem_play_idx, telem_play_n, telem_rec_no = 0xFFFFFFFFu, telem_rec_err;
char telem_play_file[48];                 /* PC 'Y': file to play ('' = the last recording) */
u8  telem_play_req;
/* virtual pads on ports 0-3 (docs/modules/dev.md). mask bit p = a fake pad may fill port p
 * (a real pad in it wins), excl bit p (with mask) = the real pad of p is ignored too, want = asm-side scratch (tl_xgdc
 * -> tl_xopen: the next open of p is the fake). inj[p] = the PC-input mailbox of port p, written with `xbx poke`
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
static u8 *tl_rx;                         /* receive buffer (title heap; 1 KB, the old upload chunk size) */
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
/* replies (the H hello / P ping answer; the peek and upload replies went in #634 S9) */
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
    telem_stat[0]++;                      /* #634: batches made; they are no longer pushed to the PC over 7720 (xbx telem pulls them, xs.c) */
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

/* PC -> console packets on UDP 7720: 'HTLM' + kind. H hello, P ping -> the console replies 'HTLM' 'p' + telem_stat (xbx link probe).
 * #634: nothing else is read from this port any more; the commands are xl ops (src/dev/xl, UDP 7721). The control words they used to set
 * (telem_on, telem_hang_req, dk_req, tl_crash_test, telem_mbench_va, telem_autorecover ...) stay pokeable by symbol (xbx poke). */
static void tl_launch_prep(const char *name);
extern u32 dk_req;                         /* disk_sim.c (#258): the slow-disk mode request, mode + 1 */
static void tl_pong(struct ws_sockaddr_in *to);
static u32 tl_readable(u32 addr, u32 len);
static void tl_send(const void *b, u32 n, struct ws_sockaddr_in *to);
/* ---- Code poke. The stock image's code is read-only: .text VA 0x11000..0x180E40 (XBE flags 0x16 = executable, not writable) and
 * XNET..BINK32M 0x1AF3E0..0x1CF4E0 (re/names.tsv xbe_text_section / xbe_xnet_section); a plain store into it faults (CR0.WP is set).
 * So do the read-only data sections .rdata 0x1D6620..0x1F1250 and DOLBY 0x3A5FA0..0x3ACD38 (flags 0x6; xbe_rdata_section /
 * xbe_dolby_section): a plain poke refuses all four (tl_ro; xl.c).
 * Like the mod's own patches (10_core_hooks.asm install_mem_handler_patch, dw_detect.c dw_patch): interrupts off, CR0.WP (bit 16) cleared
 * around the store, CR0 and EFLAGS back. Never faults: out of range or a page MmIsAddressValid refuses = an error status, nothing written.
 * The writer is xl op 5 (xl_op_cpoke, xl.c; it replaced the telem 'K' command and tl_codepoke, removed in #634 S9): u32 addr, u16 len (1..64),
 * bytes -> status 0 ok, 1 outside [TL_CODE_LO, TL_CODE_HI) (the image below .data), 2 page not present, 3 bad length, 4 read-back differs,
 * 5 the xl hook site, 6 xl's own memory. */
#define TL_CODE_LO 0x10000u
#define TL_CODE_HI 0x1F1260u
#define TL_TEXT_LO 0x11000u
#define TL_TEXT_HI 0x180E40u
#define TL_LIB_LO 0x1AF3E0u                  /* XNET + BINK* sections: executable, not writable either (the image ranges xbx knows from the xl hello) */
#define TL_LIB_HI 0x1CF4E0u
#define TL_RDATA_LO 0x1D6620u                /* .rdata and DOLBY: read-only data (flags 0x6) */
#define TL_RDATA_HI 0x1F1250u
#define TL_DOLBY_LO 0x3A5FA0u
#define TL_DOLBY_HI 0x3ACD38u
static u32 tl_overlaps(u32 a, u32 l, u32 lo, u32 hi) { return l && a < hi && (a >= lo || l > lo - a); }   /* [a, a + l) meets [lo, hi), no u32 wrap */
static u32 tl_ro(u32 a, u32 l)                /* [a, a + l) touches a read-only section of the image (the xl hello reports the same ranges to xbx) */
{
    return tl_overlaps(a, l, TL_TEXT_LO, TL_TEXT_HI) || tl_overlaps(a, l, TL_LIB_LO, TL_LIB_HI) ||
           tl_overlaps(a, l, TL_RDATA_LO, TL_RDATA_HI) || tl_overlaps(a, l, TL_DOLBY_LO, TL_DOLBY_HI);
}
static void tl_poll(void)
{
    u8 sbuf[64], *buf = tl_rx ? tl_rx : sbuf; s32 bufn = tl_rx ? TL_RXN : (s32)sizeof sbuf;
    struct ws_sockaddr_in from; s32 fl = sizeof from, n, guard = 8;
    if (tl_sock == -1) return;
    while (guard--) {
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
        tl_client_age = 0; tl_client_ticks = 0;   /* (#634: no tl_vp_age here: the pads' watchdog belongs to xq; no seen-this-capture here: only a ring pull counts, xs.c) */
        if (buf[4] == 'H' && n >= 9 && *(u32 *)(buf + 5)) telem_my_ip = *(u32 *)(buf + 5);   /* hello carries our IP */
        /* #634: port 7720 now answers only the link-probe ping: 'H' hello / 'P' ping -> 'p' pong (xbx link probe). Every command that
         * used to follow (C toggles, U/G/Z/D files, L map, Y play, F scene, X launch, K/M/W poke, O/Q port I/O, I pad) is gone: xbx does them over xl (7721). */
        if (buf[4] == 'H' || buf[4] == 'P') tl_pong(&from);       /* answer every hello (1/s), so the PC hears us at once */
        tl_at(TW_POLL);
    }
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

u32 telem_up_got, telem_up_size;          /* the pong still carries them (always 0 since #634: the 'U' upload is gone, xw.c puts files) */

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
 * Stop -> D:\h720dev\rec\recNNNN.inp (64-byte header 'HREC' + samples) and kept in memory for playback. Playback replaces the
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
    void *h = 0; char nm[32] = "h720dev\\rec\\rec0000.inp"; u32 no; s32 r = -1; struct tl_iosb io;     /* #700: D:\h720dev\rec\ (devdir.c: the oldest go beyond DD_CAP_REC) */
    u32 rs = dd_room("rec", DD_CAP_REC, 0, 0x100000u);
    if (rs) { telem_rec_err = 0x80000000u | rs; return; }
    for (no = telem_rec_no + 1u; no < 10000u; no++) {
        nm[15] = (char)('0' + no / 1000); nm[16] = (char)('0' + no / 100 % 10); nm[17] = (char)('0' + no / 10 % 10); nm[18] = (char)('0' + no % 10);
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
    dwi_pad(st, port);                                          /* #682: the input log / dev replay sees (and in replay replaces) the final pad */
}

/* ---- DEV SCENES (the xl frame queue, xq.c ops scene / map / good set, calls tl_scene_do; #634: the old 'F' packet is gone) copies between the console's ONE core slot (d:\core\core.bin) and a
 * scene fixture D:\h720dev\scenes\<name>.bin (name [A-Za-z0-9_-]{1,32}; #700: the dev root's owning folder, devdir.c; status 9 = the folder is at its stop, 10 = the volume is under its free-space floor), and promotes a build to good.xbe (mode 'G').
 *   mode 'L' (load): scene -> core slot (the caller then pokes core_load)      mode 'S' (save): core slot -> scene
 * status 0 ok (value = bytes), 1 bad request, 2 busy (a core
 * request byte pending), 3 source open failed (value = NTSTATUS), 4 source is not exactly
 * TL_CORE_SIZE bytes (value = bytes seen), 5 temp create failed, 6 read / write / flush failed, 7 rename failed,
 * 8 no memory.
 * Safe by construction: the source is copied into a TEMP file next to the destination, the bytes are
 * COUNTED (the size query is not trusted, Hardware: ), flushed, and only then renamed over the destination
 * (ReplaceIfExists). The destination is therefore the old file or the complete new one. If the kernel refuses the
 * replace with a NAME COLLISION (0xC0000035, only that), once: delete the destination and rename without replace (via = 1); if that rename fails too (status 7)
 * the temp file is KEPT (the only complete copy); any other rename error is status 7 with the destination untouched, and in every other failure the temp is deleted and the destination was
 * never touched. Runs on the game thread (tl_poll is called from Present) like Halo's own core_save / core_load,
 * so the two cannot overlap; the frame stalls for the 3.4 MB copy (dev builds only). */
#define TL_CORE_SIZE 0x345000u
#define TL_UPBUF 0x10000u                 /* the copy buffer (title heap, on first use) */
static u8 *tl_scbuf;
typedef s32 (KS *k_qdir_t)(void *, void *, void *, void *, struct tl_iosb *, void *, u32, u32, void *, u32);   /* NtQueryDirectoryFile (xw.c lists with it) */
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
    void *hs = 0, *hd = 0, *hx = 0; struct tl_iosb io; s32 r; u32 total = 0, st = 0, keep = 0, n; u8 *b = tl_scbuf;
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
/* the copy of PC 'F' (and of the xl frame queue, #631): mode 'L' / 'S' / 'G', the name nm (already checked), the status (see above) and its value / via */
static u32 tl_scene_do(u32 mode, const char *nm, u32 *valp, u32 *viap, u32 st)
{
    char sc[64], src[64], tmp[64], dst[64]; u32 val = 0, via = 0;
    if (!st && (*(volatile u8 *)0x2E36B5 || *(volatile u8 *)0x2E36B6)) st = 2;               /* core_save / core_load pending */
    if (!st && !tl_scbuf) { tl_scbuf = EXALLOC(TL_UPBUF); if (!tl_scbuf) st = 8; }
    if (!st) {
        hg_hold++;                                                                     /* the copy stalls the frame (watchdog: long limit) */
        str_cat(sc, str_cat(sc, 0, "\\??\\D:\\h720dev\\scenes\\"), nm);               /* \??\D:\h720dev\scenes\<name> (#700: the owning folder; was D:\scene_<name>) */
        if (mode == 'S') { u32 rs = dd_room("scenes", 0, DD_HARD_SCENES, TL_CORE_SIZE); if (rs) { st = rs; val = 0; } }   /* the folder exists, is under its stop and the volume keeps its floor */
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
        if (mode != 'G' && !st) st = tl_scene_copy(src, tmp, dst, mode == 'L', &val, &via);
        hg_hold--;
    }
    *valp = val; *viap = via;
    return st;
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
    *(u16 *)(rep + 57) = *(u16 *)0x2DEA24; *(u16 *)(rep + 59) = 0;
    if (tl_src.tag) for (i = 0; i < 23u && tl_src.tag[i]; i++) rep[61 + i] = (u8)tl_src.tag[i];
    *(u32 *)(rep + 85) = telem_presents; *(u32 *)(rep + 89) = telem_up_got; *(u32 *)(rep + 93) = telem_up_size;
    *(u32 *)(rep + 97) = telem_rx; *(u32 *)(rep + 101) = telem_tx_uni + telem_tx_bc;
    rep[105] = telem_rec_on; rep[106] = telem_play_on; *(u16 *)(rep + 107) = (u16)telem_rec_no;
    *(u32 *)(rep + 109) = telem_rec_n; *(u32 *)(rep + 113) = telem_play_idx; *(u32 *)(rep + 117) = telem_play_n;
    *(u32 *)(rep + 121) = tl_ticks(); *(u32 *)(rep + 125) = telem_rec_err;
    tl_send(rep, sizeof rep, to);
}

/* #671 (#659 S2): the fatal trap report, the KeBugCheck record page and its canary (the old "FATAL TRAP REPORT" block: tl_freport, tl_kbc_arm, tl_kbc_tick, the B40K page and D:\crash.log
 * history) are gone: every detector ends in dw_fire (src/dw/dw_fire.c) and the next boot writes D:\crashes\<id>\report.txt (src/dw/dw_boot.c). What stays here is the hook the asm
 * telem_kexec calls before a quick reboot (the kernel and its patched export bytes survive it). */
#ifdef FLIGHTREC
extern volatile u32 fr_current, fr_depth, fr_ring_i, fr_ids[16];   /* fr.c (trap163.c, included before it, reads them) */
extern u32 fr_game_ticks;
#endif
static u32 tl_fhex(u8 *d, u32 cap, u32 k, const char *tag, u32 v)   /* "<tag>xxxxxxxx" appended at d[k] (hex, lower case); the text writers of the flight recorder use these */
{
    u32 i;
    while (*tag && k < cap - 10u) d[k++] = (u8)*tag++;
    if (k >= cap - 10u) return k;
    for (i = 0; i < 8u; i++) { u32 x = (v >> (28u - 4u * i)) & 15u; d[k++] = (u8)(x < 10u ? '0' + x : 'a' + x - 10u); }
    return k;
}
static u32 tl_fstr(u8 *d, u32 cap, u32 k, const char *s) { while (*s && k < cap - 2u) d[k++] = (u8)*s++; return k; }
void dk_stop(void);                       /* disk_sim.c (#258) */
static void dk_restore(void);             /* disk_sim.c (#258): the HDD driver's dispatch pointers back before the reset */
void telem_kbc_unhook(void)
{
    dk_stop();                                /* #258: the slow-disk hook and thread out first (no asm line: telem_kexec already calls this before the quick reboot) */
    dw_unhook();                              /* KeBugCheckEx / KeBugCheck bytes back (dw_detect.c) */
}

/* every Present (asm telem_file_tick): the network runs in menus and loads too, not only in a level */
/* SURVIVABILITY: relaunch this same .xbe without anyone at the console.
 *  - crash / kernel stop / hang: dw_fire (src/dw/dw_fire.c) -> telem_kexec -> quick reboot into ourselves (no dashboard); the PC 'E' 'X' trigger went in #634 S9.
 * The launch page (LaunchDataPage format: u32 type, path 'dir;name' at +8) is built once ahead of time (persistent
 * contiguous page): at crash / DPC time only the kernel pointer is set (no allocation at a bad moment). dw_fire reads tl_self_ldp, telem_autorecover and telem_kexec_addr.
 * The streak rule (DW_STREAK_MAX fires in a row without a healthy boot -> the SMC reset instead) replaces the old "not within 1200 Presents of boot". */
static u8 *tl_self_ldp;
static void tl_self_prep(void)
{
    if (!tl_self_ldp) tl_self_ldp = fx_ldp(0, 0, 0);               /* fsx.c: "<dir>;<own name>" */
}
/* #674 review fix: the relaunch of the dw-off fallback only (ini dw=0 / arena refused: dw_exc returned 0, so crash_filter wrote D:\crash.log). With dw armed dw_exc never returns and dw_leave relaunches.
 * 1 = armed (the caller jumps to telem_kexec), 0 = do not (too early / no page / off). Loop breaker: not within 1200 Presents of boot. */
u32 telem_relaunch_arm(void)
{
    if (!telem_autorecover || !tl_self_ldp || telem_presents < 1200u || !telem_kexec_addr) return 0;
    *(u8 **)kx_export(164) = tl_self_ldp;
    telem_relaunches++;
    hg_crashed();                                                    /* #150: the boot guard's crash mark (PASSIVE only: the crash catcher) */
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
#include "xl/xl.c"                      /* #626: the xl link, UDP 7721 (receive hook in XNet's ip_input, own transmit pool) */
#include "psub.c"                     /* #268: half-step player biped measurement behind the psub_cmd poke (run-time patches) */
#include "i303.c"                       /* #303: interpolation stage rows, written beside the #291 row (s291.c calls it) */
#include "s291.c"                       /* #291: per-frame inventory of the node-matrix consumers behind the s291_cmd / s291_run pokes */
#ifdef HLPROF
#include "hl315.c"                      /* #315: hot-loop regions + rotating P6 event pairs of the culler and the GEAA passes (hl_cmd / hl_run pokes) */
#endif
void burst_frame(void);                   /* burst.c : frame burst, after every Present */
void ss_poll(void);                       /* shotfs.c : the `ss_prune_keep` mailbox (poke it with xbx), after every Present */
void seam_frame(void);                    /* seam.c : SEAM's telem part: span readback, probe / sweep polling */
#ifdef FLIGHTREC
void t163_tick(void);                     /* trap163.c */
#endif
void dv_avail_sample(void);
void telem_net_tick(void)
{ DEV_SCOPE();
    FR_SCOPE(telem_net_tick);
    telem_presents++;
    dv_avail_sample();
#ifdef FLIGHTREC
    fr_frame();
#endif
    tl_at(TW_TICK);
    if (telem_hang_req) { tl_at(TW_HANG); if (telem_hang_req == 2) K_RAISE(2); for (;;) __asm__ volatile("" ::: "memory"); }   /* experiment only (cmd 18; no PAUSE: check_isa) */
    prof_service();
    if (cbsp_req) { u32 n = cbsp_req; cbsp_req = 0; cbsp_selftest(n > 4096u ? 4096u : n); }
    if (telem_presents == 60u) tl_self_prep();    /* the launch page for dw_fire's quick reboot (#671: was Present 300; ready before the first likely crash) */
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
    xl_tick();                                    /* #626: the xl link (src/dev/xl): install the ip_input hook once, the ARP announce */
    if (psub_cmd) psub_service();               /* #268: arm / disarm the half-step patches (game thread, between ticks) */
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
    tl_recplay_update(tl_ticks());                /* toggles also take effect with no controller read */
    tl_at(TW_SEAM); seam_frame();                 /* before burst_frame (SEAM skips while the burst owns gspan_frame) */
    tl_at(TW_BURST); burst_frame();               /* after the PC's pokes of this Present (tl_poll) */
    ss_poll();                                    /* one compare while idle */
    telem_where = 0;                              /* back in Halo's code */
}
/* per frame, from gov_frame (same arguments) */
static void telem_frame_b(u32 frame_us, u32 cpu_us, u32 gpu_wait_us, u32 gpu_us, u32 target_us, u32 active)
{ DEV_SCOPE();
    u32 i, wa, w0;
    tl_fseq++;
    tl_socket_open();
    tl_poll();
    if (telem_vp.mask | telem_vp.excl | telem_vp.inj[0].n | telem_vp.inj[1].n | telem_vp.inj[2].n | telem_vp.inj[3].n) {
        tl_vp_age += frame_us;               /* watchdog: the PC is gone -> nothing stays taken over */
        if (tl_vp_age > TL_VP_WD_US) { tl_zero(&telem_vp.mask, 2); tl_zero(telem_vp.inj, sizeof telem_vp.inj); }
    }
    if (tl_client.family) { tl_client_age += frame_us; if (tl_client_age > TL_HELLO_US) { tl_client.family = 0; telem_stat[1] = 0; } }
    wa = tl_src.wait_all ? *tl_src.wait_all : 0; tl_wait_pending = wa - tl_wait_prev; tl_wait_prev = wa;
    if (telem_on != telem_on_last) {
        telem_on_last = telem_on;
        if (telem_on) {
            if (!tl_ring) { tl_ring = EXALLOC(sizeof(struct tl_batch) * TL_RING); if (tl_ring) tl_zero(tl_ring, sizeof(struct tl_batch) * TL_RING); telem_ring_ptr = (u32)tl_ring; }
            telem_ring_head = telem_ring_n = 0; tl_client_seen_this_capture = 0;   /* (#634 F2: only a ring pull, xs.c, sets it) */
            { char t[48] = "capture on net=? sock=? err=?"; t[14] = (char)('0' + (HALO_NET_UP ? 1 : 0)); t[21] = (char)('0' + (tl_sock != -1 ? 1 : 0)); t[27] = (char)('0' + (telem_stat[3] > 9 ? 9 : telem_stat[3]));
              tl_event(1, (u8)(tl_sock != -1), HALO_NET_UP, tl_src.slow_pm ? *tl_src.slow_pm : 0, tl_src.tsc_per_us ? *tl_src.tsc_per_us : 0, t); }
        } else {
            tl_event(2, 0, 0, tl_bseq, telem_ring_n, "capture off");
            tl_flush_batch();
            if (!tl_client_seen_this_capture && tl_ring && telem_ring_n) telem_flush_req = 1;   /* asm: ring -> D:\h720dev\telem\telemNNNN.bin */
        }
    }
    if (!telem_on) return;
    w0 = rdtsc32();                               /* #633: the record writes below, xs.rec_* */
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
    w0 = rdtsc32() - w0; xs_rn++; xs_rsum += w0; if (w0 > xs_rmax) xs_rmax = w0;
}
/* #633: what telem_frame costs per Present as a whole (the socket / poll work, the capture edge, the record writes), split by capture off / on: xs.c counters xs.wr_* (calls,
 * cycles, worst, the last). xs.rec_* (above) is the record writes alone: the two frame / cpu records written into the batch ring and, one Present in eight, the batch flush. */
static void telem_frame(u32 frame_us, u32 cpu_us, u32 gpu_wait_us, u32 gpu_us, u32 target_us, u32 active)
{
    u32 t0 = rdtsc32(), dt, w = telem_on ? 1u : 0u;
    telem_frame_b(frame_us, cpu_us, gpu_wait_us, gpu_us, target_us, active);
    dt = rdtsc32() - t0; xs_wlast = dt; xs_wn[w]++; xs_wsum[w] += dt; if (dt > xs_wmax[w]) xs_wmax[w] = dt;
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
