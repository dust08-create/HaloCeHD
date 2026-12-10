/* dw_kpatch.c - the kernel patch module (#659 slice S14, #683; plan #669, owner D-arch-188..190). TELEM and PLAYTEST builds only (release: none, D-arch-176).
 * #included by occ.c after dw_arena.c and before dw_detect.c (dw_detect_arm / dw_unhook are thin callers of dw_kp_arm / dw_kp_restore).
 *
 * One table, one arm, one restore. Every patch of the kernel image is FOUND by a pattern search and compared against a signature (bytes with wildcards) BEFORE a byte is written; zero or
 * several matches skip that patch and the arena says why, with the match count (no write is ever made on a guess; #717 S14b, owner D-arch-229: find-and-replace, not fixed offsets). Two kinds:
 *   by scan   (P1, P2: the two `hlt` of the stop and reset tails, hlt -> nop so the CPU spins at a known site instead of halting): the pattern is searched in every executable section of the
 *             kernel PE (headers at 0x80010000) and written only when exactly ONE copy exists. No tested-kernel list gates them; the kernel id and the text hash are report data (kid).
 *   by export (P3: KeBugCheckEx 96 / KeBugCheck 95, the push/ret into dw_kbc_*; P4: HalReturnToFirmware 49, verified here, the push/ret itself is written by asm
 *             install_cold_boot_handler at dw_kp_p4va, which skips when dw_kp_p4bad is set): the address comes from the export table, the signature is the routine's own prologue, searched
 *             in a window of DWK_WIN start offsets after the export (prologue variants); exactly one match is the site.
 * Per patch the arena records where it was found (e.va; pad = match count | section index or window offset << 16) and the report prints every patch.
 * The kernel's .text is NOT reloaded by a quick reboot (#669), so every write is undone by dw_kp_restore before any exit that is not a cold reset: dw_unhook (telem_kexec, bg_launch) and the
 * ordinary / planned branches of cold_boot_handler (dw_hrtf_trap). Original bytes live in the dw arena (control block +0x800), which survives the restart, so a boot that finds our patch
 * still in the kernel (an exit that never ran the restore) puts the arena's originals back first. After a restore the text hash is taken again and compared with the boot hash (taken
 * before the first write): result in the arena (and the next boot's report), a restore that left the kernel different is visible.
 * The hash: 32-bit FNV-1a over .text + KDCODE (VA 0x80010300 .. 0x800420C0), except the 4 bytes of the contiguous-memory limit constant (0x8002255F, widened by asm
 * patch_mem_limit_signature before dw_boot and not undone here). Cold, once per boot and once per restore: scalar, SIMD: rejected (a dependent multiply chain; about 1.5 ms (1.09 M cycles) measured on the console, the arena's hash_cyc: the one figure).
 * Signatures are instruction fragments (opcodes of the patched routine's first bytes), not kernel dumps (#152). A mismatch records only a hash of the bytes it saw and the first differing offset. */
