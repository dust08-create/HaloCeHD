/* shot_cap.c - screenshots, custom key capture, and Present-tick debug/ini dispatch
 * (filesystem module; #included by occ.c before ini_cfg.c and pf_ov.c).
 * Replaces src/asm/60_debug_tools.asm (#55 Wave 4).
 *
 * Pure integer C (no-sse,no-mmx, -Os): safe to invoke from stock hooks and Present without
 * occ_xsave (only occ_dump_prep is bracketed with gw_xsave/gw_xrest because it copies float
 * camera fields). Zero static stage buffers; zero dev/playtest code in release builds. */
#ifdef H7_SHOT_CAP_HOSTTEST
#include <stdint.h>
typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef int32_t s32;
#else
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")
#endif

#define SC_BTN_BLACK    0x0010u
#define SC_BTN_WHITE    0x0020u
#define SC_BTN_BACK     0x2000u
#define SC_BTN_L3       0x4000u
#define SC_BTN_R3       0x8000u

static const u32 shot_presets[3] = {
    SC_BTN_BACK | SC_BTN_BLACK,
    SC_BTN_BACK,
    SC_BTN_L3 | SC_BTN_R3
};

static const char *const sc_btn_names[16] __attribute__((aligned(4))) = {
    "A", "B", "X", "Y", "BLACK", "WHITE", "LT", "RT",
    "UP", "DOWN", "LEFT", "RIGHT", "START", "BACK", "L3", "R3"
};

/* Pure helpers shared with hosttests (tools/hosttest/h55_wave4_test.go). */
static u32 pad_held_mask_from(const u8 *ticks16, u32 *fresh_out)
{
    u32 held = 0u, fresh = 0u, b;
    for (b = 0u; b < 16u; b++) {
        u32 t = ticks16[b];
        if (t) {
            held |= (1u << b);
            if (t == 1u) fresh |= (1u << b);
        }
    }
    if (fresh_out) *fresh_out = fresh;
    return held;
}

static u32 shot_combo_resolve(u32 opt, u16 custom_mask)
{
    if (opt < 3u) return shot_presets[opt];
    return custom_mask ? (u32)custom_mask : (SC_BTN_BACK | SC_BTN_BLACK);
}

static u32 sc_put_w(u16 *dst, u32 pos, u32 cap, const char *s)
{
    while (*s && pos + 1u < cap) dst[pos++] = (u16)(u8)*s++;
    dst[pos] = 0u;
    return pos;
}

static u32 shot_cap_build_text(u16 *dst, u32 cap, u16 mask)
{
    u32 pos = sc_put_w(dst, 0u, cap, "SCREENSHOT KEYS: ");
    u32 b, n = 0u;
    for (b = 0u; b < 16u; b++) {
        if (!((mask >> b) & 1u)) continue;
        if (n++) pos = sc_put_w(dst, pos, cap, "+");
        pos = sc_put_w(dst, pos, cap, sc_btn_names[b]);
    }
    return pos;
}

#ifndef H7_SHOT_CAP_HOSTTEST

#define SC_HALO_GAMEPADS    0x276A5Cu
#define SC_GAMEPAD_STRIDE   0x28u
#define SC_INPUT_UPDATE     0x0E3750u
#define SC_D3D_GETBACKBUF   0x181520u
#define SC_SHOT_OCC_ROOM    0x20000u

extern void gw_xsave(void);
extern void gw_xrest(void);
extern u32 g_cur_physH;
extern u8 pf_ov_lv;
void ini_save_c(void);
void stats_tick_c(void);

u32 g_shot_custom;
u32 g_shot_prev;
u32 g_cap_state;       /* 0 off, 1 wait release, 2 recording, 3 show result, 4 fail banner (2 s) */
u32 g_cap_mask;
u32 g_cap_frames;
u32 g_cap_timeout;
const u16 g_cap_text_wait[] __attribute__((aligned(2))) = u"RELEASE ALL BUTTONS...";
const u16 g_cap_text_rec[]  __attribute__((aligned(2))) = u"HOLD YOUR SCREENSHOT BUTTONS, THEN RELEASE";
u16 g_cap_text_done[80] __attribute__((aligned(2)));

