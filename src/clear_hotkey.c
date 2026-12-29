/* clear_hotkey.c - pure freestanding C migration of src/asm/41_clear.asm logic.
 * Integer-only (no SSE/MMX, no libgcc 64-bit div). Called from minimal ABI trampolines in 41_clear.asm.
 * Target integration: #include from src/occ.c (or merge into src/gpu_own.c). */
extern unsigned int g_clr_n, g_clr_skip, g_ini_dirty;
extern unsigned char g_wb_flag;
extern unsigned int gown_clr_hook(unsigned int clear_color);
#ifdef TELEM
extern unsigned int cm_req;
#endif
#if defined(PLAYTEST) && !defined(OWNERTEST)
extern unsigned char g_late_sky;
extern unsigned char g_gov_en;
extern unsigned int  tb_on;
unsigned short ab_osd_text[80];
unsigned int   ab_osd_timer;
unsigned char  ab_pt_idx;

typedef struct {
    const char *label;
    unsigned char late_sky;
    unsigned char gov_en;
    unsigned char tb;
} ab_pt_preset_t;

static const ab_pt_preset_t ab_pt_presets[] = {
    { "1/4 DEFAULT (LATE SKY + TRIPLE BUF)", 1u, 1u, 1u },
    { "2/4 LATE SKY OFF (STOCK SKY)",        0u, 1u, 1u },
    { "3/4 TRIPLE BUFFER OFF (DOUBLE BUF)",  1u, 1u, 0u },
    { "4/4 GOVERNOR OFF",                    1u, 0u, 1u },
};
#define AB_PT_COUNT ((unsigned int)(sizeof(ab_pt_presets) / sizeof(ab_pt_presets[0])))
#endif

#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")

#if defined(PLAYTEST) && !defined(OWNERTEST)
const char *ab_pt_cur_label(void)
{
    unsigned int idx = ab_pt_idx < AB_PT_COUNT ? (unsigned int)ab_pt_idx : 0u;
    return ab_pt_presets[idx].label;
}

static void ab_osd_set(const char *s)
{
    static const char pfx[] = "BACK+L/R ";
    unsigned int i = 0u, j = 0u;
    while (pfx[j] && i < 79u) ab_osd_text[i++] = (unsigned short)(unsigned char)pfx[j++];
    j = 0u;
    while (s[j] && i < 79u) ab_osd_text[i++] = (unsigned short)(unsigned char)s[j++];
    ab_osd_text[i] = 0u;
}

static void ab_pt_step(int delta)
{
    unsigned int n = AB_PT_COUNT;
    unsigned int idx = ((unsigned int)ab_pt_idx + (delta > 0 ? 1u : (n - 1u))) % n;
    ab_pt_idx  = (unsigned char)idx;
    g_late_sky = ab_pt_presets[idx].late_sky;
    g_gov_en   = ab_pt_presets[idx].gov_en;
    tb_on      = (unsigned int)ab_pt_presets[idx].tb;
    ab_osd_set(ab_pt_presets[idx].label);
    ab_osd_timer = (idx == 0u) ? 180u : 0xFFFFFFFFu;
}

void ab_osd_tick(void)
{
    if (ab_osd_timer && ab_osd_timer != 0xFFFFFFFFu) {
        ab_osd_timer--;
        if (!ab_osd_timer) ab_osd_text[0] = 0u;
    }
}
#endif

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
#if defined(PLAYTEST) && !defined(OWNERTEST)
        (void)ab_slots;
        ab_pt_step(1);
#else
        unsigned char *p = ab_slots[0];
        if (p) { *p ^= 1u; g_ini_dirty = 1u; }
#endif
        return 1u;
    }
    if ((held & 0x2400u) == 0x2400u && (fresh & 0x2400u)) {
#if defined(PLAYTEST) && !defined(OWNERTEST)
        (void)ab_slots;
        ab_pt_step(-1);
#else
        unsigned char *p = ab_slots[2];
        if (p) { *p ^= 1u; g_ini_dirty = 1u; }
#endif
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

extern unsigned int g_cap_state;
extern unsigned int pad_held_mask_c(unsigned int pad, unsigned int *fresh_out);
extern void gov_glue_stats_tier(void);
extern void occ_on_tick(void);
extern void pf_ov_cycle(void);

void popts_hotkey_c(unsigned char **ab_slots)
{
    unsigned int pad;
    gov_glue_stats_tier();
    occ_on_tick();
#if defined(PLAYTEST) && !defined(OWNERTEST)
    ab_osd_tick();
#endif
    if (g_cap_state) return;
    for (pad = 0u; pad < 4u; pad++) {
        unsigned int fresh = 0u, held = pad_held_mask_c(pad, &fresh);
        unsigned int r = popts_hotkey_pad(held, fresh, ab_slots);
        if (r == 2u) {
            pf_ov_cycle();
            gov_glue_stats_tier();
            return;
        }
        if (r) return;
    }
}

#pragma GCC pop_options
