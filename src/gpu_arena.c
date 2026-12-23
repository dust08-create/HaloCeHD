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
#include "mem_contract.h"                 /* #477 Phase B3b: universal memory contract types (mem_stats_t snapshot below) */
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

/* GCC pads every array of 32 B or more to 32 B on x86 unless an alignment is stated (as ui_opts.c): the arrays below ask for
 * their element alignment only; none of them is touched by an aligned SSE load or store. */
struct ar_slot { u32 off, bytes, live; };
struct ar_rt { u32 g; u8 slot, w, lv, fmt; };                       /* a stock RT: texture global g, its level surfaces at g + 4 + 4 l */
static const struct ar_rt ar_rt[5] __attribute__((aligned(4))) = {                              /* rasterizer_initialize's CreateTexture arguments (W = H) */
    { 0x2E35BCu, AR_R2, 128u, 1u, 5u }, { 0x2E35C4u, AR_R3, 128u, 1u, 5u }, { 0x2E35CCu, AR_R4, 64u, 1u, 6u },
    { 0x2E35D4u, AR_R5, 64u, 1u, 6u }, { 0x2E35DCu, AR_R6, 128u, 4u, 6u } };
static const u32 ar_lay[5][3] __attribute__((aligned(4))) = {                                   /* slots R6, R2, R3, R4, R5: offset from page(Q), bytes, live */
    { 0, AR_R6_BYTES, AR_P_TR }, { 0, 0x8000u, AR_P_SHD }, { 0x8000u, 0x8000u, AR_P_SHD }, { 0, 0x4000u, AR_P_POST | AR_P_HUD },
    { 0x4000u, 0x4000u, AR_P_POST } };
u8 arena_on;                              /* KNOB (default 0) */
u8 arena_act;                             /* 1 = the quarter + RT 2..6 globals point into the arena */
u8 arena_app;                             /* the knob value the last arena_switch acted on (res_switch .same compares the knob with THIS,
                                           * not with arena_act: a refused / failed arena must not re-run the Halo side at every request) */
u32 arena_st[AR_ST_N] __attribute__((aligned(4)));
static u32 ar_va, ar_bytes;
/* #477 Phase B3b contract view of this pool (backbone.md S3.2/S5): capacity = the arena block while active, used = the live
 * mm_batch_get grant inside it (the Q/RT slots are layout, not grants), high_water = peak used since boot, degraded/refused
 * counted at the grant site. This pool only -- not total RAM. Refreshed on activation, grant and release; read-only outside. */
static mem_stats_t mem_stat_snap __attribute__((aligned(4)));
static void mem_stat_refresh(void);
/* Backing-store boundary: Z: through the memory manager is the only disk backing ever allowed, never E:. mem_contract.h has
 * no backing field yet, so the values live here; MEM_BACKING_Z is the sole disk value and anything else fails closed. */
enum mem_backing_e { MEM_BACKING_NONE = 0, MEM_BACKING_Z = 1 };
u32 mem_backing_ok(u32 backing) { return backing == MEM_BACKING_NONE || backing == MEM_BACKING_Z; }
static struct ar_slot ar_s[AR_NSLOT] __attribute__((aligned(4)));
static struct gsurf ar_h[AR_NH] __attribute__((aligned(4)));
static u32 ar_lrel[AR_NH] __attribute__((aligned(4)));                /* a surface header's Data - its texture's (RT 6 levels) */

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

/* Row bytes: linear from Size, swizzled from Format (R5G6B5 code 5 is 16 bpp; stock others are 32 bpp). */
static u32 ar_pitch(const struct gsurf *p)
{
    u32 c = p->format >> 8 & 0xFFu;
    if (p->size) return ((p->size >> 24) + 1u) * 64u;
    return (1u << (p->format >> 20 & 15u)) * (c == 5u ? 2u : 4u);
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
    mem_stat_refresh();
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
    mem_stat_refresh();
    return 1;
}

/* res_halo_apply (32_res_switch.asm), instead of the quarter's Release + CreateTexture: W, H = g_res_W / g_res_H.
 * -> 1 = the arena holds the quarter (skip the stock quarter code), 0 = stock path */
