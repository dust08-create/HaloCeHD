/* gpu_push.c - (3): bounded-chunk push-buffer writer on top of D3D's MakeSpace (R-B6; #included by
 * occ.c after gpu_surf.c, release and telem builds; in normal play called by seam.c, ). Every raw push in the mod's
 * new GPU code (governor / AA1 / the span meter) goes through it.
 *
 * Contract (RE §2f): MakeSpace 0x188680 stdcall(dev, n) guarantees n dwords at the returned Put (it may wrap the ring
 * with a JUMP, wait on GET, insert a fence and kick off; it does not re-check n), so:
 *  - one reservation is at most PUSH_MAX = 0x200 dwords (D3D's own writers chunk at <= 0x209; the hard maximum is 6136
 *    outside a draw), and a packet (header + data) never spans two reservations;
 *  - the write pointer is stored (dev+0 = Put) before any D3D call or the next MakeSpace; no pointer is kept across one.
 *
 * API (cdecl):
 *   u32 *push_begin(n)    reserve n dwords (1..PUSH_MAX) and open a group; returns the write pointer, 0 when refused
 *                         (n out of range, or a group already open: misuse, both groups are dropped)
 *   push_emit(v)          append one dword to the open group (PUSH_EMIT inline in C). Nothing is written past n,
 *                         nor once Put has moved since push_begin (a D3D call inside the group pushed and committed
 *                         its own commands at our reservation: writing on would overwrite them); the group is then
 *                         marked bad and dropped at push_end
 *   push_hdr(m, c)        append a packet header: method m, c data dwords (PUSH_HDR / PUSH_HDR_NI inline)
 *   int push_end        commit the group (Put = write pointer); returns 1. The group is DROPPED (Put unchanged, so the
 *                         stream stays valid, push_err + 1, returns 0) unless exactly n dwords were emitted (an
 *                         under-filled group would leave a packet whose data the GPU reads past Put), or if no group
 *                         is open, or if Put moved since push_begin (a D3D call inside the group).
 *                         RULE: no D3D call (setters, gquad_*, gspan_*, 0x181080 ...) between push_begin and push_end.
 *   int push_packet(m, data, c)       one packet, c = 1..0x1FF data dwords, in its own reservation
 *   int push_data(m, data, c, ni)     long method data in chunks of <= 0x1FF dwords, one header + reservation each
 *                                     (ni: non-increasing method, e.g. inline indices 0x1800; else the method address
 *                                     advances with the data); returns the number of chunks committed
 *   void push_kick      KickOff 0x188180 once at the end of a pass (MakeSpace kicks every ~48 KB by itself)
 * Packet header = c << 18 | method (subchannel 0, as D3D), | 0x40000000 for a non-increasing method. */
#define PUSH_MAX          0x200u
#define PUSH_MAXDATA      0x1FFu
#define PUSH_PUT          (*(u32 *volatile *)GC_DEV)
#define PUSH_MAKESPACE    ((u32 *(GC_STD *)(u32, u32))0x188680)

static u32 *pe_p, *pe_lim, *pe_start;
static u32 pe_open, pe_bad;
u32 push_err;                             /* groups dropped (overrun / misuse / D3D call inside a group) */
u32 push_groups, push_dwords;             /* committed */

#define PUSH_EMIT(v)      do { if (pe_p < pe_lim && PUSH_PUT == pe_start) *pe_p++ = (v); else pe_bad = 1; } while (0)
#define PUSH_HDR(m, c)    PUSH_EMIT(((u32)(c) << 18) | (u32)(m))
#define PUSH_HDR_NI(m, c) PUSH_EMIT(0x40000000u | ((u32)(c) << 18) | (u32)(m))

u32 *push_begin(u32 n)
{
    if (pe_open || n - 1u >= PUSH_MAX) {                        /* misuse: drop this group and any open one */
        pe_open = 1; pe_bad = 1; pe_p = pe_lim = pe_start = 0;
        return 0;
    }
    pe_start = pe_p = PUSH_MAKESPACE(GC_DEV, n);
    pe_lim = pe_p + n;
    pe_open = 1; pe_bad = 0;
    return pe_p;
}

void push_emit(u32 v) { PUSH_EMIT(v); }
void push_hdr(u32 m, u32 c) { PUSH_HDR(m, c); }

int push_end(void)
{
    int ok = pe_open && !pe_bad && pe_p == pe_lim && PUSH_PUT == pe_start;
    if (ok) { push_dwords += (u32)(pe_p - pe_start); PUSH_PUT = pe_p; push_groups++; }
    else push_err++;
    pe_open = 0; pe_bad = 0; pe_p = pe_lim = pe_start = 0;
    return ok;
}

int push_packet(u32 m, const u32 *data, u32 c)
{
    u32 i;
    if (c - 1u >= PUSH_MAXDATA) { push_err++; return 0; }
    if (!push_begin(c + 1u)) return push_end();
    PUSH_HDR(m, c);
    for (i = 0; i < c; i++) PUSH_EMIT(data[i]);
    return push_end();
}

int push_data(u32 m, const u32 *data, u32 c, u32 ni)
{
    u32 k, i;
    int n = 0;
    while (c) {
        k = c < PUSH_MAXDATA ? c : PUSH_MAXDATA;
        if (!push_begin(k + 1u)) { push_end(); break; }
        PUSH_EMIT((ni ? 0x40000000u : 0) | (k << 18) | m);
        for (i = 0; i < k; i++) PUSH_EMIT(data[i]);
        if (!push_end()) break;
        n++; data += k; c -= k;
        if (!ni) m += 4u * k;
    }
    return n;
}

void push_kick(void)
{
    u32 c = GC_DEV;
    __asm__ volatile ("call *%1" : "+c"(c) : "r"(0x188180u) : "eax", "edx", "memory");
}
