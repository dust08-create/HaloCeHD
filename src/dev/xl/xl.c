/* xl.c - #626 (parent #624 S2): the console side of the new PC link `xl`, UDP port 7721, beside telem.c (port 7720 stays as it is).
 * TELEM builds only (telem / study / ptagent), #included by telem.c after psub.c; release and playtest have none of it. No new asm (D-arch-129):
 * the hook stub is a naked C function, installed at run time from C (the game thread, telem_net_tick) like psub.c.
 *
 * Receive: a 5-byte jump (+ 1 nop) over the 6 displaced entry bytes of XNet's ip_input 0x1B2A40 (`55 8B EC 83 EC 0C`: push ebp / mov ebp,esp /
 * sub esp,0xC; ecx = instance, [esp+4] = pkt, ret 4; the stock path resumes at 0x1B2A46). xl_rx looks at the datagram first: UDP to port 7721
 * is ours (served right here in the receive DPC, so it answers during level loads, the intro video and a hung game thread) and the stub
 * returns `ret 4` (the stock drop path does the same); everything else runs the stock code.
 * Transmit: whole Ethernet frames from our own pool of 128 slots straight into xnet_tx_queue 0x1B3FE9 (flag 0x800), a real UDP checksum.
 *
 * Datagram = 16-byte header {u32 magic 'XLNK', u8 version, u8 op, u16 flags, u32 session, u32 sequence} + payload <= 1400 B. A reply echoes
 * op / session / sequence with flags bit 0 set; its payload starts with u32 status (0 ok). The PC picks the session id (nonzero) in its hello.
 * Per session the last 32 small replies are cached by sequence: a resent sequence replays the stored reply and is never executed again
 * (a reply over XL_CMAX bytes, i.e. a big peek, is not cached: peek is idempotent and is re-run).
 * Ops: 1 hello, 2 status, 3 peek (batched), 4 poke (batched), 5 cpoke (code poke, CR0.WP path; the old telem 'K' tl_codepoke it replaced was removed in #634 S9), 6 reboot (mode 0 only: telem_reboot_req, the game thread's SMC cold boot; a 0xCF9 reset from the DPC locked the console on hardware, so it is gone).
 * pkt (the receive packet): +0 IP header pointer (the 14 B Ethernet header precedes it), +4 u16 the RECEIVED length from the IP header on (XNet checks
 * the header's total length against it at 0x1B2AA0, then overwrites it with the total length), +6 flags.
 * #629: ops 7 job, 8 poll, 9 jobend (a worker thread runs ls / rm / df / hash / copy / rename / mkdir / put / get), 10 getreq / 11 getdata, 12 putdata, 13 putsync
 * (the windowed bulk path, bundles, the storage guard): xw.c has the format and the rules. Ops 8 and >= 10 bypass the reply cache.
 * #631: ops 14 queue, 15 qstat, 16 gblk (the reply data comes as op 17 datagrams), 18 launch: the frame queue, pads, grab, scene / map (xq.c has the wire format).
 * OP 18 LAUNCH (a quick reboot into an image of the folder of the running xbe): payload = the file name, ASCII, at most 15 bytes, NUL ended or the end of the payload; only
 *   "test.xbe", "dev.xbe", "good.xbe" (case ignored), anything else is refused with status 0x53 and nothing happens. Reply {u32 status}: 0 = accepted, sent BEFORE the reboot. The game thread
 *   (the next Present) checks that D:\<name> opens (else xq_lstat 0x54: no reboot), builds the LaunchDataPage (tl_launch_prep) and the asm telem_file_tick runs hg_planned + the quick reboot in the
 *   same Present, so the console goes silent within one frame (~35 ms) and the new image's hello (new boot id, its tag) answers about 20-35 s later. The status tail (after the xq words) has the
 *   launch word: byte 0 = 0 none / 1 requested and the page is set / 0x54 file missing / 0x55 no page, bit 8 = waiting for the game thread.
 *   The PC must wait for any xw job (put, copy, rename, hash ...) to end before it sends op 18: the reboot cuts a running job off (a .tmp file stays), and nothing here waits for the worker.
 *   Boot guard (hang.c): hg_planned ends the launching image's attempt as BG_PLANNED (not bad). The launched image writes its own pending record ("test.xbe|tag", state 1) and the record is
 *   healthy after 60 s + 600 Presents + a load. If test.xbe dies before that, the modchip's next boot is dev.xbe (the old image): its id differs from the pending one, so nothing is marked bad and it
 *   boots on; only a crash-catcher relaunch of test.xbe itself marks "test.xbe|tag" bad and the second boot launches good.xbe. dev.xbe is never marked bad by a failed test.xbe.
 * #633: ops 19 sinfo, 20 spull: the stream registry (xs.c): every stream's name, record size and field schema, and any stream pulled by cursor (answered afresh, never cached).
 * ARP: the console has no ARP responder, so on hello and then every 0.5 s while a session is active it sends an unsolicited ARP reply to the PC
 * (tha = the PC's MAC, learned from the request frame), so the PC can send unicast.
 * Everything in the DPC path is integer code (no SSE / MMX: the interrupted thread's state is unknown). The one-ones-complement checksum is a
 * 32-bit add loop: MMX would need fnsave / frstor around it on a DPC (the game thread owns the x87 state), which costs more than the loop. */