/* task 215 (owner D-geaa-12 (2), 11-23 09:21): the quarter's bytes per pixel are a PER-MODE TABLE VALUE (480P / 480P WIDE, 720P, 1080I
 * by the mode's height), so a later stage (S6 / M5: the accepted 16-bit mirror + cloak, 640x360 R5G6B5 = 460,800 B at 720P) halves it
 * by changing one row. 4 = LIN_A8R8G8B8 today; any other value is refused at the switch (the quarter header is still the 32-bit one
 * D3D makes: AR_QFMT) and counted in AR_ST_FAIL until that stage changes the header format with it. */
u8 ar_qbpp[3] = { 4u, 4u, 4u };                                     /* h <= 576, h <= 720, larger (not const: review t215 F9, emu_shb
                                                                     * pokes a row to 2 and checks the refusal below) */
static void mm_mode(void);
static u32 ar_switch(u32 w, u32 h)
{
    u32 qb = ar_qbpp[h <= 576u ? 0 : h <= 720u ? 1 : 2];
    u32 qw, qh, qp, q, need, k, l, ok;
    if (qb != 4u) {
        arena_st[AR_ST_FAIL]++; if (!arena_act || ar_give()) return 0;
        qb = 4u;          /* task 220g: give-back failed, the arena stays: rebuild with the 32-bit quarter its AR_QFMT header describes (qb 2 overran RT 2..6) */
    }
    qw = w >> 1; qh = h >> 1; qp = (qw * qb + 63u) & ~63u; q = ar_page(qp * qh); need = q + ar_page(AR_R6_BYTES);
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
    mm_mode();
    return 1;
}

u32 arena_switch(u32 w, u32 h)
{
    u8 on = arena_on;
    u32 r = ar_switch(w, h);
    arena_app = on;
    return r;
}

/* ================================================================================================================================
 * MEM v0 (task 215; design docs/modules/memory.md; D-arch-9). Inside this
 * file, no rename (M1 moves it to hal/mem). S2 above is unchanged; v0 adds:
 *  - mm_q_live(): is the quarter live at SHD of THIS window, read from Halo's own window copy (2.4): word [0x2FC6C0] == 1 (this is the
 *    mirror window) or byte [0x2FC6C4] != 0 (main window after a drawn mirror). No mod byte, nothing set or cleared anywhere. The
 *    quarter is treated as unavailable ONLY through this call (owner D-geaa-12 (3): task 217 may release it earlier).
 *  - mm_batch_get(): ONE grant per window at SHD for the shadow atlas: the largest free page-aligned span of the block (the slots live
 *    at SHD in this window: Q iff mm_q_live(); RT 2 / RT 3 are the stock per-shadow path, the ALTERNATIVE to a batch, never live
 *    together with one), the largest 128 x H R5G6B5 swizzled draw header that fits (H power of two, 128 <= H <= mm_hmax), zeta NONE
 *    (3.2), and the owner overflow rule (3.4, extended by TILING below: rounds before demotions): all at 128; while over capacity demote the smallest-ranked 128 item to 64; when none is
 *    left at 128 drop the smallest-ranked; ties: lower item index first; full u16 rank. Units of 64 x 64 x 2 B = 8,192 B: a 128 map = 4,
 *    the blur scratch = 4 while any kept 128 item blurs (MM_I_BLUR; the shadow client draws its 64 maps without the blur, so a 64 item
 *    never needs a scratch). Placement: the scratch block first, then the 128 maps in item order at 128-row blocks, then the 64 maps
 *    packed four per block (Morton quadrants). MM_E_FULL: not one 128 x 128 block free -> the client takes its stock path.
 *  - mm_put() at the walk's return (idempotent on a stale generation, counted).
 *  - headers (MEM owns them, built at the mode switch / first grant on a new base; never rewritten while D3D can hold them: the slot
 *    headers' contents depend only on the block base, so a frame never rewrites one): a draw surface header per base (128 x H) and a
 *    128 x 128 / 64 x 64 texture header per block / quadrant, Format copied from Halo's RT 2 (D3D's own header) with the log2 sizes.
 *  - mm_batch_ok(): the same span / H decision without a grant (asked before the client's probe walk).
 *  - TELEM: counters split mirror / non-mirror frame (a 'mirror frame' = mm_q_live() at the request), lifetime checks I1..I4 (I1 the
 *    block / headers under a live grant changed, I2 the grant overlaps something live at SHD by the clock / the ripple flag / a slot,
 *    I3 the bound draw header is not the one MEM built, I4 a grant alive at the next frame; details at mm_check), and the clock (2.4:
 *    mm_frame at Present, mm_window at every window begin with its kind from the window params).
 * Release cost: the code below + ~2.2 KB of headers (BSS-in-image: plain set 81, mirror set 11). The governor / scheduler interfaces (mm_stat, mm_cap, mm_query, BLOCKED)
 * are NOT in v0 (design 5.4: S3 needs granted / refused only). */