#if defined(TELEM) || defined(PLAYTEST)
#pragma GCC push_options
#pragma GCC optimize("Os,no-tree-vectorize")
#define DWK_N        5u
#define DWK_OFF      0x800u                                 /* the block in the arena's control block (the header crc and the S2..S4 words end below 0x340; the cold clear covers it) */
#define DWK_MAGIC    0x3154504Bu                            /* 'K' 'P' 'T' '1' */
#define DWK_W        0x100u                                 /* in a signature: any byte */
#define DWK_HASH_LO  0x80010300u
#define DWK_HASH_HI  0x800420C0u
#define DWK_P6       0x8002255Fu                            /* the widened limit dword: left out of the hash */
/* ent.state */
#define DWK_S_NONE   0u
#define DWK_S_APPLIED 1u                                    /* written by this module */
#define DWK_S_MISMATCH 2u                                   /* signature differs: skipped */
#define DWK_S_UNKNOWN  3u                                   /* (S14 only: a fixed-VA patch on an untested kernel; no longer set, #717) */
#define DWK_S_MULTI    7u                                   /* the pattern matched more than once: skipped (count in pad) */
#define DWK_WIN        8u                                   /* export patches: the signature may start at offsets 0 .. DWK_WIN-1 of the routine */
#define DWK_S_VERIFIED 4u                                   /* signature matches, the write is made by asm (P4) */
#define DWK_S_ABSENT   5u                                   /* export missing or outside the image: skipped */
#define DWK_S_FAR      8u                                   /* P1 found, but not within 0x400 bytes of P2 in P2's section (or P2 not applied): skipped */
#define DWK_S_PAD      9u                                   /* P4's signature found k > 0 bytes into the routine, the k bytes before it are not known padding: skipped */
#define DWK_S_STALE    6u                                  /* the site already holds a push/ret this module did not record (an older build's hook): left alone */
struct dwk_ent { u32 va, state, flags, seen_hash; u32 first_bad, pad; u8 orig[8]; };   /* 32 bytes; orig = the bytes the write replaced (chg_len <= 6) */
struct dwk_blk {
    u32 magic, ver, ts, kver0, kver1, kid;                  /* kid: index into dwk_tested, 0xFFFFFFFF = not on the list */
    u32 hash0, hash_cyc, applied, skipped, stale, live;     /* hash0: text hash before the first write; masks of patch indices; live: bytes of ours are in the kernel now */
    u32 r_hash, r_res, r_n, r_cyc;                          /* the last restore of this boot: hash after it, 1 equal to hash0 / 2 differs, count, cycles */
    u32 p_res, p_hash, p_n, mod;                            /* the previous boot's last restore (copied at arm), and the kpmod mask in force */
    u32 scan_cyc, scan_n, st;                               /* #717: cycles of the pattern searches, bytes searched, the scanner self-test (0x100 | failed-check mask) */
    struct dwk_ent e[DWK_N];
};
struct dwk_def {
    u8 act, ord_or_fixed, nsig, chg_off, chg_len, val;       /* act 0 byte at chg_off = val, 1 push target; ret (6 bytes), 2 verify only (asm writes the same 6 bytes) */
    u32 where;                                              /* export ordinal (ord_or_fixed 0); 0 for the scanned patches (ord_or_fixed 1) */
    u16 sig[16];
};
static const struct dwk_def dwk_defs[DWK_N] = {
    /* P1 stop tail: ret; cli; hlt; jmp -4. The hlt becomes nop: a cli / nop / jmp spin. Covers the NMI task, the SEH stop and the HalReturnToFirmware(4) fall-through. (Cerbios 3.1.0 Beta: 0x8001A67B) */
    { 0, 1, 5, 2, 1, 0x90, 0, { 0xC3, 0xFA, 0xF4, 0xEB, 0xFC } },
    /* P2 reset tail: mov dx,0xCF9; mov al,0xE; out dx,al; cli; hlt; jmp -4. The hlt becomes nop. (Cerbios 3.1.0 Beta: 0x8001A71D) */
    { 0, 1, 11, 8, 1, 0x90, 0, { 0x66, 0xBA, 0xF9, 0x0C, 0xB0, 0x0E, 0xEE, 0xFA, 0xF4, 0xEB, 0xFC } },
    /* P3a KeBugCheckEx (export 96): prologue, then the call to the lock helper and the two loads of the arguments. */
    { 1, 0, 14, 0, 6, 0, 96, { 0x55, 0x8B, 0xEC, 0x53, 0x56, 0x57, 0xE8, DWK_W, DWK_W, DWK_W, DWK_W, 0x8B, 0x4D, 0x18 } },
    /* P3b KeBugCheck (export 95): four pushes of zero, push [esp+0x14], call KeBugCheckEx, int3. */
    { 1, 0, 16, 0, 6, 0, 95, { 0x33, 0xC0, 0x50, 0x50, 0x50, 0x50, 0xFF, 0x74, 0x24, 0x14, 0xE8, DWK_W, DWK_W, DWK_W, DWK_W, 0xCC } },
    /* P4 HalReturnToFirmware (export 49): the prologue and the routine-2 compare. asm install_cold_boot_handler writes the push/ret. */
    { 2, 0, 12, 0, 6, 0, 49, { 0x55, 0x8B, 0xEC, 0x53, 0x56, 0x8B, 0x75, 0x08, 0x83, 0xFE, 0x02, 0x74 } },   /* (read live, #683: push ebx; push esi; mov esi,[ebp+8]) */
};
/* the tested kernels (D-arch-189/190): version words as dw_fire records them (kver[0], kver[1]), the PE TimeDateStamp, the text hash (0 = not yet measured: not compared) */
static const struct { u32 v0, v1, ts, hash; } dwk_tested[] = {
    { 0x00000001u, 0x00871F48u, 0x693700D7u, 0xF6CE48F7u }, /* Cerbios 3.1.0 Beta, kernel 1.0.8008.135, built 2025-12-08 (the owner's console, #669) */
};
u32 dw_kp_mod;                                              /* ini kpmod=: a mask of patch indices whose signature is deliberately perturbed (the mismatch drill: the real compare runs against a pattern that cannot match) */
u32 dw_kp_p4bad;                                            /* asm install_cold_boot_handler: nonzero = P4's signature did not match, do not write the trap */
u32 dw_kp_p4va;                                             /* where P4's signature was found (asm writes the push/ret there and telem_kexec restores it from there); 0 = the export start */
static u32 dwk_ts, dwk_kv0, dwk_kv1, dwk_scan_bytes;