#define XLF __attribute__((section("xlcode")))      /* every xl / xw function (prefix added to each definition) */
#define XLD __attribute__((section("xldata")))      /* every xl / xw writable static */
#ifdef TELEM
#pragma GCC push_options
#pragma GCC target("general-regs-only")
#pragma GCC optimize("no-tree-vectorize")

#define XL_PORT    7721u
#define XL_MAGIC   0x4B4E4C58u            /* 'XLNK' */
#define XL_VER     1u
#define XL_HDR     16u
#define XL_MAXP    1400u                  /* payload bytes after the header */
#define XL_TXN     128                    /* our own transmit frames */
#define XL_TXSZ    1536
#define XL_NSESS   4
#define XL_NC      32                     /* cached replies per session */
#define XL_CMAX    176u                   /* header + payload of a cacheable reply */
#define XL_F_REPLY 1u
#define XL_HOOK_VA 0x1B2A40u
#define XL_ACT_US  2000000u               /* a session is active 2 s after its last request (the TSC runs at 1.4 GHz: u32 cycles wrap after 3 s) */
#define XL_ARP_US  500000u
#define XL_E_NOSESS 0x10u
#define XL_E_BAD    0x11u
#define XL_E_OP     0x12u
#define XL_E_BIG    0x20u

/* #631 (S6): one frame-queue entry (xq.c has the kinds and the rules): applies on the game thread at the first Present >= frame */
#define XQ_N 64u
#define XQ_D 104u
struct xq_e { u32 frame, id, seq, b; u16 a; u8 kind, fl; volatile u8 used; u8 dlen; u16 pad; u8 d[XQ_D]; };

struct xl_cent { u32 seq; u16 len; u16 pad; u8 d[XL_CMAX]; };
struct xl_sess { u32 id; u32 last; u8 act, pad[3]; struct xl_cent c[XL_NC]; };
struct xl_mem { u8 tx[XL_TXN * XL_TXSZ]; struct xl_sess s[XL_NSESS]; u8 rb[XL_TXSZ]; struct xq_e q[XQ_N]; };

XLD static struct xl_mem *xl_m;
XLD u32 xl_ret = XL_HOOK_VA + 6u;             /* where the stub resumes the stock ip_input (read by the naked stub) */
XLD u32 xl_state;                             /* 0 not tried, 1 hook installed, 0xE000000n refused: n = 1 memory, 2 unreadable / entry bytes differ, 3 no read-back */
XLD u32 xl_boot_id, xl_my_ip, xl_pc_ip, xl_last_arp;
XLD u32 xl_cnt[10];                           /* rx, tx, replays, bad checksum, bad request, tx drops, arps, hellos, rx broadcast, no session */
XLD u8  xl_pc_mac[6]; XLD u8 xl_pc_ok; XLD u16 xl_pc_port;   /* the last client: MAC from the frame's source, UDP port as the network order bytes */
XLD static u32 xl_txi, xl_ipid;
XLD u32 xl_heard, xl_qhalf; XLD static u32 xl_qacc;   /* #662: any xbx request heard ever; half-seconds since the last one (the overlay shows it; counted in xl_tick) */
typedef u8 (KS *xl_valid_t)(void *);
XLD static xl_valid_t xl_valid;

/* the displaced entry bytes of xnet_ip_input, checked before the patch is written */
static const u8 xl_stock[7] = { 0x55, 0x8B, 0xEC, 0x83, 0xEC, 0x0C, 0x57 };
/* read-only ranges of the image (what a plain poke refuses): tl_ro's four ranges */
static const u32 xl_ro[8] = { TL_TEXT_LO, TL_TEXT_HI, TL_LIB_LO, TL_LIB_HI, TL_RDATA_LO, TL_RDATA_HI, TL_DOLBY_LO, TL_DOLBY_HI };
static const char xl_opnames[] = "\001hello\0\002status\0\003peek\0\004poke\0\005cpoke\0\006reboot\0\007job\0\010poll\0\011jobend\0\012getreq\0\013getdata\0\014putdata\0\015putsync\0\016queue\0\017qstat\0\020gblk\0\021gdata\0\022launch\0\023sinfo\0\024spull";
#define XL_NOPS 20u

