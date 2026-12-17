/* ui_opts.c - the ui module's option registry and settings (#411, slice U1 of #55; #included by occ.c after fsx.c).
 * Ported from 20_menu.asm (PART 2 data): the MOD OPTIONS value lists, the option / page tables, the ini keys, the help and label strings
 * (UTF-16), the template names the tag injection verifies, and the settings bytes (set_*) every other part reads. C owns the data; the asm
 * keeps `equ` aliases in 20_menu.asm (the #370 pattern) for the symbols its code and the other parts still use.
 *
 * TO ADD AN OPTION: add a UI_LIST (if the value set is new), one UI_OPT row below, a settings byte, and raise UI_OPT_COUNT here and
 * MOD_OPT_COUNT in 20_menu.asm (the _Static_asserts below name the constants that must agree).
 *
 * Layouts the asm indexes (do not change without the readers: 20_menu.asm, 60_debug_tools.asm ini_save / ini_load, 64_playtest.asm):
 *   mod_options row, 20 B: +0 label (UTF-16), +4 list id, +8 setting byte pointer, +12 help table (one string per value), +16 ini key
 *   mod_pages row, 36 B: +0 title, +4 link help, +8 row count, +12 rows[6]: an option index, or 0x8000 | page for a row that opens a page
 *   a value list: u32 count, then count UTF-16 string pointers
 * The ini bytes are what the registry says: key order = row order, value = the setting byte. Nothing here is read per frame.
 * Two accessors so far: ui_map_pick (#513) and ui_ini_cap (#692), at the end of the file. The gate refuses C that nothing reaches (dead check); ui_opt_n / key / get / set return with their first C caller (the next slices of #55).
 * Integer-only (no SSE / MMX). SIMD: rejected (tables only; no loop). */
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")

#define UI_LIST_COUNT   14u             /* (the asm no longer mirrors the list, page and row counts: only C reads them since #413) */
#define UI_PAGE_COUNT   9u             /* PAGE_COUNT */
#define UI_PAGE_MAXR    6u              /* PAGE_MAXR */
#define UI_OPT_COUNT    30u            /* total rows in mod_options (first 27 = MOD_OPT_COUNT in 20_menu.asm are ini-persisted) */
/* GCC pads every array of 32 B or more to 32 B on x86 unless an alignment is stated: the strings and tables ask for what the asm had */
#define UI_A2           __attribute__((aligned(2)))
#define UI_A4           __attribute__((aligned(4)))
#define UI_LINK(p)      (0x8000u | (p))
#define UI_AA_LIST      2u              /* AA_LIST_ID: the index of list_msaa in mod_lists */

/* ---------------------------------------------------------------------------
 * Strings (UTF-16, NUL terminated). Option labels, list values, page titles, help lines (two lines joined by \r\n).
 * ------------------------------------------------------------------------- */