enum mm_err { MM_OK = 0, MM_DEGRADED, MM_BLOCKED, MM_E_FULL, MM_E_ARG, MM_E_OFF, MM_E_CAP, MM_E_CLASS };
typedef struct { u16 idx, gen; } mm_grant;
#define MM_I_BLUR  0x01u                  /* item: blurred at 128 (needs the scratch block while it stays at 128) */
#define MM_OUT_DROP 0xFFu
#define MM_NB      16u                    /* 128-row blocks of the largest atlas (128 x 2048) */
/* TILING (owner D-geaa-13, 11-23 09:29): a batch grant may be REUSED in rounds within its phase. When the items do not fit the span
 * at 128, they are cut into rounds of consecutive items (item order = the client's draw order, kept across rounds); the client draws
 * round r into the grant, consumes it, and the next round overwrites the same bytes. Policy order: (1) one round at 128; (2) up to
 * rmax rounds at 128; (3) at rmax rounds: demote the smallest-ranked to 64 (as few as needed), then drop the smallest-ranked. Round
 * packing is next-fit in item order: a round holds the scratch block (4 units while one of ITS 128 items blurs) + 4 units per 128 map
 * + 1 per 64 map <= the span's units. rmax 1 = the single-round squeeze + drop of design 3.4. */
#define MM_RMAXC   16u                    /* rounds cap (scratch mask bits) */
/* review t215 F1 (console decides): MM_O_SCR2 = a round with >= 2 blurring 128 items gets a SECOND scratch block (4 more units), so
 * consecutive blurs of a round never read the same addresses (the client alternates). Costs no arena byte (the grant is the same span):
 * one 128 slot of capacity in such a round on a plain frame (15 -> 14 blurred at 128 x 2048); 0 on a mirror frame (8 units hold one
 * blurred 128 map per round anyway, so a second scratch never fits / is never needed there). */
#define MM_O_SCR2  0x01u
struct mm_item { u16 rank; u8 flags; u8 out; u8 round; u8 pad; };  /* out: header id or MM_OUT_DROP; size = mm_isz(); round: its round */
struct mm_batch { u16 n, kept, demoted, dropped; u16 h; u8 set, rmax, rounds, opt /* MM_O_* (input) */; u16 scrmask /* rounds that
                  use the scratch (header id 0 = block 0) */, scr2mask /* rounds with a second scratch (header id 1) */; struct mm_item *it; };
/* header ids inside a set: 0..15 = 128 x 128 at block b, 16 + 4 b + q = 64 x 64 at block b quadrant q (q = qx + 2 qy) */
#define MM_H64(b, q) (16u + 4u * (b) + (q))
/* review t215 F8: the mirror-frame set holds only the blocks of its span (ar_bytes - page(Q) = page(R6) = 90,112 B in EVERY mode:
 * ar_switch makes the block page(Q) + page(R6), whatever the quarter's bytes per pixel) = 2 blocks, 128 x 256; its headers are stored
 * compactly (t[b] for b < nb, t[nb + 4 b + q] for the 64 maps); mm_batch_get caps H at 128 x nb. -1,680 B against 2 full sets. */
#define MM_NBM     2u
_Static_assert(((AR_R6_BYTES + 0xFFFu) & ~0xFFFu) >= MM_NBM * 0x8000u && ((AR_R6_BYTES + 0xFFFu) & ~0xFFFu) < 2u * MM_NBM * 0x8000u,
               "the mirror-frame span holds exactly MM_NBM 32 KB blocks (as a power of two)");
