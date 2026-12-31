#ifndef GPU_PREEMPT_H
#define GPU_PREEMPT_H

#define GP_MAX_SLOTS    128u
#define GP_MAX_ACTIVE   4u
#define GP_FSNAP_MAX    8u
#define GP_SAFE_MARGIN  8192u /* #1285: 2 pages, strictly > NV2A PFIFO CACHE1 prefetch window */
#define GP_CONFIRM_MIN  256u  /* post-sfence DMA_GET confirmation threshold */
#define GP_TAIL_DW      96u   /* reserved words at body tail for NV097 epilogue + JUMP */
#define GP_SID_NONE     0xFFFFFFFFu

#define GP_JMP(phys)    (((u32)(phys) & 0x0FFFFFFCu) | 1u) /* NV2A NEW_JUMP (1 dword) */
#define GP_NOP(va)      GP_JMP((u32)(va) + 4u)             /* idle 1-dword NOP-JUMP */

#define GP_META_USED_BIT (1u << 24)
#define GP_META_FIDX_BIT (1u << 25)

#ifndef GP_SLOT_TYPES_DEFINED
#define GP_SLOT_TYPES_DEFINED

struct gp_frame_snap { /* 128 B exact: frame-deduped surface, viewport, vsc */
    u32 clip_h, clip_v, surf_fmt, surf_pitch, col_off, z_off;
    u32 vp_off[4], vp_scale[4], clip_min, clip_max;
    u32 vsc[16]; /* g_vsm[0..3][4] (hw c0..c3) */
};

struct gp_slot { /* 32 B exact: bit-packed per-slot record */
    u32 va, lin;
    u32 rs_bits;     /* [0..8] flags/ff, [12:9] cwrite, [15:13] zfunc, [17:16] cull, [25:18] vs_start, [31:26] stride_dw */
    u32 ps_texmodes; /* NV097_SET_SHADER_STAGE_PROGRAM (0x1E70) */
    u32 strm0_off;
    u32 poff_scale, poff_bias;
    u32 meta;        /* [15:0] frame16, [23:16] gen8, [24] used, [27:25] fidx, [31:28] tag */
};

struct gp_raw_slot {
    u32 rs_zen, rs_zwrite, rs_ablend, rs_atest, rs_fog, rs_sen, rs_poff_en, ps_has;
    u32 rs_ff, rs_cwrite, rs_zfunc, rs_cull;
    u32 vs_start, strm0_stride, strm0_off;
    u32 ps_texmodes, rs_poff_scale, rs_poff_bias;
    u32 frame16, gen8, used, fidx, tag;
};

#endif /* GP_SLOT_TYPES_DEFINED */

extern struct gp_slot       *gp_slots;
extern struct gp_frame_snap *gp_fsnap;
extern u32                  pbj_rgn[GP_MAX_ACTIVE][3];
extern u32                  gp_armed;
struct gp_gate_s { u8 active, in_preempt; };
extern volatile struct gp_gate_s gp_gate;
#ifdef TELEM
extern u32                  gp_snap_fail[12];
#endif

void  gp_set_vs_ceil(u32 vs_top_slot);
u32   gp_glin(void);
u32   gp_plin(void);
void  gp_draw_tick(void);
void  gp_rgn_set_head(u32 bva, u32 bend, u32 ret_va);
void  gp_rgn_clear_range(u32 lo, u32 hi);
void  gp_rgn_clear_all(void);
void  gp_reset_slots(void);
static inline u32 gp_slot_ps_has(u32 sid) { return (gp_slots[sid & (GP_MAX_SLOTS - 1u)].rs_bits >> 7) & 1u; }
static inline u32 gp_slot_lin(u32 sid) { return gp_slots[sid & (GP_MAX_SLOTS - 1u)].lin; }
/* #1484: NV097_SET_DEPTH_FUNC (0x0354) valid range is 0x0200..0x0207 (D3DCMP_NEVER..ALWAYS);
 * clamping invalid/zero shadow words to 0x0203 (LESSEQUAL) prevents PGRAPH ERROR int3 @ 0x0018a760. */
static inline u32 gpu_zfunc_sanitize(u32 v) { return ((v - 0x0200u) <= 7u) ? v : 0x0203u; }

u32   gp_arm(u32 tag);
u32   gp_claim(u32 min_frame, u32 margin, u32 *out_sid);
u32   gp_claim_ps(u32 min_frame, u32 margin, s32 want_ps, u32 *out_sid);
u32  *gp_emit_epilogue(u32 *p, u32 sid);
u32   gp_commit(u32 sid, u32 bva, u32 bend, u32 confirm_min);

#endif /* GPU_PREEMPT_H */

