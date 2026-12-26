/* ui_opts.c - the ui module's option registry and settings (#411, slice U1 of #55; #included by occ.c after fsx.c).
 * Ported from 20_menu.asm (PART 2 data): the MOD OPTIONS value lists, the option / page tables, the ini keys, the label strings (UTF-16)
 * and the deflate-packed help text, the template names the tag injection verifies, and the settings bytes (set_*) every other part reads.
 * C owns the data; the asm keeps `equ` aliases in 20_menu.asm (the #370 pattern) for the symbols its code and the other parts still use.
 *
 * TO ADD AN OPTION: add a UI_LIST (if the value set is new), one UI_OPT row below, a settings byte, and raise UI_OPT_COUNT here and
 * MOD_OPT_COUNT in 20_menu.asm (the _Static_asserts below name the constants that must agree).
 *
 * Layouts the asm indexes (do not change without the readers: 20_menu.asm, 60_debug_tools.asm ini_save / ini_load, 64_playtest.asm):
 *   mod_options row, 20 B: +0 label (UTF-16), +4 list id, +8 setting byte pointer, +12 help table (one u16 blob offset per value), +16 ini key
 *   mod_pages row, 36 B: +0 title, +4 link help (blob offset), +8 row count, +12 rows[6]: an option index, or 0x8000 | page for a row that opens a page
 *   a value list: u32 count, then count UTF-16 string pointers
 * The ini bytes are what the registry says: key order = row order, value = the setting byte. Nothing here is read per frame.
 * Two accessors so far: ui_map_pick (#513) and ui_ini_cap (#692), at the end of the file. The gate refuses C that nothing reaches (dead check); ui_opt_n / key / get / set return with their first C caller (the next slices of #55).
 * Integer-only (no SSE / MMX). SIMD: rejected (tables only; no loop). */
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")

#define UI_LIST_COUNT   17u             /* (the asm no longer mirrors the list, page and row counts: only C reads them since #413) */
#define UI_PAGE_COUNT   9u              /* PAGE_COUNT */
#define UI_PAGE_MAXR    7u              /* PAGE_MAXR */
#if defined(TELEM) || defined(PLAYTEST)
#define UI_OPT_COUNT    31u             /* total rows in mod_options (+1 PLAYTEST|TELEM 64MB SIM row; first 29 = MOD_OPT_COUNT ini-persisted) */
#else
#define UI_OPT_COUNT    30u             /* total rows in mod_options (first 29 = MOD_OPT_COUNT in 20_menu.asm are ini-persisted) */
#endif
/* GCC pads every array of 32 B or more to 32 B on x86 unless an alignment is stated: the strings and tables ask for what the asm had
 * (every string carries UI_A2 - without it each >= 32 B help string is 32-aligned and the padding is cave bytes) */
#define UI_A2           __attribute__((aligned(2)))
#define UI_A4           __attribute__((aligned(4)))
#define UI_LINK(p)      (0x8000u | (p))
#define UI_ACT(a)       (0x4000u | (a))
#define UI_AA_LIST      2u              /* AA_LIST_ID: the index of list_msaa in mod_lists */

/* ---------------------------------------------------------------------------
 * Strings (UTF-16, NUL terminated). Option labels, list values, page titles. Help lines (two lines joined by \r\n) are packed below.
 * ------------------------------------------------------------------------- */
static const char s_480wide[] UI_A2 = "480P WIDE";
static const char s_720p[] UI_A2 = "720P";
static const char s_1080i[] UI_A2 = "1080I";
static const char s_1080if[] UI_A2 = "1080I FIELD";
static const char s_off[] UI_A2 = "OFF";
static const char s_on[] UI_A2 = "ON";
static const char s_stf[] UI_A2 = "FPS";
static const char s_stl[] UI_A2 = "DETAILED";
#if defined(TELEM) || defined(PLAYTEST)
static const char s_stfull[] UI_A2 = "DEV";
#endif
static const char s_2x[] UI_A2 = "2X";
static const char s_4x[] UI_A2 = "4X";
static const char s_8x[] UI_A2 = "8X";
static const char s_2xq[] UI_A2 = "2X QUINCUNX";
static const char s_4xg[] UI_A2 = "4X GAUSSIAN";
static const char s_2xss[] UI_A2 = "2X SS VERTICAL";  /* Index 5, type 0x2012 */
static const char s_seam[] UI_A2 = "GEAA";  /* Index 9: post-AA Geometric Edge AA (src/seam.c) */
static const char s_2xssh[] UI_A2 = "2X SS HORIZONTAL";
static const char s_4xss[] UI_A2 = "4X SUPERSAMPLE";
static const char s_4xssg[] UI_A2 = "4X SS GAUSSIAN";
static const char s_bil[] UI_A2 = "BILINEAR";
static const char s_tri[] UI_A2 = "TRILINEAR";
static const char s_shk_bb[] UI_A2 = "BACK+BLACK";
static const char s_shk_back[] UI_A2 = "BACK";
static const char s_shk_l3r3[] UI_A2 = "L3+R3";
static const char s_shk_custom[] UI_A2 = "CUSTOM";
static const char s_fps30[] UI_A2 = "30 FPS";
static const char s_fps60[] UI_A2 = "60 FPS";
static const char s_vsoft[] UI_A2 = "SOFT";
static const char s_vsad[] UI_A2 = "ADAPTIVE";
static const char s_r720[] UI_A2 = "1280X720";
static const char s_r648[] UI_A2 = "1152X648";
static const char s_r576[] UI_A2 = "1024X576";
static const char s_r540[] UI_A2 = "960X540";
static const char s_r468[] UI_A2 = "832X468";  /* exact 16:9, H multiple of 36 */
static const char s_r432[] UI_A2 = "768X432";
static const char s_r360[] UI_A2 = "640X360";
static const char s_r324[] UI_A2 = "576X324";  /* governor */
static const char s_r288[] UI_A2 = "512X288";
static const char s_r252[] UI_A2 = "448X252";
static const char s_udma2[] UI_A2 = "UDMA 2";
static const char s_udma3[] UI_A2 = "UDMA 3";
static const char s_udma4[] UI_A2 = "UDMA 4";
static const char s_udma5[] UI_A2 = "UDMA 5";
static const char s_udma6[] UI_A2 = "UDMA 6";
static const char s_udma1[] UI_A2 = "UDMA 1";
static const char s_udma0[] UI_A2 = "UDMA 0";
static const char s_pg_res[] UI_A2 = "RESOLUTION";
static const char s_pg_aa[] UI_A2 = "ANTI-ALIASING";
static const char s_pg_fps[] UI_A2 = "FRAME RATE & VSYNC";
static const char s_pg_adv[] UI_A2 = "ADVANCED";
static const char s_pg_dyn[] UI_A2 = "DYNAMIC RESOLUTION";
static const char s_pg_svimp[] UI_A2 = "SAVE IMPORT";
static const char s_pg_svcnf[] UI_A2 = "IMPORT SAVES";
static const char s_pg_cool[] UI_A2 = "COOLING & FAN";
static const char s_fan_auto[] UI_A2 = "STOCK AUTO";
static const char s_p20[] UI_A2 = "20%";
static const char s_p30[] UI_A2 = "30%";
static const char s_p40[] UI_A2 = "40%";
static const char s_p50[] UI_A2 = "50%";
static const char s_p60[] UI_A2 = "60%";
static const char s_p70[] UI_A2 = "70%";
static const char s_p80[] UI_A2 = "80%";
static const char s_p100[] UI_A2 = "100%";
static const char s_c40[] UI_A2 = "40C";
static const char s_c45[] UI_A2 = "45C";
static const char s_c50[] UI_A2 = "50C";
static const char s_c55[] UI_A2 = "55C";
static const char s_c60[] UI_A2 = "60C";
static const char s_c65[] UI_A2 = "65C";
static const char s_c70[] UI_A2 = "70C";
/* Help text, deflate-packed (#55 pay-for): the 68 h_* strings (67 in release; h_st3 is the TELEM/PLAYTEST stats level, packed in every
 * flavour so there is one blob) are one raw-DEFLATE stream (level 9, windowBits -12), inflated once per ui_build by ui_inject.c with the
 * stock zlib 1.1.3 inflate (the ui_bake.c ABI) into the top of g_ui_scratch. Help tables, page link help and action help below hold u16
 * offsets into the inflated blob, not pointers, so the 20 B mod_options / 36 B mod_pages row layouts are unchanged. The canonical text
 * lives in tools/hosttest/ui_help_test.go, which inflates this blob and asserts every string byte-for-byte; regenerate the blob and the
 * offsets from that list (raw DEFLATE, level 9, wbits -12, strings NUL-terminated in the order below) when the text changes. */
