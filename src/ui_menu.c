/* ui_menu.c - the ui module's MOD OPTIONS menu events (#413, slice U3 of #55; #included by occ.c after ui_inject.c).
 * Ported from 20_menu.asm: mod_opts_init (event slot 3), mod_opts_save (slot 4), gdi2_dispatch (game-data-input slot 2: the profile edit list's
 * description remap or the mod pages' help line), the AA skip (aa_menu_skip + aa_ok of 30_res_modes.asm), page_of_menu and row_spinner.
 * Every function does what the asm did (the emulator identity run drives all three on synthetic widgets and compares).
 *
 * Calling conventions (D-arch-121):
 *   ui_opts_init   the engine's EVT table entry itself (patch table 11): fn(ECX = menu widget instance, 1 stack arg) -> AL, ret 4. A GC_FAST
 *                  function: ECX = w, EDX = a dummy the engine leaves there (kept so the stack argument lands where the callee pops it), the
 *                  stack argument is popped by the callee (ret 4). Returns 1.
 *   ui_opts_save   GC_FAST, ECX = w, no stack argument; called from the asm stub mod_opts_save, which owns the engine contract (ret 4, AL = 1)
 *                  and the three asm calls the save ends with (res_request_for_map, g_ini_dirty, shot_opt_saved). Returns 1 when the page was
 *                  found (the settings were written: the stub applies them), else 0.
 *   ui_gdi2        stdcall (w, res_modes, ms_ss): the asm stub gdi2_dispatch pushes ms_ss (30_res_modes.asm), res_modes and ECX; the engine's
 *                  gdi fn contract is fn(ECX = widget), ret. res_modes (RM_SIZE 40 B rows of 10 dwords: +4 physH, +16 effective mode, +28 IR)
 *                  and ms_ss (supersample AA types, by ini value) stay asm data of 30_res_modes.asm until that file moves.
 * Registers: C keeps ebx / esi / edi / ebp; the asm kept the same and cleared only eax / ecx / edx (the engine treats those as scratch).
 * Widget instance (retail NTSC 1.0, see 20_menu.asm): +0 definition tag id, +0x0E type (2 = spinner), +0x2C next sibling, +0x34 first child,
 * +0x38 focused child, +0x3C spinner index (word), +0x40 string index (word), +0x48 ext-desc widget, +0x50 bitmap index (word).
 * Work: a button press / a menu frame, a handful of loads; Integer-only (no SSE / MMX). SIMD: rejected (not hot: loops over at most 6 rows /
 * 10 AA entries per focus frame). Uses W32 / W16 of ui_inject.c. */
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")

#include "sv_ui.h"
#include "res_modes.h"
void sv_ui_snap(struct sv_ui_info *out);
void sv_ui_scan_req(void);
void sv_ui_import_req(u32 di);
void sv_ui_clear_fail(void);
u32 sv_ui_busy(void);
void sv_relaunch_self(void);

#define UI_RES_MODES    5u              /* RES_MODE_COUNT (30_res_modes.asm, checked by a nasm %error there) */
#define UI_AA_N         10u             /* MS_IDX_COUNT (30_res_modes.asm): the AA entries */
#define UI_AA_SEAM      9u              /* SEAM_IDX: post-AA GEAA, valid in every mode */
#define UI_AA_ROWS      3u              /* the three ANTI-ALIASING rows (MENU / SP / MP) */
#define UI_RM_H         1u              /* res_modes dword: physical height */
#define UI_RM_EFF       4u              /* effective mode */
#define UI_RM_IR        7u              /* IR (hybrid / dynamic upscale) */
#define UI_RM_STRIDE    10u             /* dwords per row (RM_SIZE 40) */
_Static_assert(UI_RES_MODES == 5 && RES_BOOT_MODE == 3, "RES_MODE_COUNT / RES_BOOT_MODE (30_res_modes.asm)");

/* page 0 (the root) has link rows only, so the focused row of the root page never names a setting: the live apply the asm ran there
 * (root_live_apply) never ran and is gone. Anything but links in the root page's rows must bring it back. */
_Static_assert(UI_ROOT_ALL_LINKS, "root page rows are all links: root_live_apply (deleted, #413) would be needed");

/* per AA row: the RESOLUTION, MSAA and FPS settings of that map type (MENU / SP / MP) */
static u8 *const aa_row_res[UI_AA_ROWS]  = { &set_res_menu, &set_res_sp, &set_res_mp };
static u8 *const aa_row_msaa[UI_AA_ROWS] = { &set_msaa_menu, &set_msaa_sp, &set_msaa_mp };
static u8 *const aa_row_fps[UI_AA_ROWS]  = { &set_fps_menu, &set_fps_sp, &set_fps_mp };
_Static_assert(O_FPS_SP == O_FPS_MENU + 1 && O_FPS_MP == O_FPS_MENU + 2, "O_FPS_* order");

