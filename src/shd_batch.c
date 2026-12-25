/* shd_batch.c - task 215: arena stage S3, the SHADOW BATCH (crash 197 fix, owner D-geaa-11 / D-geaa-12; design
 * docs/modules/shadows.md, docs/modules/memory.md). #included by occ.c after gpu_own.c
 * (every flavour). It is the shadow module's STOCK ADAPTER for MEM (design 1: "stock adapters are not in MEM"); it lives in the old C
 * unit, not in src/features/shadows.c, because the L3 rules allow only hal/ + stock/ includes there and MEM is still gpu_arena.c
 * (no hal/mem before M1, which the brief excludes). M1 moves it next to features/shadows.
 *
 * KNOB shb_on (u8, poke OCC_shb_on, every flavour, default 0 = the stock walk, one compare at the walk call; values below). On a MIRROR
 * frame (the quarter live at SHD, mm_q_live) the atlas gets what is free (arena end - page(current quarter size): 128 x 256 at every
 * mode today). Needs the arena (arena_act): without it the stock walk runs. Owner switch (owner-test builds only, h7 build
 * --owner-test): BACK + D-pad RIGHT / LEFT, shb_tick below. Owner D-geaa-12 (1): squeeze + drop is the mirror-frame default over (b);
 * D-geaa-13: rounds (tiling) before any drop.
 *
 * Stock walk (proven, capstone t215 on base/defaultHaloCE.xbe; re/names.tsv rows of this task): render_window @0x5D512 CALL 0x5B710
 * (EAX = the shadow context on 0x5D410's stack, byte +8 = 1 shadow mode) -> per render-list entry ([0x2D1FD8] count, [0x2D1FDC] handles)
 * stores the handle at [ctx] (0x5B72A) and CALLs 0x5B4A0 @0x5B72C (EDI = context): gates, then 0x5A860 (shadow setup; ends CALL
 * 0x6A910 @0x5A98E = the culler's shd_pre -> 0x6A910; object arg = [ctx], 0x5A8FF) and, only if it returned AL != 0, CALL 0x5B190
 * @0x5B60C (caster draw) and CALL 0x5AE60 @0x5B613 (receivers: box, CALL 0x54430 @0x5B151 - reached on every call, no branch before
 * it - then the window rebind 0x5B173 if byte 0x1F96F8 == 0). 0x6A910 (stdcall(object, &colour, radius, &ctx->r), EAX = ctx + 0xC;
 * mirror window [0x2FC6C0] != 0: returns 1 at once) sets the caster states, binds RT 2 @0x6AAD2 (0x7E8A0 DI 2, AL 0, clear 1 / colour
 * 0), copies the record to 0x27FF68..0x27FFAB, writes *arg4 = radius, zeroes 0x2E3518 / 0x2E351C / 0x2E351D / 0x1F96F8 and returns 1.
 * The blur 0x6A630 (no arguments) samples tex case 2 (RT 2) and binds RT 3 @0x6A886 (DI 3, no clear).
 *
 * THE BATCH (per window, only when [0x2FC6C0] == 0; a mirror window draws no shadows in stock either):
 *  0. mm_batch_ok() first: no span -> the stock walk (the culler's gate runs once, review t215 F9).
 *  1. PROBE walk (the stock walk, shb_walk = 1): the culler's gate in shd_pre runs as always (shadow LOD + volume occlusion); a shadow
 *     that passes reaches shb_setup, which records (object handle, rank = the volume rect's larger side in window px from the shadow
 *     module, blur flag) and returns 0: nothing is drawn, nothing bound. Culled shadows never reach it, so they take no slot (SPR 10
 *     items 6 / 8: the SAME decision the stock path uses).
 *  2. mm_batch_get (MEM v0): slot per kept shadow (128 / 64 / dropped). MM_E_FULL / E_OFF -> the stock walk instead.
 *  3. CAST walk (shb_walk = 2): ONLY the round's planned objects reach 0x5B4A0 (shb_t_obj @0x5B72C, review t215 F2: the others cost one
 *     compare); shd_pre skips its gate (the probe's verdict is the one consumed); a kept shadow runs the real 0x6A910 with its RT 2
 *     bind replaced (shb_cbind: the FIRST one binds the atlas draw header, no zeta, and clears the planned blocks
 *     that still need it, below; a blurred 128 caster gets the scratch block's viewport and a scratch clear, any
 *     other caster its slot viewport), the stock caster draw 0x5B190, then at 0x5B151 shb_cast_walk blurs a 128 map that
 *     blurs (slot viewport selected, RT 2 global -> the scratch block's header, the blur's RT 3 bind skipped, so the
 *     blur writes scratch -> slot with no CopyRects: #6), marks the item
 *     CAST (its slot is complete: review t215 F3) and sets 0x1F96F8 = 1 so 0x5AE60 does not rebind the window.
 *  4. ONE bind back: 0x7E8A0 (DI 0, AL 1, no clear) = stock's own window rebind 0x6B01E, then 0x1F96F8 = 1. A round that bound nothing
 *     (no CAST shadow) runs no bind back and NO receiver walk (F3).
 *  5. RECV walk (shb_walk = 3): only the round's planned objects again; a shadow without its CAST mark draws nothing (F3: never sample
 *     a slot not written this round); a cast one points RT 2's and RT 3's texture globals at its slot header, runs the real 0x6A910 (its
 *     bind skipped: shb_cbind does nothing) and sets 0x1F96F8 = 1; the caster draw 0x5B190 is skipped (@0x5B60C); 0x5AE60 runs the
 *     stock receiver walk with the shadow module's hooks (its blur call is skipped: already in the slot; texsel 2 or 3 both name the
 *     slot). Halo's RT 2 / RT 3 globals are restored to their arena headers after the walk; mm_put.
 *  Steps 3-5 repeat per ROUND (owner D-geaa-13, tiling): round r = the shadows MEM placed in round r (consecutive in walk order, so
 *  the receivers' order on the frame buffer stays stock's); the next round re-uses the same grant bytes after the previous round's
 *  receivers (push order). Stock already interleaves caster / receivers per shadow, so nothing needs all casters before any receiver.
 *  Binds per window with shadows: 2 per round (atlas in, window back) instead of ~2N + N RT 3 binds. A walk that records no shadow
 *  draws nothing (as stock would: the gate is the stock walk's only other outcome).
 * SKIP (F2) is safe [P]: per object, everything 0x5B4A0 / 0x5A860 / 0x6A910 / 0x5B190 / 0x5AE60 read from the context is written in the
 * same call before it is read ([ctx] by the loop 0x5B72A, +4 lighting 0x5B50B, +0xC.. axes 0x5A8CD (0xB68B0 into ctx + 0xC), +0x34..
 * +0x3C 0x5A8DD..0x5A8E6, +0x40 r by 0x6A910); the only state carried between objects is Halo's lighting cache (0x5ACB0, values
 * unchanged by a lookup) and the static 0x2D1F60, rebuilt by 0x5AE10 before use on a cache miss (0x5AE38..0x5AE50). The loop itself
 * reads only ESI / EDI after the call (0x5B731..0x5B739), both kept. So an object skipped in CAST / RECV changes nothing for the next.
 * Matching between walks: the hook compares [ctx] with the round's next planned handle (probe order = render-list order); the walks
 * see the same list (the probe and both walks run back to back in one window, nothing between them edits the render list).
 * Costs: CPU = the probe's gates + setup for every shadow object once, then 2 setups per KEPT shadow (one CAST, one RECV) instead of
 * (1 + 2 R) x N (TELEM: TSC per walk; emu_shb prints the emulator's numbers); GPU = the same caster / receiver draws, plus the blur of
 * a kept 128 shadow that has no receiver (stock blurs only at the first receiver). A blurred map is cast into scratch and blurred
 * into its slot (#6): no per-map CopyRects (stock never copies); its clear moves from the slot (round clear skips blurred blocks,
 * the blur fully overwrites them) to scratch (one clear per blurred caster, the caster is sparse), so clear traffic is unchanged
 * and copy traffic drops 65,536 B per blurred map, for one extra SetViewport call per blurred map.
 * Memory: 0 new arena bytes (the atlas is the quarter's bytes when the quarter is dead at SHD, else what is left: MEM v0); BSS below.
 * KNOB shb_f1 (review t215 F1, console decides; default 0): the blur reads the scratch the caster just wrote with no target switch in
 *  between (stock always switches: caster -> RT 2, bind RT 3, blur); 0 = as built (one scratch block per round), 1 = alternate two
 *  scratch blocks in a round with >= 2 blurred 128 maps (MEM MM_O_SCR2: 0 arena bytes; plain frame -1 slot of capacity in such a
 *  round; mirror frame 0, its 8 units hold one blurred 128 map per round), 2 = NO_OPERATION + WAIT_FOR_IDLE pushed (gown_rawok rule,
 *  own GOR_SHB region) before each blur. */
