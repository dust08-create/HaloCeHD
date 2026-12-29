/* ini_cfg.c - D:\halo_hd.ini parser and serializer (filesystem module; #included by occ.c
 * after shot_cap.c and before pf_ov.c). Replaces ini_load / ini_save / ini_extra_load of
 * retired src/asm/60_debug_tools.asm (#55 Wave 4).
 *
 * Pure integer C (no-sse,no-mmx, -Os), zero static 4 KB BSS (uses stack buffer matching
 * FX_INI_SIZE = 4000 B). Dev/playtest keys (cpu_slow, geaa_debug, bug_max) are strictly
 * compiled out of release builds (0 B release). */
#ifdef H7_INI_HOSTTEST
#include <stdint.h>
typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
#else
#pragma GCC push_options
#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")
#endif

#define INI_OPT_PERSIST   29u   /* first 29 rows of mod_options are ini-persisted (O_RES_MENU..O_TEMP_HDD) */
#define INI_AA_LIST_ID    2u    /* mod_lists index of list_msaa */
#define INI_SEAM_IDX      9u
#define INI_SEAM_RETIRED  10u
#define INI_POPT_ALL      0xFEu
#define INI_BUF_CAP       4004u /* >= FX_INI_SIZE (4000) + NUL; keeps stack frame <= 4096 B */

static const char *ini_match_key(const char *line, const char *key)
{
    while (*key) {
        if (*line != *key) return 0;
        line++;
        key++;
    }
    return (*line == '=') ? (line + 1) : 0;
}

static u32 ini_parse_u32(const char *p, u32 max_digits, u32 *out)
{
    u32 v = 0u, d = 0u;
    while (d < max_digits && *p >= '0' && *p <= '9') {
        v = v * 10u + (u32)(*p - '0');
        p++;
        d++;
    }
    if (!d) return 0u;
    *out = v;
    return 1u;
}

static u32 ini_append_str(char *buf, u32 pos, u32 cap, const char *s)
{
    while (*s && pos + 1u < cap) buf[pos++] = *s++;
    return pos;
}

static u32 ini_append_kv(char *buf, u32 pos, u32 cap, const char *key, u32 val)
{
    char tmp[10];
    u32 n = 0u;
    pos = ini_append_str(buf, pos, cap, key);
    if (pos + 1u < cap) buf[pos++] = '=';
    do { tmp[n++] = (char)('0' + (val % 10u)); val /= 10u; } while (val);
    while (n && pos + 1u < cap) buf[pos++] = tmp[--n];
    if (pos + 2u < cap) { buf[pos++] = '\r'; buf[pos++] = '\n'; }
    return pos;
}

typedef struct {
    const char *key;
    u32 list_id;
    u32 list_count;
    u8 *val;
} ini_opt_desc_t;

typedef struct {
    u32 *shot_custom;
    u32 *dyn_test;
    u8  *popts_dis;
    u8  *popts_mask;
    u32 *shot_max;
    u32 *bug_max;     /* NULL in release */
    u32 *seam_dbg;    /* NULL in release */
    u32 *slow_pm;     /* NULL outside TELEM */
    u8   popts_changed;
} ini_extra_t;

static u32 ini_format_buf(char *buf, u32 cap, const ini_opt_desc_t *opts, u32 nopt,
                          const ini_extra_t *ex)
{
    u32 pos = 0u, i;
    pos = ini_append_str(buf, pos, cap,
        "; Halo HD mod settings (values are list indices, see mod menu)\r\n"
        "; GEAA contrast default: HIER (all builds)\r\n"
        "; AA: 9=GEAA (Geometric Edge AA)\r\n");
    for (i = 0u; i < nopt; i++) {
        if (opts[i].key && opts[i].val)
            pos = ini_append_kv(buf, pos, cap, opts[i].key, (u32)*opts[i].val);
    }
    if (ex->shot_custom) pos = ini_append_kv(buf, pos, cap, "screenshot_custom", *ex->shot_custom & 0xFFFFu);
    if (ex->dyn_test)    pos = ini_append_kv(buf, pos, cap, "dyn_test", *ex->dyn_test);
    if (ex->popts_dis)   pos = ini_append_kv(buf, pos, cap, "perf_disable", (u32)*ex->popts_dis);
    if (ex->shot_max)    pos = ini_append_kv(buf, pos, cap, "shot_max", *ex->shot_max);
    if (ex->seam_dbg)    pos = ini_append_kv(buf, pos, cap, "geaa_debug", (*ex->seam_dbg >> 2) & 3u);
    if (ex->bug_max)     pos = ini_append_kv(buf, pos, cap, "bug_max", *ex->bug_max);
    if (pos < cap) buf[pos] = 0;
    return pos;
}

