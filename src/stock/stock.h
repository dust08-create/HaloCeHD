/* L0 owns stock addresses, layouts, integer/pointer casts and calling contracts.
 * These shadow/scissor declarations are hand-authored. D-arch-3a requires one
 * patch table; address evidence is re/names.tsv and base/defaultHaloCE.xbe.
 * STOCK_MODEL gives the same API as prototypes supplied by CBMC/host harnesses,
 * allowing hal/ verification without the Xbox memory map. */
#ifndef H720_STOCK_H
#define H720_STOCK_H
#include <stddef.h>
#include <stdint.h>

/* A stock object (D3D device, surface, shadow struct, vertex buffer, ...) by its virtual address. Single-member struct (T2):
 * it cannot be mixed up with a count or a pixel coordinate. va 0 = none. */
typedef struct { uint32_t va; } stock_ptr_t;
static inline stock_ptr_t stk_ptr(uint32_t va) { stock_ptr_t p = { va }; return p; }
#define stk_off(p, off) ((stock_ptr_t){ (p).va + (off) })   /* (#796: a macro, so no out-of-line copy is left for the dead-code check to name) */

/* ---- addresses (stock xbe, NTSC 1.0) ---- */
#define STK_D3D_DEV_PTR     0x192390u   /* D3D device pointer (re/names.tsv; 43_lights D3D_DEV_PTR) */
#define STK_D3D_SETSCIS     0x181D50u   /* D3DDevice_SetScissors stdcall(count, exclusive, rects): count 0 stores ONE rect = viewport (201 B1 read) */
#define STK_D3D_SETRT       0x1812C0u   /* D3DDevice_SetRenderTarget stdcall(colour surface, depth surface) (gpu_own.c GO_SETRT) */
#define STK_D3D_SETVP       0x1817F0u   /* D3DDevice_SetViewport stdcall(const D3DVIEWPORT8 *): ends in SetScissors(0, 0, 0) @0x181922 */
#define STK_D3D_AACOPY_SETUP 0x184D80u  /* D3D_aacopy_setup stdcall(state, dst surface, src AA surface, filter 2/4/5): SetRT(dst), tex0 = src copy */
#define STK_D3D_AACOPY_SAVE 0x184E50u   /* D3D_aacopy_save_state stdcall(state[0x258]): RT / Z / tex0 / shaders / viewport / RS / TSS */
#define STK_D3D_AACOPY_RESTORE 0x184FE0u /* D3D_aacopy_restore_state stdcall(state) */
#define STK_D3D_AA_QUAD     0x185100u   /* D3D_aa_copy_quad stdcall(push, sx, sy, rect*) -> end of the quad's words */
#define STK_D3D_FLUSH_STATE 0x187330u   /* D3D_FlushDirtyState (no arguments; the device is the global): apply the dev+8 dirty classes */
#define STK_D3D_STARTPUSH   0x188660u   /* XMETAL_StartPush stdcall(dev) -> the push pointer (128 dwords guaranteed) */
#define STK_D3D_GETVIS      0x1810F0u   /* D3DDevice_GetVisibilityTestResult stdcall(slot, u32 *count, u64 *timestamp) -> 0 = the report is ready (one status check, no wait) */
#define STK_SCREEN_ALIAS    0x2E359Cu   /* g_fb_alias_desc: two pointers to surface descriptors (data +4), the "screen" texture = alias[frame & 1] (0x7E790 case 0) */
#define STK_SCREEN_BB       0x2E35A4u   /* g_backbuffer_surface: Halo's "screen" target surface pointer */
#define STK_INITFB_COLOR_TILE 0x188BA8u /* InitFB's jz over SetTile (colour) at width 0x780: the 1080I tiling patch NOPs it (2 bytes) */
#define STK_INITFB_DEPTH_TILE 0x188C6Au /* the same for depth */
#define STK_TAG_HEADER      0x2DF1C4u   /* g_tag_header: the tag index header pointer (+0xC = tag count); map_load sets it (re/names.tsv) */
#define STK_TAG_ARRAY       0x39CE24u   /* g_tag_array: the tag entry array pointer, 32 B per tag (re/names.tsv) */
#define STK_MAP_TYPE        0x2DEA24u   /* g_map_type, u16: cache header copy +0x60: 0 SP 1 MP 2 UI (main menu) (re/names.tsv; reviewed) */
#define STK_FRAME_COUNT     0x1F8C70u   /* g_frame_count, +1 after each Present (re/names.tsv; reviewed) */
#define STK_CAM_POS         0x2FC6C8u   /* rasterizer_camera: pos (3 f32), fwd +0xC, up +0x18, mirrored byte +0x24 (re/names.tsv; reviewed) */
#define STK_CAM_FWD         0x2FC6D4u
#define STK_CAM_UP          0x2FC6E0u
#define STK_CAM_MIRROR      0x2FC6ECu
#define STK_SCREEN_BOUNDS   0x2FC6F4u   /* window viewport, s16 y0 @+0, x0 @+2, y1 @+4, x1 @+6 (0x7E8A0 builds the target-0 viewport from it) */
#define STK_RENDER_CAMERA   0x2FEB90u   /* render_camera_global: the window desc copy of the current window; +0x2C window rect, +0x34 title-safe rect (s16 y0, x0, y1, x1 each; 0x2FEBBC / 0x2FEBC4) (re/names.tsv) */
#define STK_FR_VERTS        0x2FC7FCu   /* rasterizer_frustum world_vertices[5] (3 f32 each) */
#define STK_BSP_IB_PTR      0x27FBB0u   /* BSP index buffer (D3D IB, Data +4) used by the env draws 0x7A3D0 */
#define STK_SLOT_TABLE      0x27CBA8u   /* env draw slot table, 12 B per list id, base index first dword */
#define STK_STRIDE_TABLE    0x1E0AB4u   /* s16 vertex stride per vertex type 0..11 */