XLF static void xl_cpy(void *d, const void *s, u32 n)
{
    u32 q = n >> 2;
    __asm__ volatile("cld; rep movsl" : "+D"(d), "+S"(s), "+c"(q) :: "memory");
    n &= 3u; __asm__ volatile("rep movsb" : "+D"(d), "+S"(s), "+c"(n) :: "memory");
}
XLF static u32 xl_us(u32 us)                  /* us -> TSC cycles; the rate is capped so 2 s (XL_ACT_US) cannot pass 2^32 */
{
    u32 k = pf_tsc_us ? pf_tsc_us : 733u;
    return us * (k > 2147u ? 2147u : k);
}
XLF static u32 xl_readable(u32 a, u32 len)
{
    u32 p, last;
    if (!len) return 1;
    last = a + len - 1u;
    if (last < a || a < 0x10000u || !xl_valid) return 0;
    for (p = a & ~0xFFFu; ; p += 0x1000u) {
        if (!xl_valid((void *)p)) return 0;
        if (p >= (last & ~0xFFFu)) break;
    }
    return 1;
}

/* ones-complement sum (not complemented) of n bytes on top of acc; 32-bit loads, the carries are caught in a u64 */
typedef unsigned long long xl_u64;
XLF static u32 xl_sum(const u8 *b, u32 n, xl_u64 acc)
{
    while (n >= 4u) { acc += *(const u32 *)b; b += 4; n -= 4u; }
    if (n >= 2u) { acc += *(const u16 *)b; b += 2; n -= 2u; }
    if (n) acc += *b;
    while (acc >> 16) acc = (acc & 0xFFFFu) + (acc >> 16);
    return (u32)acc;
}
/* UDP checksum over pseudo header (src, dst ip as stored, proto 17, udp length) + udp (checksum field as it is) */
XLF static u32 xl_udpsum(const u8 *ip, const u8 *udp, u32 ulen)
{
    xl_u64 acc = (xl_u64)*(const u32 *)(ip + 12) + *(const u32 *)(ip + 16) + 0x1100u + (((ulen & 0xFFu) << 8) | (ulen >> 8));
    return xl_sum(udp, ulen, acc);
}

