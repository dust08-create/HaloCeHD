/* dw_pool.c - the DSOUND page-pool canary (#698). TELEM and PLAYTEST builds only (release: none, D-arch-176). #included by occ.c before dw_fire.c, which copies dwp into the crash record.
 *
 * The rare warm-reboot boot crash: KeBugCheckEx 0x0A at 0x19B633 inside dsound_pool_alloc_range (0x19B603) on a garbage node pointer, in a node pool that dsound_contig_alloc_zero
 * (0x19A696) zeroed a moment before. Something wrote into those pages after the zeroing. Two hooks (asm 47_waits_limiter.asm, patch table 11_patch_table.asm, HANGG only):
 *   dw_pc_zrec(base, size, copy_src, caller)  after every 0x19A696 return: the zero-filled allocations (copy_src == 0) are listed with their base, size, tick and caller;
 *   dw_pc_chk(obj)                            at every entry of 0x19B603 before the first Present (obj = ECX, the pool object): identifies the pool's storage as the listed allocation that
 *      the object's list heads ([obj+4], [obj+0xC], [obj+0x18]) point into. Hardware (t698pta10): that storage is one allocation of 0xA000 bytes = 2048 nodes of 0x14 bytes (next at +4,
 *      node 0 at the base), all linked into the free list at the first call, and the nodes' other fields hold external pointers and addresses, so "zero except the allocator's nodes"
 *      is checked as: every node's next pointer is 0 or the address of a node of the array; a garbage pointer in the walked list ([obj+0xC] chain) counts too. The first anomaly is kept:
 *      node offset, 64 bytes from it, the ms since the zeroing, a guess at its kind (DWP_K_*), the bad pointer and the node before it.
 * It only reads: a pointer is dereferenced after it was proven to lie inside a listed allocation, so a garbage pointer cannot fault the check. It cannot repair anything: dw catches and
 * recovers the crash itself; this names the writer. Cost: a few hundred loads per call, about 30 calls per boot, none after the first Present. SIMD: plain compares, the allocation is one
 * 4 KB page or a few (an SSE compare would save microseconds once per boot: not worth the FPU-state handling in a hook). The state is in dwp (peek it by symbol on a clean boot to see it is clean). */
#if defined(TELEM) || defined(PLAYTEST)
#pragma GCC push_options
#pragma GCC optimize("Os,no-tree-vectorize")
#define DWP_NZ      36u                                 /* zero-filled allocations listed */
#define DWP_NODE    0x14u                                   /* bytes per node (the chain 0xFA014, 0xFA028, ... on hardware) */
#define DWP_MAXN    4096u                                   /* nodes checked per call at most */
#define DWP_MAXCALL 48u                                     /* calls checked per boot */
#define DWP_F_ENTER 1u                                      /* the entry hook ran */
#define DWP_F_FOUND 2u                                      /* the pool's allocation was identified */
#define DWP_F_DIRTY 4u                                      /* the scan found a non-zero word outside the reachable nodes */
#define DWP_F_BAD   8u                                      /* garbage pointer in the walked list */
#define DWP_F_FULL  16u                                     /* more zero-filled allocations than the list holds */
#define DWP_F_NOOBJ 32u                                     /* the pool object was not readable */
#define DWP_F_LOST  64u                                     /* no listed allocation holds any of the object's list heads (the heads are not in zeroed memory, or are garbage) */
#define DWP_K_NONE  0u
#define DWP_K_ETH   1u                                      /* an Ethernet frame header (NIC receive DMA) */
#define DWP_K_APU   2u                                      /* page-aligned physical addresses: APU voice / SGE tables */
#define DWP_K_OURS  3u                                      /* our arena or a snapshot / record magic, or a pointer into the arena */
#define DWP_K_KPTR  4u                                      /* kernel-range pointers (another allocator's list nodes) */
#define DWP_K_OTHER 5u
struct dwp_z { u32 base, size, tick, caller; };
struct dwp_res {
    u32 flags, calls, obj, head[3], pgfree;                 /* head[]: [obj+4], [obj+0xC], [obj+0x18] */
    u32 base, size, age_ms, zcaller;                        /* the pool's allocation, ms from its zeroing to the failing check, who allocated it */
    u32 doff, ndirty, kind, dcall;                          /* first dirty byte offset, dirty words, DWP_K_*, the call that saw it */
    u32 bad, prev;                                          /* the garbage pointer and the node (or object) it was read from */
    u32 data[16];                                           /* 64 bytes at the first dirty word */
    u32 nz;                                                 /* zero-filled allocations seen */
    struct dwp_z z[DWP_NZ];
};
struct dwp_res dwp;
static u32 dwp_pool;                                        /* index + 1 of the pool's allocation once identified */