static const u16 s_480p[] UI_A2 = u"480P";
static const u16 s_480ana[] UI_A2 = u"480P ANA";
static const u16 s_480wide[] UI_A2 = u"480P WIDE";
static const u16 s_720p[] UI_A2 = u"720P";
static const u16 s_1080i[] UI_A2 = u"1080I";
static const u16 s_off[] UI_A2 = u"OFF";
static const u16 s_on[] UI_A2 = u"ON";
static const u16 s_stf[] UI_A2 = u"FPS";
static const u16 s_stl[] UI_A2 = u"DETAILED";
#if defined(TELEM) || defined(PLAYTEST)
static const u16 s_stfull[] UI_A2 = u"DEV";
#endif
static const u16 s_2x[] UI_A2 = u"2X";
static const u16 s_4x[] UI_A2 = u"4X";
static const u16 s_2xq[] UI_A2 = u"2X QUINCUNX";
static const u16 s_4xg[] UI_A2 = u"4X GAUSSIAN";
static const u16 s_2xss[] UI_A2 = u"2X SS VERTICAL";  /* Index 5, type 0x2012 */
static const u16 s_seam[] UI_A2 = u"GEAA";  /* Index 9: post-AA Geometric Edge AA (src/seam.c) */
static const u16 s_2xssh[] UI_A2 = u"2X SS HORIZONTAL";
static const u16 s_4xss[] UI_A2 = u"4X SUPERSAMPLE";
static const u16 s_4xssg[] UI_A2 = u"4X SS GAUSSIAN";
static const u16 s_tfdef[] UI_A2 = u"DEFAULT";
static const u16 s_tfa2[] UI_A2 = u"ANISO 2X";
static const u16 s_tfa4[] UI_A2 = u"ANISO 4X";
static const u16 s_linear[] UI_A2 = u"LINEAR";
static const u16 s_gauss[] UI_A2 = u"GAUSSIAN";
static const u16 s_shk_bb[] UI_A2 = u"BACK+BLACK";
static const u16 s_shk_back[] UI_A2 = u"BACK";
static const u16 s_shk_l3r3[] UI_A2 = u"L3+R3";
static const u16 s_shk_custom[] UI_A2 = u"CUSTOM";
static const u16 s_fps30[] UI_A2 = u"30 FPS";
static const u16 s_fps60[] UI_A2 = u"60 FPS";
static const u16 s_vsoft[] UI_A2 = u"SOFT";
static const u16 s_vsad[] UI_A2 = u"ADAPTIVE";
static const u16 s_r720[] UI_A2 = u"1280X720";
static const u16 s_r648[] UI_A2 = u"1152X648";
static const u16 s_r576[] UI_A2 = u"1024X576";
static const u16 s_r540[] UI_A2 = u"960X540";
static const u16 s_r468[] UI_A2 = u"832X468";  /* exact 16:9, H multiple of 36 */
static const u16 s_r432[] UI_A2 = u"768X432";
static const u16 s_r360[] UI_A2 = u"640X360";
static const u16 s_r324[] UI_A2 = u"576X324";  /* governor */
static const u16 s_r288[] UI_A2 = u"512X288";
static const u16 s_r252[] UI_A2 = u"448X252";
static const u16 s_udma2[] UI_A2 = u"UDMA 2";
static const u16 s_udma3[] UI_A2 = u"UDMA 3";
static const u16 s_udma4[] UI_A2 = u"UDMA 4";
static const u16 s_udma5[] UI_A2 = u"UDMA 5";
static const u16 s_udma6[] UI_A2 = u"UDMA 6";
static const u16 s_udma1[] UI_A2 = u"UDMA 1";
static const u16 s_udma0[] UI_A2 = u"UDMA 0";
static const u16 s_pg_res[] UI_A2 = u"RESOLUTION";
static const u16 s_pg_aa[] UI_A2 = u"ANTI-ALIASING";
static const u16 s_pg_fps[] UI_A2 = u"FRAME RATE & VSYNC";
static const u16 s_pg_adv[] UI_A2 = u"ADVANCED";
static const u16 s_pg_dyn[] UI_A2 = u"DYNAMIC RESOLUTION";
static const u16 s_pg_svimp[] UI_A2 = u"SAVE IMPORT";
static const u16 s_pg_svcnf[] UI_A2 = u"CONFIRM IMPORT";
static const u16 s_pg_svrst[] UI_A2 = u"RESTART";
static const u16 h_lk0[] UI_A2 = u"Halo HD mod settings.";
static const u16 h_lk1[] UI_A2 = u"Resolution for the main menu, campaign and\r\nmultiplayer, and the upscale filter.";
static const u16 h_lk2[] UI_A2 = u"Anti-aliasing for the main menu, campaign and\r\nmultiplayer, and texture filtering.";
static const u16 h_lk3[] UI_A2 = u"Target frame rate and v-sync for the main menu,\r\ncampaign and multiplayer.";
static const u16 h_lk4[] UI_A2 = u"Adaptive quality, culling, stats overlay,\r\nscreenshot buttons, disk speed.";
static const u16 h_lk5[] UI_A2 = u"Dynamic resolution for the main menu, campaign and\r\nmultiplayer, and its highest and lowest resolution.";
static const u16 h_lk6[] UI_A2 = u"Copy stock Halo saves into this game folder.";
static const u16 h_lk7[] UI_A2 = u"Import saves from the selected drive.\r\nSame-name mod saves are replaced.";
static const u16 h_lk8[] UI_A2 = u"Restart after an import so the new\r\nsaves are swapped in at game start.";
static const u16 h_dy0[] UI_A2 = u"Fixed resolution (the RESOLUTION setting for\r\nthis mode).";
static const u16 h_dy1[] UI_A2 = u"3D resolution drops toward DYN RES MIN to hold\r\nthe FRAME RATE. HUD stays sharp. Forces V-sync.";
static const u16 h_dx0[] UI_A2 = u"Highest 3D resolution (720p output; HUD/UI\r\nalways at 720p).";
static const u16 h_dn0[] UI_A2 = u"Lowest 3D resolution it may drop to.";
static const u16 h_fp0[] UI_A2 = u"30 FPS target (original cap). Slow frames are\r\npaced evenly; objects drawn between game ticks.";
static const u16 h_fp1[] UI_A2 = u"60 FPS target: motion drawn between the 30 Hz\r\ngame ticks (no extra lag). Lower res helps.";
static const u16 h_vs1[] UI_A2 = u"V-sync on: frames flip on the TV refresh.\r\nNo tearing.";
static const u16 h_vs2[] UI_A2 = u"Adaptive: v-sync, but a late frame is shown\r\nright away (one tear) instead of a refresh later.";
static const u16 h_vs3[] UI_A2 = u"Soft: v-sync; a frame that is just late flips at\r\nonce (tear in the top 10%, mostly offscreen).";
static const u16 h_rn0[] UI_A2 = u"Main menu at the original 640x480 (4:3).";
static const u16 h_rn1[] UI_A2 = u"640x480 anamorphic 16:9 (TV stretches it).";
static const u16 h_rn2[] UI_A2 = u"Main menu at 854x480 widescreen,\r\nscaled up to a 720p signal.";
static const u16 h_rn3[] UI_A2 = u"Main menu at 1280x720 widescreen.";
static const u16 h_rn4[] UI_A2 = u"Main menu at 1920x1080 interlaced. Your TV must\r\nsupport 1080i (dashboard setting is overridden).";
static const u16 h_rs0[] UI_A2 = u"Campaign at the original 640x480 (4:3).";
static const u16 h_rs1[] UI_A2 = u"640x480 anamorphic 16:9 (TV stretches it).\r\nHUD is drawn 4:3 in the centre.";
static const u16 h_rs2[] UI_A2 = u"Campaign 3D at 854x480 scaled to 720p, HUD and\r\ntext sharp at 720p. Faster than 720P.";
static const u16 h_rs3[] UI_A2 = u"Campaign at 1280x720 widescreen,\r\nwith a pillarboxed HUD.";
static const u16 h_rs4[] UI_A2 = u"Campaign at 1920x1080 interlaced. Your TV must\r\nsupport 1080i (dashboard setting is overridden).";
static const u16 h_rm0[] UI_A2 = u"Multiplayer at the original 640x480 (4:3).\r\nBest performance for 4-player split screen.";
static const u16 h_rm1[] UI_A2 = u"Multiplayer 640x480 anamorphic 16:9\r\n(TV stretches it).";
static const u16 h_rm2[] UI_A2 = u"Multiplayer at 854x480 widescreen, scaled up\r\nto 720p. Good for split screen performance.";
static const u16 h_rm3[] UI_A2 = u"Multiplayer at 1280x720 widescreen,\r\nwith a pillarboxed HUD.";
static const u16 h_rm4[] UI_A2 = u"Multiplayer at 1920x1080 interlaced. Your TV must\r\nsupport 1080i (dashboard setting is overridden).";
static const u16 h_aa0[] UI_A2 = u"No hardware anti-aliasing.";
static const u16 h_aa1[] UI_A2 = u"2x multisample anti-aliasing. EXPERIMENTAL:\r\nsome screen effects may break. Off at 1080I.";
static const u16 h_aa2[] UI_A2 = u"4x multisample anti-aliasing. EXPERIMENTAL.\r\nOff at 1080I.";
static const u16 h_aa3[] UI_A2 = u"2x multisample, quincunx filter (blurs across\r\nneighbours: smoother, softer). Off at 1080I.";
static const u16 h_aa4[] UI_A2 = u"4x multisample, gaussian filter (softer than 4X).\r\nOff at 1080I.";
static const u16 h_aa5[] UI_A2 = u"2x vertical supersample: smooths near-horizontal\r\nedges. EXPERIMENTAL. Not at 480P WIDE/dynamic/1080I.";
static const u16 h_aa6[] UI_A2 = u"2x horizontal supersample: smooths near-vertical\r\nedges. EXPERIMENTAL. Not at 480P WIDE/dynamic/1080I.";
static const u16 h_aa7[] UI_A2 = u"4x supersample, linear (very heavy GPU load).\r\nEXPERIMENTAL. Not at 480P WIDE/dynamic/1080I.";
static const u16 h_aa8[] UI_A2 = u"4x supersample, gaussian (softer, very heavy).\r\nEXPERIMENTAL. Not at 480P WIDE/dynamic/1080I.";
static const u16 h_aa9[] UI_A2 = u"GEAA (Geometric Edge AA): geometry edge lines.\r\nCuller on. Skips at 1080I.";
static const u16 h_po0[] UI_A2 = u"Fixed quality. (No-visual-change optimizations\r\nalways stay on.)";
static const u16 h_oc0[] UI_A2 = u"No CPU occlusion culling (lowest CPU use).";
static const u16 h_oc1[] UI_A2 = u"CPU skips hidden level/objects/effects (no visual\r\nchange). Costs CPU time: an overclock helps a lot.";
static const u16 h_po1[] UI_A2 = u"Light radius, flares and decals give a little\r\nquality first to hold the FRAME RATE.";
static const u16 h_tf0[] UI_A2 = u"Texture filtering as the game sets it\r\n(trilinear).";
static const u16 h_tf2[] UI_A2 = u"Anisotropic 2x: sharper textures at glancing\r\nangles. Costs fill rate.";
static const u16 h_tf3[] UI_A2 = u"Anisotropic 4x (Xbox hardware maximum; 8x/16x\r\nare not supported). Heavy on fill rate.";
static const u16 h_st0[] UI_A2 = u"No stats overlay. This is the highest level\r\nBACK+DOWN can reach, so it shows nothing.";
static const u16 h_st1[] UI_A2 = u"Highest level FPS: in game, BACK+DOWN turns\r\nthe frame rate readout on and off.";
static const u16 h_st2[] UI_A2 = u"Highest level DETAILED: BACK+DOWN cycles OFF,\r\nFPS, then the full top line with CPU and GPU.";
#if defined(TELEM) || defined(PLAYTEST)
static const u16 h_st3[] UI_A2 = u"Highest level DEV: BACK+DOWN cycles OFF, FPS,\r\nDETAILED, then DEV (build, network, debug).";
#endif
static const u16 h_sk0[] UI_A2 = u"Screenshot (D:\\screenshots): hold BACK,\r\npress BLACK.";
static const u16 h_sk1[] UI_A2 = u"Screenshot (D:\\screenshots): BACK alone.\r\n(BACK is also used by some menus.)";
static const u16 h_sk2[] UI_A2 = u"Screenshot (D:\\screenshots): click both\r\nthumbsticks (L3+R3).";
static const u16 h_sk3[] UI_A2 = u"Custom combo. After ACCEPT, hold the buttons\r\nyou want, then release them.";
static const u16 h_fl0[] UI_A2 = u"480P WIDE upscale uses bilinear filtering\r\n(sharper, can look uneven at 1.5x).";
static const u16 h_fl1[] UI_A2 = u"480P WIDE upscale uses gaussian filtering\r\n(softer, smoother). EXPERIMENTAL.";
/* DISK SPEED help (#786): one string per value, then one per state (diskmode.h UD_ST_*; the row shows a state's string instead of the value's) */
static const u16 h_dk0[] UI_A2 = u"UDMA 2 is the default.";
static const u16 h_dk1[] UI_A2 = u"Faster level loads. Tested when applied.";
static const u16 h_dku[] UI_A2 = u"No faster mode here.";
static const u16 h_dkl[] UI_A2 = u"Set by the console's system software.\r\nShown only.";
static const u16 h_dkt[] UI_A2 = u"Not kept. UDMA 2 saved.";
static const u16 s_no[] UI_A2 = u"NO";
static const u16 s_yes[] UI_A2 = u"YES";
static const u16 s_drv_e[] UI_A2 = u"E:";
static const u16 s_drv_c[] UI_A2 = u"C:";
static const u16 s_drv_f[] UI_A2 = u"F:";
static const u16 s_drv_g[] UI_A2 = u"G:";
static const u16 s_drv_h[] UI_A2 = u"H:";
static const u16 s_drv_i[] UI_A2 = u"I:";
static const u16 s_drv_j[] UI_A2 = u"J:";
static const u16 s_drv_k[] UI_A2 = u"K:";
static const u16 s_drv_l[] UI_A2 = u"L:";
static const u16 s_drv_m[] UI_A2 = u"M:";
static const u16 s_drv_n[] UI_A2 = u"N:";
static const u16 h_sv_init[] UI_A2 = u"SCANNING...\r\nChecking hard disk drives for stock Halo saves.";
static const u16 h_svg0[] UI_A2 = u"OVERWRITES MOD SAVES - RESTART TO APPLY.\r\nChange to YES and press A to start import.";
static const u16 h_svg1[] UI_A2 = u"Stay in the main menu until it finishes.\r\nNothing changes until you restart.";
static const u16 h_svr0[] UI_A2 = u"Restart to swap in imported saves.\r\nLaunch the game again after restart.";
static const u16 h_svr1[] UI_A2 = u"Restarts the console to the dashboard.\r\nLaunch the game again to apply saves.";
static const u16 s_lbl_svdrv[] UI_A2 = u"IMPORT FROM:";
static const u16 s_lbl_svgo[] UI_A2 = u"IMPORT SAVES:";
static const u16 s_lbl_svrst[] UI_A2 = u"RESTART NOW:";
static const u16 s_lbl_disk[] UI_A2 = u"DISK SPEED:";
static const u16 s_lbl_res_menu[] UI_A2 = u"RESOLUTION (MENU):";
static const u16 s_lbl_res_sp[] UI_A2 = u"RESOLUTION (SP):";
static const u16 s_lbl_res_mp[] UI_A2 = u"RESOLUTION (MP):";
static const u16 s_lbl_msaa_menu[] UI_A2 = u"ANTI-ALIASING (MENU):";
static const u16 s_lbl_msaa_sp[] UI_A2 = u"ANTI-ALIASING (SP):";
static const u16 s_lbl_msaa_mp[] UI_A2 = u"ANTI-ALIASING (MP):";
static const u16 s_lbl_filter[] UI_A2 = u"480P WIDE SCALING:";
static const u16 s_lbl_stats[] UI_A2 = u"STATS OVERLAY:";
static const u16 s_lbl_shot[] UI_A2 = u"SCREENSHOT KEYS:";
static const u16 s_lbl_vsync_menu[] UI_A2 = u"VSYNC (MENU):";
static const u16 s_lbl_fps_menu[] UI_A2 = u"FRAME RATE (MENU):";
static const u16 s_lbl_dyn_menu[] UI_A2 = u"DYNAMIC RES (MENU):";
static const u16 s_lbl_dyn_sp[] UI_A2 = u"DYNAMIC RES (SP):";
static const u16 s_lbl_dyn_mp[] UI_A2 = u"DYNAMIC RES (MP):";
static const u16 s_lbl_dyn_max[] UI_A2 = u"DYN RES MAX:";
static const u16 s_lbl_dyn_min[] UI_A2 = u"DYN RES MIN:";
static const u16 s_lbl_texf_menu[] UI_A2 = u"TEXTURE FILTER (MENU):";
static const u16 s_lbl_texf_sp[] UI_A2 = u"TEXTURE FILTER (SP):";
static const u16 s_lbl_texf_mp[] UI_A2 = u"TEXTURE FILTER (MP):";
static const u16 s_lbl_popts[] UI_A2 = u"ADAPTIVE QUALITY:";
static const u16 s_lbl_occ[] UI_A2 = u"OCCLUSION CULLING:";
static const u16 s_lbl_fps_sp[] UI_A2 = u"FRAME RATE (SP):";
static const u16 s_lbl_fps_mp[] UI_A2 = u"FRAME RATE (MP):";
static const u16 s_lbl_vsync_sp[] UI_A2 = u"VSYNC (SP):";
static const u16 s_lbl_vsync_mp[] UI_A2 = u"VSYNC (MP):";
const u16 s_item[] UI_A2 = u"MOD OPTIONS";
const u16 s_item_desc[] UI_A2 = u"Halo HD mod settings\r\n\r\nCurrent Profile:";

