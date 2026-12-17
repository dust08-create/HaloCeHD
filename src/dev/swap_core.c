/* SPDX-License-Identifier: MIT
 * swap_core.c - #895 (S5c of #806): the pure and kernel-call parts of the switch to our kernel, as the game's own MIT code (#included by swap.c; every flavour, inside the boot-only section H7BOOT,
 * #889 S5e: 0 bytes in the resident cave).
 *
 * Clean room. Written from the behaviour in docs/modules/loader.md, the hand-over record's format (the kernel's titles/hand_over_record.h: fields, magics, lengths), FIPS 180-4 (SHA-256),
 * the PE format, and what the PC tests (tools/xbepack/kswap_test.go, cave_test.go, parts_test.go, probe1_test.go's hand-over checks) demand of it. What was read of loader/ and the kernel
 * fork, exactly: the numbers of loader/probe1/layout.h (addresses and offsets of the stage block, window and regions), the kernel import ordinals of loader/common/common_imports.h and
 * loader/probe1/imports.h (their order is what the tests pin), and the kernel's titles/hand_over_record.h and hardware/ide/host_proof.h (the record's format, the checksum and flag meanings).
 * No loader/ source code was read, and nothing of loader/ is included by this file.
 *
 * What is here: the SHA-256, the kernel file's checks (size, SHA-256, PE header), the list of live physical ranges (adjacent pages merged), the layout checks, the staging block's
 * allocation, the stage block itself (the trampoline's parameters, its GDT and code, the hand-over record version 5), the read-only file reads (the running xbe's section, the host's
 * partitions). The machine itself (ports, screen, the device quiesce, the trampoline) is swap_hw.c.
 * Integer only (the pragma of swap.c): one-shot boot work, no FPU state to save; the SHA-256 is a serial chain of 32-bit rotates and adds. */

#define SW_SC __attribute__((stdcall))
static void sw_w32(u8 *p, u32 v) { p[0] = (u8)v; p[1] = (u8)(v >> 8); p[2] = (u8)(v >> 16); p[3] = (u8)(v >> 24); }
static u32 sw_r32(const u8 *p) { return (u32)p[0] | (u32)p[1] << 8 | (u32)p[2] << 16 | (u32)p[3] << 24; }
static void sw_zero(u8 *p, u32 n) { while (n--) *p++ = 0; }
static u32 sw_rotl(u32 x, u32 n) { return x << n | x >> (32u - n); }

/* ---- SHA-256 (FIPS 180-4) ---- */
static const u32 K256[64] = {
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5, 0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da, 0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3, 0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2 };
static u32 sw_ror(u32 x, u32 n) { return x >> n | x << (32u - n); }
static void sha_block(u32 *h, const u8 *b)
{
    u32 w[64], a, e, i, v[8], t1, t2;
    for (i = 0; i < 16u; i++) w[i] = (u32)b[4 * i] << 24 | (u32)b[4 * i + 1] << 16 | (u32)b[4 * i + 2] << 8 | b[4 * i + 3];
    for (; i < 64u; i++) {
        a = w[i - 15]; e = w[i - 2];
        w[i] = w[i - 16] + (sw_ror(a, 7) ^ sw_ror(a, 18) ^ (a >> 3)) + w[i - 7] + (sw_ror(e, 17) ^ sw_ror(e, 19) ^ (e >> 10));
    }
    for (i = 0; i < 8u; i++) v[i] = h[i];
    for (i = 0; i < 64u; i++) {
        a = v[0]; e = v[4];
        t1 = v[7] + (sw_ror(e, 6) ^ sw_ror(e, 11) ^ sw_ror(e, 25)) + ((e & v[5]) ^ (~e & v[6])) + K256[i] + w[i];
        t2 = (sw_ror(a, 2) ^ sw_ror(a, 13) ^ sw_ror(a, 22)) + ((a & v[1]) ^ (a & v[2]) ^ (v[1] & v[2]));
        v[7] = v[6]; v[6] = v[5]; v[5] = e; v[4] = v[3] + t1; v[3] = v[2]; v[2] = v[1]; v[1] = a; v[0] = t1 + t2;
    }
    for (i = 0; i < 8u; i++) h[i] += v[i];
}
void sha256(const u8 *p, u32 n, u8 *out)
{
    static const u32 iv[8] = { 0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19 };
    u32 h[8], i, rest = n & 63u;
    u8 t[128];
    for (i = 0; i < 8u; i++) h[i] = iv[i];
    for (i = 0; i + 64u <= n; i += 64u) sha_block(h, p + i);
    for (i = 0; i < rest; i++) t[i] = p[n - rest + i];
    t[rest++] = 0x80;
    for (i = rest; i < 128u; i++) t[i] = 0;
    i = rest > 56u ? 128u : 64u;
    t[i - 1] = (u8)(n << 3); t[i - 2] = (u8)(n >> 5); t[i - 3] = (u8)(n >> 13); t[i - 4] = (u8)(n >> 21); t[i - 5] = (u8)(n >> 29);
    for (rest = 0; rest < i; rest += 64u) sha_block(h, t + rest);
    for (i = 0; i < 32u; i++) out[i] = (u8)(h[i >> 2] >> (24u - 8u * (i & 3u)));
}

