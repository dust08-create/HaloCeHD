/* gpu_arena.c - the OFFSCREEN ARENA, stage S2 (design docs/modules/memory.md; owner
 * D-geaa-11: no memory increase, reduction wanted). #included by occ.c after gpu_surf.c (every flavour).
 *
 * KNOB arena_on (poke OCC_arena_on, every flavour, default 0 = the stock path, nothing allocated, no D3D call): applied at the next mode
 * switch (res_halo_apply; a same-mode request applies it too: res_switch .same). arena_act = what is in force (asm reads it).
 *
 * ONE contiguous block per video mode, made in res_halo_apply where the mod re-creates Halo's quarter texture today (GPU idle, gown RES
 * region, texture stages unbound), from the kernel's contiguous memory the way D3D makes textures (0x184C00: MmAllocateContiguousMemoryEx,
 * WC 0x404; highest = the mod's raised limit GS_HIGHEST, as D3D's patched call), base 16 KB aligned. It holds Halo's quarter (mod size
 * W/2 x H/2, LIN_A8R8G8B8: the quarter texture is not made) and RT 2..6 (created by rasterizer_initialize 0x7FD38..0x7FE98 at boot, Released at the first knob-on switch; only readers of
 * their globals 0x2E35BC..0x2E35EC: 0x7E790, 0x7E8A0, the ripple generator 0x64DCC, dead 0x7DCC0: full-image scan, re/names.tsv).
 * Halo keeps reading the same globals: they point at the headers here (formats, sizes, mip layout copied from D3D's own headers).
 *
 * Layout S2 (slot offsets page aligned like the stock textures; formats UNCHANGED):
 *   slot  offset         bytes                       content                               live (frame phases, AR_P_*)
 *   Q     0              pitch x H/2, pitch =        quarter: mirror window / camo         MIR | SHD | TR (SHD only on a mirror
 *                        align64(W/2 x 4)                                                  frame: S3 re-places Q per frame)
 *   R6    page(Q)        87,040 (4 mips 128..16)     water ripple RT 6                     TR (first water draw .. water draws)
 *   R2    R6             32,768 R5G6B5 swz 128       shadow caster RT 2                    SHD
 *   R3    R6 + 0x8000    32,768 R5G6B5 swz 128       shadow blur RT 3                      SHD
 *   R4    R6             16,384 A8R8G8B8 swz 64      sun glow mask / motion sensor RT 4    POST | HUD
 *   R5    R6 + 0x4000    16,384 A8R8G8B8 swz 64      sun glow ping-pong RT 5               POST
 * = page(Q) + 90,112 B against stock page(Q) + 188,416 B: -98,304 B in every mode (arena_st[AR_ST_BYTES] vs [AR_ST_STOCK]).
 * Hazard (R+): RT 6 is generated once per FRAME (0x2E350D set at frame begin 0x80217); RT 2..5 overwrite its level 0 later in a window,
 * so while arena_act gm_wb sets 0x2E350D at EVERY window begin: each window (split screen, the mirror window) regenerates its ripple.
 *
 * Allocator API for the later stages (S3 shadow atlas, S4 / S5 camo / mirror): a slot = (offset, bytes, live phase mask) in ar_s[];
 * ar_place(id, off, bytes, live) refuses a slot outside the block, an offset not page aligned, or a range that overlaps a slot live in
 * any shared phase (memory may be shared ONLY by timing); ar_hdr(h, proto, type, id, rel) makes a header over slot id + rel with proto's
 * Format / Size and refuses a render level whose pitch is < 64 B (chip, design 10 item 12). Lifetime: the block and the headers live
 * from one mode switch to the next (GPU idle at both ends); a slot's content is valid only inside its phases of the current frame
 * (written before read in every phase it is live, as stock does with each of these targets); nothing is allocated per frame.
 * Telemetry (TELEM, rt74_srt = every SetRenderTarget): binds per header, bytes of the arena under the targets bound in a frame (union
 * of their slots), its maximum. */
