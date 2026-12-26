/* camo.c - the active-camo test switch (issue #51, D-proc-75). TELEM builds only (dev): #included by occ.c
 * after telem.c; release and playtest have none of it.
 *
 * BACK + L3 (41_clear.asm popts_hotkey, any pad) or a PC poke cm_req = 1 asks for a toggle; cm_frame runs once per Present
 * (31_present_pacing.asm present_hook, after D3D Present) and applies it:
 *   off -> on   Halo's own hs cheat_active_camouflage body 0x109A80 (first player with a unit 0x1099A0 -> [unit+0x32C] = 1.0,
 *               [unit+0x1B4] |= 0x10). Writing those two fields from here does NOT give camo (Halo never draws it and the
 *               amount decays, 220h-camo jobs 11-28); only the call does (210d owner build g210d, ch0671).
 *   on  -> off  the fields the cheat set, cleared: [unit+0x1B4] &= ~0x30, [unit+0x32C] = 0.
 * cm_on (peek / the FULL stats line '  CAMO ON|OFF', src/pf_ov.c ov_tags_dbg) = the player's unit has bit 0x10 and a positive
 * amount, refreshed every Present. No GPU work, no allocation; outside a level (no player unit) a request is dropped.
 * Addresses: re/names.tsv (players 0x2FAD28 / objects 0x2FC6AC data arrays, 0x1099A0, 0x109A80, unit_camo_flags / _amount). */
#define CM_PLAYERS    0x2FAD28u            /* players data array pointer: +0x28 'd@t@', +0x2E first_unalloc (u16), +0x34 elements (0xD4 B, salt @+0, unit handle @+0x34) */
#define CM_OBJECTS    0x2FC6ACu            /* objects data array pointer: +0x28 'd@t@', +0x2E first_unalloc (u16), +0x34 elements (12 B, salt @+0, object @+8) */
#define CM_DATA_SIG   0x64407440u          /* s_data_array +0x28 signature ('d@t@') */
#define CM_UNIT_FLAGS 0x1B4u               /* unit flags: 0x10 active camo (cheat), 0x20 set by a second cheat call */
#define CM_UNIT_AMT   0x32Cu               /* active-camo amount (f32, 1.0 = full) */
#define CM_CHEAT      ((void (*)(void))0x109A80u)   /* cdecl, no args, integer only (EAX / ECX / EDX) */
#define CM_GR __attribute__((target("general-regs-only")))

u32 cm_req, cm_on, cm_n_on, cm_n_off;      /* PC-visible: request, state, toggles applied */

/* #1329: validate pointer lies inside mapped 128 MB Xbox RAM (low 0x00010000..0x07FFFC00 or KSEG 0x80010000..0x87FFFC00) */
static CM_GR u32 cm_ram_ok(u32 p)
{
    u32 lo = p & 0x7FFFFFFFu;
    return ((p & 0x78000000u) == 0u) && lo >= 0x00010000u && lo < 0x07FFFC00u;
}

/* the unit of the first player that has one (0x1099A0 / 0x0A91F0 walk), or 0 */
static CM_GR u32 cm_unit(void)
{
    u32 pa, oa, pe, oe, k, h, p_hi, o_hi, idx, u;
    if (*(volatile const u16 *)STK_MAP_TYPE >= 2u) return 0;   /* skip boot / UI menu (#1329) */
    pa = *(volatile const u32 *)CM_PLAYERS; oa = *(volatile const u32 *)CM_OBJECTS;
    if (!cm_ram_ok(pa) || !cm_ram_ok(oa)) return 0;
    if (*(volatile const u32 *)(pa + 0x28u) != CM_DATA_SIG || *(volatile const u32 *)(oa + 0x28u) != CM_DATA_SIG) return 0;
    p_hi = *(volatile const u16 *)(pa + 0x2Eu); o_hi = *(volatile const u16 *)(oa + 0x2Eu);
    pe = *(volatile const u32 *)(pa + 0x34u); oe = *(volatile const u32 *)(oa + 0x34u);
    if (!p_hi || !o_hi || !cm_ram_ok(pe) || !cm_ram_ok(oe)) return 0;
    if (p_hi > 4u) p_hi = 4u;
    for (k = 0; k < p_hi; k++) {
        if (!*(volatile const u16 *)(pe + k * 0xD4u)) continue;
        h = *(volatile const u32 *)(pe + k * 0xD4u + 0x34u);
        if (h == 0xFFFFFFFFu) continue;
        idx = h & 0xFFFFu;
        if (idx >= o_hi) continue;
        if (*(volatile const u16 *)(oe + idx * 12u) != (u16)(h >> 16)) continue;
        u = *(volatile const u32 *)(oe + idx * 12u + 8u);
        return cm_ram_ok(u) ? u : 0u;
    }
    return 0;
}

/* present_hook, after D3D Present (pushad context, cld): apply a pending toggle, refresh cm_on */
CM_GR void cm_frame(void)
{
    static u32 hold;                       /* Presents left in which a request is dropped (one press is seen on up to 2 Presents) */
    u32 u = cm_unit();
    if (hold) { hold--; cm_req = 0; }
    else if (cm_req) {
        cm_req = 0; hold = 10u;
        if (u && cm_on) {
            *(volatile u32 *)(u + CM_UNIT_FLAGS) &= ~0x30u; *(volatile u32 *)(u + CM_UNIT_AMT) = 0; cm_n_off++;
        } else if (u) { CM_CHEAT(); cm_n_on++; }
    }
    cm_on = u && (*(volatile const u32 *)(u + CM_UNIT_FLAGS) & 0x10u) && (s32)*(volatile const u32 *)(u + CM_UNIT_AMT) > 0;
}
