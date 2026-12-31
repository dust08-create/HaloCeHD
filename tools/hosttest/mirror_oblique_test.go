package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

func extractGPUTimingSlice(t *testing.T, begMarker, endMarker string) string {
	t.Helper()
	raw, err := os.ReadFile(filepath.Join("..", "..", "src", "gpu_timing.c"))
	if err != nil {
		t.Fatalf("read gpu_timing.c: %v", err)
	}
	s := string(raw)
	i0 := strings.Index(s, begMarker)
	i1 := strings.Index(s, endMarker)
	if i0 < 0 || i1 <= i0 {
		t.Fatalf("markers %q..%q not found in src/gpu_timing.c", begMarker, endMarker)
	}
	return s[i0 : i1+len(endMarker)]
}

func runMirrorObliqueDriver(t *testing.T, name, code string) {
	t.Helper()
	gcc, err := exec.LookPath("gcc")
	if err != nil {
		t.Skip("gcc not in PATH")
	}
	dir := t.TempDir()
	src := filepath.Join(dir, name+".c")
	exe := filepath.Join(dir, name)
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	if err := os.WriteFile(src, []byte(code), 0644); err != nil {
		t.Fatal(err)
	}
	cmd := exec.Command(gcc, "-O2", "-Wall", "-Wextra", "-Werror", src, "-o", exe, "-lm")
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("compile %s failed: %v\n%s", name, err, out)
	}
	if out, err := exec.Command(exe).CombinedOutput(); err != nil {
		t.Fatalf("run %s failed: %v\n%s", name, err, out)
	}
}

const mirrorObliqueCommon = `
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include <math.h>
typedef uint8_t  u8;
typedef uint16_t u16;
typedef uint32_t u32;
#define H7_F540_HOSTTEST 1

static inline float eval_z_clip(const float p[16], float x, float y, float z) {
    return x*p[2] + y*p[6] + z*p[10] + p[14];
}
static inline float eval_w_clip(const float p[16], float x, float y, float z) {
    return x*p[3] + y*p[7] + z*p[11] + p[15];
}
static inline float eval_z_ndc(const float p[16], float x, float y, float z) {
    return eval_z_clip(p, x, y, z) / eval_w_clip(p, x, y, z);
}
static inline int check_finite_mat(const float p[16]) {
    for (int i = 0; i < 16; i++) {
        if (!isfinite(p[i])) return 0;
    }
    return 1;
}
`

func TestObliquePlaneExactZero(t *testing.T) {
	oblique := extractGPUTimingSlice(t, "/* MIRROR_OBLIQUE_SLICE_BEGIN */", "/* MIRROR_OBLIQUE_SLICE_END */")
	driver := mirrorObliqueCommon + oblique + `
int main(void) {
    const float degs[4] = { 0.0f, 30.0f, 45.0f, 60.0f };
    const float p00 = 0.803f, p11 = 1.428f, zf = 100.0f;
    const float dist = 5.0f;
    const float pi = 3.14159265358979323846f;

    for (int i = 0; i < 4; i++) {
        float rad = degs[i] * pi / 180.0f;
        /* View-space plane in Halo convention: C = (-nx, -ny, -nz, d) with normal pointing toward camera (-nz = -cos) */
        float nx = sinf(rad), ny = 0.0f, nz = cosf(rad);
        float pl[4] = { nx, ny, nz, -dist };
        float p[16];
        if (mirror_oblique_fill(p, pl, p00, p11, 0.0f, 0.0f, zf) != 1) {
            printf("FAIL angle=%.1f expected oblique=1\n", degs[i]);
            return 1;
        }
        if (!check_finite_mat(p)) return 2;

        /* Effective oblique clip plane: -nx*x - ny*y - nz*z + (-dist + MIRROR_PLANE_EPS) == 0 */
        float d_eff = dist - MIRROR_PLANE_EPS;
        /* Sample multiple lateral offsets along the mirror plane */
        const float xs[3] = { -1.5f, 0.0f, +1.5f };
        for (int k = 0; k < 3; k++) {
            float x = xs[k];
            float y = (float)(k - 1) * 0.75f;
            float z = -(d_eff + nx * x) / nz;
            float zndc = eval_z_ndc(p, x, y, z);
            if (fabsf(zndc) >= 1e-5f) {
                printf("FAIL exact_zero angle=%.1f x=%.2f zndc=%.8f\n", degs[i], x, zndc);
                return 3;
            }
            /* Point 0.05 wu in front of mirror (between camera and mirror) -> Z_clip < 0 (clipped) */
            float z_front = eval_z_clip(p, x + 0.05f * nx, y, z + 0.05f * nz);
            if (!(z_front < 0.0f)) {
                printf("FAIL front_clip angle=%.1f z_front=%.6f\n", degs[i], z_front);
                return 4;
            }
            /* Point 2.0 wu behind mirror (reflected scene) -> 0 < Z_clip <= W_clip */
            float bx = x - 2.0f * nx, bz = z - 2.0f * nz;
            float z_back = eval_z_clip(p, bx, y, bz);
            float w_back = eval_w_clip(p, bx, y, bz);
            if (!(z_back > 0.0f && z_back <= w_back)) {
                printf("FAIL back_visible angle=%.1f z=%.6f w=%.6f\n", degs[i], z_back, w_back);
                return 5;
            }
        }
        /* Raw un-pulled mirror surface stays slightly > 0 (zero floor z-fighting) */
        float z_raw = eval_z_ndc(p, 0.0f, 0.0f, -dist / nz);
        if (!(z_raw > 0.0f && z_raw < 0.002f)) {
            printf("FAIL raw_pullback angle=%.1f z_raw=%.6f\n", degs[i], z_raw);
            return 6;
        }
    }
    printf("PASS TestObliquePlaneExactZero\n");
    return 0;
}
`
	runMirrorObliqueDriver(t, "oblique_zero", driver)
}