#pragma GCC push_options
#pragma GCC optimize("Os")                /* cold: mode switches only (telem: + one lookup per SetRenderTarget) */
#define AR_P_MIR   1u                     /* the mirror window (before the main window begin) */
#define AR_P_SHD   2u                     /* object shadows (OBJ / SHD) */
#define AR_P_TR    4u                     /* transparents: camo snapshot, water */
#define AR_P_POST  8u                     /* gm_post: sun glow */
#define AR_P_HUD   16u                    /* HUD: motion sensor */
enum { AR_Q, AR_R6, AR_R2, AR_R3, AR_R4, AR_R5, AR_NSLOT = 8 };
enum { AR_H_QT, AR_H_QS, AR_H_RT, AR_NH = AR_H_RT + 13 };          /* headers: quarter texture / surface, then RT 2..6 (tex, surfaces) */
enum { AR_ST_BYTES, AR_ST_STOCK, AR_ST_ACT, AR_ST_SW, AR_ST_REFUSE, AR_ST_WHY, AR_ST_FAIL, AR_ST_LEAK, AR_ST_GIVEF,
#ifdef TELEM
       AR_ST_INUSE, AR_ST_MAX, AR_ST_FRAME, AR_ST_VIOL, AR_ST_BIND, AR_ST_N = AR_ST_BIND + AR_NH
#else
       AR_ST_N
#endif
};
#define AR_ALIGN    0x1000u
#define AR_R6_BYTES 87040u                /* 128x128 x 4 B + 64x64 + 32x32 + 16x16 (D3D's mip chain, no padding) */
#define AR_STOCK_RT 188416u               /* RT 2..6 as D3D allocates them: whole pages (32 + 32 + 16 + 16 + 88 KB) */
#define AR_QFMT     0x0001122Au           /* the Format D3D's CreateTexture gives the quarter (LIN_A8R8G8B8, 1 level, DMA B; Halo's own
                                           * aliases use 0x11229): emu_arena compares it with D3D's header in every mode */
#define AR_G(a)     (*(volatile u32 *)(a))
#define AR_CREATETEX ((u32 (GC_STD *)(u32, u32, u32, u32, u32, u32, u32))0x180E60)
#define AR_GETSURF   ((u32 (GC_STD *)(u32, u32, u32))0x184B60)

struct ar_slot { u32 off, bytes, live; };
struct ar_rt { u32 g; u8 slot, w, lv, fmt; };                       /* a stock RT: texture global g, its level surfaces at g + 4 + 4 l */
static const struct ar_rt ar_rt[5] = {                              /* rasterizer_initialize's CreateTexture arguments (W = H) */
    { 0x2E35BCu, AR_R2, 128u, 1u, 5u }, { 0x2E35C4u, AR_R3, 128u, 1u, 5u }, { 0x2E35CCu, AR_R4, 64u, 1u, 6u },
    { 0x2E35D4u, AR_R5, 64u, 1u, 6u }, { 0x2E35DCu, AR_R6, 128u, 4u, 6u } };
static const u32 ar_lay[5][3] = {                                   /* slots R6, R2, R3, R4, R5: offset from page(Q), bytes, live */
    { 0, AR_R6_BYTES, AR_P_TR }, { 0, 0x8000u, AR_P_SHD }, { 0x8000u, 0x8000u, AR_P_SHD }, { 0, 0x4000u, AR_P_POST | AR_P_HUD },
    { 0x4000u, 0x4000u, AR_P_POST } };
u8 arena_on;                              /* KNOB (default 0) */
u8 arena_act;                             /* 1 = the quarter + RT 2..6 globals point into the arena */
u8 arena_app;                             /* the knob value the last arena_switch acted on (res_switch .same compares the knob with THIS,
                                           * not with arena_act: a refused / failed arena must not re-run the Halo side at every request) */
u32 arena_st[AR_ST_N];
static u32 ar_va, ar_bytes;
static struct ar_slot ar_s[AR_NSLOT];
static struct gsurf ar_h[AR_NH];
static u32 ar_lrel[AR_NH];                /* a surface header's Data - its texture's (RT 6 levels) */

static u32 ar_page(u32 n) { return (n + 0xFFFu) & ~0xFFFu; }
static u32 ar_hb(u32 k) { return AR_H_RT + 2u * k; }                 /* first header of stock RT k (RT 6: 5 headers) */

