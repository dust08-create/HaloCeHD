/* dw_dump.c - the page hash, the stash and the early-boot full RAM dump (#659 design Tier B "hash every page, stash the pages the reset destroys", slice S4 #673).
 * TELEM builds only (telem / study / ptagent: the agent set; D-arch-176: release carries none, 0 bytes; a PLAYTEST build without TELEM gets empty stubs, D-arch-180: no full dump) and
 * never attached publicly (D-arch-187). #included by occ.c after dw_boot.c (it uses its crash folder helpers and the fx_* file layer).
 *
 * THE FATAL SIDE, dw_hs (called by dw_leave after the record is sealed, before the disk quiesce and the reboot request; interrupts off, private stack, no allocation, one kernel call kind:
 * MmIsAddressValid, the same one dw_stack uses):
 *   1. snapshot the control block and the six rings (the dump must show the crash moment: the next boot keeps writing the rings);
 *   2. copy the crashed process's page directory and up to 73 page tables (the quick reboot destroys the page tables; without them a game VA cannot be translated);
 *   3. hash every page that the kernel's 0x80000000 identity map holds (= allocated at the crash; a free page is a hole, #661) except the arena itself: DW_OFF_HASH, one u32 each,
 *      0 = not hashed, 1 = an all-zero page. The hash is the #661 SSE1 one (below), 0.165 s for 128 MB (#668 probe 2, cached mapping);
 *   4. stash the pages of the first 4 MB (kernel, image .data / .bss, pool, tables: the ONLY pages the quick reboot destroys, #668 probe 2b: 1042 of 32768 pages changed, 982 of them
 *      allocated, all but a few in 0-4 MB) into DW_OFF_STASH, zero pages skipped, the pages the process maps first (user VAs: the image's globals), then the rest ascending; truncated flag when
 *      the 783 pages are not enough;
 *   5. the table crc and DW_C_HS_STATE = 1, last.
 * The quick reboot keeps everything else (the arena sits at 76 MB, which survives it). An SMC reset loses 37-54 MB too: the stash does not cover that (DW_C_HS_RESET = 2 says it).
 *
 * THE NEXT BOOT: dw_report (kernel_init) writes the text report, then dw_dump_arm: a valid hash table for that very record arms the job. The job writes D:\crashes\<id>\dump.tmp and renames it to
 * dump.h7d when complete. Where it runs is the ini key dwdump=:
 *   1 (default) DEFERRED: dw_tick slices (DW_DUMP_FRAME_PG = 128 pages per frame) after the first Present, so the first Present is not delayed at all. The new boot keeps allocating and
 *     overwriting free pages meanwhile: a page whose RAM no longer matches its fire-time hash is class STALE (no data), never mislabelled.
 *   2 EARLY: the whole job at kernel_init before the game allocates anything (nothing is stale), the hang watchdog petted (hg_idle = 0) between 256-page slices. This delays the first Present
 *     by the dump time (seconds): the measured numbers are on #673.
 * The page classes (DW_PC_*), the file layout (DW_D_*) and the stats words (DW_C_DM_*) are in dw.h; tools/h7dump reads the file. A job that dies (DM_STATE still RUNNING at the next boot) is
 * never repeated.
 * Caps (D-proc-162, D-proc-216): the dump lives in the crash's own folder D:\crashes\<id>\dump.h7d. At most DW_DUMP_KEEP (2) dumps are kept; the third being written is dump.tmp (so at most 3
 * files exist at any moment, the oldest is rotated out right after the rename). The volume keeps DW_FLOOR_MB (64 MiB) free after the write: before it starts, older dumps are deleted (to 1, then to 0)
 * until the estimate fits, else the job is skipped (DW_DE_FLOOR). Folder rotation (DW_KEEP = 9 crash folders, dw_boot.c) deletes the dump with its folder. A dump is at most 128 MB + 0.4 MB
 * (typically the allocated non-zero pages, 70-100 MB): the cap is 3 files, 385 MB worst case, never below the floor.
 * SIMD: the hash runs SSE1 (xmm0-4, 16-byte loads, prefetchnta, shufps / xorps / orps): in the fatal path nothing returns to the interrupted code, so the xmm state needs no save (CR0.TS is
 * cleared by dw_fire_m; the CR4.OSFXSR bit is checked at boot, else the bit-exact scalar twin runs); in the next boot's job every hash is bracketed by cli + fxsave / fxrstor (the game thread's xmm
 * state). MMX rejected: same speed (#661), but it needs emms and clobbers the x87 tag word of whatever the fatal path interrupted before the kernel's reboot callbacks run.
 * The memory copies are rep movsl (4 KB, memory-bound, cold path). */
