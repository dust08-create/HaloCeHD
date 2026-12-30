package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

const fpDepthPartitionDriver = `
#include <stdio.h>
#include <stdint.h>
#include <math.h>
#include <string.h>

typedef uint8_t  u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef int32_t  s32;

#define H7_FP_ZPART_HOSTTEST 1
%PROD_BLOCK%

static u32 f2u(float f) { u32 u; memcpy(&u, &f, 4); return u; }
static float u2f(u32 u) { float f; memcpy(&f, &u, 4); return f; }

/* Stock 0x05BD90 OpenGL-style FP projection Z_clip/W_clip for view depth d > 0 */
static float stock_fp_z_ndc(float d, float n, float f) {
    float m22 = -((n + f) / (f - n));
    float m32 = (-2.0f * n * f) / (f - n);
    /* Halo view space has z_view = -d, w_clip = +d */
    return (m22 * (-d) + m32) / d;
}

/* Stock world D3D [0,1] Z_clip/W_clip for view depth d > 0 */
static float stock_world_z_ndc(float d, float n, float f) {
    return (f / (f - n)) * (1.0f - n / d);
}

int main(void) {
    const u32 fp_z0 = f2u(0.01171875f); /* [0x1F8CA4] = 3/256 */
    const u32 fp_z1 = f2u(1024.0f);     /* [0x1F8CA8] = 1024 */
    const u32 w_z0  = f2u(0.0625f);     /* [0x1F8C9C] = 1/16 */

    /* 1. Bit-exact IEEE-754 0.125f scaling on normal, negative, zero, tiny, Inf, NaN */
    const float samples[] = { 1.0f, -1.0f, 0.93306f, 42.861431f, -0.023438f, 1024.0f, -1e-20f };
    for (size_t i = 0; i < sizeof(samples)/sizeof(samples[0]); i++) {
        u32 got = fp_zpart_scale8_u32(f2u(samples[i]));
        u32 want = f2u(samples[i] * 0.125f);
        if (got != want) {
            fprintf(stderr, "scale8 mismatch idx=%zu got=0x%08x want=0x%08x\n", i, got, want);
            return 1;
        }
    }
    if (fp_zpart_scale8_u32(0x00000000u) != 0x00000000u) return 2; /* +0.0 */
    if (fp_zpart_scale8_u32(0x80000000u) != 0x80000000u) return 3; /* -0.0 */
    if (fp_zpart_scale8_u32(0x01000000u) != 0x00000000u) return 4; /* exp=2 underflow -> +0 */
    if (fp_zpart_scale8_u32(0x81000000u) != 0x80000000u) return 5; /* exp=2 underflow -> -0 */
    if (fp_zpart_scale8_u32(0x7F800000u) != 0x7F800000u) return 6; /* +Inf preserved */
    if (fp_zpart_scale8_u32(0x7FC00001u) != 0x7FC00001u) return 7; /* NaN preserved */

    /* 2. Gate logic: active on all 4 split-screen windows (0x2FC6C0==0), bypassed on mirror/world/sky/off */
    for (u32 widx = 0; widx < 4u; widx++) {
        u32 win = widx << 16u;
        if (!fp_zpart_should_apply(1u, win, fp_z0, fp_z1, fp_z0, fp_z1, 0u)) return 10;
    }
    if (fp_zpart_should_apply(0u, 0u, fp_z0, fp_z1, fp_z0, fp_z1, 0u)) return 11; /* toggle off */
    if (fp_zpart_should_apply(1u, 1u, fp_z0, fp_z1, fp_z0, fp_z1, 0u)) return 12; /* mirror window */
    if (fp_zpart_should_apply(1u, 0u, w_z0,  fp_z1, fp_z0, fp_z1, 0u)) return 13; /* world near */
    if (fp_zpart_should_apply(1u, 0u, 0xBF800000u, 0xBF800000u, fp_z0, fp_z1, 0u)) return 14; /* (-1,-1) win begin */
    if (fp_zpart_should_apply(1u, 0u, 0u, 0u, fp_z0, fp_z1, 0u)) return 15; /* (0,0) restore */
    if (fp_zpart_should_apply(1u, 0u, fp_z0, fp_z1, fp_z0, fp_z1, 2u)) return 16; /* late_sky draw */
    if (fp_zpart_should_apply(1u, 0u, 0u, 0u, 0u, 0u, 0u)) return 17; /* uninit fp_z0==0 */

    /* 3. Row 2 transform preserves Rows 0, 1, 3 bit-for-bit and scales Row 2 by 0.125f */
    u32 rows[16];
    for (u32 i = 0; i < 16u; i++) rows[i] = f2u((float)(i + 1) * 0.75f);
    u32 orig[16];
    memcpy(orig, rows, sizeof(rows));
    fp_zpart_apply_row2(rows);
    for (u32 i = 0; i < 16u; i++) {
        if (i >= 8u && i <= 11u) {
            if (rows[i] != f2u(u2f(orig[i]) * 0.125f)) return 20;
        } else {
            if (rows[i] != orig[i]) return 21;
        }
    }

    /* 4. #36 Core Geometric Proof:
     *    - Stock FP barrel at d=0.35 wu collides with close world flare at d=0.90 wu (Z_world < Z_fp -> BLEED!).
     *    - Partitioned FP weapon stays strictly in [0.0, 0.125] and monotonic across [0.03..1024 wu],
     *      so EVERY world flare from d=0.075 wu to d=1000 wu satisfies Z_fp_part < Z_world (0 bleed!). */
    float z_fp_stock_barrel = stock_fp_z_ndc(0.35f, 0.01171875f, 1024.0f);
    float z_w_close_flare   = stock_world_z_ndc(0.90f, 0.0625f, 1024.0f);
    if (!(z_w_close_flare < z_fp_stock_barrel)) {
        fprintf(stderr, "expected stock bleed repro: z_w=%f z_fp=%f\n", z_w_close_flare, z_fp_stock_barrel);
        return 30;
    }

    float prev_z = -1.0f;
    const float fp_depths[] = { 0.03f, 0.08f, 0.15f, 0.25f, 0.35f, 0.50f, 0.75f, 1.5f, 10.0f, 1024.0f };
    for (size_t i = 0; i < sizeof(fp_depths)/sizeof(fp_depths[0]); i++) {
        float z_raw = stock_fp_z_ndc(fp_depths[i], 0.01171875f, 1024.0f);
        float z_part = u2f(fp_zpart_scale8_u32(f2u(z_raw)));
        if (!(z_part > prev_z) || z_part < 0.0f || z_part > 0.125001f) {
            fprintf(stderr, "FP depth monotonicity/range fail at d=%f: z_part=%f prev=%f\n", fp_depths[i], z_part, prev_z);
            return 31;
        }
        prev_z = z_part;
    }

    const float flare_depths[] = { 0.075f, 0.15f, 0.50f, 0.90f, 1.80f, 5.0f, 50.0f, 1000.0f };
    for (size_t i = 0; i < sizeof(flare_depths)/sizeof(flare_depths[0]); i++) {
        float z_w = stock_world_z_ndc(flare_depths[i], 0.0625f, 1024.0f);
        if (!(prev_z < z_w)) {
            fprintf(stderr, "world flare at d=%f (z=%f) not strictly behind FP max %f\n", flare_depths[i], z_w, prev_z);
            return 32;
        }
    }

    return 0;
}
`