func TestStraddlingAndBehindCamera(t *testing.T) {
	oblique := extractGPUTimingSlice(t, "/* MIRROR_OBLIQUE_SLICE_BEGIN */", "/* MIRROR_OBLIQUE_SLICE_END */")
	driver := mirrorObliqueCommon + oblique + `
int main(void) {
    /* Sweep c_w across in-front (-0.5..-0.050), straddling (-0.049..+0.049), and behind-camera (+0.050..+0.5):
     * for pl = (0, 0, 1, cw), plane is at z = cw, so cw <= -0.05 is in front of camera (oblique=1),
     * |cw| < 0.05 straddles camera (stock=0), and cw >= +0.05 lies behind camera (+Z, dot_cq < 0 -> stock=0). */
    const float cws[9] = { -0.5f, -0.051f, -0.050f, -0.049f, 0.0f, +0.049f, +0.050f, +0.051f, +0.5f };
    const int want[9]  = {  1,     1,       1,       0,       0,    0,       0,       0,       0    };
    const float p00 = 0.803f, p11 = 1.428f, zf = 100.0f;
    const float stock_scale = zf / (zf - 0.0625f);

    for (int i = 0; i < 9; i++) {
        float pl[4] = { 0.0f, 0.0f, 1.0f, cws[i] };
        float p[16];
        int got = mirror_oblique_fill(p, pl, p00, p11, 0.0f, 0.0f, zf);
        if (got != want[i]) {
            printf("FAIL cw=%.4f got=%d want=%d\n", cws[i], got, want[i]);
            return 1;
        }
        if (!check_finite_mat(p)) {
            printf("FAIL non-finite cw=%.4f\n", cws[i]);
            return 2;
        }
        if (got == 0) {
            /* Must be exact stock RH D3D near=0.0625 projection */
            if (fabsf(p[2]) > 1e-7f || fabsf(p[6]) > 1e-7f ||
                fabsf(p[10] - (-stock_scale)) > 1e-5f ||
                fabsf(p[14] - (-0.0625f * stock_scale)) > 1e-5f) {
                printf("FAIL stock_fallback mismatch cw=%.4f\n", cws[i]);
                return 3;
            }
        }
    }

    /* Degenerate zero normal and NaN plane must cleanly return stock projection with zero NaN */
    {
        float p[16];
        float zero_pl[4] = { 0.0f, 0.0f, 0.0f, -1.0f };
        if (mirror_oblique_fill(p, zero_pl, p00, p11, 0.0f, 0.0f, zf) != 0 || !check_finite_mat(p)) return 4;
        float nan_pl[4] = { 0.0f, 0.0f, 1.0f, NAN };
        if (mirror_oblique_fill(p, nan_pl, p00, p11, 0.0f, 0.0f, zf) != 0 || !check_finite_mat(p)) return 5;
        float valid_pl[4] = { 0.0f, 0.0f, 1.0f, -2.0f };
        if (mirror_oblique_fill(p, valid_pl, p00, p11, 0.0f, 0.0f, NAN) != 1 || !check_finite_mat(p)) return 6;
    }

    printf("PASS TestStraddlingAndBehindCamera\n");
    return 0;
}
`
	runMirrorObliqueDriver(t, "straddling", driver)
}