/* ---- the kernel file ---- */
#define FILE_MAX 0x200000u               /* the largest kernel file taken (a stage block of it still fits one 4 MB region) */
struct kexpect { u32 size; u8 sha[32]; };
struct kinfo { u32 entry, image_len; };
enum { KF_OK = 0, KF_SIZE = 1, KF_HASH = 2, KF_HEADER = 3 };
/* The file is what the build pinned (size, SHA-256), and a PE image for 0x80010000 whose SizeOfImage is the file's size and whose entry point lies inside it. */
u32 kfile_check(const u8 *f, u32 len, const struct kexpect *ex, struct kinfo *ki)
{
    u8 d[32]; u32 i, nt, ep;
    if (len != ex->size || len < 0x200u || len > FILE_MAX) return KF_SIZE;
    sha256(f, len, d);
    for (i = 0; i < 32u && d[i] == ex->sha[i]; i++) ;
    if (i < 32u) return KF_HASH;
    nt = sw_r32(f + 0x3C);
    if (nt < 0x40u || nt > len - 0x58u || sw_r32(f + nt) != 0x4550u || sw_r32(f + nt + 0x34) != 0x80010000u || sw_r32(f + nt + 0x50) != len) return KF_HEADER;
    ep = sw_r32(f + nt + 0x28);
    if (ep == 0 || ep >= len) return KF_HEADER;
    ki->entry = 0x80010000u + ep; ki->image_len = len;
    return KF_OK;
}