/* #1350/#1381/#1189: clamp mode-locked dependent options whenever resolution changes or a page opens/saves.
 * At 1080i / 1080i field (list_res >= 2): MSAA forces OFF (0) unless GEAA (9);
 * at 1080i field (list_res == 3): FPS forces 60 (1), locking out 30 FPS. */
static void ui_clamp_res_deps(void)
{
    u32 i;
    for (i = 0; i < UI_AA_ROWS; i++) {
        if (*aa_row_res[i] >= 2u) {
            if (*aa_row_msaa[i] != 0u && *aa_row_msaa[i] != UI_AA_SEAM) *aa_row_msaa[i] = 0u;
            if (*aa_row_res[i] == 3u) *aa_row_fps[i] = 1u;
        }
    }
}
/* per AA row: the value last seen, 0xFF = not focused yet (reset by ui_opts_init) */
u8 aa_prev[4] UI_A4 = { 0xFF, 0xFF, 0xFF, 0xFF };

/* the page whose menu widget this is (-1 = none): the menu tag ids the injection recorded */
static s32 ui_page_of(u32 w)
{
    u32 tag = W32(w, 0), p;
    for (p = 0; p < UI_PAGE_COUNT; p++)
        if (g_page_menu_tag[p] == tag) return (s32)p;
    return -1;
}

/* the spinner child of a row (0 = none) */
static u32 ui_row_spinner(u32 row)
{
    u32 c = W32(row, 0x34);
    while (c && W16(c, 0x0E) != 2) c = W32(c, 0x2C);
    return c;
}

/* the page walk both event fns share: init (save = 0) writes each spinner from its setting, save (save = 1) reads them back.
 * Returns the save result (1 = page found and read, 0 = the SAVE IMPORT row, which never saves); init ignores it. */
static __attribute__((noinline)) u32 ui_opts_walk(u32 w, s32 pg, u32 save)
{
    const struct ui_page *p = &mod_pages[pg];
    u32 row = W32(w, 0x34), b;
    for (b = 0; row && b < p->rows_n; b++, row = W32(row, 0x2C)) {
        u32 r = p->row[b], sp, v;
        const struct ui_opt *o;
        if (r & 0xC000u) continue;
        sp = ui_row_spinner(row);
        if (!sp) continue;
        o = &mod_options[r];
        if (!save) {
            if (r == O_SVIMP_DRV) v = g_sv_ui ? g_sv_ui->drv : 0u;
            else v = r == O_DISK ? ud_row_init() : *o->set;      /* DISK SPEED shows the mode IN USE (a fresh IDENTIFY), not the saved choice (#786) */
            if (o->list == UI_AA_LIST && v < UI_AA_N) v = aa_i2p[v];
            W16(sp, 0x3C) = (u16)v;
            continue;
        }
        v = W16(sp, 0x3C);
        if (v >= mod_lists[o->list][0]) v = 0;  /* clamp to the list count */
        if (r == O_SVIMP_DRV) {
            if (g_sv_ui) { g_sv_ui->drv = (u8)v; g_sv_ui->touched = 1u; }
            return 0;
        }
        if (r == O_DISK) { ud_commit(v); continue; }   /* DISK SPEED: applied and tested by diskmode.c, which sets set_disk itself (#786) */
        if (o->list == UI_AA_LIST) v = aa_p2i[v];   /* AA rows: display position -> ini value */
        *o->set = (u8)v;
    }
    return 1;
}

/* event fn 3: the spinners show the settings (AA rows: the display position of the ini value; out of range stays as is, the skip and the save clamp it) */
u32 GC_FAST ui_opts_init(u32 w, u32 dummy_edx, u32 arg)
{
    s32 pg;
    (void)dummy_edx; (void)arg;
    W32(aa_prev, 0) = 0xFFFFFFFFu;                  /* AA rows: first focus applies res_compute's clamp, not a direction */
    pg = ui_page_of(w);
    if (pg >= 0) {
        ui_clamp_res_deps();
        if (pg == 5) {
            struct sv_ui_info info;
            sv_ui_scan_req();
            sv_ui_snap(&info);
            if (g_sv_ui) {
                g_sv_ui->prev = 0xFFu;
                g_sv_ui->last_key = 0xFFFFFFFFu;
                if (info.scan_state == SVS_S_DONE && (!g_sv_ui->touched || g_sv_ui->drv >= SVS_NPART || !info.avail[g_sv_ui->drv]))
                    g_sv_ui->drv = (u8)sv_ui_def_drv(info.avail, info.letter, SVS_NPART);
            }
        }
        ui_opts_walk(w, pg, 0);
    }
    return 1;
}