static void ini_parse_buf(const char *buf, const ini_opt_desc_t *opts, u32 nopt,
                          ini_extra_t *ex)
{
    const char *p = buf;
    ex->popts_changed = 0u;
    while (*p) {
        const char *v;
        u32 i, num;
        for (i = 0u; i < nopt; i++) {
            if (!opts[i].key || !opts[i].val) continue;
            v = ini_match_key(p, opts[i].key);
            if (!v) continue;
            num = 0u;
            while (*v >= '0' && *v <= '9') { num = num * 10u + (u32)(*v - '0'); v++; }
            if (num == INI_SEAM_RETIRED && opts[i].list_id == INI_AA_LIST_ID) num = INI_SEAM_IDX;
            if (num < opts[i].list_count) *opts[i].val = (u8)num;
        }
        if (ex->shot_custom && (v = ini_match_key(p, "screenshot_custom")) != 0) {
            num = 0u;
            while (*v >= '0' && *v <= '9') { num = num * 10u + (u32)(*v - '0'); v++; }
            *ex->shot_custom = num & 0xFFFFu;
        }
        if (ex->slow_pm && (v = ini_match_key(p, "cpu_slow")) != 0) {
            num = 0u;
            while (*v >= '0' && *v <= '9') { num = num * 10u + (u32)(*v - '0'); v++; }
            num *= 10u;
            if (num >= 1000u && num <= 4000u) *ex->slow_pm = num;
        }
        if (ex->dyn_test && (v = ini_match_key(p, "dyn_test")) != 0) {
            if (*v >= '0' && *v <= '9') *ex->dyn_test = (u32)(*v - '0');
        }
        if (ex->popts_dis && ex->popts_mask && (v = ini_match_key(p, "perf_disable")) != 0) {
            if (*v >= '0' && *v <= '9') {
                num = (u32)(*v - '0');
                if (v[1] >= '0' && v[1] <= '9') num = num * 10u + (u32)(v[1] - '0');
                *ex->popts_dis = (u8)num;
                *ex->popts_mask = (u8)((~num) & INI_POPT_ALL);
                ex->popts_changed = 1u;
            }
        }
        if (ex->shot_max && (v = ini_match_key(p, "shot_max")) != 0) {
            if (ini_parse_u32(v, 6u, &num) && num >= 1u && num <= 9999u) *ex->shot_max = num;
        }
        if (ex->bug_max && (v = ini_match_key(p, "bug_max")) != 0) {
            if (ini_parse_u32(v, 6u, &num) && num >= 1u && num <= 9999u) *ex->bug_max = num;
        }
        while (*p && *p != '\n') p++;
        if (*p == '\n') p++;
    }
}

#ifndef H7_INI_HOSTTEST

#ifdef TELEM
extern u32 g_slow_pm;
#endif
extern u8 g_popts_dis, g_popts_mask;
u8 gov_glue_popts(void);

static void ini_build_descs(ini_opt_desc_t *opts, ini_extra_t *ex)
{
    u32 i;
    for (i = 0u; i < INI_OPT_PERSIST; i++) {
        opts[i].key = mod_options[i].key;
        opts[i].list_id = mod_options[i].list;
        opts[i].list_count = mod_lists[mod_options[i].list][0];
        opts[i].val = mod_options[i].set;
    }
    ex->shot_custom = &g_shot_custom;
    ex->dyn_test = &g_dyn_test;
    ex->popts_dis = &g_popts_dis;
    ex->popts_mask = &g_popts_mask;
    ex->shot_max = &ss_shot_max;
#ifdef PLAYTEST
    ex->bug_max = &ss_bug_max;
    ex->seam_dbg = &seam_dbg;
#else
    ex->bug_max = 0;
    ex->seam_dbg = 0;
#endif
#ifdef TELEM
    ex->slow_pm = &g_slow_pm;
#else
    ex->slow_pm = 0;
#endif
    ex->popts_changed = 0u;
}

static __attribute__((noinline)) void ini_save_work(u8 *buf)
{
    ini_opt_desc_t opts[INI_OPT_PERSIST];
    ini_extra_t ex;
    u32 len;
    ini_build_descs(opts, &ex);
    len = ini_format_buf((char *)buf, INI_BUF_CAP, opts, INI_OPT_PERSIST, &ex);
    if (!fx_ini_save(buf, len)) ini_fail_c();
}

void ini_save_c(void)
{
    u8 buf[INI_BUF_CAP];
    ini_save_work(buf);
}

static __attribute__((noinline)) void ini_load_work(u8 *buf)
{
    ini_opt_desc_t opts[INI_OPT_PERSIST];
    ini_extra_t ex;
    buf[0] = 0u;
    (void)fx_ini_load(buf, INI_BUF_CAP);
    ini_build_descs(opts, &ex);
    ini_parse_buf((const char *)buf, opts, INI_OPT_PERSIST, &ex);
    if (ex.popts_changed) gov_glue_popts();
    g_shot_prev = (u32)set_shot;
#ifdef PLAYTEST
    seam_ini(buf);
#endif
}

void ini_load_c(void)
{
    u8 buf[INI_BUF_CAP];
    ini_load_work(buf);
}

#pragma GCC pop_options
#endif /* !H7_INI_HOSTTEST */