#if defined(TELEM) || defined(PLAYTEST)
#ifndef TELEM
/* a playtest build without the agent set takes no full dump (D-arch-180): the three entry points are empty and dw_dump_mode stays 0 (no page hash in its fatal path, no 4 KB header, nothing to write) */
u32 dw_dump_mode;
static void dw_hs(u32 *w) { (void)w; }
void dw_dump_init(const u8 *ini) { (void)ini; }
void dw_dump_arm(const char *id, u32 fires) { (void)id; (void)fires; }
void dw_dump_tick(void) { }
#else
#pragma GCC push_options
#pragma GCC optimize("Os,no-tree-vectorize")
#define DW_VA 0x80000000u
#define DW_DOFF_NONE 0xFFFFFFFFu

u32 dw_dump_mode;                                           /* ini dwdump= */
static u32 dw_hs_top, dw_sse, dw_htried;
static u8 dw_fx[512] __attribute__((aligned(16)));

_Static_assert(__builtin_offsetof(struct dw_rec, st) == 122u * 4u, "dw_rec layout: tools/h7dump record offsets");
_Static_assert(__builtin_offsetof(struct dw_rec, heads) == 59u * 4u, "dw_rec layout: tools/h7dump record offsets");
_Static_assert(__builtin_offsetof(struct dw_rec, tag) == 116u * 4u, "dw_rec layout: tools/h7dump record offsets");
_Static_assert(DW_OFF_SNAP + DW_SNAP_RINGS + DW_RINGS_SIZE <= DW_OFF_DHDR, "snapshot overlaps the dump header page");
_Static_assert(DW_OFF_DHDR + 0x1000u <= DW_OFF_PMAP && DW_OFF_PMAP + DW_PMAP_SIZE <= DW_OFF_EP, "page map outside its range");
_Static_assert(DW_OFF_HASH + DW_HASH_PAGES * 4u <= DW_OFF_PTCOPY, "hash table overlaps the page table copy");
_Static_assert(DW_OFF_PTCOPY + 0x2000u + DW_PT_MAXPT * 0x1000u <= DW_OFF_REPORT, "page table copy overlaps the report buffer");
_Static_assert(DW_OFF_STASH + 0x1000u + DW_STASH_MAX * 0x1000u <= DW_OFF_METER, "stash overlaps the meter scratch");
_Static_assert(DW_D_OFF_PT + DW_D_PT_SIZE == DW_D_OFF_PMAP && DW_D_OFF_PMAP + DW_PMAP_SIZE == DW_D_OFF_DATA, "dump file sections are not contiguous");

/* ---- the page hash (#661): 8 x 32-bit lanes, a dword rotation and an xor per 16 bytes; bit 0 forced set, so 0 means "not hashed" and 1 is an all-zero page ---- */
static u32 dw_hfold(const u32 *r, u32 n)
{
    u32 h = 0, i;
    for (i = 0; i < n; i++) h = ((h << 5) | (h >> 27)) ^ (r[i] * 0x9E3779B1u);
    return h | 1u;
}
static u32 dw_hash_sse(const u32 *p, u32 *zero)
{
    u32 r[12] __attribute__((aligned(16))); const u32 *q = p; u32 n = 128;
    __asm__ volatile(
        "xorps %%xmm0,%%xmm0\n\txorps %%xmm3,%%xmm3\n\txorps %%xmm1,%%xmm1\n"
        "1:\n\tprefetchnta 256(%0)\n\tmovaps (%0),%%xmm2\n\tmovaps 16(%0),%%xmm4\n"
        "\tshufps $0x93,%%xmm0,%%xmm0\n\txorps %%xmm2,%%xmm0\n\torps %%xmm2,%%xmm1\n"
        "\tshufps $0x93,%%xmm3,%%xmm3\n\txorps %%xmm4,%%xmm3\n\torps %%xmm4,%%xmm1\n"
        "\tadd $32,%0\n\tdec %1\n\tjnz 1b\n"
        "\tmovups %%xmm0,(%2)\n\tmovups %%xmm3,16(%2)\n\tmovups %%xmm1,32(%2)\n"
        : "+r"(q), "+r"(n) : "r"(r) : "memory", "cc");
    *zero = !(r[8] | r[9] | r[10] | r[11]);
    return dw_hfold(r, 8u);
}
static u32 dw_hash_c(const u32 *p, u32 *zero)                /* the bit-exact scalar twin of dw_hash_sse */
{
    u32 a[4] = { 0, 0, 0, 0 }, b[4] = { 0, 0, 0, 0 }, o = 0, i, k, t, r[8];
    for (i = 0; i < 1024u; i += 8u) {
        t = a[3]; a[3] = a[2]; a[2] = a[1]; a[1] = a[0]; a[0] = t;               /* shufps $0x93: [x3 x0 x1 x2] */
        for (k = 0; k < 4u; k++) { a[k] ^= p[i + k]; o |= p[i + k]; }
        t = b[3]; b[3] = b[2]; b[2] = b[1]; b[1] = b[0]; b[0] = t;
        for (k = 0; k < 4u; k++) { b[k] ^= p[i + 4u + k]; o |= p[i + 4u + k]; }
    }
    for (k = 0; k < 4u; k++) { r[k] = a[k]; r[4u + k] = b[k]; }
    *zero = !o;
    return dw_hfold(r, 8u);
}
static u32 dw_hash(const u32 *p, u32 *zero) { return dw_sse ? dw_hash_sse(p, zero) : dw_hash_c(p, zero); }
static u32 dw_hash_safe(const u32 *p, u32 *zero)                /* the game thread's call (the dump job): interrupts off and the xmm state saved around the SSE hash */
{
    u32 fl, h;
    if (!dw_sse) return dw_hash_c(p, zero);
    __asm__ volatile("pushfl; popl %0; cli; fxsave %1" : "=&r"(fl), "=m"(*(u8 (*)[512])dw_fx) :: "memory");
    h = dw_hash_sse(p, zero);
    __asm__ volatile("fxrstor %0; pushl %1; popfl" :: "m"(*(u8 (*)[512])dw_fx), "r"(fl) : "memory", "cc");
    return h;
}
static void dw_pcopy(void *d, const void *s, u32 n)           /* n bytes (a multiple of 4) */
{
    u32 c = n >> 2;
    __asm__ volatile("cld; rep movsl" : "+D"(d), "+S"(s), "+c"(c) :: "memory", "cc");
}
static void dw_pzero(void *d, u32 n)
{
    u32 c = n >> 2;
    __asm__ volatile("cld; rep stosl" : "+D"(d), "+c"(c) : "a"(0) : "memory", "cc");
}