/* ---- transmit: a frame of our own pool into the XNet TX queue */
XLF static s32 xl_frame(const u8 *dmac, const u8 *pl, u32 n, u16 etype, u32 dip, u16 dport, u8 arp, const u8 *pl2, u32 n2)
{
    u8 *inst = XN_INST, *slot = 0, *f, *ip, *udp; struct tl_pkt *p; struct xl_mem *m = xl_m; u32 i, k, sum, n1 = n; u8 irql;
    if (!inst || !m) return -1;
    n += n2;                                                               /* the datagram = pl (n1) then pl2 (n2): the bulk blocks go from the ring without a staging copy */
    if (n > XL_TXSZ - 80u) return -1;
    irql = K_RAISE(2);                                                     /* the slot claim and the queueing at DISPATCH_LEVEL (the RX DPC and the game thread both send) */
    for (k = 0; k < XL_TXN; k++) { i = (xl_txi + k) & (XL_TXN - 1); if (!m->tx[i * XL_TXSZ]) { slot = m->tx + i * XL_TXSZ; xl_txi = i + 1u; break; } }
    if (!slot) { K_LOWER(irql); xl_cnt[5]++; return -1; }
    slot[0] = 1; p = (struct tl_pkt *)(slot + 4); f = slot + 32; ip = f + 14; udp = ip + 20;
    xl_cpy(f, dmac, 6); xl_cpy(f + 6, inst + 0x1C0, 6); f[12] = (u8)(etype >> 8); f[13] = (u8)etype;
    if (arp) {                                                            /* 28 B ARP reply + 18 B pad = a 60 B frame */
        for (i = 0; i < 46u; i++) ip[i] = 0;
        ip[1] = 1; ip[2] = 8; ip[4] = 6; ip[5] = 4; ip[7] = 2;
        xl_cpy(ip + 8, inst + 0x1C0, 6); *(u32 *)(ip + 14) = xl_my_ip; xl_cpy(ip + 18, dmac, 6); *(u32 *)(ip + 24) = dip;
        p->len = 46;
    } else {
        for (i = 0; i < 20u; i++) ip[i] = 0;
        ip[0] = 0x45; ip[2] = (u8)((28u + n) >> 8); ip[3] = (u8)(28u + n); ip[4] = (u8)(xl_ipid >> 8); ip[5] = (u8)xl_ipid; xl_ipid++;
        ip[8] = 64; ip[9] = 17; *(u32 *)(ip + 12) = xl_my_ip; *(u32 *)(ip + 16) = dip;
        sum = xl_sum(ip, 20, 0); *(u16 *)(ip + 10) = (u16)~sum;
        udp[0] = (u8)(XL_PORT >> 8); udp[1] = (u8)XL_PORT; *(u16 *)(udp + 2) = dport;
        udp[4] = (u8)((8u + n) >> 8); udp[5] = (u8)(8u + n); udp[6] = udp[7] = 0;
        xl_cpy(udp + 8, pl, n1); if (n2) xl_cpy(udp + 8 + n1, pl2, n2);
        sum = ~xl_udpsum(ip, udp, 8u + n) & 0xFFFFu; if (!sum) sum = 0xFFFFu;
        *(u16 *)(udp + 6) = (u16)sum;
        p->len = (u16)(28u + n);
    }
    p->ip = ip; p->flags = 0x0800; p->next = 0; p->done = (void *)tl_tx_done;
    XN_TXQ(inst, p, 0xFFFFFFFFu);
    K_LOWER(irql);
    xl_cnt[1]++;
    return 0;
}
XLF static s32 xl_send(const u8 *pl, u32 n)
{
    if (!xl_pc_ok || n > XL_HDR + XL_MAXP || !xl_my_ip) return -1;
    return xl_frame(xl_pc_mac, pl, n, 0x0800u, xl_pc_ip, xl_pc_port, 0, 0, 0);
}
XLF static void xl_arp(void)
{
    if (!xl_pc_ok || !xl_my_ip) return;
    xl_last_arp = rdtsc32();
    if (!xl_frame(xl_pc_mac, 0, 0, 0x0806u, xl_pc_ip, 0, 1, 0, 0)) xl_cnt[6]++;
}
#include "xw.c"                           /* #629: the worker thread and the bulk path (ops 7 .. 13) */
#include "xq.c"                           /* #631: the frame queue, pads, grab, scene / map load (ops 14 .. 17) */
#include "xs.c"                           /* #633: the stream registry: counters, the telem ring, the profiler and boot records with their schemas (ops 19, 20) */

