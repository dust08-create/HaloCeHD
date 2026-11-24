// Included by telem / study (FLIGHTREC) builds.
/* Flight recorder v1. Datagram: HTLM, 'R', version=1, kind (H/D/L/A), flags,
 * followed by LE u32 seq,presents,ticks,tsc_lo,tsc_hi,where,where_p,current,depth,
 * ring_i,ids[16]. IDs are entry VAs; bit31 marks an exit. See tools/fr_view.py.
 * GPU addresses: re/names.tsv CDevice_* and occ_pbj.c.
 * No GPU calls, waits, report allocation or disk I/O in the heartbeat. */
#include "../helpers.h"
#ifdef FLIGHTREC
#include "fr_imports.h"
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("no-tree-vectorize")
#define FR_NSTACK 64u
volatile u32 fr_current, fr_depth, fr_ring_i, fr_ids[16], fr_stack[FR_NSTACK];
u32 fr_errors, fr_seq, fr_drops, fr_completed[4], fr_completed_slot, fr_completed_valid, fr_game_ticks;
struct fr_header { u32 magic; u8 channel, version, kind, flags; u32 seq, presents, ticks, tsc[2], where, where_p, current, depth, ring_i, ids[16]; };
struct fr_heartbeat { struct fr_header h; u32 get, put, write, fence, report[4], drops; /* fence = completed report slot */ };
typedef char fr_header_size[sizeof(struct fr_header) == 112 ? 1 : -1];
void fr_enter(u32 id)
{ DEV_SCOPE();
    u32 f = fr_lock(), d = fr_depth;
    if (d < FR_NSTACK) fr_stack[d] = id; else fr_errors++;
    fr_depth = d + 1u; fr_current = id; fr_ids[fr_ring_i++ & 15u] = id;
    fr_unlock(f);
#ifdef GUARD
    if (d >= FR_NSTACK) fr_assert(id, (u32)&fr_depth, d);
#endif
}
void fr_exit(u32 id)
{ DEV_SCOPE();
    u32 f = fr_lock(), d = fr_depth, bad = !d || d > FR_NSTACK || fr_stack[d - 1u] != id;
    if (bad) fr_errors++;
    if (d) d--;
    fr_depth = d; fr_current = d && d <= FR_NSTACK ? fr_stack[d - 1u] : 0;
    fr_ids[fr_ring_i++ & 15u] = id | 0x80000000u;
    fr_unlock(f);
#ifdef GUARD
    if (bad) fr_assert(id, (u32)&fr_depth, d);
#endif
}
static void fr_header(struct fr_header *h, u32 kind)
{
    u32 i;
    h->magic = TL_MAGIC; h->channel = 'R'; h->version = 1; h->kind = (u8)kind; h->flags = 0;
    { u32 f = fr_lock(); h->seq = fr_seq++; fr_unlock(f); } h->presents = telem_presents;
    h->ticks = kind == 'D' || kind == 'A' ? fr_game_ticks : (fr_game_ticks = tl_ticks());
    __asm__ volatile("rdtsc" : "=a"(h->tsc[0]), "=d"(h->tsc[1]));
    h->where = telem_where; h->where_p = telem_where_p;
    { u32 f = fr_lock();
    h->current = fr_current; h->depth = fr_depth; h->ring_i = fr_ring_i;
    for (i = 0; i < 16; i++) h->ids[i] = fr_ids[i];
    fr_unlock(f); }
}
/* Only two of the 16 slots may carry recorder traffic at once. Leave 14 available
 * to capture records / replies; when the NIC stalls, drop without waiting. */