struct mm_set { u32 off, h, nb, ck; struct gsurf draw; struct gsurf *t; }; /* ck = draw Data ^ Format (TELEM I3) */
u16 mm_hmax = 2048u;                      /* TABLE VALUE (E1b, design 7.1 (6)): the largest atlas height; a failed 2048 on the console
                                           * steps it to 1024 / 512 (poke OCC_mm_hmax). The batch knob shb_on stays 0 until E1b passes */
static struct gsurf mm_t0[5u * MM_NB] __attribute__((aligned(4))), mm_t1[5u * MM_NBM] __attribute__((aligned(4)));
static struct mm_set mm_s[2] __attribute__((aligned(4))) = { { 0xFFFFFFFFu, 0, MM_NB, 0, { 0 }, mm_t0 }, { 0xFFFFFFFFu, 0, MM_NBM, 0, { 0 }, mm_t1 } };
                                          /* [0] non-mirror base, [1] mirror-frame base (both built lazily per base) */
static struct gsurf *mm_th(const struct mm_set *s, u8 out) { return &s->t[out < 16u ? out : s->nb + (out - 16u)]; }
static u16 mm_gen = 1u, mm_live_gen;      /* the one batch grant: gen of the live grant (0 = none) */
static u32 mm_loff, mm_lbytes;            /* its range in the block */
static void mem_stat_refresh(void)
{
    mem_stat_snap.capacity_bytes = arena_act ? ar_bytes : 0u;
    mem_stat_snap.used_bytes = arena_act && mm_live_gen ? mm_lbytes : 0u;
    if (mem_stat_snap.used_bytes > mem_stat_snap.high_water_bytes)
        mem_stat_snap.high_water_bytes = mem_stat_snap.used_bytes;
}
const mem_stats_t *gpu_arena_stat_current(void) { return &mem_stat_snap; }
/* Transient aliasing (backbone.md S3.2): two phase masks may share bytes only when both are non-empty and disjoint;
 * an empty mask fails closed, so scheduler/shadow clients never alias on an undeclared lifetime. */
u32 mem_alias_compatible(uint16_t mask_a, uint16_t mask_b)
{
    return mask_a != 0 && mask_b != 0 && (mask_a & mask_b) == 0;
}

u32 mm_q_live(void)
{
    return *(volatile const u16 *)0x2FC6C0u == 1u || *(volatile const u8 *)0x2FC6C4u != 0;
}
static void mm_mode(void)                 /* res_halo_apply on a real switch (arena built): every grant invalid, headers rebuilt */
{
    mm_s[0].off = mm_s[1].off = 0xFFFFFFFFu; mm_s[0].h = mm_s[1].h = 0;
    mm_gen++; mm_live_gen = 0;
    mem_stat_refresh();                   /* activation: capacity is the (re)built block, no grant survives a mode switch */
}
static u32 mm_isz(u8 out) { return out < 16u ? 128u : 64u; }
/* R5G6B5 swizzled header over block offset off; Format cloned from Halo's own RT 2. */
static u32 mm_hdr(struct gsurf *d, u32 type, u32 off, u32 ww, u32 hh)
{
    const struct gsurf *p = &ar_h[ar_hb(0)];                       /* RT 2 texture header (R5G6B5 swz 128, 1 level) */
    u32 lw = 0, lh = 0;
    while ((1u << lw) < ww) lw++;
    while ((1u << lh) < hh) lh++;
    d->common = type | GS_REF; d->lock = 0; d->parent = 0; d->size = 0;
    d->format = (p->format & ~0x0FF00000u) | lw << 20 | lh << 24;
    d->data = (ar_va + off) & 0x0FFFFFFFu;
    return ar_pitch(d) >= 64u && off + ww * hh * 2u <= ar_bytes;
}
static u32 mm_build(struct mm_set *s, u32 off, u32 h)
{
    u32 b, q, bb = 0x8000u;                                   /* bytes of a 128 x 128 block */
    if (s->off == off && s->h == h) return 1;
    if (h > 128u * s->nb || !mm_hdr(&s->draw, GS_SURFACE, off, 128u, h)) return 0;
    for (b = 0; b < s->nb; b++) {
        if (off + (b + 1u) * bb > ar_bytes) { memset(mm_th(s, (u8)b), 0, sizeof s->t[0]); memset(mm_th(s, (u8)MM_H64(b, 0)), 0, 4u * sizeof s->t[0]); continue; }
        mm_hdr(mm_th(s, (u8)b), GS_TEXTURE, off + b * bb, 128u, 128u);
        for (q = 0; q < 4u; q++) mm_hdr(mm_th(s, (u8)MM_H64(b, q)), GS_TEXTURE, off + b * bb + q * (bb / 4u), 64u, 64u);
    }
    s->off = off; s->h = h; s->ck = s->draw.data ^ s->draw.format;
    return 1;
}
/* the slot's viewport in the draw header (x, y, w, h); q = qx + 2 qy: the Morton quadrant at byte (qx + 2 qy) x 8,192 of its block
 * (x in the even swizzle bits, as D3D / NV2A swizzle: [I], console check) */