/* ---- D3D device layout (offsets from [STK_D3D_DEV_PTR]; 197e capstone reads) ---- */
#define STK_DEV_PUT         0x0000u     /* push-buffer Put */
#define STK_DEV_RT          0x040Cu     /* bound colour surface */
#define STK_DEV_ZS          0x0410u     /* bound depth surface */
#define STK_DEV_VP          0x0B00u     /* D3DVIEWPORT8 X, Y, W, H (u32), MinZ, MaxZ (f32) */
#define STK_DEV_BACKBUF     0x2150u     /* back buffer surface (embedded) ... */
#define STK_DEV_BACKBUF_LOG 0x2168u     /* ... sized through this logical front-buffer descriptor (SetViewport 0x1817FC..) */
#define STK_DEV_BACKBUF_Z   0x219Cu     /* ... and the depth descriptor next to it (SetRenderTarget(back, this)) */
#define STK_DEV_SCIS        0x227Cu     /* struct stock_d3d_scis */
/* D3D surface / resource header */
#define STK_SURF_FORMAT     0x000Cu     /* Format; swizzled: log2 W bits 20-23, log2 H bits 24-27 */
#define STK_SURF_SIZE       0x0010u     /* Size: (W-1) | (H-1) << 12 (bits 0-23), 0 = swizzled */
#define STK_RES_DATA        0x0004u     /* D3D resource Data (physical; | 0x80000000 = cached view) */

/* D3D's scissor state as SetScissors stores it (0x181EAD..0x181ECA): rects {x1, y1, x2, y2}, x2 / y2 exclusive. */
struct stock_d3d_scis { int32_t rect[8][4]; uint32_t count; uint32_t exclusive; };
_Static_assert(offsetof(struct stock_d3d_scis, count) == 0x22FCu - STK_DEV_SCIS, "dev+0x22FC = scissor count");
_Static_assert(offsetof(struct stock_d3d_scis, exclusive) == 0x2300u - STK_DEV_SCIS, "dev+0x2300 = exclusive flag");
_Static_assert(sizeof(struct stock_d3d_scis) == 0x88u, "8 rects + count + exclusive");
struct stock_d3d_vp { uint32_t x, y, w, h; float zmin, zmax; };
_Static_assert(sizeof(struct stock_d3d_vp) == 24u, "D3DVIEWPORT8");

/* Shadow struct (0x5AE60 / 0x5A860; EBX - 0x34 at 0x5B151): volume axes u, v, w (w = the projection), centre, size r.
 * Volume = |u.d| <= r, |v.d| <= r, -0.5 r <= w.d <= 4 r (Halo's six planes, ). */
struct stock_shadow { uint8_t pad0[0x10]; float u[3]; float v[3]; float w[3]; float c[3]; float r; };
_Static_assert(offsetof(struct stock_shadow, u) == 0x10u, "shadow u");
_Static_assert(offsetof(struct stock_shadow, v) == 0x1Cu, "shadow v");
_Static_assert(offsetof(struct stock_shadow, w) == 0x28u, "shadow w");
_Static_assert(offsetof(struct stock_shadow, c) == 0x34u, "shadow centre");
_Static_assert(offsetof(struct stock_shadow, r) == 0x40u, "shadow r");
/* Receiver VB descriptor (arg 3 of 0x7A3D0): s16 vertex type @+0, D3D vertex buffer @+0x10 */
#define STK_VBD_TYPE        0x00u
#define STK_VBD_VB          0x10u
/* the camera the window is drawn with */
struct stock_cam { float pos[3], fwd[3], up[3]; uint8_t mirrored; float frv[5][3]; int16_t sb[4]; };