static u32 fr_send(const void *p, u32 n)
{
    u32 i, busy = 0; u8 irql;
    if (!tl_client.family || !tl_tx) return 0;
    irql = K_RAISE(2);
    for (i = 0; i < TL_TXN; i++) busy += !!tl_tx[i * TL_TXSZ];
    if (busy >= 2u || tl_raw_send(p, n) < 0) { fr_drops++; K_LOWER(irql); return 0; }
    K_LOWER(irql); return 1;
}
static void fr_flush_loads(void);
static void fr_arena_peaks(void);
void fr_frame(void)
{ DEV_SCOPE();
    struct fr_heartbeat p;
    u32 mmio, reports;
    fr_arena_peaks();
    m64_frame();                         /* wall rebalance + memory samples (nothing unless mem64) */
#ifdef GUARD
    fr_guard_step();
#endif
    if (!tl_client.family) return;
    /* Allocate on the game thread, before any DPC uses the raw sender. */
    if (!tl_tx) { tl_tx = EXALLOC(TL_TXN * TL_TXSZ); if (!tl_tx) return; tl_zero(tl_tx, TL_TXN * TL_TXSZ); }
    fr_timer_start();
    fr_header(&p.h, 'H');
    mmio = *(volatile u32 *)(0x18F800u + 0x404u);
    p.get = mmio ? *(volatile u32 *)(mmio + 0x3244u) : 0;
    p.put = mmio ? *(volatile u32 *)(mmio + 0x3240u) : 0;
    p.write = *(volatile u32 *)0x18F800u;
    /* Reuse the reports already issued by the mod. Page 4: three rotating
     * GM_PRESENT slots; page 15: SEAM retirement fence 0xFEF. Never allocate. */
    {
        u32 k, slot, *r;
        for(k=0;k<4u;k++) {
            slot = k<3u ? 0x400u+k*26u+25u : 0xFEFu;
            reports = *(volatile u32 *)(0x18F800u+0x48Cu+(slot>>8)*4u);
            if (!reports) continue;
            r=(u32 *)(reports+(slot&255u)*16u);
            if (((volatile u32 *)r)[3]!=0xFFFFFFFFu && (!fr_completed_valid || r[1]>fr_completed[1] ||
                (r[1]==fr_completed[1] && r[0]>=fr_completed[0]))) {
                tl_copy(fr_completed,r,16); fr_completed_slot=slot; fr_completed_valid=1;
            }
        }
    }
    p.fence = fr_completed_slot; p.h.flags |= fr_completed_valid;
    tl_copy(p.report, fr_completed, 16);
    p.drops = fr_drops; fr_send(&p, sizeof p); fr_flush_loads();
}

#define FR_MEM_N 256u
struct fr_mem { u32 va, bytes, base, kind; };
static struct fr_mem fr_mem[FR_MEM_N];
u32 fr_mem_used[2], fr_mem_peak[2], fr_mem_live, fr_mem_overflow;