/* ---- ops: each fills r (the reply payload after the header), returns its length; r[0..3] is the status */
XLF static u32 xl_op_hello(const u8 *q, u32 n, u8 *r)
{
    u32 i = 0, k;
    (void)q; (void)n;
    *(u32 *)r = 0; *(u32 *)(r + 4) = xl_boot_id; *(u16 *)(r + 8) = (u16)XL_VER; *(u16 *)(r + 10) = (u16)XL_MAXP;
    *(u32 *)(r + 12) = pf_tsc_us; *(u32 *)(r + 16) = xl_my_ip; *(u32 *)(r + 20) = 1u | (xw_up == 1u ? 2u : 0u) | 4u | 8u;     /* caps bit 0: ARP announce, bit 1: the worker and bulk ops, bit 2: the frame queue, pads and grab (#631), bit 3: the stream registry (#633) */
    for (k = 0; k < 24u; k++) r[24 + k] = (tl_src.tag && k < 23u && tl_src.tag[k]) ? (u8)tl_src.tag[k] : 0;   /* build tag, 24 B NUL padded */
    *(u16 *)(r + 48) = XL_NOPS;
    for (k = 0; k < sizeof xl_opnames; k++) r[50 + k] = (u8)xl_opnames[k];            /* {op, name, NUL} x XL_NOPS, the last NUL is the array's */
    i = 50u + (u32)sizeof xl_opnames;
    *(u16 *)(r + i) = 4; i += 2;                                                     /* read-only ranges: pokes into them are refused (use cpoke) */
    for (k = 0; k < 8u; k++) { *(u32 *)(r + i) = xl_ro[k]; i += 4; }
    *(u16 *)(r + i) = (u16)XW_BS; *(u16 *)(r + i + 2) = (u16)XW_RB; i += 4;          /* bulk block size and ring blocks (after the ranges) */
    return i;
}
XLF static u32 xl_op_status(u8 *r)
{
    u32 k, i;
    *(u32 *)r = 0; *(u32 *)(r + 4) = telem_presents; *(u32 *)(r + 8) = tl_ticks(); *(u32 *)(r + 12) = *(u32 *)0x1F8C70u;
    *(u32 *)(r + 16) = HALO_NET_UP; *(u32 *)(r + 20) = xl_boot_id;
    xl_cpy(r + 24, (void *)0x2DE9E4u, 32); r[55] = 0;                               /* the map name (the header copy telem's pong carries) */
    for (k = 0, i = 56; k < 10u; k++, i += 4u) *(u32 *)(r + i) = xl_cnt[k];
    *(u32 *)(r + i) = xw_up; i += 4;                                                  /* #629: the worker state, then its counters (see xw_cnt) */
    for (k = 0; k < 12u; k++, i += 4u) *(u32 *)(r + i) = xw_cnt[k];
    for (k = 0; k < 6u; k++, i += 4u) *(u32 *)(r + i) = xw_tm[k];
    *(u32 *)(r + i) = (u32)xw_prio; i += 4;                                           /* the worker's previous priority (8 = normal: it now runs at 7) */
    *(u32 *)(r + i) = xw_fio; i += 4;                                                 /* #631: the worker's file calls in flight (was never read) */
    i += xq_status(r + i);                                                            /* #631: the frame queue (xq.c) */
    return i;
}
XLF static u32 xl_op_peek(const u8 *q, u32 n, u8 *r)
{
    u32 cnt, k, need = 8, o = 8; const u8 *e;
    if (n < 4u) return *(u32 *)r = XL_E_BAD, 4u;
    cnt = *(const u16 *)q;
    if (!cnt || cnt > 64u || n < 4u + cnt * 8u) return *(u32 *)r = XL_E_BAD, 4u;
    for (k = 0, e = q + 4; k < cnt; k++, e += 8) need += 4u + *(const u16 *)(e + 4);
    if (need > XL_MAXP) return *(u32 *)r = XL_E_BIG, 4u;
    *(u32 *)r = 0; *(u16 *)(r + 4) = (u16)cnt; *(u16 *)(r + 6) = 0;
    for (k = 0, e = q + 4; k < cnt; k++, e += 8) {
        u32 a = *(const u32 *)e, l = *(const u16 *)(e + 4), ok = xl_readable(a, l);
        *(u16 *)(r + o) = (u16)(ok ? 0 : 1); *(u16 *)(r + o + 2) = (u16)(ok ? l : 0); o += 4;
        if (ok) { xl_cpy(r + o, (void *)a, l); o += l; }
    }
    return o;
}
__attribute__((used, noinline)) u32 xl_rx(const struct tl_pkt *pk);
__attribute__((naked)) void xl_ipin(void);
/* a plain poke may not touch what keeps the link alive. Every xl / xw function is in the section `xlcode` and every writable static in `xldata` (XLF / XLD below), so the
 * linker's __start_ / __stop_ symbols (C-identifier section names) bound them whatever order the compiler chooses; plus the allocations (xl_m, xw) and xl_tick's page. */