/* ---- the fatal side ---- */
static void dw_ptcopy(u8 *b, u32 cr3, u32 top, u32 *fl)
{
    u32 *h = (u32 *)(b + DW_OFF_PTCOPY), *pd, n = 0, i, pa, sm;
    h[0] = 0; h[1] = cr3; h[2] = 0; h[3] = 0;
    pa = cr3 & 0xFFFFF000u;
    if (!cr3 || pa >= (top << 12) || !dw_pgok(DW_VA | pa)) { *fl |= DW_HF_PD_BAD; return; }
    pd = (u32 *)(b + DW_OFF_PTCOPY + 0x1000u);
    dw_pcopy(pd, (const void *)(DW_VA | pa), 0x1000u);
    sm = (pd[768] & 1u) && (pd[768] & 0xFFFFF000u) == pa;                /* the NT self map: PDE 768 maps the page directory itself, so PT i is at 0xC0000000 + i * 4 KB (page tables are NOT in the identity map: t673pta2 hardware, MmIsAddressValid = 0 on them) */
    for (i = 0; i < 1024u; i++) {                                       /* every 4 KB page table except the identity map (PDE 512 + k) and the self map; 4 MB entries (PSE) hold no RAM the dump needs */
        u32 e = pd[i], ppa = e & 0xFFFFF000u, v;
        if (!(e & 1u) || (e & 0x80u) || i == 768u || (i >= 512u && i - 512u < ((top + 1023u) >> 10))) continue;
        if (ppa >= (top << 12)) continue;
        v = sm ? 0xC0000000u + (i << 12) : (DW_VA | ppa);
        if (!dw_pgok(v)) continue;
        if (n >= DW_PT_MAXPT) { *fl |= DW_HF_PT_FULL; break; }
        dw_pcopy(b + DW_OFF_PTCOPY + 0x2000u + n * 0x1000u, (const void *)v, 0x1000u);
        h[4u + n] = i; n++;
    }
    h[2] = n; h[3] = *fl;
    h[0] = DW_PT_MAGIC;
}
static u32 dw_stash_one(u8 *b, u32 *n, u32 pg, u16 *idx, u32 *seen, u32 *fl)   /* 0 = stop (full) */
{
    u32 *d, *s = (u32 *)(DW_VA + (pg << 12)), i, o = 0;
    if (seen[pg >> 5] & (1u << (pg & 31u))) return 1;
    seen[pg >> 5] |= 1u << (pg & 31u);
    if (!dw_pgok((u32)s)) return 1;                                      /* a page only the process maps (hashed through its VA): the next boot maps it by physical address, no stash */
    if (*n >= DW_STASH_MAX) { *fl |= DW_HF_STASH_FULL; return 0; }
    d = (u32 *)(b + DW_OFF_STASH + 0x1000u + *n * 0x1000u);
    dw_pcopy(d, s, 0x1000u);
    for (i = 0; i < 1024u; i++) o |= d[i];
    if (!o) return 1;                                                    /* an all-zero page is hash 1: nothing to keep */
    idx[pg] = (u16)(++*n);
    return 1;
}
static void dw_stash(u8 *b, const u32 *tab, u32 *fl, u32 *out_n)
{
    u32 *sh = (u32 *)(b + DW_OFF_STASH), seen[DW_STASH_PAGES / 32u], n = 0, pg, j, k;
    u16 *idx = (u16 *)(sh + 4);
    const u32 *pt = (const u32 *)(b + DW_OFF_PTCOPY);
    sh[0] = 0;
    dw_pzero(idx, DW_STASH_PAGES * 2u);
    dw_pzero(seen, sizeof seen);
    if (pt[0] == DW_PT_MAGIC) {                                          /* pass 0: the pages the process maps (the image's globals, the game thread's user data) */
        for (j = 0; j < pt[2]; j++) {
            const u32 *p = (const u32 *)(b + DW_OFF_PTCOPY + 0x2000u + j * 0x1000u);
            for (k = 0; k < 1024u; k++) {
                u32 e = p[k];
                if (!(e & 1u)) continue;
                pg = e >> 12;
                if (pg < DW_STASH_PAGES && tab[pg] > 1u && !dw_stash_one(b, &n, pg, idx, seen, fl)) goto done;
            }
        }
    }
    for (pg = 0; pg < DW_STASH_PAGES; pg++)                              /* pass 1: everything else of the first 4 MB, ascending */
        if (tab[pg] > 1u && !dw_stash_one(b, &n, pg, idx, seen, fl)) break;
done:
    sh[1] = n; sh[2] = *fl; sh[3] = 0;
    sh[0] = DW_STASH_MAGIC;
    *out_n = n;
}
static void dw_hs(u32 *w)
{
    u8 *b = (u8 *)w; u32 *tab = (u32 *)(b + DW_OFF_HASH), top = dw_hs_top, pg, nh = 0, t0, t1, t2, fl = 0, z, ns = 0, t3;
    const struct dw_rec *r = (const struct dw_rec *)(b + DW_OFF_RECORD + DW_REC_HDR);
    if (!dw_dump_mode || !top || dw_htried) return;
    dw_htried = 1;
    w[DW_C_HS_STATE / 4u] = 0; w[DW_C_DM_STATE / 4u] = DW_DS_NONE;                  /* the previous job (if any) is void from here */
    w[DW_C_STAGE / 4u] = DW_STG_HASH;
    t0 = rdtsc32();
    dw_pcopy(b + DW_OFF_SNAP, b, 0x1000u);
    dw_pcopy(b + DW_OFF_SNAP + DW_SNAP_RINGS, b + DW_OFF_RINGS, DW_RINGS_SIZE);
    w[DW_C_HS_NPASS2 / 4u] = 0;
    dw_ptcopy(b, r->cr3, top, &fl);
    if (dw_sse) fl |= DW_HF_SSE;
    t1 = rdtsc32();
    for (pg = 0; pg < top; pg++) {
        u32 va = DW_VA + (pg << 12);
        if (!(pg & 1023u)) w[DW_C_HS_BKT / 4u + (pg >> 10)] = rdtsc32();                              /* per 4 MB: the cycle stamp, turned into a delta below */
        if (pg - (DW_ARENA_PHYS >> 12) < (DW_ARENA_SIZE >> 12) || !dw_pgok(va)) { tab[pg] = 0; continue; }   /* the arena changes under us; not in the identity map: pass 2 */
        tab[pg] = dw_hash((const u32 *)va, &z); nh++;
    }
    for (; pg < DW_HASH_PAGES; pg++) tab[pg] = 0;
    t3 = rdtsc32();
    for (pg = 0; pg < ((top + 1023u) >> 10); pg++) w[DW_C_HS_BKT / 4u + pg] = (pg + 1u < ((top + 1023u) >> 10) ? w[DW_C_HS_BKT / 4u + pg + 1u] : t3) - w[DW_C_HS_BKT / 4u + pg];
    {                                                                    /* pass 2: the pages only the process maps (image, heaps, stacks), hashed through their user VA with the crashed CR3 still loaded */
        const u32 *pt = (const u32 *)(b + DW_OFF_PTCOPY);
        u32 j, k;
        if (pt[0] == DW_PT_MAGIC) for (j = 0; j < pt[2]; j++) {
            const u32 *p = (const u32 *)(b + DW_OFF_PTCOPY + 0x2000u + j * 0x1000u);
            for (k = 0; k < 1024u; k++) {
                u32 e = p[k], q = e >> 12, va = (pt[4u + j] << 22) | (k << 12);
                if (!(e & 1u) || q >= top || tab[q] || q - (DW_ARENA_PHYS >> 12) < (DW_ARENA_SIZE >> 12) || !dw_pgok(va)) continue;
                tab[q] = dw_hash((const u32 *)va, &z); nh++; w[DW_C_HS_NPASS2 / 4u]++;
            }
        }
    }
    t2 = rdtsc32();
    dw_stash(b, tab, &fl, &ns);
    w[DW_C_HS_CYC_S / 4u] = rdtsc32() - t2;
    w[DW_C_HS_CYC_H / 4u] = t2 - t1;
    w[DW_C_HS_NHASH / 4u] = nh; w[DW_C_HS_NSTASH / 4u] = ns; w[DW_C_HS_FLAGS / 4u] = fl;
    w[DW_C_HS_NPT / 4u] = ((const u32 *)(b + DW_OFF_PTCOPY))[2]; w[DW_C_HS_SEQ / 4u] = r->fires;
    w[DW_C_HS_CRC / 4u] = dw_crc(tab, DW_HASH_PAGES);
    w[DW_C_HS_CYC / 4u] = rdtsc32() - t0;
    __asm__ volatile("" ::: "memory");
    w[DW_C_HS_STATE / 4u] = 1u;                                                      /* valid, last */
}

