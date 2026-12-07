/* fs_ini.c - the filesystem module's ini option text (#414, slice U4 of #55; D-arch-120: the filesystem module owns the ini; #included by occ.c
 * after shotfs.c, so it reads the ui registry of ui_opts.c). Ported from 60_debug_tools.asm (settings .ini): the ini text buffer and its
 * state words, the header comment, and the two walks over the MOD OPTIONS registry: the write (one `key=value` line per registry row) and
 * the parse (every line against every row's key). fsx.c fx_ini_load / fx_ini_save still read and write the file itself (bounded, cleaned,
 * crc32 trailer); the extra keys (screenshot_custom, debug_log, ...) stay in 60_debug_tools.asm ini_save / ini_extra_load until the 60 slices.
 * The asm keeps the names through `equ` aliases (g_ini_buf, g_ini_dirty, g_ini_loaded; the #370 pattern) and calls the two functions below
 * from ini_save / ini_load.
 *
 * The ini bytes are what the registry says: key order = row order, value = the setting byte in decimal, CR LF after each line. The parse
 * sees text fx_ini_clean made safe: a line is `key=<1..9 digits>` or a comment, so a number cannot wrap. A value past its list's count is
 * dropped (the setting keeps its value); an AA row's 10 (the retired SEAM ADAPTIVE) loads as GEAA (9) and the next save writes 9.
 * g_ini_buf is a C data object, so a GUARD build brackets it with the canaries of every C data section (the asm FR_GUARD pair is gone).
 * Work: once per boot and once per settings save, a few hundred byte compares; Integer-only (no SSE / MMX). SIMD: rejected (byte-wise
 * text parse of a 4 KB buffer, not hot). */
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")

#define FS_INI_RETIRED  10u             /* SEAM_RETIRED_IDX (30_res_modes.asm): the retired SEAM ADAPTIVE */

u32 g_ini_dirty;                        /* set by the menu / clear code: the main loop writes the ini and clears it */
u32 g_ini_loaded;                       /* option lines the parse accepted (the emulator tests read it) */
u8 g_ini_buf[4096] UI_A4;               /* the ini text, NUL terminated; fx_ini_load fills it, ini_save builds it, fx_ini_save writes it */
static const char s_ini_head[] =
    "; Halo HD mod settings (values are list indices, see mod menu)\r\n"
    "; GEAA contrast default: HIER (all builds)\r\n"
    "; AA: 9=GEAA (Geometric Edge AA)\r\n";

/* the header and one `key=value\r\n` line per registry row at d; the end pointer (the asm adds its extra keys there) */
u8 *fs_ini_put_opts(u8 *d)
{
    const struct ui_opt *r; u32 v; const char *s;
    for (s = s_ini_head; *s; s++) *d++ = (u8)*s;
    for (r = mod_options; r < mod_options + UI_OPT_COUNT; r++) {
        for (s = r->key; *s; s++) *d++ = (u8)*s;
        *d++ = '=';
        v = *r->set;                                                    /* a byte: one to three digits */
        if (v >= 100u) *d++ = (u8)('0' + v / 100u);
        if (v >= 10u) *d++ = (u8)('0' + v / 10u % 10u);
        *d++ = (u8)('0' + v % 10u);
        *d++ = 0x0D; *d++ = 0x0A;
    }
    return d;
}

/* every line of the NUL terminated text p against every row's key: `key=<digits>` sets the row's setting byte when the value is inside its list */
void fs_ini_parse_opts(const u8 *p)
{
    const struct ui_opt *r; u32 v, c; const u8 *s; const char *k;
    while (*p) {
        for (r = mod_options; r < mod_options + UI_OPT_COUNT; r++) {
            s = p; k = r->key;
            while (*k && (u8)*k == *s) { k++; s++; }
            if (*k || *s != '=') continue;
            for (v = 0, s++; (c = (u32)*s - '0') <= 9u; s++) v = v * 10u + c;
            if (v == FS_INI_RETIRED && r->list == UI_AA_LIST) v = UI_AA_SEAM;
            if (v >= mod_lists[r->list][0]) continue;
            *r->set = (u8)v;
            g_ini_loaded++;
        }
        while (*p) if (*p++ == 0x0A) break;                             /* the next line */
    }
}
#pragma GCC pop_options