u32 ar_place(u32 id, u32 off, u32 bytes, u32 live)
{
    u32 k;
    if (id >= AR_NSLOT || !bytes || !live || (off & (AR_ALIGN - 1u)) || off > ar_bytes || bytes > ar_bytes - off) return 0;
    for (k = 0; k < AR_NSLOT; k++)
        if (k != id && ar_s[k].bytes && (ar_s[k].live & live) && off < ar_s[k].off + ar_s[k].bytes && ar_s[k].off < off + bytes) return 0;
    ar_s[id].off = off; ar_s[id].bytes = bytes; ar_s[id].live = live;
    return 1;
}

/* row bytes of the level a header describes: linear from Size, swizzled from Format (log2 U, 16 bpp for R5G6B5 code 5) */
static u32 ar_pitch(const struct gsurf *p)
{
    if (p->size) return ((p->size >> 24) + 1u) * 64u;
    return (1u << (p->format >> 20 & 15u)) * ((p->format >> 8 & 0xFFu) == 5u ? 2u : 4u);
}

u32 ar_hdr(struct gsurf *h, const struct gsurf *proto, u32 type, u32 id, u32 rel)
{
    *h = *proto;
    h->common = type | GS_REF; h->lock = 0; h->parent = 0;
    if (id >= AR_NSLOT || rel >= ar_s[id].bytes || ar_pitch(h) < 64u) { memset(h, 0, sizeof *h); return 0; }
    h->data = (ar_va + ar_s[id].off + rel) & 0x0FFFFFFFu;
    return 1;
}

/* Releasing the stock RT 2..6 is safe only if nothing but Halo's globals holds them: D3D-made, exactly their own references (texture
 * 1 + its level surfaces, surface 1, parent = the texture), no internal (bound) reference, not D3D's render target / zeta. */
static u32 ar_stock_ok(void)
{
    u32 k, l, t, s, c;
    for (k = 0; k < 5u; k++) {
        t = AR_G(ar_rt[k].g); c = t ? AR_G(t) : 0;
        if (!t || (c & 0x17FFFFFu) != (0x1040000u | (1u + ar_rt[k].lv))) { arena_st[AR_ST_WHY] = ar_rt[k].g; return 0; }
        for (l = 0; l < ar_rt[k].lv; l++) {
            s = AR_G(ar_rt[k].g + 4u + 4u * l); c = s ? AR_G(s) : 0;
            if (!s || (c & 0x7FFFFFu) != 0x50001u || AR_G(s + 0x14u) != t || s == GC_D(0x40C) || s == GC_D(0x410)) {
                arena_st[AR_ST_WHY] = ar_rt[k].g + 4u + 4u * l; return 0;
            }
        }
    }
    return 1;
}

static void ar_globals(void)              /* Halo's globals -> our headers */
{
    u32 k, l;
    AR_G(0x2E35ACu) = (u32)&ar_h[AR_H_QT]; AR_G(0x2E35B4u) = (u32)&ar_h[AR_H_QS];
    for (k = 0; k < 5u; k++)
        for (l = 0; l <= ar_rt[k].lv; l++) AR_G(ar_rt[k].g + 4u * l) = (u32)&ar_h[ar_hb(k) + l];
}

/* arena on: Halo's D3D quarter goes (as the stock path would release it), RT 2..6 headers cloned, then the stock textures Released */
static void ar_take(void)
{
    u32 k, l, t, s;
    if ((s = AR_G(0x2E35B4u))) GC_RELEASE(s);
    if ((t = AR_G(0x2E35ACu))) GC_RELEASE(t);
    for (k = 0; k < 5u; k++) {
        t = AR_G(ar_rt[k].g);
        memcpy(&ar_h[ar_hb(k)], (const void *)t, 20u);              /* (a D3D texture header is 0x14 bytes) */
        for (l = 0; l < ar_rt[k].lv; l++) {
            s = AR_G(ar_rt[k].g + 4u + 4u * l);
            memcpy(&ar_h[ar_hb(k) + 1u + l], (const void *)s, sizeof ar_h[0]);
            ar_lrel[ar_hb(k) + 1u + l] = AR_G(s + 4u) - AR_G(t + 4u);
            GC_RELEASE(s);
        }
        if (GC_RELEASE(t)) arena_st[AR_ST_LEAK]++;                  /* (0 = destroyed: its memory is back with the kernel) */
    }
    arena_act = 1;
}