#pragma GCC push_options
#pragma GCC optimize("Os")
#define SHB_NMAX 256u                     /* render list cap (0x5A7D9: 0x100) */
#define SHB_PROBE 1u
#define SHB_CAST  2u
#define SHB_RECV  3u
#define SHB_I_CAST 0x02u                  /* item flag (client bit; MEM keeps only MM_I_BLUR through mm_batch_get): slot written this round */
#define SHB_G(a)  (*(volatile u32 *)(a))
#define SHB_B(a)  (*(volatile u8 *)(a))
u32 shd_rank(u32 shadow);                 /* src/features/shadows.c */
/* KNOB shb_on: 0 = stock, 1 = BATCH + ROUNDS. The old squeeze/drop mode is shb_rmax[_m] = 1;
 * stock-on-mirror mode was superseded by rounds (220d). Caps: plain 4 (60 blurred 128 maps at 720P,
 * 8 binds), mirror 3 (24 at 64, 6 binds); docs/modules/shadows.md gives the cost / scene evidence. */
u8 shb_on;
u8 shb_rmax = 4u, shb_rmax_m = 3u;      /* TABLE VALUES: max rounds on a non-mirror / a mirror frame (reasons: task file) */
#ifdef TELEM
u8 shb_f1;                                /* KNOB (default 0): blur scratch mitigation, header comment */
#else
#define shb_f1 0u                         /* #1278 (#136 S1): baked compile-time constant in release/playtest */
#endif
static u16 shb_units;                     /* planned map cells this round (64 = 1, 128 = 4), excludes scratch */
u8 shb_walk;                              /* asm reads: 0 none, 1 probe, 2 cast, 3 recv */
u32 shb_nexth;                            /* asm reads (shb_t_obj): the handle of the round's next planned object */
static u8 shb_bound, shb_cur_out, shb_round, shb_hit, shb_scr, shb_nblur;
static u16 shb_n, shb_k, shb_cur, shb_cbi;   /* shb_cbi: the item shb_cbind selected a slot for (0xFFFF none) */
static u32 shb_obj[SHB_NMAX];
static struct mm_item shb_it[SHB_NMAX];
static struct mm_batch shb_b;
#ifdef TELEM
/* OCC_shb_st (u32): windows batched, windows stock (knob / arena / mirror window / mm refusal), refusal count, reserved word 3, shadows
 * probed, slots used, planned-but-not-cast (a planned object whose CAST setup was not reached: F3), probe / cast / recv TSC cycles
 * (sum), max shadows in a window, atlas binds, bind-backs, blurs run, kept shadows that drew no receiver (owner item 11: a slot taken
 * by a shadow that changed no pixel), receiver draws, objects skipped before 0x5B4A0 in CAST / RECV (F2), receivers refused for a slot
 * not cast this round (F3), rounds without a bind (RECV walk skipped, F3), GPU idles pushed (shb_f1 2), blurs from the second scratch */