/* ---- the live physical ranges: everything the swap must not put its block on ---- */
#define LIVE_MAX 384u
struct lrange { u32 lo, hi; };           /* inclusive */
struct live { struct lrange *r; u32 n, max; };   /* n counts every range asked for; above max the list is a refusal (LAY_FULL), never a check against a short one */
struct live_in { u32 cr3, selfmap; const volatile u32 *pde; u32 gdt_base, gdt_lim, idt_base, idt_lim, fb_lo, fb_bytes, img_va, img_bytes, sp; };
static void live_add(struct live *l, u32 lo, u32 hi)
{
    u32 i = 0;
    if (l->n > l->max) { l->n++; return; }
    while (i < l->n) {                   /* take in every listed range this one overlaps or touches (a merge can make it touch the next) */
        struct lrange *r = &l->r[i];
        if ((r->hi >= lo || (r->hi != 0xFFFFFFFFu && r->hi + 1u == lo)) && (r->lo <= hi || (hi != 0xFFFFFFFFu && hi + 1u == r->lo))) {
            if (r->lo < lo) lo = r->lo;
            if (r->hi > hi) hi = r->hi;
            *r = l->r[--l->n];
            i = 0;
        } else i++;
    }
    if (l->n < l->max) { l->r[l->n].lo = lo; l->r[l->n].hi = hi; }
    l->n++;
}
static void live_va(struct live *l, u32 va)       /* the page of a virtual address, if the kernel maps it */
{
    u32 ph;
    if (!k_valid(va)) return;
    ph = k_phys(va) & ~0xFFFu;
    live_add(l, ph, ph | 0xFFFu);
}
void live_gather(struct live *l, const struct live_in *e)
{
    u32 i, p;
    l->n = 0;
    live_add(l, e->cr3 & ~0xFFFu, e->cr3 | 0xFFFu);
    for (i = 0; i < 1024u; i++) {        /* every page table (a 4 MB entry has none) */
        p = e->pde[i];
        if ((p & 1u) && !(p & 0x80u)) live_add(l, p & ~0xFFFu, p | 0xFFFu);
    }
    for (p = e->gdt_base & ~0xFFFu; p <= (e->gdt_base + e->gdt_lim) >> 12 << 12; p += 0x1000u) live_va(l, p);
    for (p = e->idt_base & ~0xFFFu; p <= (e->idt_base + e->idt_lim) >> 12 << 12; p += 0x1000u) live_va(l, p);
    if (e->fb_bytes) live_add(l, e->fb_lo, e->fb_lo + e->fb_bytes - 1u);
    for (i = 0; i < e->img_bytes; i += 0x1000u) live_va(l, e->img_va + i);    /* the running image (this code) */
    live_va(l, (e->sp & ~0xFFFu) - 0x1000u);                                   /* the stack's page and the one below it */
    live_va(l, e->sp & ~0xFFFu);
}

/* ---- the layout: where the stage block may be ---- */
#define SW_WIN_LO 0x01000000u            /* the staging window: 16 MB to 60 MB less a byte; the kernel keeps everything outside it (and the first 16 MB) */
#define SW_WIN_HI 0x03BFFFFFu
#define SW_RGN_FIRST 4u                  /* 4 MB regions inside it that the block may take */
#define SW_RGN_LAST 14u
enum { LAY_OK = 0, LAY_FULL = 1, LAY_WINDOW = 2, LAY_FORBID = 3, LAY_TARGET = 4, LAY_LIVE = 5, LAY_FB_TARGET = 6, LAY_FB_STAGE = 7 };
static u32 sw_hit(u32 alo, u32 ahi, u32 blo, u32 bhi) { return alo <= bhi && blo <= ahi; }
/* The block [sph, sph + sbytes) against: the window, what the kernel keeps (CONTRACT: the first megabyte, 0x400000.., the splash area at 0xC00000.., the top 4 MB), what the trampoline writes
 * (the kernel at 0x10000, page 2, the page directory at 0xF000), every live range; then the screen buffer against the copy targets and the block. 0 or LAY_*; *which: the list's index. */
u32 stage_layout(u32 sph, u32 sbytes, u32 image_len, u32 fb_lo, u32 fb_bytes, const struct live *l, u32 *which)
{
    static const struct lrange forbid[4] = { { 0, 0xFFFFF }, { 0x400000, 0x405FFF }, { 0xC00000, 0xC3FFFF }, { 0x3FE0000, 0xFFFFFFFFu } };
    struct lrange tg[3] = { { 0x10000, 0x10000u + image_len - 1u }, { 0x2000, 0x2FFF }, { 0xF000, 0xFFFF } };
    u32 i, shi = sph + sbytes - 1u;
    *which = 0;
    if (l->n > l->max) return LAY_FULL;
    if (!sbytes || shi < sph || sph < SW_WIN_LO || shi > SW_WIN_HI) return LAY_WINDOW;
    for (i = 0; i < 4u; i++) if (sw_hit(sph, shi, forbid[i].lo, forbid[i].hi)) { *which = i; return LAY_FORBID; }
    for (i = 0; i < 3u; i++) if (sw_hit(sph, shi, tg[i].lo, tg[i].hi)) { *which = i; return LAY_TARGET; }
    for (i = 0; i < l->n; i++) if (sw_hit(sph, shi, l->r[i].lo, l->r[i].hi)) { *which = i; return LAY_LIVE; }
    if (fb_bytes) {
        for (i = 0; i < 3u; i++) if (sw_hit(fb_lo, fb_lo + fb_bytes - 1u, tg[i].lo, tg[i].hi)) return LAY_FB_TARGET;
        if (sw_hit(fb_lo, fb_lo + fb_bytes - 1u, sph, shi)) return LAY_FB_STAGE;
    }
    return LAY_OK;
}