void dw_pc_zrec(u32 base, u32 size, u32 copy_src, u32 caller)
{
    if (!base || copy_src) return;
    if (dwp.nz >= DWP_NZ) { dwp.flags |= DWP_F_FULL; return; }
    dwp.z[dwp.nz].base = base; dwp.z[dwp.nz].size = size; dwp.z[dwp.nz].caller = caller;
    dwp.z[dwp.nz].tick = *(volatile u32 *)kx_export(156);
    dwp.nz++;
}
static u32 dwp_in(u32 i, u32 p, u32 len)                    /* p..p+len lies inside listed allocation i (word aligned) */
{
    return !(p & 3u) && p >= dwp.z[i].base && p - dwp.z[i].base <= dwp.z[i].size && dwp.z[i].size - (p - dwp.z[i].base) >= len;
}
static u32 dwp_kind(const u32 *w)                           /* a guess from the 64 bytes at the first dirty word */
{
    const u8 *b = (const u8 *)w; u32 i, aligned = 0, kp = 0;
    for (i = 0; i < 16u; i++) {
        if (w[i] == DW_MAGIC || w[i] == DW_REC_MAGIC || w[i] == DW_STASH_MAGIC || w[i] == DW_PT_MAGIC || w[i] == DW_D_MAGIC || w[i] == 0x4E533748u) return DWP_K_OURS;
        if (w[i] - (0x80000000u + DW_ARENA_PHYS) < DW_ARENA_SIZE) return DWP_K_OURS;
    }
    for (i = 0; i < 2u; i++) {                              /* ethertype after the two MACs, with or without 2 pad bytes (IPv4, ARP, IPv6) */
        u32 o = 12u + 2u * i, t = (u32)b[o] << 8 | b[o + 1u];
        if (t == 0x0800u || t == 0x0806u || t == 0x86DDu) return DWP_K_ETH;
    }
    if (w[0] == 0xFFFFFFFFu && (w[1] & 0xFFFFu) == 0xFFFFu) return DWP_K_ETH;   /* broadcast destination */
    for (i = 0; i < 8u; i++) { if (w[i] && !(w[i] & 0xFFFu) && w[i] < 0x08000000u) aligned++; if (w[i] - 0x80000000u < 0x08000000u) kp++; }
    if (aligned >= 3u) return DWP_K_APU;
    if (kp >= 3u) return DWP_K_KPTR;
    return DWP_K_OTHER;
}
void dw_pc_chk(u32 obj)
{
    u32 i, k, n, p, prev, lim, size, ndirty = 0, first = 0xFFFFFFFFu;
    if (hg_beat || dwp.calls >= DWP_MAXCALL) return;        /* boot only */
    dwp.calls++; dwp.flags |= DWP_F_ENTER;
    if (dwp.flags & DWP_F_DIRTY) return;                    /* the first anomaly is the evidence: later calls keep it */
    if (!dw_pgok(obj) || !dw_pgok(obj + 0x18u)) { dwp.flags |= DWP_F_NOOBJ; dwp.obj = obj; return; }
    dwp.obj = obj;
    dwp.head[0] = ((const u32 *)obj)[1]; dwp.head[1] = ((const u32 *)obj)[3]; dwp.head[2] = ((const u32 *)obj)[6]; dwp.pgfree = ((const u32 *)obj)[5];
    if (!dwp_pool) {
        for (i = 0; i < dwp.nz && !dwp_pool; i++) for (k = 0; k < 3u; k++) if (dwp.head[k] && dwp_in(i, dwp.head[k], 4u)) { dwp_pool = i + 1u; break; }
        if (!dwp_pool) { if (dwp.head[0] | dwp.head[1] | dwp.head[2]) dwp.flags |= DWP_F_LOST; return; }
    }
    i = dwp_pool - 1u;
    dwp.flags |= DWP_F_FOUND; dwp.flags &= ~DWP_F_LOST;
    dwp.base = dwp.z[i].base; dwp.size = dwp.z[i].size; dwp.zcaller = dwp.z[i].caller;
    size = dwp.size;
    {                                                       /* the list the failing walk reads ([obj+0xC], next at +4): every pointer must be a node of the array */
        prev = obj;
        for (n = 0, p = dwp.head[1]; p && n < DWP_MAXN; n++) {
            if (!dwp_in(i, p, DWP_NODE) || (p - dwp.base) % DWP_NODE) { dwp.flags |= DWP_F_BAD; dwp.bad = p; dwp.prev = prev; break; }
            prev = p; p = ((const u32 *)p)[1];
        }
    }
    lim = size / DWP_NODE < DWP_MAXN ? size / DWP_NODE : DWP_MAXN;
    for (k = 0; k < lim; k++) {                             /* every node's next pointer: 0 or a node of the array */
        u32 nx = ((const u32 *)(dwp.base + k * DWP_NODE))[1];
        if (nx && (!dwp_in(i, nx, DWP_NODE) || (nx - dwp.base) % DWP_NODE)) { if (first == 0xFFFFFFFFu) first = k; ndirty++; }
    }
    if (ndirty || (dwp.flags & DWP_F_BAD)) {
        dwp.flags |= DWP_F_DIRTY; dwp.dcall = dwp.calls; dwp.age_ms = *(volatile u32 *)kx_export(156) - dwp.z[i].tick;
        if (first != 0xFFFFFFFFu) {
            const u32 *f = (const u32 *)(dwp.base + first * DWP_NODE);
            dwp.doff = first * DWP_NODE; dwp.ndirty = ndirty;
            for (k = 0; k < 16u; k++) dwp.data[k] = dwp.doff + 4u * k < dwp.size ? f[k] : 0;
            dwp.kind = dwp_kind(dwp.data);
        } else {                                            /* only a garbage pointer in the walked list: its value says the kind */
            dwp.doff = 0xFFFFFFFFu; dwp.data[0] = dwp.bad;
            dwp.kind = DWP_K_OTHER;
        }
    }
}
#pragma GCC pop_options
#endif