/* ---------------------------------------------------------------------------
 * Value lists: u32 count, then count string pointers. list_msaa / help_msaa are in DISPLAY order (cheapest to most expensive GPU cost);
 * the ini value (set_msaa_*, the index into ms_types / ms_ss / ms_samples in 30_res_modes.asm) stays append-only; aa_p2i maps a spinner
 * position to the ini value, aa_i2p back (mod_opts_init / mod_opts_save / aa_menu_skip). Ini value 10, position 2 loads as SEAM (ini_load).
 * ------------------------------------------------------------------------- */
#define UI_LIST(name, n, ...) \
    static const struct { u32 count; const u16 *s[n]; } name UI_A4 = { n, { __VA_ARGS__ } }; \
    _Static_assert(sizeof((const u16 *[]){ __VA_ARGS__ }) == (n) * sizeof(u32), #name " count")

UI_LIST(list_res,   5, s_480p, s_480ana, s_480wide, s_720p, s_1080i);
UI_LIST(list_onoff, 2, s_off, s_on);
UI_LIST(list_msaa, 10, s_off, s_seam, s_2x, s_2xq, s_2xss, s_2xssh, s_4x, s_4xg, s_4xss, s_4xssg);
UI_LIST(list_texf,  3, s_tfdef, s_tfa2, s_tfa4);
UI_LIST(list_filter, 2, s_linear, s_gauss);
#if defined(TELEM) || defined(PLAYTEST)
UI_LIST(list_stats, 4, s_off, s_stf, s_stl, s_stfull);   /* the highest level BACK+DOWN cycles to (pf_ov.c: set_stats = the top, pf_ov_lv = the live level) */
#else
UI_LIST(list_stats, 3, s_off, s_stf, s_stl);              /* release: no DEV level */
#endif
UI_LIST(list_shot,  4, s_shk_bb, s_shk_back, s_shk_l3r3, s_shk_custom);
UI_LIST(list_fps,   2, s_fps30, s_fps60);
UI_LIST(list_vsync, 3, s_on, s_vsoft, s_vsad);   /* value = position: 0 ON / 1 SOFT / 2 ADAPTIVE (no uncapped mode, D-arch-77) */
UI_LIST(list_dmax,  5, s_r720, s_r648, s_r576, s_r540, s_r468);
UI_LIST(list_dmin,  9, s_r360, s_r432, s_r468, s_r540, s_r576, s_r720, s_r324, s_r288, s_r252);
UI_LIST(list_disk,  7, s_udma2, s_udma3, s_udma4, s_udma5, s_udma6, s_udma1, s_udma0);   /* DISK SPEED: the value is the index, UDMA 2 + value; the last two only show a drive below UDMA 2 (diskmode.h) */
UI_LIST(list_svdrv, 11, s_drv_e, s_drv_c, s_drv_f, s_drv_g, s_drv_h, s_drv_i, s_drv_j, s_drv_k, s_drv_l, s_drv_m, s_drv_n);   /* SAVE IMPORT: scan order (partitions 1, 2, 6..14) */
UI_LIST(list_yesno, 2, s_no, s_yes);

/* the list table: index = list id (the order mod_options' list ids and AA_LIST_ID name) */
const u32 *const mod_lists[UI_LIST_COUNT] UI_A4 = {
    (const u32 *)&list_res, (const u32 *)&list_onoff, (const u32 *)&list_msaa, (const u32 *)&list_filter, (const u32 *)&list_shot,
    (const u32 *)&list_fps, (const u32 *)&list_dmax, (const u32 *)&list_dmin, (const u32 *)&list_texf, (const u32 *)&list_stats,
    (const u32 *)&list_vsync, (const u32 *)&list_disk, (const u32 *)&list_svdrv, (const u32 *)&list_yesno,
};
_Static_assert(sizeof(mod_lists) / sizeof(mod_lists[0]) == 14, "MOD_LIST_COUNT");

const u8 aa_p2i[10] UI_A2 = { 0, 9, 1, 3, 5, 6, 2, 4, 7, 8 };   /* spinner position -> ini value */
const u8 aa_i2p[10] UI_A2 = { 0, 2, 6, 3, 7, 4, 5, 8, 9, 1 };   /* ini value -> spinner position */

/* ---------------------------------------------------------------------------
 * The settings (persisted in halo_hd.ini): the value = the index into the option's list. One u8 each, so the knob scan sees every one.
 * ------------------------------------------------------------------------- */
u8 set_res_menu = 3;                    /* 720P (index into list_res) */
u8 set_res_sp = 3;
u8 set_res_mp = 3;
u8 set_msaa_menu;                       /* OFF */
u8 set_msaa_sp;
u8 set_msaa_mp;
u8 set_filter;                          /* LINEAR */
u8 set_stats;                           /* OFF: the TOP stats level (saved; BACK+DOWN cycles the live level pf_ov_lv up to it) */
u8 set_shot;                            /* BACK+BLACK */
u8 set_vsync_menu;                      /* ON (per map type; 0 ON / 1 SOFT / 2 ADAPTIVE) */
u8 set_vsync_sp;
u8 set_vsync_mp;
u8 set_fps_menu;                        /* 30 (per map type) */
u8 set_dyn_menu;                        /* dynamic resolution, main menu (OFF; ini dynres_menu, #514) */
u8 set_dyn_sp;                          /* dynamic resolution */
u8 set_dyn_mp;
u8 set_dyn_max;                         /* 1280x720 */
u8 set_dyn_min;                         /* 640x360 */
u8 set_fps_sp;
u8 set_fps_mp;
u8 set_texf_menu;                       /* TEXTURE FILTER per map type */
u8 set_texf_sp;
u8 set_texf_mp;
u8 set_texfilt;                         /* EFFECTIVE */
u8 set_pstats;                          /* PERF STATS overlay (GPU timing) */
u8 set_popts = 1;                       /* governor ADAPTIVE QUALITY (-> g_popts_on; default ON) */
u8 set_occ = 1;                         /* OCCLUSION CULLING (-> g_occ_on 0 / 2) */
u8 set_fps;                             /* EFFECTIVE */
u8 set_vsync;                           /* EFFECTIVE */
u8 g_ip_en = 1;                         /* governor interpolation always on (internal, A/B slot target) */
u8 set_dyn;                             /* EFFECTIVE DYNAMIC RES for the map type (ui_map_pick; appended after the last setting: PC readers use the offsets) */
u8 set_disk;                            /* DISK SPEED, the saved choice: the list index, UDMA 2 + value (ini disk_speed; diskmode.c applies it at the start, #786) */
u8 set_disk_try;                        /* not a row: ini disk_try, 1 from the save of a raised mode until the first level loaded at it (diskmode.h) */
static u8 sv_ui_dummy;                  /* SAVE IMPORT rows never persist to halo_hd.ini (live state lives in g_ui_scratch) */

/* ---------------------------------------------------------------------------
 * Help tables: one string per VALUE of the option's list (same order). The bottom help line shows help[value] for the focused row
 * (engine gdi 17: index = sum(item counts of rows above) + current value).
 * ------------------------------------------------------------------------- */
static const u16 *const help_res_menu[] UI_A4 = { h_rn0, h_rn1, h_rn2, h_rn3, h_rn4 };
static const u16 *const help_res_sp[] UI_A4   = { h_rs0, h_rs1, h_rs2, h_rs3, h_rs4 };
static const u16 *const help_res_mp[] UI_A4   = { h_rm0, h_rm1, h_rm2, h_rm3, h_rm4 };
static const u16 *const help_msaa[] UI_A4     = { h_aa0, h_aa9, h_aa1, h_aa3, h_aa5, h_aa6, h_aa2, h_aa4, h_aa7, h_aa8 };   /* display order (= list_msaa) */
static const u16 *const help_popts[] UI_A4    = { h_po0, h_po1 };
static const u16 *const help_occ[] UI_A4      = { h_oc0, h_oc1 };
static const u16 *const help_texf[] UI_A4     = { h_tf0, h_tf2, h_tf3 };
static const u16 *const help_filter[] UI_A4   = { h_fl0, h_fl1 };
#if defined(TELEM) || defined(PLAYTEST)
static const u16 *const help_stats[] UI_A4    = { h_st0, h_st1, h_st2, h_st3 };
#else
static const u16 *const help_stats[] UI_A4    = { h_st0, h_st1, h_st2 };
#endif
static const u16 *const help_shot[] UI_A4     = { h_sk0, h_sk1, h_sk2, h_sk3 };
static const u16 *const help_vsync[] UI_A4    = { h_vs1, h_vs3, h_vs2 };
static const u16 *const help_fps[] UI_A4      = { h_fp0, h_fp1 };
static const u16 *const help_dyn[] UI_A4      = { h_dy0, h_dy1 };
static const u16 *const help_dmax[] UI_A4     = { h_dx0, h_dx0, h_dx0, h_dx0, h_dx0 };
static const u16 *const help_dmin[] UI_A4     = { h_dn0, h_dn0, h_dn0, h_dn0, h_dn0, h_dn0, h_dn0, h_dn0, h_dn0 };
static const u16 *const help_disk[] UI_A4     = { h_dk0, h_dk1, h_dk1, h_dk1, h_dk1, h_dk0, h_dk0, h_dku, h_dkl, h_dkt };   /* 7 values, then the states UNAVAIL, LOCK, FELL (UD_HELP_N) */
static const u16 *const help_svdrv[] UI_A4    = { h_sv_init, h_sv_init };
static const u16 *const help_svgo[] UI_A4     = { h_svg0, h_svg1 };
static const u16 *const help_svrst[] UI_A4    = { h_svr0, h_svr1 };

/* ---------------------------------------------------------------------------
 * The option registry: label, list id, setting byte, help table, ini key. 20 B per row (the asm indexes it by OPT_SZ).
 * ------------------------------------------------------------------------- */
struct ui_opt { const u16 *label; u32 list; u8 *set; const u16 *const *help; const char *key; };
_Static_assert(sizeof(struct ui_opt) == 20, "mod_options row: OPT_SZ (20_menu.asm), +4 list +8 setting +12 help +16 key");
_Static_assert(__builtin_offsetof(struct ui_opt, list) == 4 && __builtin_offsetof(struct ui_opt, set) == 8 &&
               __builtin_offsetof(struct ui_opt, help) == 12 && __builtin_offsetof(struct ui_opt, key) == 16, "mod_options row offsets");

#define UI_OPT(lbl, list, set, help, key) { lbl, list, &set, help, key }
const struct ui_opt mod_options[UI_OPT_COUNT] UI_A4 = {
    UI_OPT(s_lbl_res_menu,   0, set_res_menu,   help_res_menu, "res_menu"),
    UI_OPT(s_lbl_res_sp,     0, set_res_sp,     help_res_sp,   "res_sp"),
    UI_OPT(s_lbl_res_mp,     0, set_res_mp,     help_res_mp,   "res_mp"),
    UI_OPT(s_lbl_msaa_menu,  2, set_msaa_menu,  help_msaa,     "msaa_menu"),
    UI_OPT(s_lbl_msaa_sp,    2, set_msaa_sp,    help_msaa,     "msaa_sp"),
    UI_OPT(s_lbl_msaa_mp,    2, set_msaa_mp,    help_msaa,     "msaa_mp"),
    UI_OPT(s_lbl_filter,     3, set_filter,     help_filter,   "wide_filter"),
    UI_OPT(s_lbl_stats,      9, set_stats,      help_stats,    "debug_stats"),
    UI_OPT(s_lbl_shot,       4, set_shot,       help_shot,     "screenshot_keys"),
    UI_OPT(s_lbl_vsync_menu, 10, set_vsync_menu, help_vsync,   "vsyn3_menu"),
    UI_OPT(s_lbl_vsync_sp,   10, set_vsync_sp,  help_vsync,    "vsyn3_sp"),
    UI_OPT(s_lbl_vsync_mp,   10, set_vsync_mp,  help_vsync,    "vsyn3_mp"),
    UI_OPT(s_lbl_fps_menu,   5, set_fps_menu,   help_fps,      "fps_menu"),
    UI_OPT(s_lbl_fps_sp,     5, set_fps_sp,     help_fps,      "fps_sp"),
    UI_OPT(s_lbl_fps_mp,     5, set_fps_mp,     help_fps,      "fps_mp"),
    UI_OPT(s_lbl_dyn_sp,     1, set_dyn_sp,     help_dyn,      "dynres_sp"),
    UI_OPT(s_lbl_dyn_mp,     1, set_dyn_mp,     help_dyn,      "dynres_mp"),
    UI_OPT(s_lbl_dyn_max,    6, set_dyn_max,    help_dmax,     "dynres_max"),
    UI_OPT(s_lbl_dyn_min,    7, set_dyn_min,    help_dmin,     "dynres_min"),
    UI_OPT(s_lbl_texf_menu,  8, set_texf_menu,  help_texf,     "texture_filter_menu"),
    UI_OPT(s_lbl_texf_sp,    8, set_texf_sp,    help_texf,     "texture_filter_sp"),
    UI_OPT(s_lbl_texf_mp,    8, set_texf_mp,    help_texf,     "texture_filter_mp"),
    UI_OPT(s_lbl_popts,      1, set_popts,      help_popts,    "adaptive_quality"),   /* governor ADAPTIVE QUALITY */
    UI_OPT(s_lbl_occ,        1, set_occ,        help_occ,      "occlusion_culling"),
    UI_OPT(s_lbl_dyn_menu,   1, set_dyn_menu,   help_dyn,      "dynres_menu"),   /* appended (#514): ini key order = row order */
    UI_OPT(s_lbl_disk,      11, set_disk,       help_disk,     "disk_speed"),    /* appended (#786): DISK SPEED, on the ADVANCED page */
    UI_OPT(s_lbl_disk,       1, set_disk_try,   help_disk,     "disk_try"),      /* #786: on no page (no row, no spinner): it only gives the "trying" mark its ini line; 0 / 1 = OFF / ON of list 1 */
    UI_OPT(s_lbl_svdrv,     12, sv_ui_dummy,    help_svdrv,    0),               /* #772 S4: SAVE IMPORT rows (key 0: never persisted in halo_hd.ini) */
    UI_OPT(s_lbl_svgo,      13, sv_ui_dummy,    help_svgo,     0),
    UI_OPT(s_lbl_svrst,     13, sv_ui_dummy,    help_svrst,    0),
    /* Triple buffering and interpolation are always on. Dynamic resolution uses FRAME RATE; AA follows the mode, FULL STATS supplies
     * performance counters, and VSYNC SOFT controls top-band tearing. */
};
_Static_assert(sizeof(mod_options) / sizeof(mod_options[0]) == 30, "UI_OPT_COUNT");

/* ---------------------------------------------------------------------------
 * Pages: root + sub menus. A row is an option index (into mod_options) or UI_LINK(p) = a row that opens page p. Page 0 = root (opened by
 * the MOD OPTIONS item). A on a link row opens the page; A elsewhere = save this page + back.
 * ------------------------------------------------------------------------- */
enum {
    O_RES_MENU, O_RES_SP, O_RES_MP, O_MSAA_MENU, O_MSAA_SP, O_MSAA_MP, O_FILTER, O_STATS, O_SHOT, O_VSYNC_MENU, O_VSYNC_SP, O_VSYNC_MP,
    O_FPS_MENU, O_FPS_SP, O_FPS_MP, O_DYN_SP, O_DYN_MP, O_DYN_MAX, O_DYN_MIN, O_TEXF_MENU, O_TEXF_SP, O_TEXF_MP, O_POPTS, O_OCC, O_DYN_MENU,
    O_DISK, O_DISK_TRY, O_SVIMP_DRV, O_SVIMP_GO, O_SVIMP_RST
};
_Static_assert(O_DISK_TRY + 1u == 27u && O_SVIMP_DRV == 27u, "first 27 rows = MOD_OPT_COUNT (20_menu.asm ini-persisted)");
/* the root page: six rows that open the sub pages (links only: ui_menu.c asserts it, the live-apply of a root row is gone) */
#define UI_ROOT_ROWS    UI_LINK(1), UI_LINK(2), UI_LINK(3), UI_LINK(4), UI_LINK(5), UI_LINK(6)
#define UI_ROOT_N       6u
#define UI_ROOT_ALL_LINKS ((UI_LINK(1) & UI_LINK(2) & UI_LINK(3) & UI_LINK(4) & UI_LINK(5) & UI_LINK(6) & 0x8000u) != 0 && sizeof((const u32[]){ UI_ROOT_ROWS }) == UI_ROOT_N * sizeof(u32))
struct ui_page { const u16 *title; const u16 *link_help; u32 rows_n; u32 row[UI_PAGE_MAXR]; };
_Static_assert(sizeof(struct ui_page) == 36 && UI_PAGE_MAXR == 6, "mod_pages row: 12 + 4 * PAGE_MAXR (read by ui_menu.c / ui_inject.c)");
const struct ui_page mod_pages[UI_PAGE_COUNT] UI_A4 = {
    { s_item,     h_lk0, UI_ROOT_N, { UI_ROOT_ROWS } },
    { s_pg_res,   h_lk1, 4, { O_RES_MENU, O_RES_SP, O_RES_MP, O_FILTER, 0, 0 } },
    { s_pg_aa,    h_lk2, 6, { O_MSAA_MENU, O_MSAA_SP, O_MSAA_MP, O_TEXF_MENU, O_TEXF_SP, O_TEXF_MP } },
    { s_pg_fps,   h_lk3, 6, { O_FPS_MENU, O_FPS_SP, O_FPS_MP, O_VSYNC_MENU, O_VSYNC_SP, O_VSYNC_MP } },
    { s_pg_adv,   h_lk4, 5, { O_POPTS, O_OCC, O_STATS, O_SHOT, O_DISK, 0 } },
    { s_pg_dyn,   h_lk5, 5, { O_DYN_MENU, O_DYN_SP, O_DYN_MP, O_DYN_MAX, O_DYN_MIN, 0 } },
    { s_pg_svimp, h_lk6, 3, { O_SVIMP_DRV, UI_LINK(7), UI_LINK(8), 0, 0, 0 } },
    { s_pg_svcnf, h_lk7, 1, { O_SVIMP_GO, 0, 0, 0, 0, 0 } },
    { s_pg_svrst, h_lk8, 1, { O_SVIMP_RST, 0, 0, 0, 0, 0 } },
};
_Static_assert(sizeof(mod_pages) / sizeof(mod_pages[0]) == 9, "PAGE_COUNT");
_Static_assert(O_MSAA_MENU == 3 && UI_AA_LIST == 2, "O_MSAA_MENU (ui_menu.c) / AA_LIST_ID (20_menu.asm, 60_debug_tools.asm)");
/* new-tag count the injection allocates (ui_inject.c K_TOTAL): K_PAGES + PAGE_COUNT * PAGE_K = (1 + 2 * lists) + pages * (6 + 2 * PAGE_MAXR) */
_Static_assert(1 + 2 * UI_LIST_COUNT + UI_PAGE_COUNT * (6 + 2 * UI_PAGE_MAXR) + 4 == 195, "K_TOTAL (ui_inject.c): the pages and lists, plus the 4 EXIT GAME tags (#802)");
_Static_assert(sizeof(help_disk) / sizeof(help_disk[0]) == UD_HELP_N && sizeof(list_disk.s) / sizeof(list_disk.s[0]) == UD_LIST, "DISK SPEED: the values and the states (diskmode.h)");

/* description pic remap for the 6-item profile edit list (the bitmap has 5 pics) */
const u16 edit_pic_map[6] UI_A2 = { 0, 1, 2, 3, 2, 4 };

/* ---------------------------------------------------------------------------
 * Template verification (ui_inject): tag index (the last is UI_TAGS - 1, ui_inject.c) and the name the
 * ui.map tag must have, ended by 0xFFFFFFFF. The injection copies these templates, so a different map must not match.
 * ------------------------------------------------------------------------- */
#define UI_MM  "ui\\shell\\main_menu\\"
#define UI_ERR "ui\\shell\\error\\"
#define UI_PPE UI_MM "settings_select\\player_setup\\player_profile_edit\\"
struct ui_tmpl { u32 index; const char *name; };
const struct ui_tmpl mod_tmpl_check[] UI_A4 = {
    { 0x1CC, UI_PPE "color_profile_item" },                         /* TI_COLOR_ITEM */
    { 0x1B1, UI_PPE "advanced_controls\\advanced_controls_screen" }, /* TI_ADV_SCREEN */
    { 0x1B2, UI_PPE "advanced_controls\\advanced_controls_menu" },   /* TI_ADV_MENU */
    { 0x1B5, UI_PPE "advanced_controls\\op_invert_joystick" },       /* TI_ROW */
    { 0x1B6, UI_PPE "advanced_controls\\invert_joystick_label" },    /* TI_LABEL */
    { 0x1B8, UI_PPE "advanced_controls\\invert_joystick_spinner" },  /* TI_SPIN */
    { 0x190, UI_PPE "profile_edit_select_list" },                    /* TI_EDIT_LIST */
    { 0x1DC, UI_PPE "save_changes_profile_item" },                   /* TI_SAVE_ITEM */
    { 0x19A, UI_PPE "profile_edit_options" },                        /* TI_EDIT_OPTS */
    { 0x193, UI_PPE "profile_edit_descriptions" },                   /* TI_EDIT_DESC */
    { 0x18C, UI_PPE "player_profile_edit_screen" },                  /* TI_EDIT_SCREEN */
    { 0x1B3, UI_PPE "advanced_controls\\advanced_controls_help" },   /* TI_ADV_HELP */
    { 982, "levels\\ui\\ui" },                                       /* UI_TAG_COUNT - 1: the scenario */
    /* EXIT GAME (#802, D-arch-284): the confirm modal's three tags (cloned) and the main menu's row and its strings (edited in place) */
    { 905, UI_ERR "confirm_delete_profile_modal_fullscreen" },       /* TI_X_MODAL */
    { 906, 0 },                                                      /* TI_X_BOX: the modal's child (confirm_delete_profile), unnamed here */
    { 907, 0 },                                                      /* TI_X_TEXT: the box's first child (confirm_delete_profile_text_box) */
    { 380, UI_MM "main_menu_options" },                              /* TI_X_OPTS: the main menu's row strings */
    { 911, UI_MM "main_menu_item_game_demos" },                      /* TI_X_ITEM: the GAME DEMOS row */
    { 0xFFFFFFFFu, 0 },
};
const char n_newtag[] UI_A2 = "ui\\mod720\\mod_options";                 /* the name of the injected ui tag */

#pragma GCC pop_options

/* ---- ui_map_pick (#513, D-arch-156): the registry's first accessor. res_request_for_map's one call per map change (inside its pushad frame):
 * picks the map type's setting of each per-map option, SP / MP / MENU (STK_MAP_TYPE 1 = MP, 2 = MENU, anything else = SP, as the asm did), writes
 * the effective bytes set_vsync, set_fps, set_texfilt and set_dyn (the map type's DYNAMIC RES, the main menu's own set_dyn_menu included: dyn_request tests it), and returns res | msaa << 8 for the
 * asm to range-check and request. Integer-only, runs once per map change. SIMD: rejected: scalar table lookup, runs once per map change. ---- */
static u8 *const map_pick[5][3] UI_A4 = {   /* {SP, MP, MENU} per option */
    { &set_res_sp,   &set_res_mp,   &set_res_menu },
    { &set_msaa_sp,  &set_msaa_mp,  &set_msaa_menu },
    { &set_vsync_sp, &set_vsync_mp, &set_vsync_menu },
    { &set_fps_sp,   &set_fps_mp,   &set_fps_menu },
    { &set_texf_sp,  &set_texf_mp,  &set_texf_menu },
};
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")
u32 ui_map_pick(void)
{
    u32 t = *(volatile u16 *)STK_MAP_TYPE;
    u32 i = t == 1u ? 1u : t == 2u ? 2u : 0u;
    set_vsync = *map_pick[2][i];
    set_fps = *map_pick[3][i];
    set_texfilt = *map_pick[4][i];
    set_dyn = i == 2u ? set_dyn_menu : i ? set_dyn_mp : set_dyn_sp;
    return *map_pick[0][i] | (u32)*map_pick[1][i] << 8;
}
#pragma GCC pop_options

/* ---- ui_ini_cap (#692, D-arch-205): fsx.c's ini cleaner asks, for every `key=value` line, how many values the key's list has: a value at
 * or past it never reaches the asm parser (the line becomes a comment, the setting keeps its default). The AA rows take one more (ini value 10
 * loads as GEAA, ini_load). 0 = not a registry key (the cleaner leaves those to their own readers). n = the key's length (no '='). Runs once
 * per boot, per ini line. Integer-only. SIMD: rejected: a short string compare over 27 rows, once per boot. ---- */
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")
static u32 ui_ini_cap(const u8 *k, u32 n)
{
    const struct ui_opt *o;
    u32 j;
    for (o = mod_options; o < mod_options + UI_OPT_COUNT; o++) {
        if (!o->key) continue;
        for (j = 0; j < n && (u8)o->key[j] == k[j]; j++) ;
        if (j == n && !o->key[j]) return mod_lists[o->list][0] + (o->list == UI_AA_LIST);
    }
    return 0;
}
#pragma GCC pop_options
