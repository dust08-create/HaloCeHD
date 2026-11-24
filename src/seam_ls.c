/* seam_ls.c - NV2A LINE SMOOTHING on GEAA's own edge lines, a dev-only HW EXPERIMENT. TELEM builds only (telem / study /
 * ptagent): #included by seam.c under TELEM; release and playtest have none of it (SLS_PRE / SLS_POST / SLS_LUTOK compile to nothing).
 * Nothing changes while the PC poke geaa_ls is 0 (the default): one compare per GEAA frame (sls_pre), one per LUT check (se_lutok).
 *
 * RE: D3DRS_EDGEANTIALIAS (rs 0x83, setter 0x182180) sends NV097 0x320 SET_LINE_SMOOTH_ENABLE AND 0x324
 * SET_POLY_SMOOTH_ENABLE; D3D's intended use is smoothing the convex OUTLINE as lines - what GEAA draws. Here ONLY 0x320 is pushed (raw,
 * gpu_push.c; polygon smoothing never touched). GEAA's state block (se_state) already gives what smoothed lines need: blend on,
 * SRC_ALPHA / INV_SRC_ALPHA / ADD, alpha test off (ALWAYS), Z write off, LINEWIDTH 1.0 (rs 0x88), EDGEANTIALIAS 0. The hardware coverage
 * multiplies the fragment alpha = the LUT's w (P1 PS: rgb = t1 beta + t2 (1 - beta), alpha = w; band inside |d| < SE_BAND).
 *
 * Wrap point: seam_frame, after se_state, around every GEAA line draw call (BSP se_lines + se_cbdraw, sem_draw = rigid S-CPU (se_lines),
 * skinned LV-S (seam_skin.c se_lines) and S-HYB (seam_hyb.c SEMH_DRAWV)); nothing inside those paths touches rs 0x83 / 0x88 / blend / alpha
 * test , so ONE set / restore per frame covers both S-CPU and S-HYB and costs 2 packets, not 2 per draw. Restored before the
 * P2 probe / sweep (telem) and sc_post (its own region): GPU 0x320 = D3D's shadow (rs 0x83, 0 after se_state), LINEWIDTH = the saved shadow.
 *
 * geaa_ls bits (raw LE hex pokes: `poke geaa_ls 01000000`):
 *   1 SLS_ON     NV097 0x320 = 1 around GEAA's line draws (LINE smooth only)
 *   2 SLS_NOLUT  the LUT's coverage weight w is replaced by the constant geaa_lsa / 255 (default 128 = 0.5, the LUT's peak at d = 0) in
 *                every texel; beta (the side) stays the LUT's: with SLS_ON = the hardware coverage alone, without = a control (flat
 *                alpha). The LUT is rewritten by se_lutok behind the existing fence (as a soft-LUT sigma change): 0 bytes of memory; GEAA
 *                skips the frames until the fence returns (SM_SKWAIT), as for a sigma change.
 *   4 SLS_WIDTH  rs 0x88 LINEWIDTH = geaa_lsw (float bits, 0 = 1.5) through D3D's setter (0x182360 -> NV097 0x380) around the draws
 * Expected on HW (to read on the shots; M = from GL / NV line-smooth semantics, not yet seen on HW):
 *   (M) a smoothed line covers ~2 pixels across (width 1 + the filter), so pixels next to GEAA's one-pixel line now blend too. The LUT is
 *   64 x 64 per pixel, WRAP addressed: such a pixel reads the same LUT texel as the line's own pixel (same beta / w), so `ls` (LUT on)
 *   blends a second pixel with the first one's side and weight (extra softening or a doubled edge), `ls_nolut` gives alpha = 0.5 x coverage
 *   on both. xemu: its GL renderer forwards 0x320 to the host's GL_LINE_SMOOTH (driver dependent), Vulkan ignores it: HW only.
 * Counters geaa_lsst[SLS_*]: FR frames wrapped, REST restores, BAD a restore that could not be confirmed (a dropped push group or the width
 * shadow not back: never expected), LUT LUT rewrites caused by a geaa_ls / geaa_lsa change. */