/* #55 Wave 5: retired src/asm/20_menu.asm. ui_map_load_hook, ui_opts_save, and ui_gdi2
 * are now direct static XBE replacements in src/recipe/image.tsv (zero ASM trampolines). */
u32 g_st_font_map;                      /* cached tag-array pointer for 61_stats.asm font resolution; zeroed on map load */
u32 g_shot_prev;                        /* previous set_shot value (CUSTOM capture trigger; 60_debug_tools.asm reads/writes) */
u32 g_cap_state;                        /* 0 off, 1 wait release, 2 recording, 3 show result, 4 screenshot-failed line */
u32 g_cap_mask;
u32 g_cap_frames;
u32 g_cap_timeout;

static void shot_opt_saved_c(void)
{
    u32 v = set_shot;
    if (v == g_shot_prev) return;
    g_shot_prev = v;
    if (v != 3u) return;
    g_cap_state   = 1u;
    g_cap_mask    = 0u;
    g_cap_frames  = 0u;
    g_cap_timeout = 600u;
}

/* Direct static XBE replacement for CALL map_load (0x353B0) @0x58DD4 (stdcall 1 arg -> EAX scenario tag id).
 * Preserves ALL 8 GPRs, EFLAGS, DF, and Halo's original stack frame around pre/post helpers, invoking
 * stock 0x353B0 directly on Halo's original argument slot (identical ABI to retired 20_menu.asm). */
u32 ui_map_load_ret;

static __attribute__((used, noinline)) void ui_map_load_pre(void)
{
    pbc_mapgen++;
    if (*(volatile const u8 *)0x2DE9C0u) res_gpu_idle_direct();
    pp_ip_map_teardown();
    mem_map_end();
    mem_tag_tail_evacuate();
}

static __attribute__((used, noinline)) void ui_map_load_post(void)
{
    pbc_mapgen++;
    g_st_font_map = 0u;
    if (*(volatile const u8 *)0x2DE9C0u) mem_tag_tail_register();
    ui_inject();
    rm_request_for_map_c();
}

__asm__(".text\n"
        ".globl ui_map_load_hook\n"
        "ui_map_load_hook:\n"
        "    popl ui_map_load_ret\n"
        "    pushfl\n"
        "    pushal\n"
        "    cld\n"
        "    call ui_map_load_pre\n"
        "    popal\n"
        "    popfl\n"
        "    call 0x000353B0\n"
        "    pushfl\n"
        "    pushal\n"
        "    cld\n"
        "    call ui_map_load_post\n"
        "    popal\n"
        "    popfl\n"
        "    jmp  *ui_map_load_ret\n");

/* event fn 4 (A = accept + back; direct engine EVT table entry at 0x209040, ret 4, AL = 1):
 * read this page's spinners back into the settings, apply resolution, mark ini dirty, and arm CUSTOM capture. */
u32 GC_FAST ui_opts_save(u32 w, u32 dummy_edx, u32 arg)
{
    s32 pg = ui_page_of(w);
    (void)dummy_edx; (void)arg;
    if (pg == 6) {                                   /* CONFIRM IMPORT page: Row 0 = CONFIRM IMPORT, Row 1 = CANCEL */
        u32 foc = W32(w, 0x38);
        if (foc && foc == W32(w, 0x34) && g_sv_ui && g_sv_ui->drv < SVS_NPART) sv_ui_import_req(g_sv_ui->drv);
        return 1u;
    }
    if (pg >= 0) {
        u32 ok = ui_opts_walk(w, pg, 1);
        if (ok) {
            ui_clamp_res_deps();
            if (pg == 7) kern_thermal_apply();
            rm_request_for_map_c();
            g_ini_dirty = 1u;
            shot_opt_saved_c();
        }
    }
    return 1u;
}

/* does res_compute keep this AA type (an ini value) in the effective mode eff? 1080-class physical height has no D3D AA (SEAM is valid there);
 * supersample types only in the direct (non-IR) modes (was aa_ok, 30_res_modes.asm) */