func TestGrazingAngleZ24Monotonicity(t *testing.T) {
	oblique := extractGPUTimingSlice(t, "/* MIRROR_OBLIQUE_SLICE_BEGIN */", "/* MIRROR_OBLIQUE_SLICE_END */")
	driver := mirrorObliqueCommon + oblique + `
int main(void) {
    const float p00 = 0.803f, p11 = 1.428f, zf = 100.0f;
    const float pi = 3.14159265358979323846f;
    const double z24_max = 16777215.0;

    /* 1. Sweep grazing wall mirror incidence 75..89.5 deg + 90.0 deg horizontal floor (c40_reflect_jump) */
    const float degs[10] = { 75.0f, 78.0f, 80.0f, 82.0f, 85.0f, 87.0f, 88.5f, 89.0f, 89.5f, 90.0f };
    for (int i = 0; i < 10; i++) {
        float rad = degs[i] * pi / 180.0f;
        float nx = sinf(rad), nz = cosf(rad);
        /* Plane C = (-nx, 0, -nz, -1.5): reflected scene visible on -X side (x < 0) or +X when flipped */
        float pl[4] = { -nx, 0.0f, nz, -1.5f }; /* C = (+nx, 0, -nz, -1.5) -> visible for +X */
        float p[16];
        int ok = mirror_oblique_fill(p, pl, p00, p11, 0.0f, 0.0f, zf);
        if (!check_finite_mat(p)) return 1;
        if (ok != 1) {
            printf("FAIL grazing angle=%.1f unexpectedly rejected\n", degs[i]);
            return 2;
        }
        /* Evaluate along a visible ray inside frustum (dx = +0.5/p00, dy = 0) at z = -99.5 and z = -100.0 wu */
        float dx = 0.5f / p00;
        float t1 = 99.5f, t2 = 100.0f;
        float z1 = eval_z_ndc(p, dx * t1, 0.0f, -t1);
        float z2 = eval_z_ndc(p, dx * t2, 0.0f, -t2);
        if (!(z1 > 0.0f && z2 > z1 && z2 <= 1.0f)) {
            printf("FAIL range angle=%.1f z1=%.6f z2=%.6f\n", degs[i], z1, z2);
            return 3;
        }
        double q1 = floor((double)z1 * z24_max);
        double q2 = floor((double)z2 * z24_max);
        if (!(q2 > q1)) {
            printf("FAIL z24_mono angle=%.1f q1=%.0f q2=%.0f\n", degs[i], q1, q2);
            return 4;
        }
    }

    /* 2. Sweep past-parallel angles 95..150 deg: guard MUST trip cleanly before dot_cq -> 0 singularity,
     * and every accepted or fallback matrix keeps finite entries and monotonic Z24 depth. */
    int tripped = 0;
    for (int deg = 95; deg <= 150; deg += 5) {
        float rad = (float)deg * pi / 180.0f;
        float pl[4] = { -sinf(rad), 0.0f, cosf(rad), -1.5f };
        float p[16];
        int ok = mirror_oblique_fill(p, pl, p00, p11, 0.0f, 0.0f, zf);
        if (!check_finite_mat(p)) return 5;
        if (ok == 0) {
            tripped = 1;
        } else {
            /* Accepted angle must keep Row2 bounded (scale <= 100) and Z24 strictly increasing on visible ray */
            float dx = 0.99f / p00;
            float t1 = 99.5f, t2 = 100.0f;
            float z1 = eval_z_ndc(p, dx * t1, 0.0f, -t1);
            float z2 = eval_z_ndc(p, dx * t2, 0.0f, -t2);
            if (!(z2 > z1 && floor((double)z2 * z24_max) > floor((double)z1 * z24_max))) {
                printf("FAIL past_parallel deg=%d z1=%.6f z2=%.6f\n", deg, z1, z2);
                return 6;
            }
        }
    }
    if (!tripped) {
        printf("FAIL singularity guard never tripped across 95..150 deg\n");
        return 7;
    }

    /* 3. Extreme ultra-wide FOV with minimum |cw| = 0.05 trips Z24 precision floor (scale*|cw| < 0.02) */
    {
        float p[16];
        float pl[4] = { -0.7071f, 0.0f, 0.7071f, -0.05f };
        if (mirror_oblique_fill(p, pl, 0.15f, 0.15f, 0.0f, 0.0f, zf) != 0) {
            printf("FAIL z24 floor guard did not trip for ultra-wide min-cw\n");
            return 8;
        }
    }

    printf("PASS TestGrazingAngleZ24Monotonicity\n");
    return 0;
}
`
	runMirrorObliqueDriver(t, "grazing_z24", driver)
}