#define SLS_ON      1u
#define SLS_NOLUT   2u
#define SLS_WIDTH   4u
enum { SLS_FR, SLS_REST, SLS_BAD, SLS_LUT, SLS_N };
u32 geaa_ls, geaa_lsw, geaa_lsa = 128u;
u32 geaa_lsst[SLS_N];
static u32 sls_act, sls_w0, sls_lk;            /* sls_act: what the wrap changed; sls_w0: rs 0x88 before; sls_lk: the LUT key se_lutfill wrote */
#define SLS_NV_LSMOOTH 0x320u                  /* NV097 SET_LINE_SMOOTH_ENABLE */
#define SLS_RS_EDGE    0x83u
#define SLS_RS_LW      0x88u

/* the LUT key: 0 = the normal LUT; NOLUT = 0x100 | the constant alpha */
static u32 sls_key(void) { return (geaa_ls & SLS_NOLUT) ? 0x100u | (geaa_lsa & 0xFFu) : 0u; }
/* se_lutfill: w for this texel (the LUT's own w unless NOLUT); records the key it wrote */
static float sls_w(float w) { return (geaa_ls & SLS_NOLUT) ? (float)(geaa_lsa & 0xFFu) * (1.0f / 255.0f) : w; }
static void sls_lutdone(void) { u32 k = sls_key(); if (k != sls_lk) { sls_lk = k; geaa_lsst[SLS_LUT]++; } }

/* seam_frame (TELEM, inside GOR_SEAM's lexical span: the 0x320 push itself sits there, gpu_own rule) - the frame's wrap:
 *   if (sls_pre) sls_mark(push_packet(0x320, &sls_v, 1));       after se_state, before the first GEAA line draw
 *   if (sls_post) sls_mark(push_packet(0x320, &sls_v, 1)); sls_end;     after the last one
 * sls_pre: LINEWIDTH (setter), returns 1 = push sls_v = 1; sls_post: LINEWIDTH back, returns 1 = push sls_v = D3D's rs 0x83 shadow (se_state:
 * 0) so GPU = shadow; sls_mark: the push's result (pre: line smooth is on; post: a dropped group = BAD); sls_end: REST / BAD counted. */
static u32 sls_v, sls_ph, sls_bad;             /* sls_v: the 0x320 value to push; sls_ph: 1 = pre, 2 = post phase */
u32 sls_pre(void)
{
    u32 b = geaa_ls & (SLS_ON | SLS_WIDTH);
    sls_act = 0; sls_ph = 1; sls_bad = 0;
    if (!b) { sls_ph = 0; return 0; }
    if (b & SLS_WIDTH) { sls_w0 = GC_RS[SLS_RS_LW]; GC_SETRS(SLS_RS_LW, geaa_lsw ? geaa_lsw : 0x3FC00000u); sls_act |= SLS_WIDTH; }
    geaa_lsst[SLS_FR]++;
    sls_v = 1u;
    return (b & SLS_ON) != 0u;
}
void sls_mark(u32 ok)
{
    if (sls_ph == 1u) { if (ok) sls_act |= SLS_ON; }
    else if (!ok) sls_bad = 1;
}
u32 sls_post(void)
{
    u32 a = sls_act;
    sls_ph = a ? 2u : 0u;
    if (!a) return 0;
    if (a & SLS_WIDTH) { GC_SETRS(SLS_RS_LW, sls_w0); if (GC_RS[SLS_RS_LW] != sls_w0) sls_bad = 1; }
    sls_v = GC_RS[SLS_RS_EDGE] ? 1u : 0u;
    return (a & SLS_ON) != 0u;
}
void sls_end(void)
{
    if (sls_ph != 2u) { sls_ph = 0; return; }
    sls_ph = 0; sls_act = 0;
    geaa_lsst[SLS_REST]++;
    if (sls_bad) geaa_lsst[SLS_BAD]++;
}