void mm_vp(u8 out, u32 *vp)
{
    u32 b = out < 16u ? out : (out - 16u) >> 2, q = out < 16u ? 0 : (out - 16u) & 3u;
    vp[0] = out < 16u ? 0 : 64u * (q & 1u); vp[1] = 128u * b + (out < 16u ? 0 : 64u * (q >> 1));
    vp[2] = vp[3] = mm_isz(out);
}
struct gsurf *mm_tex(const struct mm_batch *bt, u8 out) { return mm_th(&mm_s[bt->set], out); }
struct gsurf *mm_draw(const struct mm_batch *bt) { return &mm_s[bt->set].draw; }

#ifdef TELEM
/* OCC_mm_st (u32): [f * MM_SN + i], f = 0 non-mirror / 1 mirror frame: requests, kept, demoted, dropped, bytes granted (sum), refused
 * (E_FULL / E_OFF), max items in one request, last H, rounds (sum), max rounds in one request; then MM_ST_I1..: invariant violations (I1, I2, I3, I4 leaks, stale puts), the clock
 * (frame, wseq, last window kind, windows seen with kind 1), atlas binds, mirror windows begun THIS frame.
 * Review t215 F7: the checks are LIFETIME checks that a real error can trip (not re-derivations of the policy arithmetic):
 *  I1 (mm_put of a live grant): the arena block it points into is gone or moved (arena_act 0 / ar_va changed without a mode switch,
 *     e.g. a give-back inside the walk), or its header set was rebuilt to another base / H while it was live.
 *  I2 (at the grant, task 218 lifetime rows): (a) the clock saw a mirror window begin this frame but mm_q_live() says the quarter is
 *     dead (the atlas would overwrite the mirror's quarter: Halo's window copy and the clock disagree); (b) the grant overlaps R6 while
 *     this window's ripple is already generated (byte 0x2E350D = 0: 0x650B9 clears it after generating [P]; RT 6 is then live until the
 *     window's water draws: the 211 re-arm at gm_wb is missing or water drew before SHD); (c) a slot flagged live at SHD overlaps it.
 *  I3 (arena_bind = every SetRenderTarget of the atlas): the bound draw header is not what mm_build made (Data ^ Format changed, Size
 *     != 0, pitch < 64): a stray write or rebuild of a header D3D is taking. */
enum { MM_REQ, MM_KEPT, MM_DEM, MM_DROP, MM_BYTES, MM_REF, MM_NMAX, MM_H, MM_RND, MM_RNDMAX, MM_SN,
       MM_I1 = 2 * MM_SN, MM_I2, MM_I3, MM_I4, MM_STALE, MM_CK_FRAME, MM_CK_WSEQ, MM_CK_KIND, MM_CK_MIRW, MM_BIND, MM_CK_FMIRW, MM_STN };