func TestSniperZoomNarrowFOV(t *testing.T) {
	oblique := extractGPUTimingSlice(t, "/* MIRROR_OBLIQUE_SLICE_BEGIN */", "/* MIRROR_OBLIQUE_SLICE_END */")
	driver := mirrorObliqueCommon + oblique + `
int main(void) {
    const float base_p00 = 0.803f, base_p11 = 1.428f, zf = 100.0f;
    const float zooms[3] = { 2.0f, 8.0f, 8.0f };
    const float ana_k[3] = { 1.0f, 1.0f, 2.0f }; /* 2x, 8x, and 8x in 1080I FIELD */
    float pl[4] = { 0.5f, 0.25f, 0.8291562f, -4.0f }; /* tilted wall/floor mirror */
    float p_unzoomed[16];
    if (mirror_oblique_fill(p_unzoomed, pl, base_p00, base_p11, 0.0f, 0.0f, zf) != 1) return 1;

    for (int i = 0; i < 3; i++) {
        float p00 = base_p00 * zooms[i] * ana_k[i];
        float p11 = base_p11 * zooms[i];
        float p[16];
        if (mirror_oblique_fill(p, pl, p00, p11, 0.0f, 0.0f, zf) != 1) {
            printf("FAIL zoom=%.0fx expected oblique=1\n", zooms[i]);
            return 2;
        }
        if (!check_finite_mat(p)) return 3;

        /* Row 2 MUST differ from unzoomed projection (proves live zoomed M00/M11 used, not cached) */
        if (fabsf(p[2] - p_unzoomed[2]) < 1e-3f) {
            printf("FAIL zoom=%.0fx did not use live zoomed M00/M11\n", zooms[i]);
            return 4;
        }

        /* Point on effective oblique clip plane projects to |Z_clip / W_clip| < 1e-5f */
        float d_eff = 4.0f - MIRROR_PLANE_EPS;
        float z_on = -(d_eff) / pl[2];
        float zndc_plane = eval_z_ndc(p, 0.0f, 0.0f, z_on);
        if (fabsf(zndc_plane) >= 1e-5f) {
            printf("FAIL zoom=%.0fx plane zndc=%.8f\n", zooms[i], zndc_plane);
            return 5;
        }

        /* Live zoomed opposite far corner q = (-zf/p00, -zf/p11, -zf) MUST project to Z_ndc == 1.0f */
        float zndc_q = eval_z_ndc(p, -zf / p00, -zf / p11, -zf);
        if (fabsf(zndc_q - 1.0f) >= 1e-4f) {
            printf("FAIL zoom=%.0fx live far corner zndc=%.6f\n", zooms[i], zndc_q);
            return 6;
        }
    }

    /* Degenerate |M00| <= 1e-4f or |M11| <= 1e-4f -> clean stock fallback, zero NaN */
    {
        float p[16];
        if (mirror_oblique_fill(p, pl, 1e-5f, base_p11, 0.0f, 0.0f, zf) != 0 || !check_finite_mat(p)) return 7;
        if (mirror_oblique_fill(p, pl, base_p00, -1e-5f, 0.0f, 0.0f, zf) != 0 || !check_finite_mat(p)) return 8;
        if (mirror_oblique_fill(p, pl, NAN, base_p11, 0.0f, 0.0f, zf) != 0 || !check_finite_mat(p)) return 9;
    }

    printf("PASS TestSniperZoomNarrowFOV\n");
    return 0;
}
`
	runMirrorObliqueDriver(t, "sniper_zoom", driver)
}