/* ---- the stage block: allocation ---- */
#define ST_ZERO     0x1000u              /* a page of zeros (the source of page 2) */
#define ST_RECORD   0x2000u              /* the hand-over record (0x2C4 bytes) */
#define ST_LIVE     0x2400u              /* the live list, LIVE_MAX entries, up to ST_IMAGE */
#define ST_IMAGE    0x3000u              /* the kernel file as read */
#define STAGE_SLACK 0x1000u
/* The first 4 MB region (16 MB to 60 MB) whose page-directory entry is empty and in which the kernel gives a block: its virtual address, 0 when none (*why: a text, 'BAD...' when the kernel
 * gave a block that is not inside the region it was asked for or is not page aligned). *phys: its physical address, *region: the region. */
u32 stage_alloc(u32 bytes, u32 cr3, const volatile u32 *pde, u32 *phys, u32 *region, const char **why)
{
    u32 r, va, ph;
    (void)cr3;
    *why = 0;
    for (r = SW_RGN_FIRST; r <= SW_RGN_LAST; r++) {
        if (pde[r]) continue;
        va = k_alloc(bytes, r << 22, (r << 22) + 0x3FFFFFu, 0x1000u, 0x04u);
        if (!va) continue;
        ph = k_phys(va);
        if ((va & 0xFFFu) || (ph & 0xFFFu) || ph < (r << 22) || ph + bytes - 1u > (r << 22) + 0x3FFFFFu) { *why = "BAD BLOCK"; return 0; }
        *phys = ph; *region = r;
        return va;
    }
    *why = "NO FREE REGION";
    return 0;
}