static struct dwk_blk *dwk_b(void) { return (struct dwk_blk *)(dw_base + DWK_OFF); }
static void dwk_wp(u32 on, u32 *sv)                         /* CR0.WP off (on = 0) saving cr0 + eflags in sv[0..1], back (on = 1); interrupts off while off */
{
    if (!on) {
        __asm__ volatile("pushfl; popl %0; cli; movl %%cr0, %1" : "=r"(sv[1]), "=r"(sv[0]) :: "memory");
        __asm__ volatile("movl %0, %%cr0" :: "r"(sv[0] & ~0x10000u) : "memory");
    } else {
        __asm__ volatile("movl %0, %%cr0; pushl %1; popfl" :: "r"(sv[0]), "r"(sv[1]) : "memory", "cc");
    }
}
static const u8 *dwk_pe(void)                               /* the PE header, validated before any read past the DOS header (#717 review): e_lfanew in [0x40, 0x800], "PE\0\0", the optional header
                                                             * big enough for SizeOfImage, and the whole section table inside the first page; 0 = not a PE we can walk */
{
    const u8 *kb = (const u8 *)0x80010000u, *pe; u32 lf, ns, soh;
    if (kb[0] != 'M' || kb[1] != 'Z') return 0;
    lf = *(const u32 *)(kb + 0x3C);
    if (lf < 0x40u || lf > 0x800u) return 0;
    pe = kb + lf;
    if (*(const u32 *)pe != 0x00004550u) return 0;
    ns = *(const u16 *)(pe + 6); soh = *(const u16 *)(pe + 0x14);
    if (ns > 32u || soh < 0x3Cu || soh > 0x200u || lf + 0x18u + soh + ns * 40u > 0x1000u) return 0;
    return pe;
}
static u32 dwk_in_img(u32 a, u32 n)                         /* [a, a+n) lies inside the kernel image (PE SizeOfImage) */
{
    const u8 *pe = dwk_pe(); u32 sz;
    if (!pe) return 0;
    sz = *(const u32 *)(pe + 0x50u);
    return a >= 0x80010000u && n <= sz && a - 0x80010000u <= sz - n;
}
static u32 dwk_hash(void)                                   /* the text hash (see the header); the P6 dword skipped */
{
    const u8 *p = (const u8 *)DWK_HASH_LO, *e = (const u8 *)DWK_HASH_HI; u32 h = 0x811C9DC5u;
    if (!dwk_in_img(DWK_HASH_LO, DWK_HASH_HI - DWK_HASH_LO)) return 0;
    for (; p < e; p++) { if ((u32)p - DWK_P6 < 4u) continue; h = (h ^ *p) * 0x01000193u; }
    return h;
}
static u32 dwk_site(u32 i)                                  /* the export's address (export patches), 0 = not resolvable or a scanned patch */
{
    const struct dwk_def *d = &dwk_defs[i]; u32 a;
    if (d->ord_or_fixed) return 0;
    a = (u32)kx_export(d->where);
    return a == 0x80010000u ? 0 : a;
}
/* the pattern search: count the copies of d's signature that START in [lo, hi) (bytes up to hi + nsig - 1 are read), *first = the first one. pert (the kpmod drill): the last signature byte cannot
 * match, so the count is 0. The first byte is the filter (no signature starts with a wildcard). */