enum { SHB_WIN, SHB_STOCK, SHB_STK_FULL, SHB_RESERVED3, SHB_NPROBE, SHB_NSLOT, SHB_MISS, SHB_CYC_P, SHB_CYC_C, SHB_CYC_R, SHB_NMAXW,
       SHB_BINDS, SHB_BACK, SHB_BLUR, SHB_NORCV, SHB_RDN, SHB_SKIP, SHB_NOCAST, SHB_RNOB, SHB_IDLE, SHB_SCR2, SHB_STN };
u32 shb_st[SHB_STN];
#ifdef DETCTR                             /* (#796: the receiver-draw counter, with its asm hook, is a --det-ctr build's) */
u32 shb_rdn;                              /* receiver draws of the current RECV shadow (shd_t_rdraw increments while shb_walk == 3) */
#endif
u32 shb_nskip;                            /* shb_t_obj increments: objects skipped before 0x5B4A0 (asm) */
static u32 shb_tsc(void) { u32 lo, hi; __asm__ volatile("rdtsc" : "=a"(lo), "=d"(hi)); (void)hi; return lo; }
#define SHB_T0() u32 t0 = shb_tsc()
#define SHB_T(i) (shb_st[i] += shb_tsc() - t0, t0 = shb_tsc())
#else
#define SHB_T0() do {} while (0)
#define SHB_T(i) do {} while (0)
#endif