/* ---- boot: the ini, RAM size, the SSE flag ---- */
void dw_dump_init(const u8 *ini)
{
    u32 mm[9], i, cr4 = 0, *w = (u32 *)dw_base;
    dw_dump_mode = bg_key(ini, "dwdump=", 1u);                                        /* 0 off, 1 deferred (default), 2 early */
    if (dw_dump_mode > 2u) dw_dump_mode = 1u;
    for (i = 0; i < 9u; i++) mm[i] = 0;
    mm[0] = sizeof mm;
    dw_hs_top = 0;
    if (((s32 (__attribute__((stdcall)) *)(u32 *))kx_export(181))(mm) >= 0 && mm[1]) dw_hs_top = mm[1] > DW_HASH_PAGES ? DW_HASH_PAGES : mm[1];
    __asm__ volatile("movl %%cr4, %0" : "=r"(cr4));
    dw_sse = (cr4 & 0x200u) != 0;                                                     /* OSFXSR: the kernel allows SSE */
    w[DW_C_HS_TOP / 4u] = dw_hs_top;
    w[DW_C_T_PRES1 / 4u] = 0;
    if (w[DW_C_DM_STATE / 4u] == DW_DS_RUNNING) {                                     /* the last boot's job never finished: counted, never repeated */
        w[DW_C_DM_FAILS / 4u]++; w[DW_C_DM_STATE / 4u] = DW_DS_FAILED; w[DW_C_DM_ERR / 4u] = DW_DE_DIED;
    }
}