static u32 dwk_scan_range(const struct dwk_def *d, u32 pert, const u8 *lo, const u8 *hi, const u8 **first)
{
    const u8 *p = lo; u32 n = d->nsig, cnt = 0, j, s0 = d->sig[0];
    for (; p < hi; p++) {
        if (*p != s0) continue;
        for (j = 1; j < n; j++) {
            u32 x = d->sig[j];
            if (pert && j == n - 1u) x = 0x1FFu;
            if (x != DWK_W && x != p[j]) break;
        }
        if (j == n) { if (!cnt) *first = p; cnt++; }
    }
    return cnt;
}
/* the whole kernel: every executable section of the PE (CODE or EXECUTE characteristic) that is NOT discardable (the INIT section is freed after boot: its pages are unmapped, hardware #717
 * first run: #PF at 0x80049000), *sec = the index of the section of the first match */
static u32 dwk_scan_img(const struct dwk_def *d, u32 pert, const u8 **first, u32 *sec)
{
    const u8 *pe = dwk_pe(), *sh; u32 ns, s, cnt = 0, c;
    if (!pe) return 0;
    ns = *(const u16 *)(pe + 6); sh = pe + 0x18 + *(const u16 *)(pe + 0x14);
    for (s = 0; s < ns && s < 32u; s++, sh += 40) {
        u32 ch = *(const u32 *)(sh + 36), vs = *(const u32 *)(sh + 8), va = 0x80010000u + *(const u32 *)(sh + 12);
        if (!(ch & 0x20000020u) || (ch & 0x02000000u) || vs < d->nsig || !dwk_in_img(va, vs)) continue;
        dwk_scan_bytes += vs;
        c = dwk_scan_range(d, pert, (const u8 *)va, (const u8 *)va + (vs - d->nsig + 1u), first);
        if (c && !cnt) *sec = s;
        cnt += c;
    }
    return cnt;
}
/* the scanner on a scratch buffer (not the kernel): a lone copy of each signature counts 1 (wildcard bytes filled with junk), a second copy counts 2, the drill counts 0, a clean buffer 0.
 * Returns the mask of failed checks (bit 0 lone, 1 duplicate, 2 wildcard copy, 3 perturbed, 4 absent). */