func Test1080IFieldYShiftParity(t *testing.T) {
	f540 := extractGPUTimingSlice(t, "/* F540_SHIFT_BEGIN", "/* F540_SHIFT_END */")
	oblique := extractGPUTimingSlice(t, "/* MIRROR_OBLIQUE_SLICE_BEGIN */", "/* MIRROR_OBLIQUE_SLICE_END */")
	driver := mirrorObliqueCommon + f540 + "\n" + oblique + `
static void drive_vsm_rows(float rows[16], u32 win, u32 res_cur, u32 loading_seen) {
    if (vsm_f540_should_shift(win, res_cur, (u32)g_f540_lock60, loading_seen) != 0u) {
        vsm_field_shift_y(rows, (u32)g_f540_parity, (u32)(g_f540_lock60 - 4u));
    }
}

int main(void) {
    /* Build a real Lengyel oblique mirror projection (transposed into 4 view*proj rows for VSC c0..c3) */
    float proj[16];
    float pl[4] = { 0.0f, 0.5f, 0.8660254f, -3.0f };
    if (mirror_oblique_fill(proj, pl, 0.803f * 2.0f, 1.428f, 0.0f, 0.0f, 100.0f) != 1) return 1;
    float base_rows[16];
    for (int r = 0; r < 4; r++) {
        for (int c = 0; c < 4; c++) {
            base_rows[r * 4 + c] = proj[c * 4 + r];
        }
    }

    /* Ramp to steady-state 60 Hz lock (g_f540_lock60 == 46 / F540_LOCK_MAX) with alternating mirror + main window passes per VBlank */
    u32 vbl = 500u;
    gm_wb_f540_step(0u, vbl, 0u, 0u, 0u); /* seed prev on main window */
    for (int f = 0; f < 48; f++) {
        vbl += 1u;
        /* Mirror pass (win_kind == 1) runs FIRST on this VBlank: must NOT step f540_vbl_step or drop lock60 */
        gm_wb_f540_step(1u, vbl, 0u, 0u, 0u);
        /* Main window (win_kind == 0) runs SECOND on same VBlank: sees dvbl == 1 and stays locked */
        gm_wb_f540_step(0u, vbl, 0u, 0u, 0u);
    }
    if (g_f540_lock60 != 46u) {
        printf("FAIL mirror pass broke 60Hz lock: lock60=%u\n", (unsigned)g_f540_lock60);
        return 2;
    }

    /* 1. Mirror pass (win = 0x00000001u, or split-screen mirror 0x00010001u): dy == 0.0f, Row 1 & oblique Row 2 exact */
    const u32 mirror_wins[2] = { 0x00000001u, 0x00010001u };
    for (int k = 0; k < 2; k++) {
        float rows[16];
        memcpy(rows, base_rows, sizeof(rows));
        drive_vsm_rows(rows, mirror_wins[k], 7u, 0u);
        if (memcmp(rows, base_rows, sizeof(rows)) != 0) {
            printf("FAIL mirror pass mutated rows for win=0x%08X\n", mirror_wins[k]);
            return 3;
        }
    }

    /* 2. Main pass (win = 0x00000000u) across consecutive alternating parities (0 and 1):
     * exact +/-0.0009259259f * Row3 shift and 0.0f DC mean, Row 2 untouched. */
    float shifted[2][16];
    for (int step = 0; step < 2; step++) {
        vbl += 1u;
        gm_wb_f540_step(1u, vbl, 0u, 0u, 0u);
        gm_wb_f540_step(0u, vbl, 0u, 0u, 0u);
        if (g_f540_lock60 != 46u) return 4;
        u32 p = (u32)g_f540_parity;
        memcpy(shifted[p], base_rows, sizeof(base_rows));
        drive_vsm_rows(shifted[p], 0x00000000u, 7u, 0u);
        float want_dy = (p == 0u) ? -0.0009259259f : +0.0009259259f;
        for (int c = 0; c < 4; c++) {
            float want_y = base_rows[4 + c] + want_dy * base_rows[12 + c];
            if (fabsf(shifted[p][4 + c] - want_y) > 1e-7f) {
                printf("FAIL main shift p=%u c=%d got=%.8f want=%.8f\n", p, c, shifted[p][4 + c], want_y);
                return 5;
            }
            if (memcmp(&shifted[p][8 + c], &base_rows[8 + c], 4) != 0) {
                printf("FAIL main pass mutated Row 2\n");
                return 6;
            }
        }
    }
    /* Verify 0.0f DC mean across even+odd pair */
    for (int c = 0; c < 4; c++) {
        float mean_y = 0.5f * (shifted[0][4 + c] + shifted[1][4 + c]);
        if (fabsf(mean_y - base_rows[4 + c]) > 1e-7f) {
            printf("FAIL non-zero DC mean c=%d\n", c);
            return 7;
        }
    }

    /* 3. Non-1080I mode (res_cur == 3) or loading screen (loading_seen == 1) never shifts */
    if (vsm_f540_should_shift(0u, 3u, 46u, 0u) != 0u) return 8;
    if (vsm_f540_should_shift(0u, 7u, 46u, 1u) != 0u) return 9;

    printf("PASS Test1080IFieldYShiftParity\n");
    return 0;
}
`
	runMirrorObliqueDriver(t, "f540_mirror_parity", driver)
}