extern u8 __start_xlcode[], __stop_xlcode[], __start_xldata[], __stop_xldata[];
static void xl_tick(void);
XLF static u32 xl_guard(u32 a, u32 l)
{
    u32 e = a + l - 1u, t;
    if (e < a) return 1;
    if (xl_m && a < (u32)xl_m + sizeof *xl_m && e >= (u32)xl_m) return 1;
    if (xw && a < (u32)xw + sizeof *xw && e >= (u32)xw) return 1;
    if (a < (u32)__stop_xlcode && e >= (u32)__start_xlcode) return 1;
    if (a < (u32)__stop_xldata && e >= (u32)__start_xldata) return 1;
    t = (u32)xl_tick & ~0xFFFu;                                                          /* xl_tick is in the section too; its page(s) as well */
    if (a < t + 0x2000u && e >= t) return 1;
    return 0;
}
XLF static u32 xl_op_poke(const u8 *q, u32 n, u8 *r)
{
    u32 cnt, k, o = 8; u32 used;
    if (n < 4u) return *(u32 *)r = XL_E_BAD, 4u;
    cnt = *(const u16 *)q;
    if (!cnt || cnt > 64u) return *(u32 *)r = XL_E_BAD, 4u;
    for (k = 0, used = 4; k < cnt; k++) {                                            /* the whole request must parse before one byte is written */
        if (used + 8u > n) return *(u32 *)r = XL_E_BAD, 4u;
        used += 8u + *(const u16 *)(q + used + 4);
        if (used > n) return *(u32 *)r = XL_E_BAD, 4u;
    }
    *(u32 *)r = 0; *(u16 *)(r + 4) = (u16)cnt; *(u16 *)(r + 6) = 0;
    for (k = 0, used = 4; k < cnt; k++) {
        u32 a = *(const u32 *)(q + used), l = *(const u16 *)(q + used + 4), st = 0; const u8 *d = q + used + 8;
        used += 8u + l;
        if (!l) st = 3;
        else if (tl_ro(a, l)) st = 1;                                               /* read-only image: cpoke */
        else if (xl_guard(a, l)) st = 4;                                            /* our own DPC code pages, the frame pool, the sessions */
        else if (!xl_readable(a, l)) st = 2;
        else xl_cpy((void *)a, d, l);
        *(u16 *)(r + o) = (u16)st; o += 2;
    }
    return (o + 3u) & ~3u;
}
XLF static u32 xl_op_cpoke(const u8 *q, u32 n, u8 *r)
{
    u32 a, l, st = 0, i, cr0, fl; volatile u8 *p;
    if (n < 8u) return *(u32 *)r = XL_E_BAD, 4u;
    a = *(const u32 *)q; l = *(const u16 *)(q + 4); p = (volatile u8 *)a;
    if (!l || l > 64u || l > n - 8u) st = 3;
    else if (a < TL_CODE_LO || a >= TL_CODE_HI || l > TL_CODE_HI - a) st = 1;
    else if (a < XL_HOOK_VA + 6u && a + l > XL_HOOK_VA) st = 5;                      /* our own hook site */
    else if (xl_guard(a, l)) st = 6;                                                 /* our own code pages, the frame pool, the sessions (#631: the same guard as a plain poke; unreachable today, the code range ends below the cave) */
    else if (!xl_readable(a, l)) st = 2;
    if (!st) {
        __asm__ volatile("pushfl; popl %0; cli; movl %%cr0, %1" : "=r"(fl), "=r"(cr0) :: "memory");
        __asm__ volatile("movl %0, %%cr0" :: "r"(cr0 & ~0x10000u) : "memory");
        for (i = 0; i < l; i++) p[i] = q[8 + i];
        __asm__ volatile("movl %0, %%cr0; pushl %1; popfl" :: "r"(cr0), "r"(fl) : "memory", "cc");
        for (i = 0; i < l; i++) { r[8 + i] = p[i]; if (p[i] != q[8 + i]) st = 4; }
    }
    *(u32 *)r = st; *(u16 *)(r + 4) = (u16)((st == 0 || st == 4) ? l : 0); *(u16 *)(r + 6) = 0;
    return 8u + ((st == 0 || st == 4) ? l : 0u);
}