static u32 dwk_selftest(void)
{
    u8 b[96]; const u8 *f; u32 i, j, bad = 0, n;
    for (i = 0; i < sizeof b; i++) b[i] = 0x11;
    if (dwk_scan_range(&dwk_defs[1], 0, b, b + sizeof b - 11u + 1u, &f) != 0) bad |= 16u;
    for (j = 0; j < 11u; j++) b[20 + j] = (u8)dwk_defs[1].sig[j];
    n = dwk_scan_range(&dwk_defs[1], 0, b, b + sizeof b - 11u + 1u, &f);
    if (n != 1u || f != b + 20) bad |= 1u;
    if (dwk_scan_range(&dwk_defs[1], 1, b, b + sizeof b - 11u + 1u, &f) != 0) bad |= 8u;
    for (j = 0; j < 11u; j++) b[60 + j] = (u8)dwk_defs[1].sig[j];
    if (dwk_scan_range(&dwk_defs[1], 0, b, b + sizeof b - 11u + 1u, &f) != 2u) bad |= 2u;
    for (i = 0; i < sizeof b; i++) b[i] = 0x11;
    for (j = 0; j < 14u; j++) b[40 + j] = dwk_defs[2].sig[j] == DWK_W ? 0x77 : (u8)dwk_defs[2].sig[j];
    if (dwk_scan_range(&dwk_defs[2], 0, b, b + sizeof b - 14u + 1u, &f) != 1u || f != b + 40) bad |= 4u;
    if (dwk_scan_range(&dwk_defs[2], 0, b + 40 - 3, b + 40 - 3 + DWK_WIN, &f) != 1u || f != b + 40) bad |= 32u;          /* the export window: a start 3 bytes in is found, one 1 byte past the window is not */
    if (dwk_scan_range(&dwk_defs[2], 0, b + 40 - 3 - DWK_WIN, b + 40 - DWK_WIN, &f) != 0) bad |= 32u;
    return bad;
}
/* is the patch's written state at f? (byte: the value; push/ret forms: 0x68, the target this module recorded in e->flags, 0xC3) */
static u32 dwk_is_ours(const struct dwk_def *d, const struct dwk_ent *e, const u8 *f)
{
    if (d->act == 0) return f[d->chg_off] == d->val;
    return f[0] == 0x68u && f[5] == 0xC3u && e->flags && *(const u32 *)(f + 1) == e->flags;
}
static u32 dwk_ident(u32 *ts, u32 *v0, u32 *v1)             /* the live kernel's PE stamp and version words; 0 = no PE at the base */
{
    const u8 *pe = dwk_pe(); const u16 *kv;
    if (!pe || !dwk_in_img(0x80010000u, 0x1000u)) return 0;
    *ts = *(const u32 *)(pe + 8u);
    *v0 = *v1 = 0;
    kv = (const u16 *)kx_export(324);
    if ((u32)kv != 0x80010000u && dwk_in_img((u32)kv, 8u)) { *v0 = (u32)kv[0] | (u32)kv[1] << 16; *v1 = (u32)kv[2] | (u32)kv[3] << 16; }
    return 1;
}
static void dwk_put(u32 va, const u8 *src, u32 n)            /* n bytes into the kernel, WP off around the stores */
{
    u32 sv[2], j; u8 *f = (u8 *)va;
    dwk_wp(0, sv);
    for (j = 0; j < n; j++) f[j] = src[j];
    dwk_wp(1, sv);
}
/* put the recorded originals back at every site that still holds our bytes. A site that does not (an earlier restore, a cold reset, someone else's code) is left alone.
 * The arena survives an SMC reset, so a record may be older than the kernel: unless the arena's kernel id (PE stamp, version words) equals the live kernel's, the record is dropped
 * without a write; a push/ret site is ours only when its target is the one recorded at the write. */
static void dwk_undo(struct dwk_blk *k)
{
    u32 i, ts, v0, v1, same;
    if (!k->live) return;
    same = dwk_ident(&ts, &v0, &v1) && k->ts == ts && k->kver0 == v0 && k->kver1 == v1;
    for (i = 0; i < DWK_N; i++) {
        const struct dwk_def *d = &dwk_defs[i]; struct dwk_ent *e = &k->e[i]; u8 *f;
        if (!(k->live & (1u << i)) || !e->va || !dwk_in_img(e->va, 16u)) continue;
        f = (u8 *)e->va;
        if (same && dwk_is_ours(d, e, f)) dwk_put(e->va + d->chg_off, e->orig, d->chg_len);
        k->live &= ~(1u << i);
    }
}
/* the signature compare: 0 = equal, else 1 + the first differing offset; *seen = a hash of the n bytes read */
static u32 dwk_cmp(const struct dwk_def *d, const u8 *f, u32 pert, u32 *seen)
{
    u32 j, bad = 0, h = 0x811C9DC5u;
    for (j = 0; j < d->nsig; j++) {
        u32 x = d->sig[j]; h = (h ^ f[j]) * 0x01000193u;
        if (j == 0 && pert) x ^= 1u;                         /* the drill: the first byte cannot match */
        if (x != DWK_W && x != f[j] && !bad) bad = j + 1u;
    }
    *seen = h;
    return bad;
}

