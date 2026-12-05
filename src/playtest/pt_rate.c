/* pt_rate.c - #330 (D-arch-95 slice A, parent #329): RATING BUILDS. #included by gov.c (before the gov_frame wrapper) ONLY when the build has
 * RATE_LEV (H720_RATE=<lever> with --playtest --owner-test: gate/crates/build/src/flavour.rs); no other flavour compiles a byte of it.
 * One build per lever. The owner steps THAT lever with BACK + D-pad RIGHT (one reduction step down) / LEFT (one step up), clamped to 0..max,
 * and rates what he sees 0..10 (0 = invisible). Every other lever is held at 0 = full quality, so only the rated lever changes. The label
 * "RATE <lever> step n/max" is drawn from boot (the shadows owner-build path: shb_tick in shd_batch.c does the pad, 61_stats.asm the text).
 * The governor still runs (its measurements stay valid) but cannot move anything: rate_apply runs after every gov_frame_core and writes
 * every level the asm reads (gov_lv[], gov_cl_lv[] + gcs_apply, the shadow / object-detail derived values, rate_ip_en for IP). */
#ifdef RATE_LEV
#if !defined(PLAYTEST) || !defined(OWNERTEST)
#error "RATE_LEV (H720_RATE) is a playtest owner-test build option: never release"
#endif
#define RL_RAD  1u
#define RL_DEC  2u
#define RL_RES  3u
#define RL_SHD  4u
#define RL_GEAA 5u
#define RL_IP   6u
#define RL_PTL  7u
#define RL_TL   8u
#define RL_AI   9u
static const char rate_nm[10][5] = { "", "RAD", "DEC", "RES", "SHD", "GEAA", "IP", "PTL", "TL", "AI" };
u32 rate_step;                            /* the owner's step of the rated lever (0 = full quality); readable / pokeable */
u8 rate_ip_en = 1;                        /* IP rating: 1 = interpolation on (asm ip_tick_wrap / ip_render_wrap read it instead of g_ip_en: RATE_LEV nasm define) */
u32 rate_n;                               /* its max for this scene (0 = the lever is not available now: RES needs DYNAMIC RESOLUTION) */
static u32 rate_maxv(void)
{
    switch (RATE_LEV) {
    case RL_RAD:  return gl[GL_RAD].max;
    case RL_DEC:  return gl[GL_DEC].max;
    case RL_RES:  return gov_res_steps;
    case RL_SHD:  return gl[GL_SHD].max;
    case RL_GEAA: return gl[GL_SEAM].max;
    case RL_IP:   return 1u;              /* interpolation has no steps (CL_IP retired): 0 = on, 1 = off */
    case RL_PTL:  return cl_max[CL_PTL];
    case RL_TL:   return cl_max[CL_TL];
    default:      return cl_max[CL_AI];
    }
}
/* pad: d > 0 = BACK + RIGHT (one reduction down), d < 0 = BACK + LEFT (one up); clamped */
void rate_move(s32 d)
{
    u32 mx = rate_maxv();
    if (d > 0) { if (rate_step < mx) rate_step++; }
    else if (rate_step) rate_step--;
}
void rate_apply(void)
{
    u32 i, s;
    rate_n = rate_maxv();
    if (rate_step > rate_n) rate_step = rate_n;
    s = rate_step;
    for (i = 0; i < GL_N; i++) gov_lv[i] = 0;
    for (i = 0; i < CL_N; i++) gov_cl_lv[i] = 0;
    switch (RATE_LEV) {
    case RL_RAD:  gov_lv[GL_RAD] = s; break;
    case RL_DEC:  gov_lv[GL_DEC] = s; break;
    case RL_RES:  gov_lv[GL_RES] = s; gov_policy = 1u; gov_allow |= GBIT(GL_RES); break;   /* (asm: allow bit + policy 1 = the governor path sets the height, not dyn_tick; the bit stays set at step 0 so the asm restores the full height) */
    case RL_SHD:  gov_lv[GL_SHD] = s; gov_odt_en = gov_shd_en = 1u; break;
    case RL_GEAA: gov_lv[GL_SEAM] = s; if (s) gov_allow |= GBIT(GL_SEAM); break;   /* the lever works with ADAPTIVE QUALITY off too */
    case RL_IP:   rate_ip_en = s ? 0u : 1u; break;   /* the asm wrappers reload ip_on from it every tick / render */
    case RL_PTL:  gov_cl_lv[CL_PTL] = s; break;
    case RL_TL:   gov_cl_lv[CL_TL] = s; break;
    default:      gov_cl_lv[CL_AI] = s; break;
    }
    gcs_apply();
    gov_lod_k = gov_odt_en ? gov_lod_tab[gov_lv[GL_SHD] > 4u ? 4u : gov_lv[GL_SHD]] : 1.0f;
    gov_shd_lv = gov_shd_en ? gov_lv[GL_SHD] : 0u;
}
/* label "RATE <lever> step n/max" (utf16, 0-terminated) into out[80] */
static u32 rate_put(u16 *o, u32 n, const char *t) { while (*t && n < 78u) o[n++] = (u16)(u8)*t++; return n; }
static u32 rate_putd(u16 *o, u32 n, u32 v)
{
    char b[4]; u32 i = 0;
    if (v > 99u) v = 99u;
    if (v >= 10u) b[i++] = (char)('0' + v / 10u);
    b[i++] = (char)('0' + v % 10u); b[i] = 0;
    return rate_put(o, n, b);
}
u32 rate_key(void) { return rate_step | rate_n << 8; }
void rate_label(u16 *o)
{
    u32 n = rate_put(o, 0, "RATE ");
    n = rate_put(o, n, rate_nm[RATE_LEV]); n = rate_put(o, n, " step "); n = rate_putd(o, n, rate_step);
    n = rate_put(o, n, "/"); n = rate_putd(o, n, rate_n);
    if (!rate_n) n = rate_put(o, n, RATE_LEV == RL_RES ? " (needs DYNAMIC RESOLUTION)" : " (n/a)");
    o[n] = 0;
}
#endif