static u32 ui_aa_ok(u32 ini, u32 eff, const u32 *rm, const u8 *ss)
{
    if (ini == 0) return 1;                         /* (callers pass aa_p2i[position < UI_AA_N]: ini is always < UI_AA_N) */
    if (ini == UI_AA_SEAM) return 1;                /* every mode, 1080I included */
    if (rm[eff * UI_RM_STRIDE + UI_RM_H] >= 1080 || eff == 7u) return 0;
    if (ss[ini] == 0) return 1;
    return rm[eff * UI_RM_STRIDE + UI_RM_IR] == 0;
}

/* The AA skip. Spinner values are display positions (aa_p2i -> ini value). If the focused row is one of the three ANTI-ALIASING rows and the
 * spinner shows an AA type that res_compute would clamp in that row's resolution mode, move on to the next valid entry in the direction the
 * player was turning (wraps; entry 0 OFF is always valid). Runs every frame the row is focused, so the native spinner never rests on an
 * unusable entry. Called with the row's option index r (not a link). */
static __attribute__((noinline)) void ui_aa_skip(u32 r, u32 sp, const u32 *rm, const u8 *ss)
{
    u32 a = r - O_MSAA_MENU, res, eff, cur, prev, n;
    s32 dir;
    static const u8 ui_res_l2m[4] = { 2u, 3u, 4u, 7u };
    if (a >= UI_AA_ROWS) return;                    /* (a row below the first AA row wraps to a huge number) */
    res = ui_res_l2m[*aa_row_res[a] & 3u];          /* list_res 0..3 -> res_modes 2,3,4,7 (1080I FIELD) */
    eff = rm[res * UI_RM_STRIDE + UI_RM_EFF];
    cur = W16(sp, 0x3C);                            /* value now */
    if (cur >= UI_AA_N) return;
    prev = aa_prev[a];                              /* value last frame (0xFF = first focus since the page opened) */
    if (prev == 0xFFu) {                            /* first focus, nobody turned it yet: an invalid stored value goes to res_compute's own */
        if (!ui_aa_ok(aa_p2i[cur], eff, rm, ss)) {  /* clamp target, so what is shown, saved and played agree */
            if (rm[eff * UI_RM_STRIDE + UI_RM_H] >= 1080 || eff == 7u) cur = 0;   /* 1080-class: no AA (OFF, position 0) */
            else cur = aa_i2p[1];                   /* supersample in an IR mode: res_compute plays 2X multisample */
        }
    } else {
        dir = 1;                                    /* +1 unless the player turned down */
        if (cur > prev) { if (prev == 0 && cur == UI_AA_N - 1) dir = -1; }   /* up - but last entry after 0 is a wrap backward */
        else if (cur < prev) { if (cur != 0 || prev != UI_AA_N - 1) dir = -1; }   /* down - but 0 after the last entry is a wrap forward */
        for (n = UI_AA_N; n; n--) {                 /* at most one lap (entry 0 is always valid) */
            if (ui_aa_ok(aa_p2i[cur], eff, rm, ss)) goto done;   /* (cur is the display position, aa_ok takes the ini value) */
            cur += (u32)dir;
            if ((s32)cur < 0) cur = UI_AA_N - 1;
            if (cur >= UI_AA_N) cur = 0;
        }
        cur = 0;
    }
done:
    aa_prev[a] = (u8)cur;
    W16(sp, 0x3C) = (u16)cur;
}

/* #1189: FPS locks to 60 (1) whenever that map type's resolution is 1080I FIELD (list_res 3). */
static __attribute__((noinline)) void ui_fps_skip(u32 r, u32 sp)
{
    u32 a = r - O_FPS_MENU;
    if (a < UI_AA_ROWS && *aa_row_res[a] == 3u) W16(sp, 0x3C) = 1u;
}

/* gdi fn 2 on the profile edit list: description text index = the focused item, pic index = edit_pic_map[focused] */
static void ui_edit_list(u32 w)
{
    u32 it = W32(w, 0x34), idx = 0, d, t, pic;
    if (it) {
        u32 foc = W32(w, 0x38);
        while (it != foc) {
            it = W32(it, 0x2C);
            idx++;
            if (!it) break;
        }
    }
    if (idx > 5) idx = 5;
    d = W32(w, 0x48);
    if (!d) return;
    t = W32(d, 0x34);                               /* desc text */
    if (!t) return;
    W16(t, 0x40) = (u16)idx;
    pic = W32(t, 0x2C);                             /* desc pic */
    if (pic) W16(pic, 0x50) = edit_pic_map[idx];
}

