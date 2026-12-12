/* ea_skin.c - : HARDWARE EDGE AA for skinned characters, a dev-only EXPERIMENT. TELEM (dev) builds only: #included by occ.c after seam.c; release and playtest have none of it (the asm points and the C calls compile out).
 * Nothing changes while the PC poke ea_skin is 0 (the default): one compare per opaque object part (occ_scen_part), one per object in the
 * sort, two per Halo model base pass (the 0x7039A / 0x7040A call targets below).
 *
 * RE (re/names.tsv): D3DRS_EDGEANTIALIAS = Halo's rs 0x83, setter 0x182180 = ONE push packet 0x00080320 (method
 * 0x320, count 2): NV097 SET_LINE_SMOOTH_ENABLE (0x320) and SET_POLY_SMOOTH_ENABLE (0x324) both = the BOOL, shadow 0x18F58C; immediate, no
 * dirty flag, no surface / memory: a per-draw state. Halo never sets it (its 39 calls are the inlined SetRenderState switch copies). Model
 * base pass (0x70110 @0x7030D..0x70429): Z write 1, ZFUNC LEQUAL, colour mask RGB, BLEND ENABLE 0 (shader flags 0x28 bit 3: decal 1),
 * SRC_ALPHA / INV_SRC_ALPHA / ADD, ALPHA TEST = !(flags & 4), ref 0x7F (GREATER): blending is switched OFF inside the draw, so the edge
 * coverage (alpha) only shows when that push is overridden (ea_blh).
 *
 * ea_skin bits (raw LE hex pokes: `poke ea_skin 01000000`):
 *   1 EA_ON      the parts of BIPED objects (datum type 0, the object's own ctx: held weapons / attachments excluded) whose object sphere
 *                centre is >= ea_near / 100 world units from the camera are drawn with edge AA on and the base pass's blend enable forced
 *                to 1 (Halo's factors SRC_ALPHA / INV_SRC_ALPHA); state restored after each draw. Nearer bipeds: unchanged (GEAA).
 *   2 EA_NOAT    also alpha test off in that base pass (GREATER 0x7F kills edge pixels below ~50 % coverage)
 *   4 EA_NOGEAA  the wrapped parts are not recorded for GEAA (no lines on them)
 *   8 EA_SORT    the object sort (occ_obj_sort, culler on): wrapped bipeds go to the END of their group, BACK TO FRONT
 *  16 EA_NOBLEND edge AA without the blend override (diagnostic: coverage then only meets the alpha test)
 * ea_near: hundredths of a world unit (default 300 = 3 units ~ 9 m). Requires the culler on (g_occ_on: scen_begin sets g_sem_datum).
 * Counters ea_st[EA_*] (name order below). */
#define EA_ON       1u
#define EA_NOAT     2u
#define EA_NOGEAA   4u
#define EA_SORT     8u
#define EA_NOBLEND  16u
enum { EA_SEEN, EA_NEAR, EA_WRAP, EA_SKIPG, EA_REST, EA_BLEND, EA_AT, EA_BAD, EA_NEST, EA_SORTN, EA_DH, EA_N = EA_DH + 8 };
/* SEEN biped parts (own ctx) while on, NEAR of them kept as is (closer than ea_near), WRAP draws wrapped, SKIPG not recorded for GEAA,
 * REST restores, BLEND / AT base-pass pushes overridden, BAD a restore left rs 0x83 / 59 / 60's shadow and the wrapped value apart (never
 * expected), NEST a wrap found a gown region open (skipped), SORTN objects moved to the back-to-front tail, DH wrapped parts by distance:
 * < 2, 4, 8, 16, 32, 64, 128, >= 128 world units. ea_st[5] / [6] are read by 45_occ_glue.asm (EA_BLEND / EA_AT): keep the order. */
_Static_assert(EA_BLEND == 5 && EA_AT == 6, "45_occ_glue.asm ea_blh / ea_ath count into ea_st[5] / [6]");
u32 ea_skin;
u32 ea_cur;                                   /* occ_scen_part -> part_wrap: this part is wrapped */
u32 ea_act;                                   /* inside a wrapped 0x70110 (ea_blh / ea_ath act) */
u32 ea_ovr;                                   /* bit 0 blend / bit 1 alpha test pushed other than the shadow during the wrap */
u32 ea_st[EA_N];
static u32 ea_sv;                             /* rs 0x83 at ea_pre */
#define EA_RS_EDGE  0x83u