/* ---- the stage block: the trampoline's parameters, its GDT and code, and the record ---- */
#define PB_MAGIC     0x00u               /* page 0 of the block: the parameters the trampoline reads */
#define PB_ENTRY     0x04u               /* the kernel's entry (virtual) */
#define PB_KEYS      0x08u               /* the second argument of the entry: 0 (the kernel takes no keys) */
#define PB_RECORD    0x0Cu               /* the record's physical address */
#define PB_NCOPY     0x10u               /* the copy list: PB_NCOPY entries of {source, target, bytes} at PB_COPY, at most 4 */
#define PB_COPY      0x14u
#define PB_BSS_DST   0x44u
#define PB_BSS_LEN   0x48u
#define PB_SUM       0x4Cu               /* the checksum the first copy must have (sw_sum) */
#define PB_FB        0x50u
#define PB_FBDW      0x54u
#define PB_FILL_JUMP 0x58u
#define PB_FILL_BAD  0x5Cu
#define PB_FILL_PG   0x60u
#define PB_HOLD      0x64u               /* PM ticks a failure sign stays up */
#define PB_RESULT    0x68u               /* the trampoline's: 2 handed over, 3 a check failed */
#define PB_LED_JUMP  0x6Cu               /* the SMC LED patterns, one byte each */
#define PB_LED_BAD   0x6Du
#define PB_LED_PG    0x6Eu
#define PB_HOLD_GOOD 0x70u
#define PB_GDT       0x80u               /* 3 descriptors */
#define PB_GDTR      0x98u               /* limit (16 bits), base */
#define TR_CODE      0x100u
#define TR_CODE_MAX  0x700u
#define REC_SIZE     0x2C4u
enum { STAGE_OK = 0, STAGE_TRAMP_BIG = 1, STAGE_TRAMP_COPY = 2, STAGE_BAD_GAME = 3, STAGE_NO_PARTS = 4, STAGE_NO_SHA = 5 };
struct host_part { u32 status, flags, start_lo, start_hi, len_lo, len_hi, sum, rsv0, number, rsv1; };   /* what the host kernel answered for a partition, 40 bytes, as the record carries it */
#define PARTS_COUNT 8u
struct stage_args {
    u8 *P; u32 ph, entry, image_len, bss_len, fb_phys, fb_dwords, fill_jump, fill_bad, fill_pg;
    const char *game; u32 game_len;
    const struct host_part *parts; u32 time_lo, time_hi;
    const u8 *sha;
};
extern const u8 swap_tramp_start[], swap_tramp_end[];     /* swap_hw.c: the trampoline, position independent */
/* The checksum of the copy: rotate left by one, add the byte. */
u32 sw_sum(const u8 *p, u32 n)
{
    u32 s = 0;
    while (n--) s = sw_rotl(s, 1) + *p++;
    return s;
}
u32 stage_build(const struct stage_args *a)
{
    u8 *P = a->P; u32 i, n = (u32)(swap_tramp_end - swap_tramp_start), ph = a->ph;
    u8 *R = P + ST_RECORD;
    if (n > TR_CODE_MAX) return STAGE_TRAMP_BIG;
    if (!a->game_len || a->game_len > 255u) return STAGE_BAD_GAME;
    for (i = 0; i < a->game_len; i++) if ((u8)a->game[i] < 0x20 || (u8)a->game[i] > 0x7E) return STAGE_BAD_GAME;
    if (!a->parts) return STAGE_NO_PARTS;
    if (!a->sha) return STAGE_NO_SHA;
    sw_zero(P, ST_LIVE);                  /* page 0, the zero page, the record's page up to the live list (which stays) */
    sw_w32(P + PB_MAGIC, 0x31425250u); sw_w32(P + PB_ENTRY, a->entry); sw_w32(P + PB_RECORD, ph + ST_RECORD);
    sw_w32(P + PB_NCOPY, 2);
    sw_w32(P + PB_COPY, ph + ST_IMAGE); sw_w32(P + PB_COPY + 4, 0x10000u); sw_w32(P + PB_COPY + 8, a->image_len);          /* the kernel to 0x10000 */
    sw_w32(P + PB_COPY + 12, ph + ST_ZERO); sw_w32(P + PB_COPY + 16, 0x2000u); sw_w32(P + PB_COPY + 20, 0x1000u);          /* page 2 zeroed */
    sw_w32(P + PB_BSS_DST, 0x10000u + a->image_len); sw_w32(P + PB_BSS_LEN, a->bss_len);
    sw_w32(P + PB_SUM, sw_sum(P + ST_IMAGE, a->image_len));
    sw_w32(P + PB_FB, a->fb_phys); sw_w32(P + PB_FBDW, a->fb_dwords);
    sw_w32(P + PB_FILL_JUMP, a->fill_jump); sw_w32(P + PB_FILL_BAD, a->fill_bad); sw_w32(P + PB_FILL_PG, a->fill_pg);
    sw_w32(P + PB_HOLD, 5062500u);        /* 1.5 s of the 3.375 MHz PM timer */
    P[PB_LED_JUMP] = 0xF5; P[PB_LED_BAD] = 0xF0; P[PB_LED_PG] = 0x3C;
    sw_w32(P + PB_GDT + 8, 0x0000FFFFu); sw_w32(P + PB_GDT + 12, 0x00CF9A00u);      /* flat 4 GB code, then data */
    sw_w32(P + PB_GDT + 16, 0x0000FFFFu); sw_w32(P + PB_GDT + 20, 0x00CF9200u);
    P[PB_GDTR] = 23; P[PB_GDTR + 1] = 0; sw_w32(P + PB_GDTR + 2, ph + PB_GDT);
    for (i = 0; i < n; i++) P[TR_CODE + i] = swap_tramp_start[i];
    for (i = 0; i < n && P[TR_CODE + i] == swap_tramp_start[i]; i++) ;
    if (i < n) return STAGE_TRAMP_COPY;
    /* the record, version 5 (the kernel's hand_over_record.h): header, the loader's text, Length, the game's path, 'OXKT', the partition table, 'OXKE', the host's time, the kernel's SHA-256 */
    sw_w32(R, 0x464B584Fu); sw_w32(R + 4, ph + ST_RECORD); sw_w32(R + 8, 5);
    { static const char tx[] = "H720 probe1 loader"; for (i = 0; i < sizeof tx - 1; i++) R[0x14 + i] = (u8)tx[i]; }
    sw_w32(R + 0x3C, REC_SIZE); sw_w32(R + 0x40, a->game_len);
    for (i = 0; i < a->game_len; i++) R[0x44 + i] = (u8)a->game[i];
    sw_w32(R + 0x144, 0x544B584Fu); sw_w32(R + 0x148, 0x504B584Fu); sw_w32(R + 0x14C, PARTS_COUNT);
    for (i = 1; i < PARTS_COUNT; i++) {   /* entry 0 and the two reserved words stay zero */
        const struct host_part *h = &a->parts[i];
        u8 *e = R + 0x150 + 40u * i;
        sw_w32(e, h->status); sw_w32(e + 4, h->flags); sw_w32(e + 8, h->start_lo); sw_w32(e + 12, h->start_hi); sw_w32(e + 16, h->len_lo); sw_w32(e + 20, h->len_hi);
        sw_w32(e + 24, h->sum); sw_w32(e + 32, h->number);
    }
    sw_w32(R + 0x290, 0x454B584Fu); sw_w32(R + 0x294, a->time_lo); sw_w32(R + 0x298, a->time_hi); sw_w32(R + 0x29C, 0x444B584Fu);
    for (i = 0; i < 32u; i++) R[0x2A0 + i] = a->sha[i];
    sw_w32(R + 0x2C0, 0x494B584Fu);
    return STAGE_OK;
}