u32 g_shot_next;
u32 g_shot_last;
u32 g_shot_ok;
static u32 g_shot_surf;
static u32 g_shot_alloc;
static u32 g_shot_w, g_shot_h, g_shot_pitch, g_shot_src;
static u32 g_shot_tpitch, g_shot_tva, g_shot_talloc;
static u32 g_shot_tsurf[6] __attribute__((aligned(4)));
static u32 g_ini_warned;

u32 pad_held_mask_c(u32 pad, u32 *fresh_out)
{
    const volatile u8 *p = (const volatile u8 *)(SC_HALO_GAMEPADS + pad * SC_GAMEPAD_STRIDE + 0x10u);
    u8 tmp[16];
    u32 i;
    for (i = 0u; i < 16u; i++) tmp[i] = p[i];
    return pad_held_mask_from(tmp, fresh_out);
}

static u32 shot_combo_mask_c(void)
{
    return shot_combo_resolve((u32)set_shot, (u16)g_shot_custom);
}

/* Called from mod_opts_save when settings are accepted: switching to CUSTOM starts key capture. */
void shot_opt_saved_c(void)
{
    u32 cur = (u32)set_shot;
    if (cur == g_shot_prev) return;
    g_shot_prev = cur;
    if (cur != 3u) return;
    g_cap_state = 1u;
    g_cap_mask = 0u;
    g_cap_frames = 0u;
    g_cap_timeout = 600u; /* ~20 s */
}

/* Hooked CALL input_update @0xBD746 (image.tsv OCC_input_update_hook). */
void input_update_hook(void)
{
    u32 held = 0u, pad;
    ((void (*)(void))SC_INPUT_UPDATE)();
    if (!g_cap_state) return;
    if (g_cap_state == 4u) {
        if (!--g_cap_timeout) g_cap_state = 0u;
        return;
    }
    for (pad = 0u; pad < 4u; pad++) held |= pad_held_mask_c(pad, 0);
    if (!--g_cap_timeout) {
        g_cap_state = 0u;
    } else if (g_cap_state == 1u) {
        if (!held) g_cap_state = 2u;
    } else if (g_cap_state == 2u) {
        if (held) {
            g_cap_mask |= held;
            g_cap_frames++;
        } else if (g_cap_frames >= 6u) {
            g_shot_custom = g_cap_mask & 0xFFFFu;
            g_ini_dirty = 1u;
            g_cap_state = 3u;
            g_cap_timeout = 90u;
            shot_cap_build_text(g_cap_text_done, 80u, (u16)g_shot_custom);
        }
    }
    {
        volatile u32 *gp = (volatile u32 *)SC_HALO_GAMEPADS;
        u32 i;
        for (i = 0u; i < 0x28u; i++) gp[i] = 0u;
    }
}

static void shot_fail_c(u32 reason)
{
    static const char *const reasons[4] __attribute__((aligned(4))) = {
        "DISK FULL", "FOLDER LIMIT", "CANNOT CREATE FILE", "WRITE ERROR"
    };
    u32 pos;
    if (g_cap_state) return;
    if (!reason || reason > 4u) reason = 3u;
    pos = sc_put_w(g_cap_text_done, 0u, 80u, "SCREENSHOT FAILED: ");
    sc_put_w(g_cap_text_done, pos, 80u, reasons[reason - 1u]);
    g_cap_state = 4u;
    g_cap_timeout = 60u;
}

void ini_fail_c(void)
{
    if (g_ini_warned) return;
    g_ini_warned = 1u;
    if (g_cap_state) return;
    sc_put_w(g_cap_text_done, 0u, 80u, "SETTINGS NOT SAVED");
    g_cap_state = 4u;
    g_cap_timeout = 60u;
}

static void shot_gpu_idle(void)
{
    u32 dev = GC_DEV;
    __asm__ __volatile__("call *%1" : "+c"(dev) : "r"(0x188180u) : "eax", "edx", "memory");
    while (((GC_D(0) ^ *(volatile const u32 *)(GC_D(0x2304u) + 0x44u)) & 0x0FFFFFFFu) != 0u) {
        ((void (*)(void))0x187F50u)();
    }
}