/* stock calls (calling conventions of the proven rows above; ebx / esi / edi / ebp are kept by the callees) */
GO_GR static void shb_x_walk(u32 ctx)
{
    __asm__ volatile("call *%1" : "+a"(ctx) : "r"(0x5B710u) : "ecx", "edx", "memory", "cc");
}
GO_GR static void shb_x_blur(void)
{
    u32 f = 0x6A630u;
    __asm__ volatile("call *%0" : "+a"(f) : : "ecx", "edx", "memory", "cc");
}
GO_GR static void shb_x_bindback(void)
{
    u32 al = 1u, di = 0;                  /* 0x7E8A0 stdcall(level, colour, clear) DI = case 0 ([0x2FC6C0] == 0 here), AL = 1 depth */
    __asm__ volatile("push $0\n\tpush $0\n\tpush $0\n\tcall *%2" : "+a"(al), "+D"(di) : "r"(0x7E8A0u) : "ecx", "edx", "memory", "cc");
}

/* the RT 2 / RT 3 texture globals (Halo reads them at use time: 211 full-image scan) */
static void shb_texg(u32 t2, u32 t3) { SHB_G(0x2E35BCu) = t2; SHB_G(0x2E35C4u) = t3; }
static void shb_texg_restore(void) { shb_texg((u32)&ar_h[ar_hb(0)], (u32)&ar_h[ar_hb(1)]); }

/* the round's next planned object from item j on: shb_k / shb_nexth (none left: shb_k = shb_n) */
static void shb_seek(u32 j)
{
    while (j < shb_n && (shb_it[j].out == MM_OUT_DROP || shb_it[j].round != shb_round)) j++;
    shb_k = (u16)j;
    shb_nexth = j < shb_n ? shb_obj[j] : 0xFFFFFFFFu;
}
/* shb_t_obj (@0x5B72C) in a CAST / RECV walk when [ctx] == shb_nexth: -> 1 = run 0x5B4A0 for it (the round's next planned object, now
 * shb_cur), 0 = skip (nothing planned is left: a handle equal to the sentinel) */
GO_GR u32 shb_obj_hit(void)
{
    if (shb_k >= shb_n) return 0;
    shb_cur = shb_k; shb_cur_out = shb_it[shb_k].out; shb_hit = 1;
    shb_seek(shb_k + 1u);
    return 1;
}
static void shb_walk_start(u8 w)
{
    shb_hit = 0; shb_cbi = 0xFFFFu; shb_walk = w;
    shb_seek(0);
}

/* shd_pre -> shb_t_setup (src/stock/thunks_shadows.asm) while shb_walk != 0: -> 0 = return 0 (nothing drawn), 1 = tail into 0x6A910,
 * 2 = call 0x6A910 and set 0x1F96F8 = 1 (RECV) */
GO_GR u32 shb_setup(u32 obj, u32 colour, u32 radius, u32 rptr)
{
    u32 j;
    (void)colour;
    switch (shb_walk) {
    case SHB_PROBE:
        if (shb_n >= SHB_NMAX || !rptr) return 0;
        SHB_G(rptr) = radius;                                       /* (what 0x6A910 writes there: the struct's r for the rank) */
        j = shd_rank(rptr - 0x40u);
        shb_obj[shb_n] = obj;
        shb_it[shb_n].rank = (u16)j; shb_it[shb_n].flags = (j & 0x10000u) ? 0u : MM_I_BLUR; shb_it[shb_n].out = MM_OUT_DROP;
        shb_n++;
        return 0;
    case SHB_CAST:
    case SHB_RECV:
        if (!shb_hit || obj != shb_obj[shb_cur]) return 0;         /* (0x5A860 passes [ctx] = the hook's handle: cannot differ) */
        shb_hit = 0;
        if (shb_walk == SHB_CAST) { shb_it[shb_cur].flags &= (u8)~SHB_I_CAST; return 1; }
        if (!(shb_it[shb_cur].flags & SHB_I_CAST)) {               /* F3: its slot was not written this round */
#ifdef TELEM
            shb_st[SHB_NOCAST]++;
#endif
            return 0;
        }
#ifdef DETCTR
        if (!shb_rdn) shb_st[SHB_NORCV]++;                         /* (the previous shadow of this walk drew no receiver) */
        shb_rdn = 0;
#endif
        shb_texg((u32)mm_tex(&shb_b, shb_cur_out), (u32)mm_tex(&shb_b, shb_cur_out));
        return 2;
    }
    return 1;
}