#ifndef STOCK_MODEL
static inline uint32_t stk_rd32(stock_ptr_t p) { return *(const volatile uint32_t *)(uintptr_t)p.va; }
static inline uint16_t stk_rd16(stock_ptr_t p) { return *(const volatile uint16_t *)(uintptr_t)p.va; }
static inline float stk_rdf(stock_ptr_t p) { return *(const volatile float *)(uintptr_t)p.va; }
static inline stock_ptr_t stk_dev(void) { return stk_ptr(stk_rd32(stk_ptr(STK_D3D_DEV_PTR))); }
static inline uint32_t stk_frame(void) { return stk_rd32(stk_ptr(STK_FRAME_COUNT)); }
static inline void stk_dev_scis(stock_ptr_t dev, struct stock_d3d_scis *o)
{ *o = *(const volatile struct stock_d3d_scis *)(uintptr_t)(dev.va + STK_DEV_SCIS); }
static inline void stk_dev_vp(stock_ptr_t dev, struct stock_d3d_vp *o)
{ *o = *(const volatile struct stock_d3d_vp *)(uintptr_t)(dev.va + STK_DEV_VP); }
static inline void stk_d3d_set_scissors(uint32_t n, uint32_t exclusive, const int32_t (*rects)[4])
{ ((void (__attribute__((stdcall)) *)(uint32_t, uint32_t, const int32_t (*)[4]))(uintptr_t)STK_D3D_SETSCIS)(n, exclusive, rects); }
static inline void stk_d3d_set_rt(stock_ptr_t colour, stock_ptr_t depth)
{ ((void (__attribute__((stdcall)) *)(uint32_t, uint32_t))(uintptr_t)STK_D3D_SETRT)(colour.va, depth.va); }
static inline void stk_d3d_set_vp(const struct stock_d3d_vp *vp)
{ ((void (__attribute__((stdcall)) *)(const struct stock_d3d_vp *))(uintptr_t)STK_D3D_SETVP)(vp); }
static inline void stk_shadow(stock_ptr_t p, struct stock_shadow *o) { *o = *(const volatile struct stock_shadow *)(uintptr_t)p.va; }
static inline void stk_cam(struct stock_cam *o)
{
    const volatile float *f = (const volatile float *)(uintptr_t)STK_CAM_POS;
    const volatile float *v = (const volatile float *)(uintptr_t)STK_FR_VERTS;
    const volatile int16_t *b = (const volatile int16_t *)(uintptr_t)STK_SCREEN_BOUNDS;
    uint32_t i;
    for (i = 0; i < 3u; i++) { o->pos[i] = f[i]; o->fwd[i] = f[3 + i]; o->up[i] = f[6 + i]; }
    o->mirrored = *(const volatile uint8_t *)(uintptr_t)STK_CAM_MIRROR;
    for (i = 0; i < 15u; i++) o->frv[i / 3u][i % 3u] = v[i];
    for (i = 0; i < 4u; i++) o->sb[i] = b[i];
}
/* receiver draw inputs (0x7A3D0: EAX = triangles, stdcall(list id, first, vb descriptor)) */
static inline stock_ptr_t stk_bsp_ib(void) { return stk_ptr(stk_rd32(stk_ptr(STK_BSP_IB_PTR))); }
static inline uint32_t stk_slot_base(uint32_t list) { return stk_rd32(stk_ptr(STK_SLOT_TABLE + list * 12u)); }
static inline int32_t stk_vtype_stride(uint32_t t) { return (int16_t)stk_rd16(stk_ptr(STK_STRIDE_TABLE + t * 2u)); }
#else
uint32_t stk_rd32(stock_ptr_t p);
uint16_t stk_rd16(stock_ptr_t p);
float stk_rdf(stock_ptr_t p);
stock_ptr_t stk_dev(void);
uint32_t stk_frame(void);
void stk_dev_scis(stock_ptr_t dev, struct stock_d3d_scis *o);
void stk_dev_vp(stock_ptr_t dev, struct stock_d3d_vp *o);
void stk_d3d_set_scissors(uint32_t n, uint32_t exclusive, const int32_t (*rects)[4]);
void stk_d3d_set_rt(stock_ptr_t colour, stock_ptr_t depth);
void stk_d3d_set_vp(const struct stock_d3d_vp *vp);
void stk_shadow(stock_ptr_t p, struct stock_shadow *o);
void stk_cam(struct stock_cam *o);
stock_ptr_t stk_bsp_ib(void);
uint32_t stk_slot_base(uint32_t list);
int32_t stk_vtype_stride(uint32_t t);
#endif
#endif