/* ---- the next boot: the job ---- */
static void *dw_dh;                                          /* the dump.tmp handle while the job runs */
static u32 dw_dtop, dw_dnb, dw_dmap_c = DW_DOFF_NONE, dw_dmapva, dw_dstart_cyc, dw_dfree_mb, dw_dnz;
static char dw_did[16];
static u8 *dw_dstash, *dw_dbounce;
typedef void *(__attribute__((stdcall)) *dw_mmap_t)(u32, u32, u32);
typedef void (__attribute__((stdcall)) *dw_munmap_t)(u32, u32);

static u32 dw_dfile_has(const char *name, const char *leaf)        /* name\leaf exists in D:\crashes */
{
    void *h; u32 n = dw_path(dw_pa, name, leaf);
    if (fx_open(dw_pa, n, &h, 0x00100001u, 1, 0x60, 0x80) < 0) return 0;
    fx_close(h);
    return 1;
}
static u32 dw_dprune(u32 keep)                               /* delete the dump files of the oldest crash folders until at most keep remain; every dump.tmp goes; the count deleted */
{
    u32 i, j, kept = 0, del = 0; u8 done[DW_NDIR];
    if (dw_scan() == 0xFFFFFFFFu) return 0;
    for (i = 0; i < dw_ndir; i++) { done[i] = 0; fx_rm(dw_pa, dw_path(dw_pa, dw_dirs[i].nm, "dump.tmp"), 0); }
    for (j = 0; j < dw_ndir; j++) {                                      /* newest first */
        u32 best = DW_DOFF_NONE;
        for (i = 0; i < dw_ndir; i++) if (!done[i] && (best == DW_DOFF_NONE || dw_dirs[i].seq > dw_dirs[best].seq)) best = i;
        done[best] = 1;
        if (!dw_dfile_has(dw_dirs[best].nm, DW_DUMP_FILE)) continue;
        if (++kept > keep) { fx_rm(dw_pa, dw_path(dw_pa, dw_dirs[best].nm, DW_DUMP_FILE), 0); del++; }
    }
    return del;
}
static void dw_dunmap(void)
{
    if (dw_dmapva) ((dw_munmap_t)kx_export(183))(dw_dmapva, 0x100000u);
    dw_dmapva = 0; dw_dmap_c = DW_DOFF_NONE;
}
static void dw_dend(u32 *w, u32 st, u32 err)                 /* the job is over (done, failed or skipped): unmap, close, the stats */
{
    dw_dunmap();
    if (dw_dh && st != DW_DS_DONE) { fx_unlink(dw_dh); }
    if (dw_dh) { fx_close(dw_dh); dw_dh = 0; }
    w[DW_C_DM_STATE / 4u] = st; w[DW_C_DM_ERR / 4u] = err;
    w[DW_C_DM_MS / 4u] = *(volatile u32 *)kx_export(156) - w[DW_C_DM_T0 / 4u];
    if (st == DW_DS_FAILED) w[DW_C_DM_FAILS / 4u]++;
    else if (st == DW_DS_SKIPPED) w[DW_C_DM_SKIP / 4u]++;
}
static u32 dw_dwr(u32 *w, const void *p, u32 n)               /* sequential write, 64 KB at a time (the arena buffers are contiguous kernel memory: safe for NtWriteFile) */
{
    const u8 *s = (const u8 *)p;
    while (n) {
        u32 c = n > 0x10000u ? 0x10000u : n;
        if (!fx_io(dw_dh, 1, (void *)s, c, 0)) return 0;
        s += c; n -= c; w[DW_C_DM_BYTES / 4u] += c;
    }
    return 1;
}
static u32 dw_dstart(u32 *w)                                 /* free space, rotation, the temp file, the fixed sections. 1 = running */
{
    u8 *b = (u8 *)w; void *h; unsigned long long av = 0; u32 n, i, est, nz = 0;
    const u32 *tab = (const u32 *)(b + DW_OFF_HASH);
    w[DW_C_DM_BYTES / 4u] = 0; w[DW_C_DM_PAGE / 4u] = 0; w[DW_C_DM_FRAMES / 4u] = 0; w[DW_C_DM_MAXCYC / 4u] = 0; w[DW_C_DM_CYC / 4u] = 0;
    for (i = 0; i < 7u; i++) w[DW_C_DM_CNT / 4u + i] = 0;
    w[DW_C_DM_T0 / 4u] = *(volatile u32 *)kx_export(156);
    dw_dtop = dw_hs_top; dw_dnb = 0; dw_dh = 0;
    for (i = 0; i < dw_dtop; i++) nz += tab[i] > 1u;                    /* the pages that carry data (an upper bound: stale ones will not) */
    est = nz * 4096u + DW_D_OFF_DATA + 0x100000u;
    dw_dnz = nz;
    dw_dprune(DW_DUMP_KEEP);                                             /* (also removes a dump.tmp left by a dead job) */
    for (i = 0; ; i++) {
        n = dw_path(dw_pa, 0, 0);
        if (fx_open(dw_pa, n, &h, 0x00100001u, 3, 0x21, 0x10) < 0) { dw_dend(w, DW_DS_SKIPPED, DW_DE_VOL); return 0; }
        n = fx_avail(h, &av); fx_close(h);
        if (!n) { dw_dend(w, DW_DS_SKIPPED, DW_DE_VOL); return 0; }
        dw_dfree_mb = (u32)(av >> 20); w[DW_C_DM_FREE / 4u] = dw_dfree_mb;
        if (av >= ((unsigned long long)DW_FLOOR_MB << 20) + est) break;
        if (i >= 2u) { dw_dend(w, DW_DS_SKIPPED, DW_DE_FLOOR); return 0; }
        w[DW_C_DM_PRUNED / 4u] += dw_dprune(DW_DUMP_KEEP - 1u - i);     /* keep 1, then 0 older dumps */
    }
    n = dw_path(dw_pa, dw_did, "dump.tmp");
    if (fx_open(dw_pa, n, &h, 0x40110000u, 5, 0x60, 0x80) < 0) { dw_dend(w, DW_DS_FAILED, DW_DE_OPEN); return 0; }
    dw_dh = h;
    /* the header page (written again, complete, at the end), the fixed sections, the page map placeholder */
    dw_pzero(b + DW_OFF_DHDR, 0x1000u);
    dw_pzero(b + DW_OFF_PMAP, DW_PMAP_SIZE);
    if (!dw_dwr(w, b + DW_OFF_DHDR, 0x1000u) || !dw_dwr(w, b + DW_OFF_SNAP, 0x1000u) || !dw_dwr(w, b + DW_OFF_RECORD, 0x1000u)
        || !dw_dwr(w, b + DW_OFF_SNAP + DW_SNAP_RINGS, DW_RINGS_SIZE) || !dw_dwr(w, b + DW_OFF_PTCOPY, DW_D_PT_SIZE) || !dw_dwr(w, b + DW_OFF_PMAP, DW_PMAP_SIZE)) {
        dw_dend(w, DW_DS_FAILED, DW_DE_WRITE); return 0;
    }
    return 1;
}
static u32 dw_dfinish(u32 *w, u32 mode)                      /* the stored pages are written: page map, header, flush, rename, rotate. */
{
    u8 *b = (u8 *)w; u32 *hd = (u32 *)(b + DW_OFF_DHDR), i, n; u32 at[2];
    const struct dw_rec *r = (const struct dw_rec *)(b + DW_OFF_RECORD + DW_REC_HDR);
    dw_dunmap();
    if (dw_dnb && !dw_dwr(w, dw_dbounce, dw_dnb * 0x1000u)) { dw_dend(w, DW_DS_FAILED, DW_DE_WRITE); return 1; }
    dw_dnb = 0;
    hd[0] = DW_D_MAGIC; hd[1] = DW_D_VERSION; hd[2] = DW_D_FLAG_COMPLETE; hd[3] = dw_dtop;
    hd[4] = w[DW_C_DM_CNT / 4u + DW_PC_VERIFIED] + w[DW_C_DM_CNT / 4u + DW_PC_STASH] + w[DW_C_DM_CNT / 4u + DW_PC_STASH_UNV];
    hd[5] = w[DW_C_FIRE_BOOT / 4u]; hd[6] = w[DW_C_BOOTSEQ / 4u]; hd[7] = w[DW_C_HS_RESET / 4u];
    hd[8] = w[DW_C_HS_CYC / 4u]; hd[9] = w[DW_C_HS_CYC_H / 4u];
    for (i = 0; i < 7u; i++) hd[10u + i] = w[DW_C_DM_CNT / 4u + i];
    hd[17] = w[DW_C_HS_NSTASH / 4u]; hd[18] = w[DW_C_HS_FLAGS / 4u]; hd[19] = w[DW_C_HS_NHASH / 4u];
    hd[20] = w[DW_C_DM_BYTES / 4u]; hd[21] = *(volatile u32 *)kx_export(156) - w[DW_C_DM_T0 / 4u]; hd[22] = mode; hd[23] = r->fires;
    for (i = 0; i < 16u; i++) ((char *)(hd + 24))[i] = dw_did[i];
    for (i = 0; i < 24u; i++) ((char *)(hd + 28))[i] = r->tag[i];
    at[0] = DW_D_OFF_PMAP; at[1] = 0;
    if (!fx_io(dw_dh, 1, b + DW_OFF_PMAP, DW_PMAP_SIZE, at)) { dw_dend(w, DW_DS_FAILED, DW_DE_WRITE); return 1; }
    at[0] = 0;
    if (!fx_io(dw_dh, 1, hd, 0x1000u, at)) { dw_dend(w, DW_DS_FAILED, DW_DE_WRITE); return 1; }
    if (!fx_flush(dw_dh)) { dw_dend(w, DW_DS_FAILED, DW_DE_FLUSH); return 1; }
    n = dw_path(dw_pb, dw_did, DW_DUMP_FILE);
    if (fx_rename(dw_dh, dw_pb, n, 0) < 0) { dw_dend(w, DW_DS_FAILED, DW_DE_RENAME); return 1; }
    w[DW_C_DM_DUMPS / 4u]++;
    dw_dend(w, DW_DS_DONE, 0);
    w[DW_C_DM_PRUNED / 4u] += dw_dprune(DW_DUMP_KEEP);                  /* the third dump rotates the oldest out */
    return 1;
}
static void dw_dstore(u32 *w, const void *src)                /* one more stored page into the bounce buffer; a full 64 KB goes to disk */
{
    dw_pcopy(dw_dbounce + dw_dnb * 0x1000u, src, 0x1000u);
    if (++dw_dnb == 16u) {
        if (!dw_dwr(w, dw_dbounce, 0x10000u)) { dw_dnb = 0; dw_dend(w, DW_DS_FAILED, DW_DE_WRITE); return; }
        dw_dnb = 0;
    }
}
static u32 dw_dstep(u32 *w, u32 maxpg)                        /* classify and store up to maxpg pages; 1 = the job is over (done or failed) */
{
    u8 *b = (u8 *)w, *pm = b + DW_OFF_PMAP; const u32 *tab = (const u32 *)(b + DW_OFF_HASH), *sh = (const u32 *)dw_dstash;
    const u16 *idx = (const u16 *)(sh + 4);
    u32 pg = w[DW_C_DM_PAGE / 4u], z, hv;
    while (maxpg-- && pg < dw_dtop) {
        u32 t = tab[pg], cls;
        if (!t) cls = DW_PC_FREE;
        else if (t == 1u) cls = DW_PC_ZERO;
        else if (pg < DW_STASH_PAGES && idx[pg] && sh[0] == DW_STASH_MAGIC) {
            const u32 *s = (const u32 *)(dw_dstash + 0x1000u + (u32)(idx[pg] - 1u) * 0x1000u);
            cls = DW_PC_STASH;
            hv = dw_hash_safe(s, &z);
            if (hv != t) cls = DW_PC_STASH_UNV;
            dw_dstore(w, s);
            if (w[DW_C_DM_STATE / 4u] != DW_DS_RUNNING) return 1;
        } else {
            u8 *slot = dw_dbounce + dw_dnb * 0x1000u;
            if (dw_dmap_c != (pg >> 8)) {
                dw_dunmap();
                dw_dmapva = (u32)((dw_mmap_t)kx_export(177))((pg >> 8) << 20, 0x100000u, 4u);
                dw_dmap_c = dw_dmapva ? (pg >> 8) : DW_DOFF_NONE;
            }
            if (!dw_dmapva) cls = DW_PC_UNREAD;
            else {
                dw_pcopy(slot, (const void *)(dw_dmapva + ((pg & 255u) << 12)), 0x1000u);
                hv = dw_hash_safe((const u32 *)slot, &z);
                if (hv != t) cls = DW_PC_STALE;
                else {
                    cls = DW_PC_VERIFIED;
                    if (++dw_dnb == 16u) {
                        if (!dw_dwr(w, dw_dbounce, 0x10000u)) { dw_dnb = 0; dw_dend(w, DW_DS_FAILED, DW_DE_WRITE); return 1; }
                        dw_dnb = 0;
                    }
                }
            }
        }
        pm[pg] = (u8)cls; w[DW_C_DM_CNT / 4u + cls]++;
        pg++;
    }
    w[DW_C_DM_PAGE / 4u] = pg;
    if (pg >= dw_dtop) { if (w[DW_C_DM_CNT / 4u + DW_PC_UNREAD] == dw_dnz && dw_dnz) { dw_dend(w, DW_DS_FAILED, DW_DE_MAP); return 1; } return dw_dfinish(w, w[DW_C_DM_MODE / 4u]); }
    return 0;
}
static void dw_dgo(u32 *w, u32 maxpg)
{
    u32 t0 = rdtsc32(), c;
    if (w[DW_C_DM_STATE / 4u] == DW_DS_ARMED) {
        w[DW_C_DM_STATE / 4u] = DW_DS_RUNNING;                          /* before any file work: a writer that dies is never repeated */
        hg_hold++;
        if (!dw_dstart(w)) { hg_hold--; return; }
        hg_hold--;
    }
    if (w[DW_C_DM_STATE / 4u] != DW_DS_RUNNING) return;
    hg_hold++;
    dw_dstep(w, maxpg);
    hg_hold--;
    c = rdtsc32() - t0;
    w[DW_C_DM_FRAMES / 4u]++; w[DW_C_DM_CYC / 4u] += c;
    if (c > w[DW_C_DM_MAXCYC / 4u]) w[DW_C_DM_MAXCYC / 4u] = c;
}
void dw_dump_arm(const char *id, u32 fires)
{
    u8 *b = dw_base; u32 *w = (u32 *)b, i;
    u32 mode = dw_dump_mode;
    w[DW_C_DM_STATE / 4u] = DW_DS_NONE;
#ifdef TELEM
    if (w[DW_C_HOLD_DUMP / 4u]) { w[DW_C_HOLD_DUMP / 4u] = 0; mode = 2u; }   /* S9 (#678): `xbx recover dump` asked for the complete dump of this crash */
#endif
    if (!mode) return;
    if (w[DW_C_HS_STATE / 4u] != 1u || w[DW_C_HS_SEQ / 4u] != fires || w[DW_C_HS_TOP / 4u] != dw_hs_top) { w[DW_C_DM_STATE / 4u] = DW_DS_SKIPPED; w[DW_C_DM_ERR / 4u] = DW_DE_NOHASH; w[DW_C_DM_SKIP / 4u]++; return; }
    if (dw_crc((const u32 *)(b + DW_OFF_HASH), DW_HASH_PAGES) != w[DW_C_HS_CRC / 4u]) { w[DW_C_DM_STATE / 4u] = DW_DS_SKIPPED; w[DW_C_DM_ERR / 4u] = DW_DE_CRC; w[DW_C_DM_SKIP / 4u]++; return; }
    for (i = 0; i < 16u; i++) dw_did[i] = id[i];
    for (i = 0; i < 16u; i++) ((char *)(w + DW_C_DM_ID / 4u))[i] = id[i];
    dw_dstash = b + DW_OFF_STASH; dw_dbounce = b + DW_OFF_REPORT;
    w[DW_C_DM_BOOT / 4u] = w[DW_C_BOOTSEQ / 4u]; w[DW_C_DM_MODE / 4u] = mode; w[DW_C_DM_ERR / 4u] = 0;
    w[DW_C_DM_STATE / 4u] = DW_DS_ARMED;
    if (mode == 2u) {                                           /* early: the whole job now, the watchdog petted between slices */
        while (w[DW_C_DM_STATE / 4u] == DW_DS_ARMED || w[DW_C_DM_STATE / 4u] == DW_DS_RUNNING) { hg_idle = 0; dw_dgo(w, 256u); }
    }
}
void dw_dump_tick(void)
{
    u32 *w = (u32 *)dw_base;
    if (!w[DW_C_T_PRES1 / 4u]) { if (hg_beat) w[DW_C_T_PRES1 / 4u] = *(volatile u32 *)kx_export(156); return; }
    if (w[DW_C_DM_MODE / 4u] != 1u) return;
    if (w[DW_C_DM_STATE / 4u] == DW_DS_ARMED || w[DW_C_DM_STATE / 4u] == DW_DS_RUNNING) dw_dgo(w, DW_DUMP_FRAME_PG);
}
#pragma GCC pop_options
#endif
#endif