/* ---- one request */
XLF static struct xl_sess *xl_find(u32 id, u32 now, u32 create)
{
    struct xl_mem *m = xl_m; u32 i, best = 0, age = 0, a;
    for (i = 0; i < XL_NSESS; i++) if (m->s[i].id == id) return &m->s[i];
    if (!create) return 0;
    for (i = 0; i < XL_NSESS; i++) {
        a = m->s[i].id ? now - m->s[i].last : 0xFFFFFFFFu;                          /* a free slot first, then the longest idle */
        if (a > age || !i) { age = a; best = i; }
    }
    { struct xl_sess *s = &m->s[best]; u32 j; u8 *z = (u8 *)s; for (j = 0; j < sizeof *s; j++) z[j] = 0; s->id = id; }
    return &m->s[best];
}
XLF static void xl_handle(const u8 *ip, const u8 *udp, u32 n)
{
    const u8 *q = udp + 8; u8 *rb = xl_m->rb, *r = rb + XL_HDR; struct xl_sess *s; struct xl_cent *c;
    u32 op, session, seq, now, rl, due, dst, nocache;
    DEV_SCOPE();
    if (n < XL_HDR || *(const u32 *)q != XL_MAGIC || q[4] != XL_VER) { xl_cnt[4]++; return; }
    op = q[5]; session = *(const u32 *)(q + 8); seq = *(const u32 *)(q + 12);
    xl_pc_ip = *(const u32 *)(ip + 12); xl_cpy(xl_pc_mac, ip - 8, 6); xl_pc_port = *(const u16 *)udp; xl_pc_ok = 1;   /* the last client */
    dst = *(const u32 *)(ip + 16);
    if (dst == 0xFFFFFFFFu) xl_cnt[8]++;
    if (op == 1u && n >= XL_HDR + 4u && *(const u32 *)(q + XL_HDR)) xl_my_ip = *(const u32 *)(q + XL_HDR);   /* the hello names the console's IP */
    else if (!xl_my_ip) xl_my_ip = dst != 0xFFFFFFFFu ? dst : telem_my_ip ? telem_my_ip : 0x144DFEA9u;       /* else the address it used, the old agent's, the default */
    xl_cnt[0]++; xl_heard = 1; xl_qhalf = 0; xl_qacc = 0;
    now = rdtsc32();
    s = session ? xl_find(session, now, op == 1u) : 0;
    *(u32 *)rb = XL_MAGIC; rb[4] = (u8)XL_VER; rb[5] = (u8)op; *(u16 *)(rb + 6) = (u16)XL_F_REPLY; *(u32 *)(rb + 8) = session; *(u32 *)(rb + 12) = seq;
    if (!s) { xl_cnt[9]++; *(u32 *)r = XL_E_NOSESS; xl_send(rb, XL_HDR + 4u); return; }
    s->last = now; s->act = 1;
    due = now - xl_last_arp > xl_us(XL_ARP_US);
    c = &s->c[seq & (XL_NC - 1)];
    nocache = op == 8u || (op >= 10u && op != 14u);                                 /* the bulk data path and the polls are idempotent and always answered afresh; the queue op (14) is not: its reply cache is what stops a resend from queueing twice (#631) */
    if (!nocache && c->len && c->seq == seq) {                                      /* a resent sequence: the stored reply, nothing executed */
        xl_cnt[2]++; if (op == 1u || due) xl_arp();
        xl_send(c->d, c->len); return;
    }
    if (op == 1u) { xl_cnt[7]++; xl_arp(); }                                        /* announce first: the PC can unicast from its next request */
    else if (due) xl_arp();
    switch (op) {
    case 1: rl = xl_op_hello(q + XL_HDR, n - XL_HDR, r); break;
    case 2: rl = xl_op_status(r); break;
    case 3: rl = xl_op_peek(q + XL_HDR, n - XL_HDR, r); break;
    case 4: rl = xl_op_poke(q + XL_HDR, n - XL_HDR, r); break;
    case 5: rl = xl_op_cpoke(q + XL_HDR, n - XL_HDR, r); break;
    case 6:
        if (n - XL_HDR < 4u || *(const u32 *)(q + XL_HDR) != 0x544F4F42u) { *(u32 *)r = XL_E_BAD; rl = 4; }   /* 'BOOT' */
        else if (n - XL_HDR >= 8u && *(const u32 *)(q + XL_HDR + 4)) { *(u32 *)r = XL_E_BAD; rl = 4; }   /* only mode 0: a 0xCF9 reset from the DPC locked the console (hardware 12-08) */
        else { *(u32 *)r = 0; rl = 4; telem_reboot_req = 1; }                        /* the game thread's reboot request: the mod's cold-boot path (SMC reset) */
        break;
    case 7: rl = xw_op_job(q + XL_HDR, n - XL_HDR, r); break;
    case 8: rl = xw_op_poll(q + XL_HDR, n - XL_HDR, r); break;
    case 9: rl = xw_op_jend(q + XL_HDR, n - XL_HDR, r); break;
    case 10: rl = xw_op_getreq(q + XL_HDR, n - XL_HDR, r, session, seq); break;
    case 12: rl = xw_op_putdata(q + XL_HDR, n - XL_HDR); break;
    case 13: rl = xw_op_putsync(q + XL_HDR, n - XL_HDR, r); break;
    case 14: rl = xq_op_queue(q + XL_HDR, n - XL_HDR, r); break;
    case 15: rl = xq_op_qstat(q + XL_HDR, n - XL_HDR, r); break;
    case 16: rl = xq_op_gblk(q + XL_HDR, n - XL_HDR, r, session, seq); break;
    case 18: rl = xq_op_launch(q + XL_HDR, n - XL_HDR, r); break;
    case 19: rl = xl_op_sinfo(q + XL_HDR, n - XL_HDR, r); break;
    case 20: rl = xl_op_spull(q + XL_HDR, n - XL_HDR, r); break;
    default: *(u32 *)r = XL_E_OP; rl = 4; break;
    }
    if (!rl) return;                                                                /* nothing to say (bulk data in, or every block of a request sent) */
    if (!nocache && XL_HDR + rl <= XL_CMAX) { c->seq = seq; c->len = (u16)(XL_HDR + rl); xl_cpy(c->d, rb, XL_HDR + rl); }
    xl_send(rb, XL_HDR + rl);
}