u32 mm_st[MM_STN] __attribute__((aligned(4)));
#define MM_ST(f, i) mm_st[(f) * MM_SN + (i)]
static u32 mm_lva;                        /* the live grant's arena VA (I1) */
static void mm_check(u32 off, u32 bytes, u32 qlive)
{
    u32 k;
    if (!qlive && mm_st[MM_CK_FMIRW] && off < ar_s[AR_Q].off + ar_s[AR_Q].bytes) mm_st[MM_I2]++;               /* I2 (a) */
    if (!*(volatile const u8 *)0x2E350Du && off < ar_s[AR_R6].off + ar_s[AR_R6].bytes && ar_s[AR_R6].off < off + bytes)
        mm_st[MM_I2]++;                                                                                         /* I2 (b) */
    for (k = 0; k < AR_NSLOT; k++)                                                                              /* I2 (c) */
        if (ar_s[k].bytes && k != AR_R2 && k != AR_R3 && (k != AR_Q || qlive) && (ar_s[k].live & AR_P_SHD) &&
            off < ar_s[k].off + ar_s[k].bytes && ar_s[k].off < off + bytes) mm_st[MM_I2]++;
}
static void mm_check_bind(const struct mm_set *s)                   /* I3 (arena_bind) */
{
    if ((s->draw.data ^ s->draw.format) != s->ck || s->draw.size || ar_pitch(&s->draw) < 64u) mm_st[MM_I3]++;
}
/* the clock (2.4): present_hook after Present (mm_frame) and gm_wb (mm_window, params = [esp + 4] at gm_wb entry, word +0 = kind).
 * Called from pushad-only asm: general registers only (review t215 F9; gpu_own.c's GO_GR is defined after this file). */
#define MM_GR __attribute__((target("general-regs-only")))
MM_GR void mm_frame(void)
{
    if (mm_live_gen) { mm_st[MM_I4]++; mm_live_gen = 0; mem_stat_snap.used_bytes = 0; }   /* I4: a per-frame grant alive at the frame boundary (one store: general-regs-only) */
    mm_st[MM_CK_FRAME]++; mm_st[MM_CK_WSEQ] = 0; mm_st[MM_CK_FMIRW] = 0;
}
MM_GR void mm_window(u32 params)
{
    u32 kind = params ? *(volatile const u16 *)params : 0;
    mm_st[MM_CK_WSEQ]++; mm_st[MM_CK_KIND] = kind;
    fc_wnd++;                                                      /* fctx.c: the window serial the stale-read check compares (TELEM) */
    if (kind == 1u) { mm_st[MM_CK_MIRW]++; mm_st[MM_CK_FMIRW]++; }
}
#endif