/* does the current CAST shadow blur? (a 128 map flagged MM_I_BLUR; 64 maps are drawn without the blur) */
static u32 shb_blurs(void) { return shb_cur_out < 16u && (shb_it[shb_cur].flags & MM_I_BLUR) && (shb_b.scrmask >> shb_round & 1u); }
/* its scratch block (header id): block 0; with shb_f1 1 the round's blurs alternate blocks 0 / 1 when MEM gave the round two */
static u8 shb_scratch(void) { return (u8)((shb_b.scr2mask >> shb_round & 1u) ? shb_nblur & 1u : 0); }
/* select header id out's viewport in the atlas (128 block or 64 quadrant: mm_vp) */
GO_GR static void shb_vp(u8 out)
{
    u32 r[4], v[6];
    mm_vp(out, r);
    v[0] = r[0]; v[1] = r[1]; v[2] = r[2]; v[3] = r[3]; v[4] = 0; v[5] = 0x3F800000u;
    GO_SETVP(v);
}
/* clear 128-row blocks [b0, b1) of the atlas. mm_pack puts scratch first, then contiguous 128 maps, then Morton 64
 * cells (last block padded). For 128 x H (H >= 128), Morton address = (y >> 7) * 16384 + interleave7(x, y & 127), so
 * rows [128*b0, 128*b1) in Clear's PITCH view (0x1830E5) are EXACTLY bytes [b0*32768, b1*32768), those R5G6B5 blocks.
 * Clear intersects the current viewport (dev+B00), so the caller selects a viewport covering the rect first: the
 * full-atlas viewport SetRenderTarget leaves for the round clear, the scratch viewport for a scratch clear. */
static void shb_clear(u32 b0, u32 b1)
{
    s32 rc[4];
    rc[0] = 0; rc[1] = (s32)(128u * b0); rc[2] = 128; rc[3] = (s32)(128u * b1);
    if (rc[3] <= (s32)shb_b.h) GO_CLEAR(1u, rc, 0xF0u, 0, 0x3F800000u, 0); /* R3 */
}
/* the round clear (#6, D-geaa-15 fewest clears): contiguous runs of planned NON-blurred 128 blocks, plus the 64-cell
 * region after them. A blurred 128 block is skipped: its caster image lives in scratch (cleared per caster in
 * shb_cbind) and the blur fully overwrites the slot. 128 blocks are consecutive in item order (mm_pack), so one pass
 * over this round's items finds the runs; 64 / dropped / other-round items do not break a run. Runs under the
 * full-atlas viewport (see shb_clear), before the first caster's own viewport. */
static void shb_round_clear(void)
{
    u32 k, run = 0, run_end = 0, end128, s = (shb_b.scrmask >> shb_round & 1u) + (shb_b.scr2mask >> shb_round & 1u);
    end128 = s;
    for (k = 0; k <= shb_n; k++) {
        if (k < shb_n) {
            if (shb_it[k].round != shb_round || shb_it[k].out >= 16u) continue;   /* drop is 0xFF: out >= 16 covers it */
            end128 = shb_it[k].out + 1u;
            if (!(shb_it[k].flags & MM_I_BLUR)) {
                if (run_end && shb_it[k].out != run_end) { shb_clear(run, run_end); run_end = 0; }
                if (!run_end) run = shb_it[k].out;
                run_end = shb_it[k].out + 1u;
                continue;
            }
        }
        if (run_end) { shb_clear(run, run_end); run_end = 0; }                     /* a blurred block, or the end */
    }
    if (end128 < s + (shb_units + 3u) / 4u) shb_clear(end128, s + (shb_units + 3u) / 4u);   /* the 64-cell region */
}

/* review t215 F4: in stock, caster k (k >= 1) follows the receiver state block of shadow k - 1 (0x6AB50 @0x6AB82..0x6AC94: SetTexture-
 * StageState 0x182150 for stages 0-2); in the CAST walk it follows the blur of k - 1 (0x6A64D..0x6A68E: stages 0-3, address 4 / mip
 * filter 1) or caster k - 1. 0x6A910 sets no texture stage state, and its PS samples stage 0 (PSTextureModes 1: 0x2FCF38 = 1 @0x6A9B5),
 * so the stage states that provably differ (emu_shb F4: the state model at every caster draw) are set back to the receivers' values
 * [P: immediates at 0x6AB82..0x6AC94]: (stage, state, value). Not for the first caster of a round (stock-like already: after the walk
 * start or the previous round's receivers). The rest of the caster-side differences is provably not read or left to the console (task
 * file F4). */
