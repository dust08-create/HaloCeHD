/* clear_hotkey.c - pure freestanding C migration of src/asm/41_clear.asm logic.
 * Integer-only (no SSE/MMX, no libgcc 64-bit div). Called from minimal ABI trampolines in 41_clear.asm.
 * Target integration: #include from src/occ.c (or merge into src/gpu_own.c). */
extern unsigned int g_clr_n, g_clr_skip, g_ini_dirty;
extern unsigned char g_wb_flag;
extern unsigned int gown_clr_hook(unsigned int clear_color);
#ifdef TELEM
extern unsigned int cm_req;
#endif

#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")

unsigned int clr_hook_c(unsigned int clear_color)
{
    unsigned int r;
    g_clr_n++;
    if (!g_wb_flag) return 0xF3u;
    g_wb_flag = 0u;
    r = gown_clr_hook(clear_color);
    if (r == 0x03u) g_clr_skip++;
    return r;
}

/* Return: 0 = no combo (continue pad loop), 1 = handled (exit), 2 = cycle stats overlay + exit. */
unsigned int popts_hotkey_pad(unsigned int held, unsigned int fresh, unsigned char **ab_slots)
{
    if ((held & 0x2800u) == 0x2800u && (fresh & 0x2800u)) {
        unsigned char *p = ab_slots[0];
        if (p) { *p ^= 1u; g_ini_dirty = 1u; }
        return 1u;
    }
    if ((held & 0x2400u) == 0x2400u && (fresh & 0x2400u)) {
        unsigned char *p = ab_slots[2];
        if (p) { *p ^= 1u; g_ini_dirty = 1u; }
        return 1u;
    }
    if ((held & 0x2200u) == 0x2200u && (fresh & 0x2200u)) {
        return 2u;
    }
#ifdef TELEM
    if ((held & 0x6000u) == 0x6000u && (fresh & 0x4000u)) {
        cm_req = 1u;
        return 1u;
    }
#endif
    return 0u;
}

#pragma GCC pop_options