/* arena off (knob 0, or the block could not be made): the stock RT 2..6 again, exactly as rasterizer_initialize makes them; the quarter
 * globals cleared so the stock path in res_halo_apply creates Halo's quarter.
 * All-or-nothing : the five textures are created into LOCAL slots first; only when every texture and level surface
 * exists are Halo's globals switched and the arena freed. If any creation fails (kernel out of contiguous memory) the ones made are
 * Released and nothing else changes: the arena stays alive, the globals keep pointing at its headers, Halo stays in arena mode
 * (-> 0, counted arena_st[AR_ST_GIVEF]; the next switch / knob change retries). A null target is NOT an option: Halo's 0x7E8A0 binds
 * the surface globals with D3D's SetRenderTarget, where NULL means "keep the current target" = shadows / sun would be drawn into the
 * screen. Peak: the arena is freed only AFTER the replacements exist, so a knob-off switch needs arena + 188,416 B for an instant
 * Freeing first would remove it but leave no way back when a creation fails (the block may
 * not come back, the globals would point at freed memory); the knob-off switch is a dev / diagnostic action, so the safe order wins.
 * -> 1 = given back */
static u32 ar_give(void)
{
    u32 k, l, t[5][5], ok = 1;
    memset(t, 0, sizeof t);
    for (k = 0; ok && k < 5u; k++) {
        const struct ar_rt *r = &ar_rt[k];
        AR_CREATETEX(r->w, r->w, r->lv, 1u, r->fmt, 0u, (u32)&t[k][0]);
        ok = t[k][0] != 0;
        for (l = 0; ok && l < r->lv; l++) { AR_GETSURF(t[k][0], l, (u32)&t[k][1 + l]); ok = t[k][1 + l] != 0; }
    }
    if (!ok) {
        for (k = 0; k < 5u; k++) {
            for (l = 1; l <= ar_rt[k].lv; l++) if (t[k][l]) GC_RELEASE(t[k][l]);
            if (t[k][0]) GC_RELEASE(t[k][0]);
        }
        arena_st[AR_ST_GIVEF]++;
        return 0;
    }
    for (k = 0; k < 5u; k++)
        for (l = 0; l <= ar_rt[k].lv; l++) AR_G(ar_rt[k].g + 4u * l) = t[k][l];
    if (ar_va) GS_KFREE(ar_va);
    ar_va = ar_bytes = 0;
    AR_G(0x2E35ACu) = 0; AR_G(0x2E35B4u) = 0;
    arena_act = 0; arena_st[AR_ST_ACT] = 0; arena_st[AR_ST_BYTES] = 0;
    return 1;
}

/* res_halo_apply (32_res_switch.asm), instead of the quarter's Release + CreateTexture: W, H = g_res_W / g_res_H.
 * -> 1 = the arena holds the quarter (skip the stock quarter code), 0 = stock path */
static u32 ar_switch(u32 w, u32 h)
{
    u32 qw = w >> 1, qh = h >> 1, qp = (qw * 4u + 63u) & ~63u, q = ar_page(qp * qh), need = q + ar_page(AR_R6_BYTES), k, l, ok;
    if (!arena_on) {
        if (!arena_act || ar_give()) return 0;
        /* give-back failed (ar_give): stay in arena mode, rebuild below for this mode */
    }
    if (!arena_act) {
        if (!ar_stock_ok()) { arena_st[AR_ST_REFUSE]++; return 0; }
        ar_take();
    }
    if (ar_va && ar_bytes != need) { GS_KFREE(ar_va); ar_va = 0; }
    if (!ar_va) { ar_va = GS_KALLOC(need, 0, GS_HIGHEST, 0x4000, 0x404); ar_bytes = need; }
    memset(ar_s, 0, sizeof ar_s);
    ok = ar_va && ar_place(AR_Q, 0, qp * qh, AR_P_MIR | AR_P_SHD | AR_P_TR) &&
         gsurf_hdr(&ar_h[AR_H_QT], GS_TEXTURE, GS_LIN_A8R8G8B8, ar_va, qw, qh, qp);
    for (k = 0; ok && k < 5u; k++) ok = ar_place(AR_R6 + k, q + ar_lay[k][0], ar_lay[k][1], ar_lay[k][2]);
    ar_h[AR_H_QT].format = AR_QFMT; ar_h[AR_H_QS] = ar_h[AR_H_QT];
    ar_h[AR_H_QS].common = GS_SURFACE | GS_REF; ar_h[AR_H_QS].parent = (u32)&ar_h[AR_H_QT];
    for (k = 0; ok && k < 5u; k++) {
        struct gsurf *t = &ar_h[ar_hb(k)];
        ok = ar_hdr(t, t, GS_TEXTURE, ar_rt[k].slot, 0);
        for (l = 1; ok && l <= ar_rt[k].lv; l++) {
            ok = ar_hdr(t + l, t + l, GS_SURFACE, ar_rt[k].slot, ar_lrel[ar_hb(k) + l]);
            t[l].parent = (u32)t;
        }
    }
    if (!ok) { arena_st[AR_ST_FAIL]++; if (ar_give()) return 0; }       /* (give-back failed too: arena kept, see ar_give) */
    ar_globals();
    arena_st[AR_ST_BYTES] = ar_bytes; arena_st[AR_ST_STOCK] = q + AR_STOCK_RT; arena_st[AR_ST_ACT] = 1; arena_st[AR_ST_SW]++;
    return 1;
}