static const u8 shb_tss_rcv[8][3] = { { 0, 15, 2 }, { 1, 10, 3 }, { 1, 11, 3 }, { 1, 15, 2 }, { 2, 10, 3 }, { 2, 11, 3 }, { 2, 12, 3 }, { 2, 15, 2 } };
GO_GR static void shb_tss(u32 stage, u32 state, u32 v)
{
    __asm__ volatile("push %2\n\tcall *%3" : "+c"(stage), "+d"(state) : "r"(v), "r"(0x182150u) : "eax", "memory", "cc");
}
/* @0x6AAD2: first CAST bind = atlas + the round clear (D-geaa-15, shb_round_clear); a blurred 128 caster then
 * selects the scratch viewport and clears scratch, any other caster selects its slot viewport (#6). */
GO_GR void shb_cbind(void)
{
    u32 k, blur;
    if (shb_walk != SHB_CAST) return;                               /* RECV: no bind, no clear (the slot already holds the map) */
    shb_scr = shb_scratch();
    blur = shb_blurs();
    gown_begin(GOR_SHB);
    if (shb_bound)                                                  /* F4: not the round's first caster */
        for (k = 0; k < 8u; k++) shb_tss(shb_tss_rcv[k][0], shb_tss_rcv[k][1], shb_tss_rcv[k][2]);
    if (!shb_bound) {
        GO_SETRT((u32)mm_draw(&shb_b), 0);                          /* the ONE atlas bind: swizzled colour, zeta NONE (design 3.2) */
        /* Retail SetRenderTarget calls SetViewport(0,0,128,H) (0x1814D2..0x18150C): Clear intersects dev+B00, so the
         * round clear MUST run under that full-atlas viewport, before the caster VP below. emu_shb F runs both real
         * setters + Clear; no extra viewport write is necessary for the round clear. */
        shb_round_clear();
        shb_bound = 1;
#ifdef TELEM
        shb_st[SHB_BINDS]++;
#endif
    }
    shb_vp(blur ? shb_scr : shb_cur_out);
    if (blur) shb_clear(shb_scr, shb_scr + 1u);                     /* sparse caster: zero background, under the scratch VP */
    gown_end(GOR_SHB, 0);                                           /* (D3D's own setters keep its shadow right) */
    shb_cbi = shb_cur;
}
/* @0x6A886: shb_t_bbind skips the stock RT 3 bind. shb_cast_walk selected the slot viewport before the blur and
 * 0x6A630's setters never change it, so no second SetViewport is needed (220c, #6). */
/* shb_f1 2: NO_OPERATION + WAIT_FOR_IDLE (the nxdk_pgraph_tests pattern after redirecting colour) before the blur samples what the
 * caster just wrote into scratch: gpu_own.c's gown_idle, its own GOR_SHB region (gown_rawok's rule; no report entry: nothing is read back). */
#ifdef TELEM
GO_GR static void shb_idle(void)
{
    if (gown_idle(GOR_SHB)) shb_st[SHB_IDLE]++;
}
#else
#define shb_idle() ((void)0)
#endif
/* @0x5B151 in the CAST walk (instead of the receiver walk): the blur into the slot; no window rebind. Runs after the caster draw
 * (0x5B60C before 0x5B613): the slot is complete here -> the item's CAST mark (F3) */
GO_GR void shb_cast_walk(void)
{
    if (shb_bound && shb_cbi == shb_cur) {
        if (shb_blurs()) {
            /* #6: the caster drew into scratch (cleared per shadow in shb_cbind, the caster is sparse); select the
             * slot viewport so the stock blur writes scratch -> slot and fully overwrites the map. No CopyRects:
             * the intermediate image never lives in the slot (stock's RT 2 -> RT 3 shape in one atlas bind). */
            gown_begin(GOR_SHB);
            shb_vp(shb_cur_out);
            gown_end(GOR_SHB, 0);
            if (shb_f1 == 2u) shb_idle();
            SHB_G(0x2E35BCu) = (u32)mm_tex(&shb_b, shb_scr); /* blur reads RT 2 only; RT 3 bind is hooked */
            shb_x_blur();                                           /* a relocated STOCK pass (d3d-ownership row 1c): D3D calls only */
            SHB_G(0x2E35BCu) = (u32)&ar_h[ar_hb(0)]; /* RT 3 was never changed: restore once after RECV */
#ifdef TELEM
            shb_st[SHB_BLUR]++; if (shb_scr) shb_st[SHB_SCR2]++;
#endif
            shb_nblur++;
        }
        shb_it[shb_cur].flags |= SHB_I_CAST;
    }
    shb_cbi = 0xFFFFu;
    SHB_B(0x1F96F8u) = 1;
}