#define FR_CANARY 0xF17ECAFEu
static u32 fr_track(u32 va, u32 n, u32 kind, u32 base)
{ DEV_SCOPE();
    u32 i;
    if (!va) return 0;
    for (i = 0; i < FR_MEM_N; i++) if (!fr_mem[i].va) {
        fr_mem[i].va = va; fr_mem[i].base = base; fr_mem[i].bytes = n; fr_mem[i].kind = kind;
        kind &= 0x101u; fr_mem[i].kind = kind; kind &= 1u;   /* bit 8 = dev memory (mem64 accounting) */
        fr_mem_used[kind] += n + 2u*(va-base); if (fr_mem_used[kind] > fr_mem_peak[kind]) fr_mem_peak[kind] = fr_mem_used[kind];
        fr_mem_live++;
#ifdef GUARD
        *(u32 *)(va-4u) = FR_CANARY; *(u32 *)(va+n) = FR_CANARY;
#endif
        return 1;
    }
    fr_mem_overflow++;
#ifdef GUARD
    fr_assert(0xFFFF0001u,va,n);
#endif
    return 0;
}
#ifdef GUARD
static void fr_check_word(u32 id, u32 addr)
{
    u32 value = *(volatile u32 *)addr;
    if (value != FR_CANARY) fr_assert(id,addr,value);
}
static void fr_check_mem(struct fr_mem *m)
{
    if (!m->va) return;
    fr_check_word(m->va,m->va-4u); fr_check_word(m->va,m->va+m->bytes);
}
#endif
void *WS_STDCALL fr_pool_alloc(u32 n)
{
    u32 base, va, pad = 0;
#ifdef GUARD
    pad = 32u;
#endif
    u32 dev = m64_is_dev();
    if (!n || n > 0x7FFFFFFFu - 2u*pad) return 0;
    if (m64_on) m64_account(1, (s32)(dev ? n+2u*pad : 2u*pad), 1);   /* the wall gives the dev part back first */
    base = (u32)(*(void *(WS_STDCALL **)(u32))0x1D66A0)(n+2u*pad);
    if (m64_on) {
        if (!base) { m64_account(1, -(s32)(dev ? n+2u*pad : 2u*pad), 1); m64_failed(dev); }
        else if (!dev) m64_account(0, (s32)n, 1);
    }
    if (!base) return 0;
    va = base+pad;
    if (!fr_track(va,n,dev ? 0x100u : 0u,base)) {
#ifdef GUARD
        (*(void (WS_STDCALL **)(u32))0x1D677C)(base); return 0;
#endif
    }
    return (void *)va;
}
u32 WS_STDCALL fr_contig_alloc(u32 n, u32 lo, u32 hi, u32 align, u32 prot)
{
    u32 base, va, pad = 0;
#ifdef GUARD
    pad = align > 0x1000u ? align : 0x1000u;
    if (pad & (pad-1u)) return 0;
#endif
    u32 dev = m64_is_dev(), pg = (n+0xFFFu) & ~0xFFFu;
    if (!n || n > 0x7FFFFFFFu-2u*pad) return 0;
    if (m64_on) m64_account(1, (s32)(dev ? pg+2u*pad : 2u*pad), 0);
    base = (*(u32 (WS_STDCALL **)(u32,u32,u32,u32,u32))0x1D6728)(n+2u*pad,lo,hi,align,prot);
    if (m64_on) {
        if (!base) { m64_account(1, -(s32)(dev ? pg+2u*pad : 2u*pad), 0); m64_failed(dev); }
        else if (!dev) m64_account(0, (s32)pg, 0);
    }
    if (!base) return 0;
    va = base+pad;
    if (!fr_track(va,n,dev ? 0x101u : 1u,base)) {
#ifdef GUARD
        (*(void (WS_STDCALL **)(u32))0x1D66DC)(base); return 0;
#endif
    }
    return va;
}
static u32 fr_untrack(u32 va, s32 *dev_b, s32 *mod_b)
{ DEV_SCOPE();
    u32 i, base, k, pad, n;
    *dev_b = *mod_b = 0;
    for (i = 0; i < FR_MEM_N; i++) if (fr_mem[i].va == va && va) {
#ifdef GUARD
        fr_check_mem(&fr_mem[i]); memset((void *)va,0xDD,fr_mem[i].bytes);
#endif
        k = fr_mem[i].kind; base = fr_mem[i].base; pad = 2u*(va-base); n = fr_mem[i].bytes;
        if (k & 1u) n = (n+0xFFFu) & ~0xFFFu;
        if (k & 0x100u) *dev_b = (s32)(n+pad); else { *dev_b = (s32)pad; *mod_b = (s32)n; }   /* what the wrapper booked */
        fr_mem_used[k & 1u] -= fr_mem[i].bytes + pad; fr_mem[i].va = 0; fr_mem_live--; return base;
    }
    return va; /* kernel / Halo-owned pointers can pass through framebuffer fallback frees */
}
static void fr_unbook(s32 dev_b, s32 mod_b, u32 pool)   /* after the kernel free: the wall takes the dev part back */
{
    if (!m64_on) return;
    if (mod_b) m64_account(0, -mod_b, pool);
    if (dev_b) m64_account(1, -dev_b, pool);
}
void WS_STDCALL fr_pool_free(u32 va) { s32 d, m; va=fr_untrack(va,&d,&m); (*(void (WS_STDCALL **)(u32))0x1D677C)(va); fr_unbook(d,m,1); }
void WS_STDCALL fr_contig_free(u32 va) { s32 d, m; va=fr_untrack(va,&d,&m); (*(void (WS_STDCALL **)(u32))0x1D66DC)(va); fr_unbook(d,m,0); }

#ifdef GUARD
extern u32 fr_guard_table[], fr_guard_end[];
u32 *fr_asm_guards, *fr_asm_guards_end;
u32 fr_assert_n, fr_guard_cursor;
struct fr_assert_packet { struct fr_header h; u32 id, addr, value; } fr_asserts[16];
void fr_assert(u32 id, u32 addr, u32 value)
{ DEV_SCOPE();
    struct fr_assert_packet *p = &fr_asserts[fr_assert_n++ & 15u];
    fr_header(&p->h,'A'); p->id=id; p->addr=addr; p->value=value; fr_send(p,sizeof *p);
}
/* Incremental sweep, eight C/asm objects plus eight dynamic allocations per frame.
 * Every allocation is also checked synchronously before free. No unbounded per-frame walk. */