u32 arena_switch(u32 w, u32 h)
{
    u8 on = arena_on;
    u32 r = ar_switch(w, h);
    arena_app = on;
    return r;
}

#ifdef TELEM
static const u8 ar_hslot[AR_NH] = { AR_Q, AR_Q, AR_R2, AR_R2, AR_R3, AR_R3, AR_R4, AR_R4, AR_R5, AR_R5, AR_R6, AR_R6, AR_R6, AR_R6, AR_R6 };
static u32 ar_touch;                      /* slots bound as a render target this frame */
static void ar_close(void)                /* frame end: bytes of the arena under this frame's targets (union of their slots) */
{
    u32 lo[AR_NSLOT], hi[AR_NSLOT], n = 0, k, j, sum = 0, a, b;
    for (k = 0; k < AR_NSLOT; k++)
        if (ar_touch >> k & 1u) {
            for (j = n; j && lo[j - 1] > ar_s[k].off; j--) { lo[j] = lo[j - 1]; hi[j] = hi[j - 1]; }
            lo[j] = ar_s[k].off; hi[j] = ar_s[k].off + ar_s[k].bytes; n++;
        }
    for (k = 0; k < n; k = j) {
        a = lo[k]; b = hi[k];
        for (j = k + 1u; j < n && lo[j] <= b; j++) if (hi[j] > b) b = hi[j];
        sum += b - a;
    }
    arena_st[AR_ST_INUSE] = sum;
    if (sum > arena_st[AR_ST_MAX]) arena_st[AR_ST_MAX] = sum;
    ar_touch = 0;
}
/* (telem only, once per frame): Halo's globals must still point at the arena headers while it is active
 * (rasterizer_initialize re-run / a stray store would orphan them); violations counted, nothing changed */
static void ar_verify(void)
{
    u32 k, l;
    if (AR_G(0x2E35ACu) != (u32)&ar_h[AR_H_QT]) arena_st[AR_ST_VIOL]++;
    if (AR_G(0x2E35B4u) != (u32)&ar_h[AR_H_QS]) arena_st[AR_ST_VIOL]++;
    for (k = 0; k < 5u; k++)
        for (l = 0; l <= ar_rt[k].lv; l++) if (AR_G(ar_rt[k].g + 4u * l) != (u32)&ar_h[ar_hb(k) + l]) arena_st[AR_ST_VIOL]++;
}
/* rt74_srt (62_telem.asm, entry of D3D SetRenderTarget) while arena_act: s = the surface argument */
void arena_bind(u32 s)
{
    u32 k, f = *(volatile const u32 *)0x1F8C70u;                     /* g_frame_count */
    if (f != arena_st[AR_ST_FRAME]) { ar_close(); ar_verify(); arena_st[AR_ST_FRAME] = f; }
    for (k = 0; k < AR_NH; k++)
        if (s == (u32)&ar_h[k]) { arena_st[AR_ST_BIND + k]++; ar_touch |= 1u << ar_hslot[k]; return; }
}
#endif
#pragma GCC pop_options