#define UI_HELP_LEN     5395u              /* inflated help blob bytes (all 73 strings, NUL-terminated) */
enum {
    H_LK0 = 0, H_LK1 = 22, H_LK2 = 79, H_LK3 = 153,
    H_LK4 = 228, H_LK5 = 294, H_LK6 = 398, H_LK7 = 443,
    H_DY0 = 524, H_DY1 = 582, H_DX0 = 678, H_DN0 = 739,
    H_FP0 = 776, H_FP1 = 871, H_VS1 = 962, H_VS2 = 1017,
    H_VS3 = 1112, H_RN2 = 1208, H_RN3 = 1270, H_RN4 = 1304,
    H_RN5 = 1402, H_RS2 = 1500, H_RS3 = 1586, H_RS4 = 1644,
    H_RS5 = 1741, H_RM2 = 1838, H_RM3 = 1928, H_RM4 = 1989,
    H_RM5 = 2089, H_AA0 = 2180, H_AA1 = 2207, H_AA2 = 2297,
    H_AA3 = 2356, H_AA4 = 2448, H_AA5 = 2513, H_AA6 = 2616,
    H_AA7 = 2719, H_AA8 = 2812, H_AA9 = 2906, H_PO0 = 2981,
    H_PO1 = 3046, H_AN0 = 3131, H_AN1 = 3163, H_AN2 = 3251,
    H_AN3 = 3338, H_TM0 = 3432, H_TM1 = 3521, H_TM2 = 3608,
    H_TA0 = 3697, H_TA1 = 3767, H_ST0 = 3856, H_ST1 = 3943,
    H_ST2 = 4023, H_ST3 = 4116, H_SK0 = 4207, H_SK1 = 4261,
    H_SK2 = 4338, H_SK3 = 4400, H_DK0 = 4475, H_DK1 = 4498,
    H_DKU = 4539, H_DKL = 4560, H_DKT = 4611, H_SV_INIT = 4635,
    H_ACT_SVRST = 4696, H_ACT_SVCNF = 4748, H_ACT_SVCAN = 4828, H_LK8 = 4889,
    H_FN0 = 4971, H_FN1 = 5048, H_TC0 = 5136, H_TB0 = 5216,
    H_TH0 = 5303,
};
static const u8 ui_help_z[] UI_A2 = {
    0xb5, 0x57, 0x5d, 0x73, 0xda, 0x48, 0x16, 0xe5, 0x99, 0x2a, 0xfe, 0xc3, 0x7d, 0x99, 0x5a, 0x5c,
    0xc1, 0x0a, 0x76, 0x9c, 0xd9, 0xac, 0xf3, 0xa4, 0x00, 0x36, 0xd4, 0x60, 0x70, 0x01, 0x71, 0x32,
    0x55, 0xfb, 0xd2, 0x48, 0x0d, 0xf4, 0x58, 0x52, 0x2b, 0xea, 0x96, 0x81, 0xfc, 0xfa, 0x3d, 0xb7,
    0x5b, 0x7c, 0xf8, 0x23, 0x99, 0xc9, 0xcc, 0xa6, 0x2a, 0x95, 0x44, 0x48, 0x7d, 0xee, 0xf7, 0xb9,
    0xa7, 0xfb, 0x22, 0xd1, 0xd4, 0xef, 0x52, 0xaa, 0x63, 0x32, 0xd2, 0x5a, 0x95, 0x2d, 0x4d, 0x50,
    0x9b, 0x48, 0xa3, 0x93, 0xd2, 0x2a, 0x9d, 0xd1, 0x42, 0x17, 0x64, 0x57, 0x92, 0x52, 0xa1, 0x32,
    0x4a, 0x65, 0x56, 0xb6, 0x28, 0x12, 0x69, 0x2e, 0xd4, 0x32, 0x23, 0x91, 0xc5, 0x8d, 0x7a, 0x5a,
    0x26, 0x56, 0xe5, 0x89, 0xd8, 0xca, 0x22, 0xa8, 0x85, 0x99, 0x55, 0xa7, 0x22, 0x51, 0xc2, 0x00,
    0xa8, 0x85, 0x0f, 0x94, 0xd1, 0xb6, 0xd0, 0xb9, 0x8a, 0xf8, 0x63, 0x4a, 0x55, 0x9e, 0x8a, 0x9c,
    0x16, 0x2a, 0xb1, 0xb2, 0xe0, 0x2f, 0x1a, 0x75, 0xfe, 0x59, 0xc4, 0x22, 0xb7, 0xea, 0x41, 0x92,
    0x95, 0x1b, 0x5b, 0xf2, 0x8b, 0xa0, 0x36, 0x13, 0xc5, 0x52, 0x5a, 0x5a, 0x14, 0x22, 0x95, 0x54,
    0x08, 0x2b, 0x1d, 0xc0, 0xc3, 0xa9, 0xd9, 0x66, 0xd1, 0x0b, 0x4e, 0x35, 0xea, 0xc7, 0x5e, 0xd1,
    0x63, 0xa7, 0x76, 0xf0, 0x5f, 0x4a, 0xb8, 0x66, 0xb7, 0x2d, 0x32, 0x56, 0x58, 0x43, 0xfa, 0x41,
    0x16, 0xf8, 0x04, 0x8f, 0x51, 0x21, 0x65, 0x66, 0x56, 0xda, 0x36, 0xea, 0xf3, 0xd2, 0x5a, 0x9d,
    0x99, 0x16, 0xc5, 0xca, 0xdc, 0x93, 0xc9, 0xa5, 0x8c, 0x83, 0x5a, 0x77, 0x9b, 0x89, 0x14, 0x31,
    0x14, 0x7f, 0x2f, 0x2f, 0x2d, 0xe7, 0x93, 0x82, 0xc9, 0x95, 0x5a, 0xae, 0xa4, 0xb1, 0xee, 0x39,
    0xd1, 0x6b, 0xfe, 0xef, 0x01, 0x33, 0xa8, 0x75, 0x74, 0xbe, 0x85, 0x73, 0x3a, 0xba, 0xa7, 0x3e,
    0x17, 0xc6, 0x88, 0x07, 0x69, 0x48, 0x65, 0x56, 0xc3, 0x96, 0x32, 0xb4, 0xe4, 0x64, 0x2c, 0x74,
    0x12, 0x73, 0x58, 0xe3, 0xbb, 0xde, 0xe4, 0xd3, 0x64, 0x30, 0xeb, 0x4d, 0xa9, 0x1f, 0x0e, 0xc7,
    0xd4, 0xe9, 0x71, 0x21, 0xa7, 0xe1, 0x5d, 0x6f, 0x1a, 0x34, 0xea, 0xb7, 0xc0, 0x35, 0x14, 0x12,
    0x8e, 0x46, 0x3a, 0x5b, 0xa8, 0x22, 0xf5, 0x4e, 0xa4, 0xb9, 0x2e, 0x38, 0xad, 0x3a, 0x45, 0xbd,
    0x13, 0x19, 0x59, 0x19, 0x53, 0x5c, 0x20, 0x3b, 0x41, 0xed, 0x4a, 0x6d, 0xf0, 0x70, 0x14, 0x63,
    0x93, 0x03, 0x9c, 0xf4, 0xa6, 0xe3, 0xe1, 0xc7, 0xd9, 0x60, 0x3c, 0xda, 0x35, 0x08, 0xc7, 0xde,
    0xa8, 0x3b, 0x87, 0xd0, 0x36, 0xf2, 0x24, 0xa8, 0xbd, 0xe9, 0x1e, 0x1f, 0x8b, 0x51, 0x70, 0x03,
    0xc3, 0x6b, 0x51, 0xc4, 0xd4, 0xfd, 0x7d, 0xc4, 0x10, 0x74, 0x33, 0x18, 0xb1, 0x2f, 0x2b, 0x38,
    0xcf, 0x67, 0x25, 0x5d, 0x4d, 0xc2, 0x9b, 0x1e, 0x4d, 0xc2, 0x59, 0x2f, 0xa0, 0xfe, 0xc7, 0x2e,
    0xd7, 0x64, 0x6b, 0xc8, 0xac, 0x44, 0x91, 0x07, 0x74, 0xa5, 0x8b, 0x08, 0x91, 0xdf, 0xb9, 0x72,
    0x07, 0xb5, 0x7e, 0x95, 0xb6, 0xc7, 0x76, 0x9a, 0xff, 0x3e, 0x6f, 0xe7, 0xa4, 0x4b, 0x9b, 0x97,
    0xf6, 0x3d, 0x63, 0xbc, 0xfe, 0x38, 0x40, 0x43, 0x25, 0x6b, 0x06, 0x12, 0x96, 0xf8, 0x35, 0x9c,
    0x1b, 0xfa, 0x3c, 0x3f, 0x3e, 0xab, 0x2c, 0x2a, 0xb7, 0x75, 0xae, 0xc2, 0x2d, 0x44, 0xd0, 0xa6,
    0xab, 0xdb, 0x29, 0x59, 0xdf, 0x75, 0x4d, 0x5d, 0xa8, 0xa5, 0xca, 0x44, 0x82, 0x9a, 0x02, 0x82,
    0xa6, 0xa8, 0x95, 0x6f, 0x45, 0x00, 0x17, 0xb2, 0x51, 0xcf, 0x45, 0x84, 0x54, 0xc9, 0x07, 0x99,
    0x25, 0xdb, 0xf7, 0xa4, 0xe7, 0x7f, 0x20, 0x91, 0x06, 0x68, 0x62, 0x9d, 0xd1, 0x5c, 0xda, 0x35,
    0xda, 0xc9, 0x17, 0xcb, 0xaa, 0xe8, 0x1e, 0x03, 0xf5, 0xeb, 0x31, 0xfc, 0x25, 0xd2, 0x56, 0x25,
    0xea, 0xf8, 0x7b, 0x4e, 0x0a, 0xdc, 0xe8, 0x7f, 0x6d, 0xd4, 0x0f, 0x47, 0xa9, 0x99, 0x69, 0xc2,
    0x54, 0x14, 0x82, 0x12, 0xb1, 0x84, 0x2b, 0x1c, 0x4d, 0xc1, 0x91, 0xd0, 0x4a, 0x26, 0x39, 0xa0,
    0x7d, 0x8e, 0x48, 0x67, 0x97, 0x3b, 0x0f, 0x17, 0x89, 0x42, 0x5a, 0x3c, 0xe0, 0xec, 0x0e, 0xdf,
    0x2e, 0xf0, 0xf9, 0x0a, 0x3d, 0x31, 0x42, 0x1b, 0x49, 0xe1, 0xe7, 0x6b, 0x37, 0x14, 0x97, 0xd5,
    0x4c, 0xb5, 0x08, 0x9d, 0x4f, 0x6c, 0x05, 0xa3, 0xe6, 0xa7, 0x4e, 0x71, 0x39, 0xf4, 0x3a, 0x6b,
    0xd4, 0x91, 0x8d, 0x15, 0x5e, 0x22, 0xb1, 0x48, 0x4d, 0x26, 0x1d, 0xca, 0x09, 0xfa, 0xd2, 0xe0,
    0x3f, 0x31, 0xe9, 0x05, 0xce, 0x55, 0x56, 0xdc, 0x79, 0x34, 0xe7, 0x54, 0x2f, 0xec, 0x0e, 0xfa,
    0x3d, 0x5e, 0x7b, 0x44, 0xbb, 0x42, 0x59, 0x00, 0xfb, 0x47, 0x89, 0x82, 0x78, 0x4b, 0xf0, 0x95,
    0x8b, 0xd5, 0xa8, 0xeb, 0x2c, 0x92, 0xe8, 0x38, 0x20, 0x03, 0xd8, 0xf9, 0x6e, 0x51, 0x9b, 0xb3,
    0xf6, 0x2f, 0x2d, 0xa4, 0xcb, 0xd8, 0x64, 0x0b, 0x3b, 0x0b, 0x3f, 0xa9, 0x28, 0xea, 0xcd, 0x6e,
    0xec, 0xb8, 0xd0, 0xef, 0xde, 0x5e, 0x6c, 0x2e, 0xde, 0xb5, 0x69, 0xad, 0x62, 0xe9, 0xbf, 0x00,
    0x1f, 0x98, 0x48, 0x24, 0xa8, 0x51, 0xc9, 0xf5, 0x85, 0x03, 0xae, 0x57, 0x0c, 0xa6, 0x53, 0x24,
    0x4f, 0x4e, 0x9f, 0x9d, 0xbf, 0x6b, 0x6f, 0xf0, 0xfa, 0xe8, 0xf8, 0xd3, 0x2f, 0xfe, 0x73, 0xde,
    0xde, 0x9c, 0xb5, 0x61, 0x01, 0xa3, 0xc8, 0x9c, 0x81, 0xe2, 0x07, 0xf4, 0xbb, 0x2e, 0x0b, 0xce,
    0x6f, 0x8a, 0x60, 0x60, 0xae, 0xcc, 0xdd, 0x64, 0xf1, 0x67, 0x8a, 0x9a, 0xb1, 0x30, 0xab, 0xb9,
    0xe6, 0x01, 0xd8, 0x0d, 0x8d, 0xf2, 0x84, 0x53, 0xa8, 0x38, 0x7e, 0x1e, 0x81, 0xb3, 0xf0, 0xf6,
    0xa2, 0x0d, 0x6a, 0x94, 0x49, 0x7c, 0x5a, 0xc8, 0x0c, 0x23, 0x0e, 0xef, 0x3d, 0xda, 0xaf, 0xed,
    0xfe, 0x57, 0x94, 0x6f, 0x22, 0xbf, 0x94, 0x8a, 0x2b, 0xef, 0xbb, 0xe9, 0x3d, 0x81, 0x2b, 0x33,
    0x2e, 0x74, 0xec, 0xe9, 0xe9, 0xf5, 0x9e, 0x47, 0x75, 0x6e, 0xd1, 0x19, 0x9d, 0x1d, 0x1f, 0xa1,
    0xf5, 0x8f, 0xb2, 0x54, 0x25, 0x06, 0x59, 0xe1, 0x9c, 0xb4, 0xdc, 0xf0, 0x39, 0xc6, 0x62, 0xf6,
    0xf5, 0x03, 0xb8, 0x9b, 0x1e, 0x0c, 0xa2, 0x40, 0x8d, 0x99, 0xe9, 0x44, 0xc6, 0xbf, 0xdc, 0x1e,
    0xa1, 0xbe, 0x9c, 0x3a, 0x64, 0x7e, 0xad, 0xec, 0x0a, 0x19, 0xcf, 0x55, 0x92, 0x88, 0x62, 0xae,
    0x99, 0x54, 0x60, 0xe3, 0xc9, 0xc9, 0x9f, 0x91, 0xd2, 0x67, 0x06, 0xfe, 0xdf, 0x19, 0xbd, 0x39,
    0x70, 0xfa, 0x37, 0xfa, 0x8e, 0xf6, 0x6d, 0x87, 0x7c, 0xea, 0x2a, 0x89, 0xd7, 0x1a, 0xdb, 0x95,
    0x17, 0x86, 0xc9, 0xb1, 0x7f, 0xaa, 0x75, 0x43, 0xb9, 0x2c, 0xf0, 0x5b, 0x2a, 0xd0, 0xf7, 0xcf,
    0x90, 0x7f, 0x2c, 0xb1, 0x4f, 0x0f, 0xff, 0x94, 0x76, 0xbd, 0xfd, 0x69, 0x59, 0x05, 0x2d, 0xa1,
    0xe9, 0x62, 0xac, 0x0b, 0x5e, 0xf2, 0x47, 0x02, 0x22, 0xa8, 0x9d, 0x6f, 0xfc, 0x2a, 0x37, 0xa8,
    0x6c, 0xf2, 0xf4, 0x2d, 0xf5, 0x3e, 0xdf, 0xf6, 0x26, 0x83, 0x9b, 0xde, 0x68, 0x16, 0x0e, 0x2f,
    0x11, 0x93, 0x06, 0xc5, 0x54, 0xc9, 0x95, 0x8b, 0x85, 0xa3, 0x64, 0x26, 0xf9, 0x79, 0x21, 0xc5,
    0x7d, 0x40, 0xe3, 0xc5, 0xc2, 0x85, 0x00, 0x57, 0x07, 0x41, 0xed, 0xe2, 0x2f, 0x23, 0x23, 0xa2,
    0xc7, 0x47, 0x1f, 0x3b, 0xd5, 0x82, 0xac, 0x50, 0x59, 0x54, 0x66, 0x9b, 0x4a, 0xd7, 0x50, 0x73,
    0x9e, 0x94, 0x05, 0x48, 0x2d, 0x2a, 0xb4, 0x31, 0x8d, 0x7a, 0x26, 0xc1, 0x9e, 0x73, 0x64, 0xdf,
    0x5c, 0x92, 0x49, 0xb5, 0x06, 0xb5, 0x41, 0x11, 0x18, 0x10, 0xa4, 0x2c, 0x4e, 0xbe, 0xef, 0x56,
    0x0b, 0x4b, 0xa4, 0x34, 0x46, 0x61, 0xf8, 0x76, 0xd8, 0xfe, 0x9c, 0x1f, 0xc8, 0x8b, 0xcf, 0x27,
    0x2f, 0x39, 0x87, 0xb2, 0x61, 0x77, 0x60, 0x79, 0xa1, 0xc8, 0xb2, 0xf0, 0x48, 0x3b, 0xd3, 0x86,
    0x32, 0x30, 0xec, 0xe9, 0x0a, 0x0b, 0xee, 0xab, 0xce, 0xac, 0x48, 0x1a, 0x75, 0x19, 0x2f, 0xa5,
    0x79, 0x12, 0x32, 0x8d, 0xb4, 0x65, 0x50, 0x74, 0xf7, 0x2d, 0x7d, 0x1a, 0x74, 0x7b, 0xaf, 0x77,
    0xb5, 0x3b, 0x98, 0x39, 0x60, 0x7c, 0xc7, 0xd0, 0xce, 0x97, 0xbf, 0x69, 0x06, 0xe9, 0x38, 0xc2,
    0x6e, 0x51, 0xa2, 0x18, 0x95, 0x9a, 0x80, 0xdd, 0x62, 0x01, 0x8a, 0x87, 0x2d, 0x5d, 0xdf, 0x7e,
    0x84, 0x94, 0x12, 0x31, 0xa7, 0xe2, 0x9f, 0x81, 0xef, 0x73, 0x5d, 0x25, 0xb9, 0x45, 0x07, 0x33,
    0x3f, 0x8e, 0x7e, 0xdd, 0x0b, 0x43, 0x6a, 0x5e, 0x4b, 0x34, 0xa5, 0x2d, 0xa0, 0x1d, 0x7b, 0x88,
    0x9f, 0xc2, 0xf0, 0xe4, 0x92, 0x96, 0xfe, 0xb7, 0x2d, 0x71, 0x4a, 0x5c, 0x48, 0x06, 0xe8, 0x9d,
    0x32, 0x49, 0x50, 0x58, 0xc8, 0x40, 0x9a, 0xde, 0xfb, 0xa5, 0xb8, 0xab, 0xa9, 0x17, 0x66, 0x95,
    0x7a, 0x0d, 0xa8, 0x39, 0xd2, 0xa7, 0x0f, 0xca, 0xe0, 0xf1, 0x34, 0x42, 0x1b, 0x2c, 0xdd, 0x1c,
    0xa9, 0x54, 0x7d, 0x15, 0xac, 0x2a, 0xcc, 0x5e, 0x02, 0xb1, 0xa2, 0x62, 0xbc, 0x93, 0xda, 0xd0,
    0xed, 0xef, 0x42, 0xc4, 0xaa, 0x84, 0xb2, 0x5d, 0x80, 0x3d, 0x58, 0xc8, 0x40, 0x0e, 0xc6, 0x12,
    0xb5, 0x81, 0xae, 0xe4, 0x61, 0xc4, 0xee, 0x57, 0xd6, 0x26, 0x50, 0x37, 0x95, 0x25, 0xf4, 0x5c,
    0x81, 0x3d, 0x5d, 0xa9, 0x36, 0x7a, 0x22, 0xda, 0xa0, 0xf5, 0x0f, 0xe2, 0x7e, 0xaf, 0xe8, 0x79,
    0x49, 0x53, 0xf3, 0x6c, 0x73, 0xf2, 0xf8, 0xfd, 0xf9, 0xe6, 0xd2, 0x6f, 0x16, 0x6e, 0x5d, 0x27,
    0xf2, 0xa5, 0x0b, 0x70, 0x99, 0x80, 0xfe, 0x70, 0x8c, 0xef, 0x01, 0xcb, 0x84, 0xfb, 0x63, 0xbc,
    0x27, 0x1d, 0x9a, 0x6f, 0x69, 0x2f, 0xdd, 0x67, 0x87, 0x9b, 0xc1, 0x31, 0xee, 0x05, 0x70, 0xa3,
    0x42, 0x19, 0xe8, 0x9d, 0x79, 0xa2, 0xbe, 0x94, 0x12, 0x11, 0x59, 0xa1, 0x12, 0x66, 0x1b, 0x84,
    0x8f, 0x8e, 0x6b, 0xd4, 0xdb, 0xa7, 0x67, 0x3f, 0x0a, 0xfb, 0x6e, 0x43, 0xcd, 0xcf, 0x20, 0xd8,
    0x03, 0x2f, 0xa5, 0x02, 0x21, 0x51, 0xa5, 0x43, 0x1b, 0x75, 0x6e, 0x3a, 0xc4, 0x0c, 0x7d, 0x08,
    0x69, 0xf2, 0x57, 0xd0, 0xa7, 0x07, 0x51, 0xff, 0xf4, 0x12, 0x44, 0xcd, 0x5c, 0x83, 0xa8, 0x5f,
    0xcf, 0x95, 0xef, 0x6e, 0x37, 0xd3, 0x07, 0xc0, 0xf5, 0x0a, 0x7f, 0x3d, 0x87, 0x64, 0x82, 0x1e,
    0x8f, 0x82, 0xda, 0x87, 0xea, 0xd4, 0x33, 0x3c, 0xb6, 0x43, 0xd0, 0x8d, 0x99, 0x51, 0xae, 0x2d,
    0x7e, 0x0c, 0x76, 0x56, 0xbc, 0x80, 0xeb, 0x27, 0xfb, 0x9f, 0x01, 0xdf, 0x88, 0x0c, 0xdd, 0xb5,
    0x6b, 0x82, 0x63, 0xf4, 0xd2, 0xa0, 0x27, 0xc2, 0xd1, 0x60, 0x3a, 0xf6, 0x72, 0x64, 0xd6, 0xfb,
    0x4c, 0x57, 0x83, 0xe1, 0xac, 0x37, 0xd9, 0xdf, 0x4c, 0x49, 0xcc, 0xb1, 0x94, 0xd0, 0x5b, 0xd7,
    0xbc, 0x9b, 0x32, 0x6c, 0xd4, 0xb3, 0xf6, 0x69, 0x51, 0xe2, 0x74, 0x22, 0x60, 0x1c, 0xc4, 0x80,
    0xca, 0xcd, 0x26, 0x03, 0x8a, 0x21, 0x5b, 0xb9, 0x71, 0x3f, 0x0c, 0x86, 0x8d, 0xfa, 0xab, 0xb3,
    0xa0, 0x4d, 0x73, 0x50, 0xfb, 0xc9, 0xbe, 0x52, 0xc7, 0x96, 0xe8, 0x60, 0xc8, 0xed, 0xa2, 0x47,
    0x97, 0xc3, 0x80, 0x66, 0x7c, 0xcf, 0xc1, 0x1f, 0x6e, 0xff, 0xdd, 0xf5, 0x2d, 0x81, 0xf2, 0x07,
    0xa5, 0x7d, 0x08, 0x3b, 0xbf, 0xbd, 0xea, 0x8e, 0x3f, 0x8d, 0x70, 0x4d, 0xc8, 0xa0, 0x80, 0x45,
    0xb4, 0x62, 0x62, 0xe7, 0xcb, 0x05, 0x0b, 0x67, 0x50, 0x20, 0xd2, 0xe5, 0xca, 0xdf, 0x3f, 0x3e,
    0xc8, 0x4b, 0xf1, 0x92, 0x45, 0x2e, 0xcb, 0xfc, 0x16, 0x1d, 0x50, 0x78, 0x4f, 0x1a, 0x7f, 0x3b,
    0x3a, 0xba, 0xf7, 0x02, 0x37, 0xc6, 0x25, 0x87, 0x5b, 0x9a, 0xbd, 0xc5, 0x80, 0x3d, 0xc5, 0xeb,
    0xf6, 0x66, 0xe1, 0x60, 0xd8, 0xeb, 0x5e, 0x1e, 0x61, 0x45, 0xdb, 0x08, 0xf3, 0x44, 0xe3, 0xab,
    0x2b, 0x08, 0x07, 0x18, 0x6c, 0x71, 0x00, 0x5e, 0x57, 0x2f, 0xc0, 0x34, 0x4e, 0x5c, 0x73, 0x85,
    0xc9, 0x89, 0x8a, 0x0e, 0xfa, 0x99, 0xc1, 0xd1, 0xd7, 0xcf, 0xc1, 0xef, 0xbe, 0x81, 0xcb, 0x71,
    0x00, 0x7c, 0x67, 0xbd, 0xb2, 0x80, 0xef, 0xb1, 0x01, 0x4b, 0x95, 0xc4, 0x2d, 0xac, 0x00, 0xbb,
    0xd6, 0xc5, 0x7d, 0x0b, 0x53, 0x39, 0x2f, 0x71, 0x7b, 0xa9, 0x4d, 0xdd, 0x76, 0x46, 0x72, 0x70,
    0xc7, 0xea, 0x5e, 0xfe, 0xd7, 0xec, 0x1f, 0x0d, 0x78, 0xd1, 0xb1, 0x0c, 0x5b, 0x02, 0x68, 0xee,
    0xae, 0xaf, 0x1f, 0x86, 0x78, 0xfa, 0x93, 0x53, 0x7c, 0x80, 0x30, 0x57, 0x99, 0x44, 0x1f, 0x36,
    0xdd, 0x13, 0xaa, 0x05, 0x56, 0xd3, 0x84, 0x8e, 0x8a, 0x79, 0x20, 0x9d, 0x30, 0x60, 0xa9, 0x6d,
    0xc0, 0x85, 0xdf, 0x05, 0x8b, 0x12, 0x5c, 0xba, 0x68, 0x8e, 0xb2, 0x71, 0x19, 0xca, 0x74, 0x6e,
    0xaa, 0x5b, 0xd8, 0xf0, 0xcd, 0xab, 0xc9, 0x1b, 0x96, 0x98, 0x50, 0x4f, 0x3a, 0xc5, 0xd8, 0xa7,
    0x73, 0x1d, 0x50, 0xe8, 0x76, 0x71, 0xd8, 0xe9, 0xf4, 0x6e, 0x67, 0xad, 0x03, 0x4b, 0xe2, 0x26,
    0x65, 0x1d, 0x11, 0x6f, 0x75, 0x49, 0x6b, 0x48, 0x8b, 0x2a, 0x35, 0x85, 0x4c, 0xa4, 0x30, 0x7c,
    0x0d, 0x92, 0x69, 0x50, 0xfb, 0xd8, 0xbd, 0x09, 0xe9, 0x7c, 0xd7, 0x5a, 0xb1, 0x5c, 0x08, 0x2c,
    0x7e, 0x90, 0xbd, 0x57, 0xdc, 0x3e, 0xf9, 0xbc, 0xd8, 0x40, 0x8a, 0x33, 0x94, 0x03, 0xa1, 0xb8,
    0xd1, 0x12, 0x39, 0x44, 0x24, 0x04, 0x1d, 0xb7, 0xea, 0xc2, 0x7f, 0x9b, 0xea, 0x18, 0xbd, 0x09,
    0x21, 0x86, 0x54, 0xe1, 0xf6, 0x8a, 0x88, 0x19, 0x31, 0x82, 0x0b, 0x3a, 0x91, 0xff, 0xc2, 0x22,
    0xd8, 0xe2, 0xb3, 0xd4, 0x49, 0x0e, 0x26, 0x33, 0xe4, 0x69, 0xca, 0xf7, 0x3a, 0x74, 0x54, 0xb2,
    0x65, 0x1c, 0x4b, 0xf7, 0x32, 0x07, 0x8d, 0x55, 0x1e, 0x19, 0xf1, 0xc0, 0xf8, 0xd3, 0x4e, 0x38,
    0x1a, 0x0d, 0x46, 0xd7, 0x41, 0xc0, 0xdb, 0x69, 0x25, 0xa3, 0x7b, 0x1e, 0x53, 0x66, 0x44, 0x8a,
    0x95, 0xb9, 0xc7, 0xed, 0x15, 0x03, 0x6e, 0xbc, 0xae, 0x3d, 0xb0, 0x1b, 0x1f, 0x86, 0xa6, 0x9b,
    0xc8, 0x44, 0x94, 0x59, 0xb4, 0xf2, 0x3f, 0x76, 0x7a, 0xd4, 0xef, 0x62, 0x1a, 0xd6, 0x3c, 0x93,
    0x66, 0x0d, 0xf6, 0x53, 0xb8, 0x55, 0xaa, 0x94, 0x25, 0x28, 0xe2, 0xaa, 0xce, 0x8c, 0xef, 0x7a,
    0x93, 0x4f, 0x93, 0xc1, 0xac, 0x37, 0xa5, 0x7e, 0x38, 0x1c, 0x57, 0xa7, 0xa6, 0xe1, 0x5d, 0x6f,
    0x0a, 0x0f, 0x6e, 0x5d, 0x47, 0x84, 0x0e, 0xc1, 0x0a, 0x48, 0x57, 0x7f, 0x1c, 0xdb, 0x92, 0xd7,
    0xdc, 0xee, 0x2e, 0x55, 0x42, 0xc7, 0x25, 0x18, 0x7f, 0x74, 0x03, 0xae, 0x03, 0x90, 0xd6, 0x89,
    0xeb, 0xeb, 0x42, 0x3a, 0x0d, 0x8a, 0xb3, 0x0c, 0x47, 0x83, 0x9b, 0xdb, 0xf1, 0x64, 0x06, 0xd0,
    0x51, 0xe5, 0x30, 0xa6, 0x00, 0x33, 0x31, 0x47, 0xd2, 0xdc, 0x42, 0x8d, 0xf7, 0x85, 0x5e, 0x60,
    0xb0, 0x4d, 0x2e, 0xe1, 0xe4, 0x22, 0xd1, 0x88, 0x94, 0xc1, 0x30, 0x2c, 0x2d, 0xf2, 0x6a, 0xd9,
    0x11, 0x95, 0x4f, 0x09, 0x67, 0x03, 0xb4, 0x96, 0x62, 0xc5, 0x09, 0x47, 0x6d, 0x70, 0x72, 0x29,
    0xc1, 0x24, 0xcd, 0xf1, 0xe7, 0xf1, 0xf4, 0x64, 0xb7, 0x02, 0xdc, 0x5a, 0x99, 0xde, 0x74, 0x48,
    0x94, 0xc0, 0xc7, 0xc6, 0x8e, 0x9c, 0x0d, 0x14, 0x0b, 0xbb, 0x07, 0x9c, 0xd2, 0x7c, 0x09, 0x82,
    0x37, 0x50, 0xc6, 0x7a, 0xc3, 0xd7, 0x9e, 0xe5, 0xb8, 0xca, 0x54, 0x5a, 0x3e, 0xf3, 0x8f, 0x2f,
    0x6c, 0xe8, 0x33, 0x08, 0x1a, 0x43, 0xfe, 0xe6, 0x7b, 0xd6, 0x6e, 0xff, 0x82, 0x54, 0x2f, 0x8e,
    0xbd, 0x46, 0x1c, 0xfd, 0x6e, 0x97, 0xe4, 0x26, 0xc2, 0x41, 0x90, 0x1b, 0x2c, 0x78, 0x4b, 0xe0,
    0x7d, 0xf7, 0xaf, 0xe3, 0x83, 0x23, 0x47, 0x8e, 0x61, 0xfd, 0x12, 0x48, 0xd0, 0x63, 0xba, 0x51,
    0x67, 0x74, 0x4f, 0xca, 0x15, 0x02, 0xae, 0x12, 0xbe, 0x91, 0x21, 0xfe, 0x3b, 0x27, 0x7b, 0xbc,
    0xd4, 0xa9, 0x5e, 0x67, 0xfd, 0xb5, 0x48, 0xe7, 0x4a, 0x62, 0x3f, 0x3d, 0xc5, 0x6f, 0xd4, 0xbd,
    0x81, 0xca, 0xe9, 0x6f, 0xc0, 0xbe, 0x7d, 0x7b, 0x04, 0xfb, 0x8d, 0xcc, 0x3f, 0x28, 0x41, 0xe1,
    0x2c, 0x44, 0x9a, 0x43, 0x57, 0xe5, 0x83, 0xf3, 0x7f, 0x82, 0xed, 0x5c, 0xfe, 0x1f,
};
/* DISK SPEED help (#786): one string per value, then one per state (diskmode.h UD_ST_*; the row shows a state's string instead of the value's) */
static const char s_drv_e[] UI_A2 = "E:";
static const char s_drv_c[] UI_A2 = "C:";
static const char s_drv_f[] UI_A2 = "F:";
static const char s_drv_g[] UI_A2 = "G:";
static const char s_drv_h[] UI_A2 = "H:";
static const char s_drv_i[] UI_A2 = "I:";
static const char s_drv_j[] UI_A2 = "J:";
static const char s_drv_k[] UI_A2 = "K:";
static const char s_drv_l[] UI_A2 = "L:";
static const char s_drv_m[] UI_A2 = "M:";
static const char s_drv_n[] UI_A2 = "N:";
static const char s_none_found[] UI_A2 = "NONE FOUND";
static const char s_lbl_svdrv[] UI_A2 = "SOURCE DRIVE:";
static const char s_act_svrst[] UI_A2 = "RESTART TO APPLY";
static const char s_act_svcnf[] UI_A2 = "CONFIRM IMPORT";
static const char s_act_svcan[] UI_A2 = "CANCEL";
static const char s_lbl_disk[] UI_A2 = "DISK SPEED:";
static const char s_lbl_res_menu[] UI_A2 = "RESOLUTION (MENU):";
static const char s_lbl_res_sp[] UI_A2 = "RESOLUTION (SP):";
static const char s_lbl_res_mp[] UI_A2 = "RESOLUTION (MP):";
static const char s_lbl_msaa_menu[] UI_A2 = "ANTI-ALIASING (MENU):";
static const char s_lbl_msaa_sp[] UI_A2 = "ANTI-ALIASING (SP):";
static const char s_lbl_msaa_mp[] UI_A2 = "ANTI-ALIASING (MP):";
static const char s_lbl_stats[] UI_A2 = "STATS OVERLAY:";
static const char s_lbl_shot[] UI_A2 = "SCREENSHOT KEYS:";
static const char s_lbl_vsync_menu[] UI_A2 = "VSYNC (MENU):";
static const char s_lbl_fps_menu[] UI_A2 = "FRAME RATE (MENU):";
static const char s_lbl_dyn_menu[] UI_A2 = "DYNAMIC RES (MENU):";
static const char s_lbl_dyn_sp[] UI_A2 = "DYNAMIC RES (SP):";
static const char s_lbl_dyn_mp[] UI_A2 = "DYNAMIC RES (MP):";
static const char s_lbl_dyn_max[] UI_A2 = "DYN RES MAX:";
static const char s_lbl_dyn_min[] UI_A2 = "DYN RES MIN:";
static const char s_lbl_aniso[] UI_A2 = "ANISO:";
static const char s_lbl_tfilt[] UI_A2 = "TEX FILTER:";
static const char s_lbl_tfilt_adapt[] UI_A2 = "ADAPTIVE TEXTURING:";
static const char s_lbl_popts[] UI_A2 = "ADAPTIVE QUALITY:";
static const char s_lbl_fps_sp[] UI_A2 = "FRAME RATE (SP):";
static const char s_lbl_fps_mp[] UI_A2 = "FRAME RATE (MP):";
static const char s_lbl_vsync_sp[] UI_A2 = "VSYNC (SP):";
static const char s_lbl_vsync_mp[] UI_A2 = "VSYNC (MP):";
static const char s_lbl_fan_floor[] UI_A2 = "MIN FAN SPEED:";
static const char s_lbl_temp_cpu[] UI_A2 = "CPU TEMP TARGET:";
static const char s_lbl_temp_board[] UI_A2 = "BOARD TEMP TARGET:";
static const char s_lbl_temp_hdd[] UI_A2 = "HDD TEMP TARGET:";
const char s_item[] UI_A2 = "MOD OPTIONS";
const char s_item_desc[] UI_A2 = "Halo HD mod settings\r\n\r\nCurrent Profile:";