/* shell sort of item indices by (rank, index) */
static void mm_sort(const struct mm_item *it, u16 n, u8 *ix)
{
    u32 g, i, j;
    for (i = 0; i < n; i++) ix[i] = (u8)i;
    for (g = n / 2u; g; g /= 2u)
        for (i = g; i < n; i++) {
            u8 v = ix[i];
            for (j = i; j >= g && (it[ix[j - g]].rank > it[v].rank || (it[ix[j - g]].rank == it[v].rank && ix[j - g] > v)); j -= g)
                ix[j] = ix[j - g];
            ix[j] = v;
        }
}
static u8 mm_ix[256] __attribute__((aligned(1)));   /* item indices (< 256: mm_batch_get caps n at 256) */
/* sizes from the sorted positions: the d smallest at 64, of them the x smallest dropped (work bits 0x80 drop, 0x40 at 64) */
static void mm_mark(struct mm_item *it, u32 n, u32 d, u32 x)
{
    u32 k;
    for (k = 0; k < n; k++) it[k].flags &= MM_I_BLUR;
    for (k = 0; k < n; k++) it[mm_ix[k]].flags |= (u8)(k < x ? 0x80u : k < d ? 0x40u : 0);
}
/* next-fit rounds in item order -> rounds used (MM_RMAXC + 1 = more than the cap); with place: rounds / scratch / slots written */
static u32 mm_pack(struct mm_batch *bt, u32 n, u32 units, u32 place)
{
    u32 k, r = 0, u = 0, scr = 0, cost, b128 = 0, c64 = 0, j, first = 0, smax = (bt->opt & MM_O_SCR2) ? 2u : 1u;
    for (k = 0; k <= n; k++) {
        struct mm_item *p = &bt->it[k < n ? k : 0];
        u32 is64 = k < n && (p->flags & 0x40u), drop = k < n && (p->flags & 0x80u), sb = k < n && !is64 && (p->flags & MM_I_BLUR);
        if (k < n && drop) { if (place) { p->out = MM_OUT_DROP; p->round = 0xFFu; } continue; }
        cost = k < n ? (is64 ? 1u : 4u) + (sb && scr < smax ? 4u : 0) : 0;   /* scratch blocks: the round's first (and second) blur */
        if (k == n || u + cost > units) {                           /* close round r: place items first..k-1 */
            if (place && r < MM_RMAXC) {
                u32 b = scr;                                        /* the scratch blocks come first (header ids 0 / 1) */
                if (scr) bt->scrmask |= (u16)(1u << r);
                if (scr > 1u) bt->scr2mask |= (u16)(1u << r);
                b128 = 0; c64 = 0;
                for (j = first; j < k; j++) if (!(bt->it[j].flags & 0xC0u)) { bt->it[j].out = (u8)(b + b128++); bt->it[j].round = (u8)r; }
                for (j = first; j < k; j++)
                    if ((bt->it[j].flags & 0xC0u) == 0x40u) { bt->it[j].out = (u8)MM_H64(b + b128 + c64 / 4u, c64 % 4u); bt->it[j].round = (u8)r; c64++; }
            }
            if (k == n) { if (u) r++; break; }
            if (u) r++;
            if (r >= MM_RMAXC) return MM_RMAXC + 1u;
            u = 0; scr = 0; first = k;
            cost = (is64 ? 1u : 4u) + (sb ? 4u : 0);
            if (cost > units) return MM_RMAXC + 1u;
        }
        if (sb && scr < smax) scr++;
        u += cost;
    }
    return r;
}
/* the largest free page-aligned span at SHD: the block minus the quarter while it is live in this window (v0's only SHD-live grant
 * besides this one; the quarter is slot Q at offset 0, so the span is [page end of Q, block end) or the whole block); its atlas H
 * (headers built) -> H, 0 = not one 128 x 128 block (E_FULL) */
static u32 mm_span(u32 qlive, u32 *lo)
{
    u32 hi = ar_bytes, h;
    *lo = qlive ? ar_page(ar_s[AR_Q].off + ar_s[AR_Q].bytes) : 0;
    for (h = mm_hmax > 2048u ? 2048u : mm_hmax; h > 128u * mm_s[qlive].nb; h >>= 1) {}
    for (; h >= 128u && (hi < *lo + 256u * h || (h & (h - 1u))); h >>= 1) {}
    return h >= 128u && hi > *lo && mm_build(&mm_s[qlive], *lo, h) ? h : 0;
}
/* would a batch request be granted now (arena on, one 128 block free)? The client asks BEFORE its probe walk, so a refusal costs no
 * second gate run (review t215 F9: MM_E_FULL after the probe ran the culler's shadow gate twice). Builds the headers like a grant.
 */
u32 mm_batch_ok(void)
{
    u32 lo;
    return arena_act && ar_va && mm_span(mm_q_live(), &lo);
}
/* fewest demotions (drop = 0) or drops (drop = 1, all demoted) that fit rmax rounds: binary search over the sorted order;
 * the count found is re-packed by the caller, so a non-monotone case only costs extra demotions / drops, never an over-full round */