void fr_guard_step(void)
{ DEV_SCOPE();
    u32 i, n = (fr_guard_end-fr_guard_table)/3u, a = fr_asm_guards ? (fr_asm_guards_end-fr_asm_guards)/3u : 0;
    for (i=0;i<8u;i++) {
        u32 k = fr_guard_cursor+i, j = k % (n+a); u32 *p;
        if (j<n) p=fr_guard_table+3u*j; else p=fr_asm_guards+3u*(j-n);
        if (p[0]) { fr_check_word(p[2],p[0]); fr_check_word(p[2],p[1]); }
        fr_check_mem(&fr_mem[k & (FR_MEM_N-1u)]);
    }
    fr_guard_cursor += 8u;
}
/* Suballocations in the already guarded framebuffer arena: remember their extent
 * so frees can poison the payload, after the existing GPU-idle / retirement gate. */
static u32 fr_fb[16][2];
void fr_fb_note(u32 va, u32 bytes)
{ DEV_SCOPE();
    u32 i; for(i=0;i<16;i++) if (!fr_fb[i][0]) { fr_fb[i][0]=va; fr_fb[i][1]=bytes; return; }
    fr_assert(0xFFFF0002u,va,bytes);
}
void fr_fb_poison(u32 va)
{ DEV_SCOPE();
    u32 i; for(i=0;i<16;i++) if(fr_fb[i][0]==va) { memset((void *)va,0xDD,fr_fb[i][1]); fr_fb[i][0]=0; return; }
}
#endif

u32 *fr_asm[4], fr_load_no, fr_load_i, fr_load_sent;
static void *fr_kimport(u32 ordinal);
struct fr_snapshot { struct fr_header h; u32 reason, load, mapgen, bsp, mm_status, mm[9], metrics[24]; char map[32]; };
struct fr_snapshot fr_loads[16];           /* peekable even when no PC is listening */
static u32 fr_load_peak[4];
static u32 fr_read_asm(u32 i) { return fr_asm[i] ? *fr_asm[i] : 0; }
static u32 fr_peak(u32 i, u32 n) { if (n > fr_load_peak[i]) fr_load_peak[i] = n; return fr_load_peak[i]; }
void fr_load(u32 reason)
{ DEV_SCOPE();
    struct fr_snapshot *p = &fr_loads[fr_load_i & 15u]; u32 fb, ui, obj, ps[3] = {12u,0,0}; void *query;
    m64_sample(1);                       /* free pages + largest block at every load (mem64 only) */
    fr_header(&p->h, 'L');
    p->reason = reason; if (reason == 1u) fr_load_no++; p->load = fr_load_no;
    p->mapgen = pbc_mapgen; p->bsp = *(volatile u16 *)0x1F845C;
    tl_zero(p->mm, sizeof p->mm); p->mm[0] = sizeof p->mm;
    p->mm_status = ((u32 (WS_STDCALL *)(u32 *))kx_export(181))(p->mm);
    fb = fr_read_asm(1) - fr_read_asm(0); ui = fr_read_asm(3) > fr_read_asm(2) ? fr_read_asm(3)-fr_read_asm(2) : 0;
    p->metrics[0] = fr_mem_used[0]; p->metrics[1] = fr_mem_peak[0];
    p->metrics[2] = fr_mem_used[1]; p->metrics[3] = fr_mem_peak[1];
    p->metrics[4] = fb; p->metrics[5] = fr_peak(0,fb); p->metrics[6] = ui; p->metrics[7] = fr_peak(1,ui);
    p->metrics[8] = se_aused(); p->metrics[9] = seam_bst[SB_ARPEAK];
    p->metrics[10] = se_sp.bytes + se_bs.p.bytes; p->metrics[11] = seam_bst[SB_SCRPEAK];
    p->metrics[12] = pbc_used; p->metrics[13] = fr_peak(2,pbc_used);
    p->metrics[14] = gsurf_perm_bytes; p->metrics[15] = fr_mem_live; p->metrics[16] = fr_mem_overflow;
    /* Data-array layout: high-water bound and capacity, NOT the number of live objects.
     * Do not guess the M-confidence object-pool header; handles come from PsQueryStatistics. */
    obj = *(volatile u32 *)0x2FC6AC;
    p->metrics[17] = obj && tl_readable(obj,0x30u) ? *(u16 *)(obj+0x2Eu) : 0xFFFFFFFFu;
    p->metrics[18] = obj && tl_readable(obj,0x30u) ? *(u16 *)(obj+0x20u) : 0xFFFFFFFFu;
    query = fr_kimport(FRI_PsQueryStatistics);
    p->metrics[19] = query && ((s32 (WS_STDCALL *)(u32 *))query)(ps) >= 0 ? ps[2] : 0xFFFFFFFFu;
    tl_copy(p->map,(void *)0x2DE9E4,32);
    p->metrics[20] = fr_gs_mode_used; p->metrics[21] = fr_gs_mode_peak;
    p->metrics[22] = fr_gs_mode_count; p->metrics[23] = sizeof fr_mem + sizeof fr_loads + sizeof fr_stack + sizeof fr_ids;
    fr_load_i++; if (fr_load_sent+1u == fr_load_i && fr_send(p,sizeof *p)) fr_load_sent = fr_load_i;
    t163_load(reason);                  /* a load inside render_windows = a capture */
}