static void shot_gpu_copy_c(void)
{
    u32 pitch, alloc, va, i, sz;
    const volatile u32 *src;
    g_shot_talloc = 0u;
    pitch = ((g_shot_w << 2) + 63u) & ~63u;
    g_shot_tpitch = pitch;
    alloc = (pitch * g_shot_h + 0xFFFu) & ~0xFFFu;
    g_shot_talloc = alloc;
    va = fb_pool_alloc(alloc, 0u, FB_POOL_HIGH, FB_POOL_ALIGN, FB_POOL_PROT);
    if (!va) return;
    g_shot_tva = va;
    src = (const volatile u32 *)(uintptr_t)g_shot_surf;
    for (i = 0u; i < 6u; i++) g_shot_tsurf[i] = src[i];
    g_shot_tsurf[1] = va & 0x0FFFFFFFu;
    sz = (((pitch >> 6) - 1u) << 24) | ((g_shot_h - 1u) << 12) | (g_shot_w - 1u);
    g_shot_tsurf[4] = sz;
    g_shot_tsurf[2] = 0u;
    g_shot_tsurf[5] = 0u;
    g_shot_tsurf[0] = (g_shot_tsurf[0] & 0xFFFF0000u) | 0x100u;

    gown_begin(GOR_SHOT);
    gpu_vs_keep(&g_vsk);
    RS_STATE_SAVE(g_resolve_state);
    RS_AACOPY_SETUP(g_resolve_state, g_shot_tsurf, g_shot_surf, 2u);
    {
        u32 push = RS_STARTPUSH(GC_DEV);
        GC_D(0) = RS_AA_QUAD(push, 1u, 1u, 0);
    }
    RS_STATE_RESTORE(g_resolve_state);
    gpu_vs_fix(&g_vsk);
    gown_end(GOR_SHOT, GO_COPY | GO_KEEPRT);
    shot_gpu_idle();
}

static void occ_dump_write_c(void)
{
    char path[36];
    void *h;
    u32 n, ok;
    if (!occ_rec_on || !occ_zb) return;
    gw_xsave();
    occ_dump_prep();
    gw_xrest();
    n = g_shot_last;
    {
        static const char pfx[] = "\\??\\D:\\screenshots\\occ";
        u32 k = str_cat(path, 0u, pfx);
        path[k++] = (char)('0' + (n / 1000u) % 10u);
        path[k++] = (char)('0' + (n / 100u) % 10u);
        path[k++] = (char)('0' + (n / 10u) % 10u);
        path[k++] = (char)('0' + n % 10u);
        k = str_cat(path, k, ".bin");
        if (fx_open(path, k, &h, 0x40110000u, 2u /* FILE_CREATE */, 0x60u, 0x80u) < 0) return;
    }
    ok = fx_io(h, 1u, &occ_dumphdr, 200u, 0);
    if (ok) ok = fx_io(h, 1u, occ_zb, (u32)(OW * OH * 2), 0);
    if (ok && occ_rec_n && occ_rec) ok = fx_io(h, 1u, occ_rec, occ_rec_n * 24u, 0);
    if (!ok) {
        fx_unlink(h);
        fx_close(h);
        return;
    }
    fx_close(h);
    ss_occ_note(1u);
}

/* Capture front buffer -> 512 B aligned FATX DMA BMP. When pt_path != NULL (playtest bug
 * snapshot), writes straight to pt_path and stores bytes written in *pt_wr_out. Returns g_shot_ok. */