/* @0x5D512 instead of CALL 0x5B710 (shb_t_walk) while shb_on != 0: ctx = EAX of the stock call */
GO_GR void shb_frame_walk(u32 ctx)
{
    mm_grant g;
    u32 q = mm_q_live(), k;
    SHB_T0();
    u32 r, opt = shb_f1 == 1u ? MM_O_SCR2 : 0;
    if (shb_on != 1u || !arena_act || *(volatile const u16 *)0x2FC6C0u != 0 || !mm_batch_ok()) {
#ifdef TELEM
        shb_st[SHB_STOCK]++; if (shb_on == 1u && arena_act && *(volatile const u16 *)0x2FC6C0u == 0) shb_st[SHB_STK_FULL]++;
#endif
        shb_x_walk(ctx);
        return;
    }
    shb_n = 0; shb_walk = SHB_PROBE;
    shb_x_walk(ctx);
    shb_walk = 0;
    SHB_T(SHB_CYC_P);
#ifdef TELEM
    shb_st[SHB_NPROBE] += shb_n; if (shb_n > shb_st[SHB_NMAXW]) shb_st[SHB_NMAXW] = shb_n;
#endif
    if (!shb_n) return;                                             /* nothing passed the gates: the stock walk draws nothing either */
    shb_b.n = shb_n; shb_b.it = shb_it; shb_b.rmax = q ? shb_rmax_m : shb_rmax;
    shb_b.opt = (u8)opt;
    if (mm_batch_get(&shb_b, &g) != MM_OK) {                        /* (not reached after mm_batch_ok: same span, same arena) */
#ifdef TELEM
        shb_st[SHB_STOCK]++; shb_st[SHB_STK_FULL]++;
#endif
        shb_x_walk(ctx);
        return;
    }
#ifdef TELEM
    shb_st[SHB_WIN]++; shb_st[SHB_NSLOT] += shb_b.kept;
#endif
    /* rounds (owner D-geaa-13): round r = CAST walk of its shadows into the grant, ONE bind back, RECV walk of its shadows; the next
     * round overwrites the same bytes (the planned map blocks are cleared once before any caster; its readers, the previous round's
     * receivers, are earlier in the push buffer). Rounds hold consecutive shadows of the walk, so the receivers keep the stock order. */
    for (r = 0; r < shb_b.rounds; r++) {
        shb_round = (u8)r; shb_bound = 0; shb_nblur = 0; shb_units = 0;
        for (k = 0; k < shb_n; k++)
            if (shb_it[k].round == r && shb_it[k].out != MM_OUT_DROP) shb_units += shb_it[k].out < 16u ? 4u : 1u;
        shb_walk_start(SHB_CAST);
        shb_x_walk(ctx);
        shb_walk = 0;
#ifdef TELEM
        for (k = 0; k < shb_n; k++)                                 /* planned for this round, not cast (F3 meter) */
            if (shb_it[k].round == r && shb_it[k].out != MM_OUT_DROP && !(shb_it[k].flags & SHB_I_CAST)) shb_st[SHB_MISS]++;
#endif
        SHB_T(SHB_CYC_C);
        if (!shb_bound) {                                           /* F3: nothing written this round -> no receiver may sample */
#ifdef TELEM
            shb_st[SHB_RNOB]++;
#endif
            continue;
        }
        gown_begin(GOR_SHB);
        shb_x_bindback();                                           /* = stock's window rebind 0x6B01E: back buffer / hybrid + depth */
        gown_end(GOR_SHB, 0);
        SHB_B(0x1F96F8u) = 1;
#ifdef TELEM
        shb_st[SHB_BACK]++;
#endif
#ifdef DETCTR
        shb_rdn = 0xFFFFFFFFu;
#endif
        shb_walk_start(SHB_RECV);
        shb_x_walk(ctx);
        shb_walk = 0;
#ifdef DETCTR
        if (!shb_rdn) shb_st[SHB_NORCV]++;
#endif
        shb_texg_restore();
        SHB_T(SHB_CYC_R);
    }
    (void)k;
#ifdef TELEM
    shb_st[SHB_SKIP] = shb_nskip;
#endif
    shb_round = 0;
    mm_put(g);
}

#ifdef DETCTR
/* shd_t_rdraw while shb_walk == 3 */
void shb_rdraw(void) { shb_rdn++; shb_st[SHB_RDN]++; }
#endif