/* the hook's C half: 1 = consumed */
XLF __attribute__((used, noinline)) u32 xl_rx(const struct tl_pkt *pk)
{
    const u8 *ip = pk->ip, *udp; u32 len = pk->len, tot, ul;
    if (len < 28u + XL_HDR || ip[0] != 0x45 || ip[9] != 17 || (ip[6] & 0x3Fu) || ip[7] || ip[22] != (u8)(XL_PORT >> 8) || ip[23] != (u8)XL_PORT) return 0;
    tot = ((u32)ip[2] << 8) | ip[3]; ul = ((u32)ip[24] << 8) | ip[25]; udp = ip + 20;
    if (!xl_m || tot > len || ul != tot - 20u) return 0;
    /* XNet's own IP checks come after this hook, so both checksums are ours: a bad IP header sum, a missing (0) or a wrong UDP sum is dropped */
    if (xl_sum(ip, 20, 0) != 0xFFFFu || !*(const u16 *)(udp + 6) || xl_udpsum(ip, udp, ul) != 0xFFFFu) { xl_cnt[3]++; return 1; }
    dv_avail_sample();
    xl_handle(ip, udp, ul - 8u);
    return 1;
}
XLF __attribute__((naked)) void xl_ipin(void)         /* entry of xnet_ip_input: ecx = instance, [esp+4] = pkt */
{
    __asm__("pushl %ecx\n\t"
            "pushl %edx\n\t"
            "pushl 12(%esp)\n\t"
            "call xl_rx\n\t"
            "addl $4, %esp\n\t"
            "popl %edx\n\t"
            "popl %ecx\n\t"
            "testl %eax, %eax\n\t"
            "jnz 1f\n\t"
            "pushl %ebp\n\t"                      /* the displaced entry: push ebp / mov ebp,esp / sub esp,0xC */
            "movl %esp, %ebp\n\t"
            "subl $12, %esp\n\t"
            "jmp *xl_ret\n"
            "1:\n\t"
            "ret $4");
}

/* the game thread, once per Present: install once; keep the sessions' active flags and the ARP announce going */
XLF static void xl_install(void)
{
    u32 i, cr0, fl, rel; volatile u8 *p = (volatile u8 *)XL_HOOK_VA; struct xl_mem *m;
    xl_valid = (xl_valid_t)kx_export(174);
    if (!xl_valid || !xl_readable(XL_HOOK_VA, 7)) { xl_state = 0xE0000002u; return; }
    for (i = 0; i < 7u; i++) if (p[i] != xl_stock[i]) { xl_state = 0xE0000002u; return; }
    m = EXALLOC(sizeof *m);
    if (!m) { xl_state = 0xE0000001u; return; }
    { u8 *z = (u8 *)m; for (i = 0; i < sizeof *m; i++) z[i] = 0; }
    xl_m = m; xl_boot_id = rdtsc32() | 1u; xl_ipid = xl_boot_id >> 8;
    rel = (u32)xl_ipin - (XL_HOOK_VA + 5u);
    __asm__ volatile("pushfl; popl %0; cli; movl %%cr0, %1" : "=r"(fl), "=r"(cr0) :: "memory");
    __asm__ volatile("movl %0, %%cr0" :: "r"(cr0 & ~0x10000u) : "memory");
    p[1] = (u8)rel; p[2] = (u8)(rel >> 8); p[3] = (u8)(rel >> 16); p[4] = (u8)(rel >> 24); p[5] = 0x90; p[0] = 0xE9;
    __asm__ volatile("movl %0, %%cr0; pushl %1; popfl" :: "r"(cr0), "r"(fl) : "memory", "cc");
    xl_state = (p[0] == 0xE9 && *(volatile u32 *)(p + 1) == rel) ? 1u : 0xE0000003u;
}
XLD static u32 xl_lastt;
XLF static void xl_tick(void)
{
    u32 i, now, act = 0, gap, t0, ran;
    if (!xl_state) xl_install();
    if (xl_state != 1u) return;
    t0 = rdtsc32();
    if (!xw_up) xw_start();                                                         /* the worker: memory + thread, once, on the game thread at PASSIVE */
    now = t0;
    gap = now - xl_lastt; xl_lastt = now;
    xl_qacc += gap; if (xl_qacc >= xl_us(XL_ARP_US)) { xl_qacc = 0; if (xl_qhalf < 7200u) xl_qhalf++; }   /* #662: one add and one compare per Present; a stall just undercounts */
    if (gap > xl_us(XL_ACT_US)) for (i = 0; i < XL_NSESS; i++) xl_m->s[i].act = 0;   /* a stall of 2 s or more: the 32-bit stamps may have wrapped (3.07 s), so no session is trusted as active; the next request re-arms it (#626 review) */
    for (i = 0; i < XL_NSESS; i++) {
        struct xl_sess *s = &xl_m->s[i];
        if (s->act && now - s->last > xl_us(XL_ACT_US)) s->act = 0;
        act |= s->act;
    }
    if (act && now - xl_last_arp > xl_us(XL_ARP_US)) xl_arp();
    ran = xq_tick();                                                                /* #631: the frame queue, once per Present */
    xq_time(rdtsc32() - t0, ran);                                                   /* this whole function's cost: idle (nothing applied) and busy (a queue entry ran) */
}
#pragma GCC pop_options
#else
XLF static inline void xl_tick(void) {}
#endif