/* ---------------------------------------------------------------------------
 * Value lists: u32 count, then count string pointers. list_msaa / help_msaa are in DISPLAY order (cheapest to most expensive GPU cost);
 * the ini value (set_msaa_*, the index into ms_types / ms_ss / ms_samples in 30_res_modes.asm) stays append-only; aa_p2i maps a spinner
 * position to the ini value, aa_i2p back (mod_opts_init / mod_opts_save / aa_menu_skip). Ini value 10, position 2 loads as SEAM (ini_load).
 * ------------------------------------------------------------------------- */
#define UI_LIST(name, n, ...) \
    static const struct { u32 count; const char *s[n]; } name UI_A4 = { n, { __VA_ARGS__ } }; \
    _Static_assert(sizeof((const char *[]){ __VA_ARGS__ }) == (n) * sizeof(u32), #name " count")

UI_LIST(list_res,   4, s_480wide, s_720p, s_1080i, s_1080if);
UI_LIST(list_onoff, 2, s_off, s_on);
UI_LIST(list_msaa, 10, s_off, s_seam, s_2x, s_2xq, s_2xss, s_2xssh, s_4x, s_4xg, s_4xss, s_4xssg);
UI_LIST(list_aniso, 4, s_off, s_2x, s_4x, s_8x);
UI_LIST(list_tfilt, 3, s_off, s_bil, s_tri);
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
UI_LIST(list_svdrv, 12, s_drv_e, s_drv_c, s_drv_f, s_drv_g, s_drv_h, s_drv_i, s_drv_j, s_drv_k, s_drv_l, s_drv_m, s_drv_n, s_none_found);   /* SAVE IMPORT: scan order + NONE FOUND */
UI_LIST(list_fan,   9, s_fan_auto, s_p20, s_p30, s_p40, s_p50, s_p60, s_p70, s_p80, s_p100);
UI_LIST(list_tcpu,  5, s_c50, s_c55, s_c60, s_c65, s_c70);
UI_LIST(list_tboard, 5, s_c45, s_c50, s_c55, s_c60, s_c65);
UI_LIST(list_thdd,  5, s_c40, s_c45, s_c50, s_c55, s_c60);

/* the list table: index = list id (the order mod_options' list ids and AA_LIST_ID name) */
const u32 *const mod_lists[UI_LIST_COUNT] UI_A4 = {
    (const u32 *)&list_res, (const u32 *)&list_onoff, (const u32 *)&list_msaa, (const u32 *)&list_aniso, (const u32 *)&list_shot,
    (const u32 *)&list_fps, (const u32 *)&list_dmax, (const u32 *)&list_dmin, (const u32 *)&list_tfilt, (const u32 *)&list_stats,
    (const u32 *)&list_vsync, (const u32 *)&list_disk, (const u32 *)&list_svdrv,
    (const u32 *)&list_fan, (const u32 *)&list_tcpu, (const u32 *)&list_tboard, (const u32 *)&list_thdd,
};
_Static_assert(sizeof(mod_lists) / sizeof(mod_lists[0]) == 17, "MOD_LIST_COUNT");

const u8 aa_p2i[10] UI_A2 = { 0, 9, 1, 3, 5, 6, 2, 4, 7, 8 };   /* spinner position -> ini value */
const u8 aa_i2p[10] UI_A2 = { 0, 2, 6, 3, 7, 4, 5, 8, 9, 1 };   /* ini value -> spinner position */

/* ---------------------------------------------------------------------------
 * The settings (persisted in halo_hd.ini): the value = the index into the option's list. One u8 each, so the knob scan sees every one.
 * ------------------------------------------------------------------------- */
u8 set_res_menu = 1;                    /* 720P (index into list_res: 0=480P WIDE, 1=720P, 2=1080I) */
u8 set_res_sp = 1;
u8 set_res_mp = 1;
u8 set_msaa_menu;                       /* OFF */
u8 set_msaa_sp;
u8 set_msaa_mp;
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
u8 set_aniso;                           /* #1217: ANISO 0=OFF, 1=2X, 2=4X, 3=8X */
u8 set_tfilt;                           /* #1374: retired from menu (global BIL removed; ini slot kept for ABI) */
u8 set_tfilt_adapt;                     /* #1374: retired from menu (folded into ADAPTIVE QUALITY; ini slot kept for ABI) */
u8 set_pstats;                          /* PERF STATS overlay (GPU timing) */
u8 set_popts = 1;                       /* governor ADAPTIVE QUALITY (-> g_popts_on; default ON) */
u8 set_occ = 1;                         /* #1217: internal always-on culler byte (removed from MOD OPTIONS menu) */
u8 set_fps;                             /* EFFECTIVE */
u8 set_vsync;                           /* EFFECTIVE */
u8 g_ip_en = 1;                         /* governor interpolation always on (internal, A/B slot target) */
u8 set_dyn;                             /* EFFECTIVE DYNAMIC RES for the map type (ui_map_pick; appended after the last setting: PC readers use the offsets) */
u8 set_disk;                            /* DISK SPEED, the saved choice: the list index, UDMA 2 + value (ini disk_speed; diskmode.c applies it at the start, #786) */
u8 set_disk_try;                        /* not a row: ini disk_try, 1 from the save of a raised mode until the first level loaded at it (diskmode.h) */
u8 set_fan_floor = 3;                   /* COOLING & FAN: 0=STOCK AUTO, 1=20%, 2=30%, 3=40% (default) .. 8=100% */
u8 set_temp_cpu = 2;                    /* 50 + idx*5 C (default 2 = 60C) */
u8 set_temp_board = 2;                  /* 45 + idx*5 C (default 2 = 55C) */
u8 set_temp_hdd = 2;                    /* 40 + idx*5 C (default 2 = 50C) */
static u8 sv_ui_dummy;                  /* SAVE IMPORT rows never persist to halo_hd.ini (live state lives in g_ui_scratch) */
#if defined(TELEM) || defined(PLAYTEST)
u8 set_sim64;                           /* #1367: 64MB SIM (0=OFF, 1=ON; PLAYTEST|TELEM only, 0 release bytes) */
static const char s_lbl_sim64[] UI_A2 = "64MB SIM";
#endif

/* ---------------------------------------------------------------------------
 * Help tables: one string per VALUE of the option's list (same order). The bottom help line shows help[value] for the focused row
 * (engine gdi 17: index = sum(item counts of rows above) + current value).
 * ------------------------------------------------------------------------- */
static const u16 help_res_menu[] UI_A2 = { H_RN2, H_RN3, H_RN4, H_RN5 };
static const u16 help_res_sp[] UI_A2   = { H_RS2, H_RS3, H_RS4, H_RS5 };
static const u16 help_res_mp[] UI_A2   = { H_RM2, H_RM3, H_RM4, H_RM5 };
static const u16 help_msaa[] UI_A2     = { H_AA0, H_AA9, H_AA1, H_AA3, H_AA5, H_AA6, H_AA2, H_AA4, H_AA7, H_AA8 };   /* display order (= list_msaa) */
static const u16 help_popts[] UI_A2    = { H_PO0, H_PO1 };
static const u16 help_aniso[] UI_A2    = { H_AN0, H_AN1, H_AN2, H_AN3 };
static const u16 help_tfilt[] UI_A2    = { H_TM0, H_TM1, H_TM2 };
static const u16 help_tfilt_adapt[] UI_A2 = { H_TA0, H_TA1 };
#if defined(TELEM) || defined(PLAYTEST)
static const u16 help_stats[] UI_A2    = { H_ST0, H_ST1, H_ST2, H_ST3 };
#else
static const u16 help_stats[] UI_A2    = { H_ST0, H_ST1, H_ST2 };
#endif
static const u16 help_shot[] UI_A2     = { H_SK0, H_SK1, H_SK2, H_SK3 };
static const u16 help_vsync[] UI_A2    = { H_VS1, H_VS3, H_VS2 };
static const u16 help_fps[] UI_A2      = { H_FP0, H_FP1 };
static const u16 help_dyn[] UI_A2      = { H_DY0, H_DY1 };
static const u16 help_dmax[] UI_A2     = { H_DX0, H_DX0, H_DX0, H_DX0, H_DX0 };
static const u16 help_dmin[] UI_A2     = { H_DN0, H_DN0, H_DN0, H_DN0, H_DN0, H_DN0, H_DN0, H_DN0, H_DN0 };
static const u16 help_disk[] UI_A2     = { H_DK0, H_DK1, H_DK1, H_DK1, H_DK1, H_DK0, H_DK0, H_DKU, H_DKL, H_DKT };   /* 7 values, then the states UNAVAIL, LOCK, FELL (UD_HELP_N) */
static const u16 help_svdrv[] UI_A2    = { H_SV_INIT, H_SV_INIT };
static const u16 help_fan[] UI_A2      = { H_FN0, H_FN1, H_FN1, H_FN1, H_FN1, H_FN1, H_FN1, H_FN1, H_FN1 };
static const u16 help_tcpu[] UI_A2     = { H_TC0, H_TC0, H_TC0, H_TC0, H_TC0 };
static const u16 help_tboard[] UI_A2   = { H_TB0, H_TB0, H_TB0, H_TB0, H_TB0 };
static const u16 help_thdd[] UI_A2     = { H_TH0, H_TH0, H_TH0, H_TH0, H_TH0 };

/* ---------------------------------------------------------------------------
 * The option registry: label, list id, setting byte, help table, ini key. 20 B per row (the asm indexes it by OPT_SZ).
 * ------------------------------------------------------------------------- */
struct ui_opt { const char *label; u32 list; u8 *set; const u16 *help; const char *key; };
_Static_assert(sizeof(struct ui_opt) == 20, "mod_options row: OPT_SZ (20_menu.asm), +4 list +8 setting +12 help +16 key");
_Static_assert(__builtin_offsetof(struct ui_opt, list) == 4 && __builtin_offsetof(struct ui_opt, set) == 8 &&
               __builtin_offsetof(struct ui_opt, help) == 12 && __builtin_offsetof(struct ui_opt, key) == 16, "mod_options row offsets");

#define UI_OPT(lbl, list, set, help, key) { lbl, list, &set, help, key }
const struct ui_opt mod_options[UI_OPT_COUNT] UI_A4 = {
    UI_OPT(s_lbl_res_menu,   0, set_res_menu,   help_res_menu, "rm3_menu"),
    UI_OPT(s_lbl_res_sp,     0, set_res_sp,     help_res_sp,   "rm3_sp"),
    UI_OPT(s_lbl_res_mp,     0, set_res_mp,     help_res_mp,   "rm3_mp"),
    UI_OPT(s_lbl_msaa_menu,  2, set_msaa_menu,  help_msaa,     "msaa_menu"),
    UI_OPT(s_lbl_msaa_sp,    2, set_msaa_sp,    help_msaa,     "msaa_sp"),
    UI_OPT(s_lbl_msaa_mp,    2, set_msaa_mp,    help_msaa,     "msaa_mp"),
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
    UI_OPT(s_lbl_aniso,      3, set_aniso,      help_aniso,    "aniso"),
    UI_OPT(s_lbl_tfilt,      8, set_tfilt,      help_tfilt,    "tfilt"),
    UI_OPT(s_lbl_tfilt_adapt,1, set_tfilt_adapt,help_tfilt_adapt, "tfilt_adapt"),
    UI_OPT(s_lbl_popts,      1, set_popts,      help_popts,    "adaptive_quality"),   /* governor ADAPTIVE QUALITY */
    UI_OPT(s_lbl_dyn_menu,   1, set_dyn_menu,   help_dyn,      "dynres_menu"),   /* appended (#514): ini key order = row order */
    UI_OPT(s_lbl_disk,      11, set_disk,       help_disk,     "disk_speed"),    /* appended (#786): DISK SPEED, on the ADVANCED page */
    UI_OPT(s_lbl_disk,       1, set_disk_try,   help_disk,     "disk_try"),      /* #786: on no page (no row, no spinner): it only gives the "trying" mark its ini line; 0 / 1 = OFF / ON of list 1 */
    UI_OPT(s_lbl_fan_floor, 13, set_fan_floor,  help_fan,      "fan_floor"),     /* appended (#1053): COOLING & FAN */
    UI_OPT(s_lbl_temp_cpu,  14, set_temp_cpu,   help_tcpu,     "temp_cpu"),
    UI_OPT(s_lbl_temp_board,15, set_temp_board, help_tboard,   "temp_board"),
    UI_OPT(s_lbl_temp_hdd,  16, set_temp_hdd,   help_thdd,     "temp_hdd"),
    UI_OPT(s_lbl_svdrv,     12, sv_ui_dummy,    help_svdrv,    0),               /* #772 S4: SAVE IMPORT drive spinner (key 0: never persisted in halo_hd.ini) */
#if defined(TELEM) || defined(PLAYTEST)
    UI_OPT(s_lbl_sim64,      1, set_sim64,      help_dyn,      0),               /* #1367: 64MB SIM session toggle (key 0: 0 release bytes) */
#endif
    /* Triple buffering and interpolation are always on. Dynamic resolution uses FRAME RATE; AA follows the mode, FULL STATS supplies
     * performance counters, and VSYNC SOFT controls top-band tearing. */
};
_Static_assert(sizeof(mod_options) / sizeof(mod_options[0]) == UI_OPT_COUNT, "UI_OPT_COUNT");

/* direct action rows (label-only, no spinner): UI_ACT(A_*) */
enum { A_SV_RESTART = 0, A_SV_CONFIRM = 1, A_SV_CANCEL = 2 };
struct ui_act { const char *label; u32 help; };   /* help = u16 offset into the inflated help blob (ui_help_z) */
static const struct ui_act mod_acts[3] UI_A4 = {
    { s_act_svrst, H_ACT_SVRST },
    { s_act_svcnf, H_ACT_SVCNF },
    { s_act_svcan, H_ACT_SVCAN },
};

/* ---------------------------------------------------------------------------
 * Pages: root + sub menus. A row is an option index (into mod_options) or UI_LINK(p) = a row that opens page p. Page 0 = root (opened by
 * the MOD OPTIONS item). A on a link row opens the page; A elsewhere = save this page + back.
 * ------------------------------------------------------------------------- */
enum {
    O_RES_MENU, O_RES_SP, O_RES_MP, O_MSAA_MENU, O_MSAA_SP, O_MSAA_MP, O_STATS, O_SHOT, O_VSYNC_MENU, O_VSYNC_SP, O_VSYNC_MP,
    O_FPS_MENU, O_FPS_SP, O_FPS_MP, O_DYN_SP, O_DYN_MP, O_DYN_MAX, O_DYN_MIN, O_ANISO, O_TFILT, O_TFILT_ADAPT, O_POPTS, O_DYN_MENU,
    O_DISK, O_DISK_TRY, O_FAN_FLOOR, O_TEMP_CPU, O_TEMP_BOARD, O_TEMP_HDD, O_SVIMP_DRV
#if defined(TELEM) || defined(PLAYTEST)
    , O_SIM64
#endif
};
_Static_assert(O_TEMP_HDD + 1u == 29u && O_SVIMP_DRV == 29u, "first 29 rows = MOD_OPT_COUNT (20_menu.asm ini-persisted)");
/* the root page: seven rows that open the sub pages (links only: ui_menu.c asserts it, the live-apply of a root row is gone) */
#define UI_ROOT_ROWS    UI_LINK(1), UI_LINK(2), UI_LINK(3), UI_LINK(4), UI_LINK(5), UI_LINK(6), UI_LINK(8)
#define UI_ROOT_N       7u
#define UI_ROOT_ALL_LINKS ((UI_LINK(1) & UI_LINK(2) & UI_LINK(3) & UI_LINK(4) & UI_LINK(5) & UI_LINK(6) & UI_LINK(8) & 0x8000u) != 0 && sizeof((const u32[]){ UI_ROOT_ROWS }) == UI_ROOT_N * sizeof(u32))
struct ui_page { const char *title; u32 link_help; u32 rows_n; u32 row[UI_PAGE_MAXR]; };   /* link_help = offset into the inflated help blob */
_Static_assert(sizeof(struct ui_page) == 40 && UI_PAGE_MAXR == 7, "mod_pages row: 12 + 4 * PAGE_MAXR (read by ui_menu.c / ui_inject.c)");
const struct ui_page mod_pages[UI_PAGE_COUNT] UI_A4 = {
    { s_item, H_LK0, UI_ROOT_N, { UI_ROOT_ROWS } },
    { s_pg_res, H_LK1, 3, { O_RES_MENU, O_RES_SP, O_RES_MP, 0, 0, 0, 0 } },
    { s_pg_aa, H_LK2, 4, { O_MSAA_MENU, O_MSAA_SP, O_MSAA_MP, O_ANISO, 0, 0, 0 } },
    { s_pg_fps, H_LK3, 6, { O_FPS_MENU, O_FPS_SP, O_FPS_MP, O_VSYNC_MENU, O_VSYNC_SP, O_VSYNC_MP, 0 } },
#if defined(TELEM) || defined(PLAYTEST)
    { s_pg_adv, H_LK4, 5, { O_POPTS, O_STATS, O_SHOT, O_DISK, O_SIM64, 0, 0 } },
#else
    { s_pg_adv, H_LK4, 4, { O_POPTS, O_STATS, O_SHOT, O_DISK, 0, 0, 0 } },
#endif
    { s_pg_dyn, H_LK5, 5, { O_DYN_MENU, O_DYN_SP, O_DYN_MP, O_DYN_MAX, O_DYN_MIN, 0, 0 } },
    { s_pg_svimp, H_LK6, 3, { O_SVIMP_DRV, UI_LINK(7), UI_ACT(A_SV_RESTART), 0, 0, 0, 0 } },
    { s_pg_svcnf, H_LK7, 2, { UI_ACT(A_SV_CONFIRM), UI_ACT(A_SV_CANCEL), 0, 0, 0, 0, 0 } },
    { s_pg_cool, H_LK8, 4, { O_FAN_FLOOR, O_TEMP_CPU, O_TEMP_BOARD, O_TEMP_HDD, 0, 0, 0 } },
};
_Static_assert(sizeof(mod_pages) / sizeof(mod_pages[0]) == 9, "PAGE_COUNT");
_Static_assert(O_MSAA_MENU == 3 && UI_AA_LIST == 2, "O_MSAA_MENU (ui_menu.c) / AA_LIST_ID (20_menu.asm, 60_debug_tools.asm)");
/* new-tag count the injection allocates (ui_inject.c K_TOTAL): K_PAGES + PAGE_COUNT * PAGE_K = (1 + 2 * lists) + pages * (6 + 2 * PAGE_MAXR) */
_Static_assert(1 + 2 * UI_LIST_COUNT + UI_PAGE_COUNT * (6 + 2 * UI_PAGE_MAXR) + 4 == 219, "K_TOTAL (ui_inject.c): the pages and lists, plus the 4 EXIT GAME tags (#802)");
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
    /* LEAVE GAME (#802/#897, D-arch-284): the confirm modal's three tags (cloned) and the main menu's row (edited in place; bitmap baked by H7BOOT) */
    { 905, UI_ERR "confirm_delete_profile_modal_fullscreen" },       /* TI_X_MODAL */
    { 906, 0 },                                                      /* TI_X_BOX: the modal's child (confirm_delete_profile), unnamed here */
    { 907, 0 },                                                      /* TI_X_TEXT: the box's first child (confirm_delete_profile_text_box) */
    { 911, UI_MM "main_menu_item_game_demos" },                      /* TI_X_ITEM: the GAME DEMOS row */
    { 0xFFFFFFFFu, 0 },
};
const char n_newtag[] UI_A2 = "ui\\mod720\\mod_options";                 /* the name of the injected ui tag */