/* ---- read-only file access: the kernel's NtCreateFile (FILE_OPEN, GENERIC_READ), NtReadFile, NtClose ---- */
struct sw_astr { u16 len, max; char *buf; };
struct sw_iosb { s32 status; u32 info; };
static s32 sw_open(const char *path, u32 n, u32 share, u32 opts, void **h)
{
    struct sw_astr s; struct { void *root; struct sw_astr *name; u32 attr; } oa; struct sw_iosb io;
    s.len = (u16)n; s.max = (u16)(n + 1u); s.buf = (char *)path;
    oa.root = 0; oa.name = &s; oa.attr = 0x40u;            /* OBJ_CASE_INSENSITIVE */
    *h = 0;
    return ((s32 (SW_SC *)(void **, u32, void *, void *, void *, u32, u32, u32, u32))kthunk[K_NTCREATE])(h, 0x80100000u, &oa, &io, 0, 0x80u, share, 1u, opts);
}
static s32 sw_read(void *h, void *buf, u32 len, u32 off, u32 *got)
{
    struct sw_iosb io; u32 at[2]; s32 st;
    at[0] = off; at[1] = 0; io.status = 0; io.info = 0;
    st = ((s32 (SW_SC *)(void *, void *, void *, void *, void *, void *, u32, void *))kthunk[K_NTREAD])(h, 0, 0, 0, &io, buf, len, at);
    *got = st < 0 ? 0 : io.info;
    return st;
}
static void sw_close(void *h) { ((s32 (SW_SC *)(void *))kthunk[K_NTCLOSE])(h); }
/* len bytes at byte offset off of the file named path (n characters, the kernel's own form) into buf; *got the bytes read. 0, or the NTSTATUS of what failed. One open, closed again. */
u32 read_file_at(const char *path, u32 n, u32 off, u8 *buf, u32 len, u32 *got)
{
    void *h; s32 st = sw_open(path, n, 1u, 0x60u, &h);
    *got = 0;
    if (st < 0) return (u32)st;
    if (!h) return 0xC0000001u;
    st = sw_read(h, buf, len, off, got);
    sw_close(h);
    return st < 0 ? (u32)st : 0;
}