func TestH36FpDepthPartition(t *testing.T) {
	gcc, err := exec.LookPath("gcc")
	if err != nil {
		t.Skipf("gcc not in PATH: %v", err)
	}
	root := filepath.Join("..", "..")
	raw, err := os.ReadFile(filepath.Join(root, "src", "gpu_timing.c"))
	if err != nil {
		t.Fatalf("read src/gpu_timing.c: %v", err)
	}
	s := string(raw)
	const beg = "/* FP_ZPART_BEGIN"
	const end = "/* FP_ZPART_END */"
	i0 := strings.Index(s, beg)
	i1 := strings.Index(s, end)
	if i0 < 0 || i1 < 0 || i1 <= i0 {
		t.Fatalf("missing FP_ZPART_BEGIN/END markers in src/gpu_timing.c")
	}
	block := s[i0 : i1+len(end)]
	src := strings.Replace(fpDepthPartitionDriver, "%PROD_BLOCK%", block, 1)

	dir := t.TempDir()
	cPath := filepath.Join(dir, "fp_zpart_test.c")
	binName := "fp_zpart_test"
	if runtime.GOOS == "windows" {
		binName += ".exe"
	}
	binPath := filepath.Join(dir, binName)
	if err := os.WriteFile(cPath, []byte(src), 0644); err != nil {
		t.Fatalf("write driver: %v", err)
	}
	cmd := exec.Command(gcc, "-std=c99", "-O2", "-Wall", "-Wextra", "-Werror", cPath, "-lm", "-o", binPath)
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("gcc compile failed: %v\n%s", err, out)
	}
	if out, err := exec.Command(binPath).CombinedOutput(); err != nil {
		t.Fatalf("fp_zpart_test failed: %v\n%s", err, out)
	}
}