void dw_kbc_ex_entry(void);
void dw_kbc_entry(void);
void dw_kp_arm(u32 kbc_ok)                                 /* kbc_ok = 0: no reset address for the stop entries, so the two bugcheck patches are skipped (never half armed) */
{
    struct dwk_blk *k; u32 ii, t0 = rdtsc32(), t1, kid;
    if (!dw_base) return;
    k = dwk_b();
    if (k->magic == DWK_MAGIC && k->ver == 1u) {                                /* a v1 record (no scan words: its e[] sits 12 bytes lower): shift e[] up into the v2 place so the undo below can take our bytes out */
        u8 *dst = (u8 *)k->e + sizeof k->e, *src = dst - 12; u32 n = sizeof k->e;
        while (n--) *--dst = *--src;
        k->scan_cyc = k->scan_n = k->st = 0; k->ver = 2u;
    }
    if (k->magic != DWK_MAGIC || k->ver != 2u) { u32 *z = (u32 *)k, n = sizeof *k / 4u; k->magic = 0; while (n--) *z++ = 0; k->ver = 2u; k->magic = DWK_MAGIC; }
    k->p_res = k->r_res; k->p_hash = k->r_hash; k->p_n = k->r_n;                /* the previous boot's restore result, before this boot overwrites it */
    k->r_res = 0; k->r_hash = 0; k->r_n = 0; k->r_cyc = 0; k->applied = k->skipped = k->stale = 0; k->mod = dw_kp_mod;
    dw_kp_p4bad = 0; dw_kp_p4va = 0; dwk_scan_bytes = 0;
    dwk_undo(k);                                                                /* our bytes left in the kernel by an exit that never ran the restore: out first (the arena holds the originals) */
    if (!dwk_in_img(0x80010000u, 0x1000u)) { k->kid = 0xFFFFFFFFu; dw_kbc_state |= 8u; return; }   /* not a PE at the kernel base: touch nothing */
    dwk_ident(&dwk_ts, &dwk_kv0, &dwk_kv1);
    k->ts = dwk_ts; k->kver0 = dwk_kv0; k->kver1 = dwk_kv1;
    k->hash0 = dwk_hash();
    for (kid = 0; kid < sizeof dwk_tested / sizeof dwk_tested[0]; kid++)
        if (dwk_tested[kid].v0 == dwk_kv0 && dwk_tested[kid].v1 == dwk_kv1 && dwk_tested[kid].ts == dwk_ts && (!dwk_tested[kid].hash || dwk_tested[kid].hash == k->hash0)) break;
    k->kid = kid < sizeof dwk_tested / sizeof dwk_tested[0] ? kid : 0xFFFFFFFFu;
    k->st = 0x100u | dwk_selftest(); t1 = rdtsc32();
    for (ii = 0; ii < DWK_N; ii++) {
        u32 i = ii == 0u ? 1u : ii == 1u ? 0u : ii;                             /* P2 before P1: P1 is checked against P2's site */
        const struct dwk_def *d = &dwk_defs[i]; struct dwk_ent *e = &k->e[i]; u32 a0 = dwk_site(i), a = a0, bad = 0, j, cnt, via = 0, pert = (dw_kp_mod >> i) & 1u;
        const u8 *fp = 0;
        e->va = a0; e->state = DWK_S_NONE; e->first_bad = 0; e->seen_hash = 0; e->flags = 0; e->pad = 0;
        if (d->ord_or_fixed) {                                                  /* scanned: the kernel image's executable sections */
            cnt = dwk_scan_img(d, pert, &fp, &via); a = (u32)fp;
        } else {                                                                /* export: the window after the export start */
            if (!a0 || !dwk_in_img(a0, d->nsig + DWK_WIN) || (d->act == 1 && !kbc_ok)) { e->state = DWK_S_ABSENT; k->skipped |= 1u << i; if (d->act == 2) dw_kp_p4bad = 1; continue; }
            cnt = dwk_scan_range(d, pert, (const u8 *)a0, (const u8 *)a0 + DWK_WIN, &fp); a = (u32)fp; via = cnt ? a - a0 : 0;
        }
        e->pad = (cnt > 0xFFFFu ? 0xFFFFu : cnt) | via << 16;
        if (cnt != 1u) {
            e->state = cnt ? DWK_S_MULTI : DWK_S_MISMATCH;
            if (a0) {
                bad = dwk_cmp(d, (const u8 *)a0, pert, &e->seen_hash); e->first_bad = bad;                  /* (what the routine's start holds: the report's bad_at / seen_hash) */
                if (!cnt && d->act != 0 && ((const u8 *)a0)[0] == 0x68u && ((const u8 *)a0)[5] == 0xC3u) { e->state = DWK_S_STALE; k->stale |= 1u << i; }
            }
            k->skipped |= 1u << i;
            if (d->act == 2) dw_kp_p4bad = 1;
            continue;
        }
        if (i == 0u) {                                                          /* P1 is a 5-byte pattern: it must lie in P2's section within 0x400 bytes of P2 (0xA2 apart on Cerbios), else it may be another routine */
            const struct dwk_ent *q = &k->e[1]; u32 dd = a > q->va ? a - q->va : q->va - a;
            if (q->state != DWK_S_APPLIED || dd >= 0x400u || (q->pad >> 16) != via) { e->va = a; e->state = DWK_S_FAR; k->skipped |= 1u; continue; }
        }
        if (d->act != 0 && via) {                                               /* a push/ret patch (P3a, P3b, P4) found k = via bytes into the routine: those k bytes are not in the signature, so they must be known padding (nops, or mov edi,edi) */
            const u8 *s = (const u8 *)a0; u32 q, ok = 1;
            if (!(via == 2u && s[0] == 0x8Bu && s[1] == 0xFFu)) for (q = 0; q < via; q++) if (s[q] != 0x90u) ok = 0;
            if (!ok) { e->va = a; e->state = DWK_S_PAD; k->skipped |= 1u << i; if (d->act == 2) dw_kp_p4bad = 1; continue; }
        }
        e->va = a;                                                              /* the site: where the search found it (the restore, the report and asm use this) */
        if (d->act == 2) dw_kp_p4va = a;
        for (j = 0; j < 8u; j++) e->orig[j] = j < d->chg_len ? ((const u8 *)a)[d->chg_off + j] : 0;
        if (d->act == 2) { e->state = DWK_S_VERIFIED; k->live |= 1u << i; continue; }   /* (live = asm will write it; the restore only acts on a site that holds the push/ret) */
        if (d->act == 0) { dwk_put(a + d->chg_off, &d->val, 1u); }
        else {
            u32 t = i == 2u ? (u32)dw_kbc_ex_entry : (u32)dw_kbc_entry; u8 w[6];
            w[0] = 0x68u; w[1] = (u8)t; w[2] = (u8)(t >> 8); w[3] = (u8)(t >> 16); w[4] = (u8)(t >> 24); w[5] = 0xC3u;
            e->flags = t; dwk_put(a, w, 6u);                 /* the target is recorded first: the restore only takes a site whose push goes there */
            dw_kbc_state |= 1u << (i - 2u);                 /* bit 0 KeBugCheckEx patched, 1 KeBugCheck patched (the report's kbc_hook, as before) */
        }
        e->state = DWK_S_APPLIED; k->applied |= 1u << i; k->live |= 1u << i;
    }
    if (k->skipped & 0x0Cu) dw_kbc_state |= 4u;         /* (kept: a stale / refused bugcheck hook shows in the same bit as before) */
    dw_kbc_state = (dw_kbc_state & 0xFFu) | (k->applied & 0xFFu) << 8 | (k->skipped & 0xFFu) << 16 | (k->kid == 0xFFFFFFFFu ? 0x2000000u : 0x1000000u);
    k->scan_cyc = rdtsc32() - t1; k->scan_n = dwk_scan_bytes; k->hash_cyc = t1 - t0;
}

/* asm install_cold_boot_handler, after it wrote the trap: the target it wrote goes into the arena record, so a later boot recognises the trap as ours (even one left by another build of this xbe) */
void dw_kp_p4set(u32 target)
{
    struct dwk_blk *k;
    if (!dw_base) return;
    k = dwk_b();
    if (k->magic == DWK_MAGIC && k->e[4].state == DWK_S_VERIFIED) k->e[4].flags = target;
}

/* before every exit that is not a cold reset into the BIOS-fresh kernel (see the header). Safe to call twice and with nothing armed. */
void dw_kp_restore(void)
{
    struct dwk_blk *k; u32 t0;
    if (!dw_base) return;
    k = dwk_b();
    if (k->magic != DWK_MAGIC || !k->live) return;
    t0 = rdtsc32();
    dwk_undo(k);
    k->r_hash = dwk_hash(); k->r_res = k->r_hash == k->hash0 ? 1u : 2u; k->r_n++; k->r_cyc = rdtsc32() - t0;
    dw_kbc_state &= ~3u;
    __asm__ volatile("wbinvd" ::: "memory");               /* the result must reach RAM: the exit that follows is a reset (hardware, #683: without it the arena kept no result across the SMC reset) */
}
#pragma GCC pop_options
#endif