/* ---- the host's partitions (#780 level 2): what the host kernel says of \Device\Harddisk0\Partition1..7, read access only ---- */
#define HP_LENGTH 1u                     /* flags of a host_part */
#define HP_START  2u
#define HP_SUM    4u
#define HP_ANSWER 8u
/* The checksum of a partition's first sector (512 bytes): start 0x3237484C; for each of the 128 dwords, rotate left 5, add the dword, xor the index. */
u32 part_sum(const u8 *s)
{
    u32 sum = 0x3237484Cu, i;
    for (i = 0; i < 128u; i++) { sum = sw_rotl(sum, 5) + sw_r32(s + 4u * i); sum ^= i; }
    return sum;
}
/* The host's PARTITION_INFORMATION (got bytes of it at in: start in bytes at 0, length in bytes at 8, the number at 20) into out's start, length, number and flags. A start or length that is 0 or not
 * a whole number of 512-byte sectors is "not reported"; a number above 255 is dropped; fewer than 24 bytes is no answer at all. */
static u32 sw_sect(u32 lo, u32 hi) { return (lo >> 9) + ((hi & 0x1FFu) << 23); }    /* the low word of a 64-bit byte count in sectors (no double shift: the test interpreter has none) */
void part_from_info(struct host_part *o, const u8 *in, u32 got)
{
    u32 sl, sh, ll, lh, nr;
    o->flags = o->start_lo = o->start_hi = o->len_lo = o->len_hi = o->rsv0 = o->number = o->rsv1 = 0;
    if (got < 24u) return;
    sl = sw_r32(in); sh = sw_r32(in + 4); ll = sw_r32(in + 8); lh = sw_r32(in + 12); nr = sw_r32(in + 20);
    o->flags = HP_ANSWER;
    if ((sl | sh) && !(sl & 511u)) { o->flags |= HP_START; o->start_lo = sw_sect(sl, sh); o->start_hi = sh >> 9; }
    if ((ll | lh) && !(ll & 511u)) { o->flags |= HP_LENGTH; o->len_lo = sw_sect(ll, lh); o->len_hi = lh >> 9; }
    if (nr < 256u) o->number = nr;
}
static u8 sector[512] __attribute__((aligned(16)));
void parts_query(struct host_part *out)
{
    static const char nm[] = "\\Device\\Harddisk0\\Partition?";
    char path[sizeof nm]; u32 n, i; u8 info[32];
    for (i = 0; i < PARTS_COUNT * 10u; i++) ((u32 *)out)[i] = 0;
    for (i = 0; i < sizeof nm; i++) path[i] = nm[i];
    for (n = 1; n < PARTS_COUNT; n++) {
        void *h; s32 st; struct sw_iosb io; u32 got;
        path[sizeof nm - 2u] = (char)('0' + n);
        st = sw_open(path, sizeof nm - 1u, 3u, 0x20u, &h);
        if (st < 0 || !h) { out[n].status = st < 0 ? (u32)st : 0xC0000001u; continue; }
        for (i = 0; i < sizeof info; i++) info[i] = 0;
        io.status = 0; io.info = 0;
        st = ((s32 (SW_SC *)(void *, void *, void *, void *, void *, u32, void *, u32, void *, u32))kthunk[K_NTIOCTL])(h, 0, 0, 0, &io, 0x74004u, 0, 0, info, 32u);   /* IOCTL_DISK_GET_PARTITION_INFO; the out length is the buffer's 32 bytes (the 28-byte struct may be padded to 32: #908) */
        if (st < 0) out[n].status = (u32)st;
        else {
            part_from_info(&out[n], info, io.info);
            if (sw_read(h, sector, 512u, 0, &got) >= 0 && got == 512u) { out[n].sum = part_sum(sector); out[n].flags |= HP_SUM; }
            sw_zero(sector, sizeof sector);                  /* none of the host's sectors stays in memory */
        }
        sw_close(h);
    }
}