static u32 mm_fit(struct mm_batch *bt, u32 n, u32 units, u32 rmax, u32 drop)
{
    u32 a = 0, z = n, m;                                    /* invariant: z fits (nothing left at 128 / nothing left) */
    while (a < z) { m = (a + z) / 2u; mm_mark(bt->it, n, drop ? n : m, drop ? m : 0); if (mm_pack(bt, n, units, 0) <= rmax) z = m; else a = m + 1u; }
    return z;
}
enum mm_err mm_batch_get(struct mm_batch *bt, mm_grant *g)
{
    u32 qlive = mm_q_live(), lo = 0, k, h, units, d, x = 0, n = bt->n > 256u ? 256u : bt->n, rmax;
#ifdef TELEM
    u32 f = qlive ? 1u : 0u;
    MM_ST(f, MM_REQ)++; if (n > MM_ST(f, MM_NMAX)) MM_ST(f, MM_NMAX) = n;
#endif
    g->idx = 0; g->gen = 0; bt->kept = bt->demoted = bt->dropped = 0; bt->rounds = 0; bt->scrmask = bt->scr2mask = 0;
    if (!arena_act || !ar_va) {
#ifdef TELEM
        MM_ST(f, MM_REF)++;
#endif
        mem_stat_snap.refused_count++; mem_stat_refresh();
        return MM_E_OFF;
    }
    if (!(h = mm_span(qlive, &lo))) {
#ifdef TELEM
        MM_ST(f, MM_REF)++;
#endif
        mem_stat_snap.refused_count++; mem_stat_refresh();
        return MM_E_FULL;
    }
    bt->h = (u16)h; bt->set = (u8)qlive;
    units = h / 32u;
    rmax = bt->rmax < 1u ? 1u : bt->rmax > MM_RMAXC ? MM_RMAXC : bt->rmax;
    mm_sort(bt->it, (u16)n, mm_ix);
    /* (1) + (2): all at 128 in <= rmax rounds; (3) the fewest demotions d, then the fewest drops x (mm_fit) */
    d = 0;
    mm_mark(bt->it, n, 0, 0);
    if (mm_pack(bt, n, units, 0) > rmax) {
        mm_mark(bt->it, n, n, 0);
        if (mm_pack(bt, n, units, 0) > rmax) { d = n; x = mm_fit(bt, n, units, rmax, 1); }   /* all at 64 still over: drops */
        else d = mm_fit(bt, n, units, rmax, 0);
    }
    mm_mark(bt->it, n, d, x);
    bt->scrmask = bt->scr2mask = 0;
    bt->rounds = (u8)mm_pack(bt, n, units, 1);
    bt->demoted = (u16)(d - x); bt->dropped = (u16)x; bt->kept = (u16)(n - x);
    for (k = 0; k < n; k++) bt->it[k].flags &= MM_I_BLUR;
    mm_lbytes = 256u * h; mm_loff = lo;
    if (++mm_gen == 0) mm_gen = 1u;
    mm_live_gen = mm_gen; g->gen = mm_gen; g->idx = (u16)(1u + qlive);
    if (bt->demoted || bt->dropped) mem_stat_snap.degraded_count++;   /* granted below the all-128 target */
    mem_stat_refresh();
#ifdef TELEM
    MM_ST(f, MM_KEPT) += bt->kept; MM_ST(f, MM_DEM) += bt->demoted; MM_ST(f, MM_DROP) += bt->dropped; MM_ST(f, MM_BYTES) += mm_lbytes;
    MM_ST(f, MM_H) = h; MM_ST(f, MM_RND) += bt->rounds; if (bt->rounds > MM_ST(f, MM_RNDMAX)) MM_ST(f, MM_RNDMAX) = bt->rounds;
    mm_lva = ar_va;
    mm_check(lo, mm_lbytes, qlive);
#endif
    return MM_OK;
}
void mm_put(mm_grant g)
{
    if (!g.gen || g.gen != mm_live_gen) {
#ifdef TELEM
        if (g.gen) mm_st[MM_STALE]++;
#endif
        return;
    }
#ifdef TELEM
    {                                                               /* I1: the block / headers the grant points into still stand */
        const struct mm_set *s = &mm_s[g.idx > 1u];
        if (!arena_act || ar_va != mm_lva || s->off != mm_loff || 256u * s->h != mm_lbytes) mm_st[MM_I1]++;
    }
#endif
    mm_live_gen = 0;
    mem_stat_refresh();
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
    for (k = 0; k < 2u; k++)                                        /* task 215: atlas binds (both bases) + I3 */
        if (s == (u32)&mm_s[k].draw) { mm_st[MM_BIND]++; mm_check_bind(&mm_s[k]); return; }
    for (k = 0; k < AR_NH; k++)
        if (s == (u32)&ar_h[k]) { arena_st[AR_ST_BIND + k]++; ar_touch |= 1u << ar_hslot[k]; return; }
}
#endif
#pragma GCC pop_options
