/* clear_hotkey.c - pure freestanding C replacement of retired src/asm/41_clear.asm (#55 Wave 1).
 * Integer-only (general-regs-only: no SSE/MMX/x87, no libgcc 64-bit div).
 * Owns clr_hook (0x07E9AB), popts_hotkey, g_cap_blk[4] (g_cap_state/mask/frames/timeout),
 * g_shot_prev, and shot_opt_saved_c. Included from src/occ.c after src/gpu_own.c. */
extern unsigned int g_clr_n, g_clr_skip, g_ini_dirty;
extern unsigned char g_wb_flag;
extern unsigned char set_shot;
extern void *ab_slots[4];
extern unsigned int gown_clr_hook(unsigned int clear_color);
extern void gov_glue_stats_tier(void);
extern void occ_on_tick(void);
extern void pf_ov_cycle(void);
extern int __attribute__((fastcall)) occ_call_xsave(void *fn);
#ifdef TELEM
extern unsigned int cm_req;
#endif
unsigned int g_cap_blk[4];   /* contiguous: [0] g_cap_state, [1] g_cap_mask, [2] g_cap_frames, [3] g_cap_timeout */
unsigned char g_shot_prev;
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
#pragma GCC target("general-regs-only")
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

static void ab_osd_tick(void)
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
/* CH_LOGIC_BEGIN (tools/hosttest/h55_wave1_test.go compiles this block as is) */
static unsigned int popts_hotkey_pad(unsigned int held, unsigned int fresh, unsigned char **ab_slots)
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
/* CH_LOGIC_END */

/* 0x07E9AB custom ABI: DI = RT case, caller [esp+0x3C] = clear color -> EAX = 0xF3 / 0x03.
 * Preserves ECX, EDX, callee-saved GPRs, and XMM/MMX/x87 (clr_hook_c is general-regs-only).
 * Module-scope asm emits exact PIII instructions without --cov-branch instrumentation. */
__asm__(".text\n"
        ".globl clr_hook\n"
        ".type clr_hook, @function\n"
        "clr_hook:\n"
        "    movl  $0xF3, %eax\n"
        "    testw %di, %di\n"
        "    jnz   1f\n"
        "    pushl %ecx\n"
        "    pushl %edx\n"
        "    pushl 0x48(%esp)\n"
        "    call  clr_hook_c\n"
        "    addl  $4, %esp\n"
        "    popl  %edx\n"
        "    popl  %ecx\n"
        "1:  ret\n"
        ".size clr_hook, .-clr_hook\n");

/* Read Halo's per-pad held-ticks array (0x276A5C + pad*0x28 + 0x10, 16 buttons: 8 analog + 8 digital). */
/* CH_PAD_BEGIN (tools/hosttest/h55_wave1_test.go compiles this block as is) */
static void pad_held_mask_buf(const volatile unsigned char *b, unsigned int *held_out, unsigned int *fresh_out)
{
    unsigned int held = 0u, fresh = 0u, bit = 1u, i;
    for (i = 0u; i < 16u; i++, bit += bit) {
        unsigned char t = b[i];
        if (t) {
            held |= bit;
            if (t == 1u) fresh |= bit;
        }
    }
    *held_out = held;
    *fresh_out = fresh;
}
/* CH_PAD_END */

/* Per-frame hotkey & PERF OPTS tick (called from dbg_present_tick under pushad). */
void popts_hotkey(void)
{
    unsigned int pad;
    gov_glue_stats_tier();
    occ_on_tick();
#if defined(PLAYTEST) && !defined(OWNERTEST)
    ab_osd_tick();
#endif
    if (g_cap_blk[0]) return;
    for (pad = 0u; pad < 4u; pad++) {
        unsigned int held, fresh, r;
        pad_held_mask_buf((const volatile unsigned char *)(0x276A5Cu + pad * 0x28u + 0x10u), &held, &fresh);
        r = popts_hotkey_pad(held, fresh, (unsigned char **)ab_slots);
        if (r == 2u) {
            occ_call_xsave((void *)pf_ov_cycle);
            gov_glue_stats_tier();
            return;
        }
        if (r != 0u) return;
    }
}

/* Called from mod_opts_save: switching SCREENSHOT KEYS to CUSTOM (3) starts button capture. */
/* CH_SHOT_BEGIN (tools/hosttest/h55_wave1_test.go compiles this block as is) */
void shot_opt_saved_c(void)
{
    unsigned char cur = set_shot;
    if (cur == g_shot_prev) return;
    g_shot_prev = cur;
    if (cur != 3u) return;
    g_cap_blk[0] = 1u;   /* wait for all buttons released */
    g_cap_blk[1] = 0u;   /* mask */
    g_cap_blk[2] = 0u;   /* frames */
    g_cap_blk[3] = 600u; /* timeout (~20 s) */
}
/* CH_SHOT_END */

#pragma GCC pop_options