u32 take_screenshot_to_c(const char *pt_path, u32 *pt_wr_out)
{
    const volatile u32 *surf;
    u32 sz, w, h, pitch, data, bytes;
    void *fh = 0;

    g_shot_surf = 0u;
    g_shot_tva = 0u;
    g_shot_alloc = 0u;
    g_shot_ok = 0u;
    shot_gpu_idle();
    ((void (GC_STD *)(s32, u32, u32 *))SC_D3D_GETBACKBUF)(-1, 0u, &g_shot_surf);
    if (!g_shot_surf) goto done;
    surf = (const volatile u32 *)(uintptr_t)g_shot_surf;
    sz = surf[4];
    if (sz) {
        w = (sz & 0xFFFu) + 1u;
        h = ((sz >> 12) & 0xFFFu) + 1u;
        if (h > g_cur_physH) h = g_cur_physH;
        pitch = ((sz >> 24) + 1u) << 6;
    } else {
        w = (u32)g_res_physW;
        pitch = w << 2;
        h = (u32)g_res_physH;
    }
    g_shot_w = w;
    g_shot_h = h;
    g_shot_pitch = pitch;

    if ((w << 2) <= pitch && pitch && h <= (0x08000000u / pitch)) {
        bytes = pitch * h;
        data = surf[1] & 0x7FFFFFFFu;
        if (bytes <= 0x08000000u && data <= 0x08000000u - bytes) {
            g_shot_src = data | 0x80000000u;
            g_shot_alloc = bytes;
            g_shot_ok = 1u;
            shot_gpu_copy_c();
            if (g_shot_tva) {
                g_shot_src = g_shot_tva;
                g_shot_pitch = g_shot_tpitch;
                g_shot_alloc = g_shot_talloc;
                g_shot_ok = 2u;
            }
            if ((w << 2) != g_shot_pitch) g_shot_ok = 0u;
        }
    }
    if (!g_shot_ok) goto done;

    if (pt_path) {
#ifdef PLAYTEST
        if (fx_open(pt_path, fx_len(pt_path), &fh, 0x40100000u, 5u /* FILE_OVERWRITE_IF */, 0x68u, 0x80u) >= 0) {
            u32 ok = ss_shot_write_bmp(fh, g_shot_src, g_shot_w, g_shot_h, g_shot_alloc);
            if (ok && pt_wr_out) *pt_wr_out = ss_shot_eof;
            fx_close(fh);
        }
#else
        (void)pt_wr_out;
#endif
        goto done;
    }

    {
        u32 need = ((g_shot_w * g_shot_h) << 2) + 512u + SC_SHOT_OCC_ROOM;
        u32 ok, res;
        fh = ss_shot_begin(0, need);
        g_shot_next = ss_next0;
        if (!fh) {
            shot_fail_c(ss_err);
            goto done;
        }
        ok = ss_shot_write_bmp(fh, g_shot_src, g_shot_w, g_shot_h, g_shot_alloc);
        res = ss_shot_end(fh, ok ? 0u : 1u);
        if (!res) {
            shot_fail_c(ss_err);
            goto done;
        }
        g_shot_last = res - 1u;
        g_shot_next = res < 10000u ? res : 0u;
        occ_dump_write_c();
    }

done:
    if (g_shot_tva) fb_pool_free(g_shot_tva);
    if (g_shot_surf) GC_RELEASE(g_shot_surf);
    return g_shot_ok;
}

void take_screenshot_c(void)
{
    (void)take_screenshot_to_c(0, 0);
}

/* Screenshot-combo poll inside Present tick.
 * Returns: 0 = done (or release screenshot already taken), 1 = call dyn_test_shot, 2 = call pt_snapshot. */
u32 dbg_present_tick_c(void)
{
    u32 mask, pad;
    if (g_cap_state) return 0u;
    mask = shot_combo_mask_c();
    if (!mask) return 0u;
    for (pad = 0u; pad < 4u; pad++) {
        u32 fresh = 0u, held = pad_held_mask_c(pad, &fresh);
        if ((held & mask) == mask && (fresh & mask)) {
            if (g_dyn_test && g_res_cur == 6u) {
                return g_dyn_tcount ? 0u : 1u;
            }
#ifdef PLAYTEST
            return 2u;
#else
            take_screenshot_c();
            return 0u;
#endif
        }
    }
    return 0u;
}

/* Present-tick tail: deferred INI save and 1 Hz stats overlay tick. */
void dbg_present_tail_c(void)
{
    if (g_ini_dirty) {
        g_ini_dirty = 0u;
        ini_save_c();
    }
    if (pf_ov_lv | set_pstats) stats_tick_c();
}

#pragma GCC pop_options
#endif /* !H7_SHOT_CAP_HOSTTEST */