static void fr_flush_loads(void)
{
    if (fr_load_i-fr_load_sent > 16u) fr_load_sent = fr_load_i-16u;
    if (fr_load_sent != fr_load_i && fr_send(&fr_loads[fr_load_sent & 15u],sizeof fr_loads[0])) fr_load_sent++;
}
static void fr_arena_peaks(void)
{
    u32 base=fr_read_asm(0), bump=fr_read_asm(1), ui=fr_read_asm(2), ub=fr_read_asm(3);
    fr_peak(0,bump>=base ? bump-base : 0); fr_peak(1,ub>=ui ? ub-ui : 0); fr_peak(2,pbc_used);
}

/* Runtime imports are range / absent-export checked. The established PE resolver avoids changing Halo's thunk table. */
static void *fr_kimport(u32 ordinal)
{
    u32 b = 0x80010000u, nt = *(u32 *)(b+0x3Cu), ed, first, n, rva;
    if (!nt || nt > 0x1000u) return 0;
    ed = *(u32 *)(b+nt+0x78u); if (!ed) return 0;
    first = *(u32 *)(b+ed+0x10u); n = *(u32 *)(b+ed+0x14u);
    if (ordinal < first || ordinal-first >= n) return 0;
    rva = ((u32 *)(b+*(u32 *)(b+ed+0x1Cu)))[ordinal-first];
    return rva ? (void *)(b+rva) : 0;
}
u32 fr_timer[10] __attribute__((aligned(8))), fr_dpc[7], fr_timer_entry;
u32 fr_timer_armed, fr_beacons;
static void *fr_cancel, *fr_remove;
/* Called through the asm FX-preserving stdcall thunk. No allocation, GPU MMIO,
 * Winsock, file I/O, drain loop or frame-dependent deadline in this DPC. */
void fr_beacon(void)
{ DEV_SCOPE();
    struct { struct fr_header h; u32 counter; } p;
    if (!fr_timer_armed) return;
    fr_header(&p.h, 'D'); p.counter = ++fr_beacons; fr_send(&p, sizeof p);
}
void fr_timer_start(void)
{
    void *init_timer, *init_dpc, *set;
    if (fr_timer_armed || !fr_timer_entry || !tl_tx || !XN_INST) return;
    init_timer = fr_kimport(FRI_KeInitializeTimerEx); init_dpc = fr_kimport(FRI_KeInitializeDpc);
    set = fr_kimport(FRI_KeSetTimerEx); fr_cancel = fr_kimport(FRI_KeCancelTimer); fr_remove = fr_kimport(FRI_KeRemoveQueueDpc);
    if (!init_timer || !init_dpc || !set || !fr_cancel || !fr_remove) return;
    ((void (WS_STDCALL *)(void *,u32))init_timer)(fr_timer, 0); /* NotificationTimer */
    ((void (WS_STDCALL *)(void *,u32,void *))init_dpc)(fr_dpc,fr_timer_entry,0);
    fr_timer_armed = 1;
    ((u8 (WS_STDCALL *)(void *,long long,u32,void *))set)(fr_timer,-1000000LL,100u,fr_dpc); /* relative 100ms in 100ns */
}
void fr_timer_stop(void)
{
    u8 irql;
    if (!fr_timer_armed) return;
    irql = K_RAISE(2); fr_timer_armed = 0;
    ((u8 (WS_STDCALL *)(void *))fr_cancel)(fr_timer);
    ((u8 (WS_STDCALL *)(void *))fr_remove)(fr_dpc);
    K_LOWER(irql);
}
#pragma GCC pop_options
#endif