#if defined(OWNERTEST) && !defined(TELEM) && !defined(PLAYTEST)
#error "OWNERTEST is a dev-flavour build option (h7 build --owner-test needs --playtest or --dev): never in release"
#endif
#if defined(OWNERTEST)
/* OWNER SWITCH (INVARIANT 9, D-proc-26; pattern of the 16-bit A/B switch on task/210-16bit-ab). OWNER-TEST BUILDS ONLY (review t215 F6: h7 build
 * --owner-test, h7 build --owner-test; normal playtest / dev builds keep their pad combos and have none of this;
 * release cannot be built with it). Active at boot (shb_pad 1; poke 0 gives the slots back). It takes over the two live A/B pad slots
 * of 42_gov_glue_ab.asm (ab_slots): playtest = BACK+RIGHT (unused there) and BACK+LEFT (the governor on / off toggle g_gov_en: displaced
 * while the switch is on); telem = BACK+RIGHT (the SEAM contrast mode cycle, task 068) and BACK+LEFT (the SEAM contrast outline
 * debug). BACK + D-pad RIGHT / LEFT toggles STOCK -> BATCH (16-bit R5G6B5).
 * A batch mode needs the arena: choosing one with the arena off sets arena_on = 1 and asks
 * for a same-mode switch (present_hook writes g_res_pending = g_res_cur; applied after the next Present, GPU idle, as 211's console
 * knob switch). The pad writes shb_on only when a combo is PRESSED (a job's pokes are not overridden). Label shb_ltext (utf16), drawn
 * always by 61_stats.asm dbg_draw_overlay: mode | rounds / demoted / dropped of the last batched window (+ MIR on a mirror frame) |
 * arena. Called once per frame from present_hook (31_present_pacing.asm) with abs = ab_slots. */
u32 shb_pad = 1u, shb_padon;
u8 shb_rb = 1u, shb_lb = 1u;
char shb_rlbl[12] = "SHD NEXT", shb_llbl[12] = "SHD PREV";
u16 shb_ltext[80];
static u32 shb_absv[4];
static u32 shb_put(u32 n, const char *s) { while (*s && n < 78u) shb_ltext[n++] = (u16)(u8)*s++; return n; }
static u32 shb_putd(u32 n, u32 v)
{
    char b[4]; u32 i = 0;
    if (v > 999u) v = 999u;
    if (v >= 100u) b[i++] = (char)('0' + v / 100u);
    if (v >= 10u) b[i++] = (char)('0' + v / 10u % 10u);
    b[i++] = (char)('0' + v % 10u); b[i] = 0;
    return shb_put(n, b);
}
DEV_GR u32 shb_tick(u32 *abs)
{
    static const char *const mn[2] = { "STOCK", "BATCH+ROUNDS" };
    u32 k, n, req = 0, m;
    if (!abs) return 0;
    if (shb_pad && !shb_padon) {
        for (k = 0; k < 4u; k++) shb_absv[k] = abs[k];
        abs[0] = (u32)&shb_rb; abs[1] = (u32)shb_rlbl; abs[2] = (u32)&shb_lb; abs[3] = (u32)shb_llbl;
        shb_padon = 1; shb_rb = shb_lb = 1;
    } else if (!shb_pad && shb_padon) {
        for (k = 0; k < 4u; k++) abs[k] = shb_absv[k];
        shb_padon = 0; shb_ltext[0] = 0;
    }
    if (!shb_padon) return 0;
#ifdef RATE_LEV
    {   /* #330 rating build (src/playtest/pt_rate.c): BACK + RIGHT = the rated lever one step down, BACK + LEFT = one up; the label is "RATE <lever> step n/max" */
        static u32 last = 0xFFFFFFFFu;
        if (!shb_rb) { shb_rb = 1; rate_move(1); }
        if (!shb_lb) { shb_lb = 1; rate_move(-1); }
        if (rate_key() != last) { last = rate_key(); rate_label(shb_ltext); }
        return 0;
    }
#endif
    m = shb_on == 1u;
    if (!shb_rb || !shb_lb) {
        shb_rb = shb_lb = 1;
        m ^= 1u; shb_on = (u8)m;
        if (m && !arena_act) { arena_on = 1; req = 1; }
    }
    n = shb_put(0, "SHADOWS "); n = shb_put(n, mn[m]);
    if (m) {
        n = shb_put(n, " 16-BIT R5G6B5");
        n = shb_put(n, " | R"); n = shb_putd(n, shb_b.rounds);
        n = shb_put(n, " DEM "); n = shb_putd(n, shb_b.demoted);
        n = shb_put(n, " DROP "); n = shb_putd(n, shb_b.dropped);
        if (shb_b.set) n = shb_put(n, " MIR");
    }
    n = shb_put(n, arena_act ? " | ARENA ON" : " | ARENA OFF");
    shb_ltext[n] = 0;
    return req;
}
#endif
#pragma GCC pop_options