#pragma GCC pop_options

/* ---- ui_map_pick (#513, D-arch-156): the registry's first accessor. res_request_for_map's one call per map change (inside its pushad frame):
 * picks the map type's setting of each per-map option, SP / MP / MENU (STK_MAP_TYPE 1 = MP, 2 = MENU, anything else = SP, as the asm did), writes
 * the effective bytes set_vsync, set_fps, set_texfilt and set_dyn (the map type's DYNAMIC RES, the main menu's own set_dyn_menu included: dyn_request tests it), and returns res | msaa << 8 for the
 * asm to range-check and request. Integer-only, runs once per map change. SIMD: rejected: scalar table lookup, runs once per map change. ---- */
static u8 *const map_pick[4][3] UI_A4 = {   /* {SP, MP, MENU} per option */
    { &set_res_sp,   &set_res_mp,   &set_res_menu },
    { &set_msaa_sp,  &set_msaa_mp,  &set_msaa_menu },
    { &set_vsync_sp, &set_vsync_mp, &set_vsync_menu },
    { &set_fps_sp,   &set_fps_mp,   &set_fps_menu },
};
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")
u32 ui_map_pick(void)
{
    u32 t = *(volatile u16 *)STK_MAP_TYPE;
    u32 i = t == 1u ? 1u : t == 2u ? 2u : 0u;
    static const u8 res_l2m[4] = { 2u, 3u, 4u, 7u };
    u32 res = res_l2m[*map_pick[0][i] & 3u];   /* list_res 0..3 -> res_modes[] 2=480P WIDE, 3=720P, 4=1080I, 7=1080I FIELD */
    set_vsync = *map_pick[2][i];
    set_dyn = i == 2u ? set_dyn_menu : i ? set_dyn_mp : set_dyn_sp;
    set_fps = (res == 7u && !set_dyn) ? 1u : *map_pick[3][i]; /* #1189: 1080I FIELD locks 60 FPS */
    return res | (u32)*map_pick[1][i] << 8;
}
#pragma GCC pop_options

/* ---- ui_ini_cap (#692, D-arch-205): fsx.c's ini cleaner asks, for every `key=value` line, how many values the key's list has: a value at
 * or past it never reaches the asm parser (the line becomes a comment, the setting keeps its default). The AA rows take one more (ini value 10
 * loads as GEAA, ini_load). 0 = not a registry key (the cleaner leaves those to their own readers). n = the key's length (no '='). Runs once
 * per boot, per ini line. Integer-only. SIMD: rejected: a short string compare over 29 rows, once per boot. ---- */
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