#ifdef DETCTR                                      /* (#779) */
u32 ea_near = 300u;
/* the object sphere (ctx +0xAC) of a biped's own part: squared distance to the camera, else -1 */
static float ea_dd(const u32 *ctx)
{
    const u8 *d = (const u8 *)g_sem_datum;
    const float *s, *o = (const float *)d;
    float x, y, z;
    if (!ctx || !d || (d[0x64] & 0x1Fu) != 0u) return -1.0f;
    s = (const float *)(ctx + 0xACu / 4u);
    if (s[0] != o[0x50 / 4] || s[1] != o[0x54 / 4] || s[2] != o[0x58 / 4]) return -1.0f;   /* attachments: their own ctx */
    x = s[0] - CAM_POS[0]; y = s[1] - CAM_POS[1]; z = s[2] - CAM_POS[2];
    return x * x + y * y + z * z;
}
static int ea_far(float dd) { float n = (float)ea_near * 0.01f; return dd >= n * n; }

/* occ_scen_part (part_wrap's capture path, before the GEAA record): 1 = wrap this part; 2 = also skip its GEAA record */
/* (#779: the two per-part / per-object hooks of the ea_skin experiment are a --det-ctr build's) */
u32 ea_sel(const u32 *ctx)
{
    float dd;
    u32 b;
    ea_cur = 0;
    if (!(ea_skin & EA_ON)) return 0;
    dd = ea_dd(ctx);
    if (dd < 0.0f) return 0;
    ea_st[EA_SEEN]++;
    if (!ea_far(dd)) { ea_st[EA_NEAR]++; return 0; }
    for (b = 0; b < 7u && dd >= (float)(4u << 2 * b); b++) { }      /* 2^(b+1) units: dd >= 4^(b+1) */
    ea_st[EA_DH + b]++;
    ea_cur = 1;
    if (ea_skin & EA_NOGEAA) { ea_st[EA_SKIPG]++; return 2; }
    return 1;
}

/* occ_obj_sort's key: a wrapped biped goes behind every other object of its group, farthest first (keys of others: view depth, < 1e4) */
float ea_key(const float *o, float z)
{
    float x, y, w;
    if (!(ea_skin & EA_ON) || !(ea_skin & EA_SORT) || !o || (((const u8 *)o)[0x64] & 0x1Fu) != 0u) return z;
    x = o[0x50 / 4] - CAM_POS[0]; y = o[0x54 / 4] - CAM_POS[1]; w = o[0x58 / 4] - CAM_POS[2];
    if (!ea_far(x * x + y * y + w * w) || !(z > -1e5f && z < 1e5f)) return z;
    ea_st[EA_SORTN]++;
    return 1.0e6f - z;
}
#endif

/* part_wrap .ea: around Halo's 0x70110 (asm: pushad + occ_xsave). D3D's own setter (shadowed), outside any draw. */
void ea_pre(void)
{
    ea_ovr = 0;
    if (gown_cur) { ea_st[EA_NEST]++; return; }    /* (no region spans object draws today: then the draw stays stock) */
    gown_begin(GOR_EASKIN);
    ea_sv = GC_RS[EA_RS_EDGE];
    GC_SETRS(EA_RS_EDGE, 1u);
    gown_end(GOR_EASKIN, GO_RS);
    ea_act = 1;
    ea_st[EA_WRAP]++;
}
void ea_post(void)
{
    u32 o = ea_ovr;
    if (!ea_act) return;
    ea_act = 0; ea_ovr = 0;
    gown_begin(GOR_EASKIN);
    GC_SETRS(EA_RS_EDGE, ea_sv);
    if (o & 1u) GC_SETRS(TF_RS_ABLEND, GC_RS[TF_RS_ABLEND]);   /* GPU = Halo's shadow again (ea_blh pushed 1, the shadow kept Halo's value) */
    if (o & 2u) GC_SETRS(TF_RS_ATEST, GC_RS[TF_RS_ATEST]);
    gown_end(GOR_EASKIN, GO_RS);
    ea_st[EA_REST]++;
    if (GC_RS[EA_RS_EDGE] != ea_sv) ea_st[EA_BAD]++;
}