/* gdi fn 2 on a mod page: help line = help_base[page][focused row] + spinner value, after the AA skip */
static void ui_help(u32 w, const u32 *rm, const u8 *ss)
{
    s32 pg = ui_page_of(w);
    u32 row, foc, idx = 0, sp, help, d;
    if (pg < 0) return;
    row = W32(w, 0x34);
    foc = W32(w, 0x38);                             /* focused row */
    for (;;) {                                      /* its index on the page (at most PAGE_MAXR rows) */
        if (!row) return;
        if (row == foc) break;
        row = W32(row, 0x2C);
        if (++idx >= UI_PAGE_MAXR) return;
    }
    help = g_help_base[pg * UI_PAGE_MAXR + idx];
    sp = ui_row_spinner(row);
    if (pg == 5 && g_sv_ui && g_sv_status_buf && g_sv_help_refs) {
        struct sv_ui_info info;
        u32 cur = g_sv_ui->drv, key;
        sv_ui_snap(&info);
        if (idx == 0 && sp) {
            cur = W16(sp, 0x3C);
            if (info.scan_state == SVS_S_DONE) {
                if (g_sv_ui->prev != 0xFFu && cur != g_sv_ui->prev) { g_sv_ui->touched = 1u; sv_ui_clear_fail(); }
                else if (!g_sv_ui->touched) cur = sv_ui_def_drv(info.avail, info.letter, SVS_NPART);
                cur = sv_ui_skip(cur, g_sv_ui->prev, info.avail, SVS_NPART);
                W16(sp, 0x3C) = (u16)cur;
            }
            g_sv_ui->prev = (u8)cur;
            g_sv_ui->drv = (u8)cur;
        }
        key = sv_ui_status_key(&info, cur);
        if (key != g_sv_ui->last_key) {
            g_sv_ui->last_key = key;
            g_sv_ui->ping ^= 1u;
            sv_ui_fmt_status(g_sv_status_buf, 128u, &info, cur);
            W32(g_sv_help_refs + (u32)g_sv_ui->ping * 20u, 0) = ui_wbytes(g_sv_status_buf);
        }
        if (idx == 0 || info.imp_busy || (idx == 1 && (info.imp_state == SVU_S_DONE || info.imp_state == SVU_S_FAIL)))
            help = g_help_base[pg * UI_PAGE_MAXR] + g_sv_ui->ping;
    } else if (sp) {
        u32 r = mod_pages[pg].row[idx];
        if (r == O_DISK) {                           /* DISK SPEED: only what the drive offers; the state's help line when there is one to tell (#786) */
            u32 v = ud_row(W16(sp, 0x3C));
            W16(sp, 0x3C) = (u16)v;
            help += ud_help_off(v);
        } else {
            ui_aa_skip(r, sp, rm, ss);              /* AA rows skip entries the mode can't use (a link / action row is no AA row: it returns) */
            ui_fps_skip(r, sp);                     /* #1189: FPS locks to 60 in 1080I FIELD */
            help += W16(sp, 0x3C);
        }
    }
    d = W32(w, 0x48);                               /* ext-desc instance = help text box */
    if (d) W16(d, 0x40) = (u16)help;                /* string index */
}

/* direct engine GDI table entry at 0x208938 (slot 2): fn(ECX = widget), ret (#55 Wave 5) */
void GC_FAST ui_gdi2(u32 w)
{
    if (W32(w, 0) == g_edit_list_tag) ui_edit_list(w);
    else if (g_rm_ctx) ui_help(w, g_rm_ctx->res_modes, g_rm_ctx->ms_ss);
}

/* event fn 87 (#802, D-arch-284): YES in the EXIT GAME confirm (the engine's slot 87 was the demos launch flag; ui_inject points it here). Engine
 * contract fn(ECX, 1 stack arg) -> AL, ret 4, as ui_opts_init. Restarts the console cold to the dashboard (smc_reset_polled, kern.c: the SMC reset
 * by polling, on any kernel). The writes are done before the press: the ini is written by the present hook one frame after a change, and every
 * write (fx_*) is synchronous with a flush; a press that lands in that frame (g_ini_dirty) is ignored, the confirm closes and the player asks again. */
u32 GC_FAST ui_exit_yes(u32 w, u32 dummy_edx, u32 arg)
{
    (void)dummy_edx; (void)arg;
    if (!g_ini_dirty && !sv_ui_busy()) {
        if (W32(w, 0) == ui_tagid(K_PAGES + 6u * PAGE_K + PK_ROWS + 2u)) sv_relaunch_self();
        smc_reset_polled();
    }
    return 1;
}

#pragma GCC pop_options
