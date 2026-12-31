package hosttest

import (
	"bytes"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

const zoomScaleDriver = `
#define H7_ZOOM_HOSTTEST 1
#include <stdio.h>
#include <math.h>
#include <stdint.h>
#include "gpu_res.c"

static int fails;

static void check_near(const char *tag, float got, float want, float eps)
{
    float d = got - want;
    if (d < 0.0f) d = -d;
    if (d > eps) {
        fprintf(stderr, "FAIL %s: got=%.6f want=%.6f (diff=%.6f > %.6f)\n", tag, got, want, d, eps);
        fails++;
    }
}

int main(void)
{
    struct {
        const char *name;
        u32 res_cur;
        s32 w, h, physW, physH;
        float ana_ik, want_kx, want_ky, tv_aspect;
    } cases[] = {
        { "480p_4x3",              0u,  640,  480,  640,  480, 1.0f,        1.0f,         1.0f,         4.0f / 3.0f },
        { "480p_wide_16x9",        1u,  640,  480,  640,  480, 4.0f / 3.0f, 4.0f / 3.0f,  1.0f,         16.0f / 9.0f },
        { "720p_16x9",             3u, 1280,  720, 1280,  720, 1.0f,        2.0f / 3.0f,  2.0f / 3.0f,  16.0f / 9.0f },
        { "dynres_960x540_in_720", 6u,  960,  540, 1280,  720, 1.0f,        8.0f / 9.0f,  8.0f / 9.0f,  16.0f / 9.0f },
        { "dynres_240p_in_720",    6u,  426,  240, 1280,  720, 1.0f,        (1280.0f / 426.0f) * (2.0f / 3.0f), 2.0f, 16.0f / 9.0f },
        { "1080i_field_1920x540",  7u, 1920,  540, 1920,  540, 0.5f,        4.0f / 9.0f,  8.0f / 9.0f,  16.0f / 9.0f },
        { "1080i_full_1920x1080",  4u, 1920, 1080, 1920, 1080, 1.0f,        4.0f / 9.0f,  4.0f / 9.0f,  16.0f / 9.0f },
        { "aniso_dynres_960x720",  6u,  960,  720, 1280,  720, 1.0f,        8.0f / 9.0f,  2.0f / 3.0f,  16.0f / 9.0f },
    };
    u32 i;
    for (i = 0u; i < (u32)(sizeof(cases) / sizeof(cases[0])); i++) {
        float kx = 0.0f, ky = 0.0f;
        float h_frac, w_frac;
        zoom_compute_mask_scale(cases[i].res_cur, cases[i].w, cases[i].h,
                                cases[i].physW, cases[i].physH, cases[i].ana_ik, &kx, &ky);
        check_near(cases[i].name, kx, cases[i].want_kx, 1e-4f);
        check_near(cases[i].name, ky, cases[i].want_ky, 1e-4f);
        /* Artist-intended 480p invariant: 256px mask spans 256/480 = 53.333% of TV height & exact circle */
        h_frac = (256.0f / ky) / (float)cases[i].h;
        w_frac = (256.0f / kx) / (float)cases[i].w;
        check_near(cases[i].name, h_frac, 256.0f / 480.0f, 1e-4f);
        check_near(cases[i].name, w_frac * cases[i].tv_aspect, h_frac, 1e-3f);
    }

    /* Row transform: preserves center, expands 720p mask to 384px, skips screen copy (1.0f) and unbound stage */
    {
        const float c0 = 1.0f / 256.0f;
        const float xc = 640.0f, yc = 360.0f;
        float rows[24];
        u8 mask[4] = { 1u, 1u, 0u, 0u };
        for (i = 0u; i < 24u; i++) rows[i] = 0.0f;
        rows[0] = c0; rows[3] = 0.5f - c0 * xc; rows[5] = c0; rows[7] = 0.5f - c0 * yc;
        rows[8] = 1.0f; rows[13] = 1.0f;
        rows[16] = c0; rows[19] = 0.5f - c0 * xc; rows[21] = c0; rows[23] = 0.5f - c0 * yc;

        zoom_apply_mask_rows(rows, mask, xc, yc, 2.0f / 3.0f, 2.0f / 3.0f);
        check_near("center_u", rows[0] * xc + rows[3], 0.5f, 1e-5f);
        check_near("center_v", rows[5] * yc + rows[7], 0.5f, 1e-5f);
        check_near("edge720_u", rows[0] * (xc + 192.0f) + rows[3], 1.0f, 1e-5f);
        check_near("edge720_v", rows[5] * (yc + 192.0f) + rows[7], 1.0f, 1e-5f);
        check_near("screen_copy_u", rows[8], 1.0f, 1e-7f);
        check_near("screen_copy_v", rows[13], 1.0f, 1e-7f);
        check_near("unbound_u", rows[16], c0, 1e-7f);
        check_near("unbound_v", rows[21], c0, 1e-7f);
    }

    /* #35: linear scope masks (flag 0x10) have c0 = c1 = 1.0 exactly - they must still scale about the
     * centre; the screen-sized dummy stage 0 (identity rows c3 = 0.5 + bounds origin) must not. */
    {
        const float xc = 640.0f, yc = 360.0f;
        float rows[24];
        u8 mask[4] = { 1u, 1u, 1u, 0u };
        u8 lin[3] = { 1u, 1u, 0u };
        for (i = 0u; i < 24u; i++) rows[i] = 0.0f;
        /* stage 0: dummy identity (x0 = 0, y0 = 0 bounds origin); stage 1: real 400x300 linear mask
         * centred on the bounds; stage 2: swizzled (lin == 0) so its 1.0 rows are the screen copy */
        rows[0] = 1.0f; rows[3] = 0.5f; rows[5] = 1.0f; rows[7] = 0.5f;
        rows[8] = 1.0f; rows[11] = 0.5f + (200.0f - xc); rows[13] = 1.0f; rows[15] = 0.5f + (150.0f - yc);
        rows[16] = 1.0f; rows[19] = 0.5f; rows[21] = 1.0f; rows[23] = 0.5f;
        zoom_mark_linear_masks(mask, rows, lin, 0.0f, 0.0f);
        if (mask[0] != 1u || mask[1] != 2u || mask[2] != 1u) {
            fprintf(stderr, "FAIL linear_mark: %u %u %u\n", mask[0], mask[1], mask[2]);
            fails++;
        }
        zoom_apply_mask_rows(rows, mask, xc, yc, 2.0f / 3.0f, 2.0f / 3.0f);
        check_near("dummy_u", rows[0], 1.0f, 1e-7f);
        check_near("dummy_c3", rows[3], 0.5f, 1e-7f);
        check_near("lin_u_scale", rows[8], 2.0f / 3.0f, 1e-6f);
        check_near("lin_v_scale", rows[13], 2.0f / 3.0f, 1e-6f);
        /* the mask centre pixel keeps its texel; the mask edge (200 px from centre) now sits at 133 px */
        check_near("lin_center_u", rows[8] * xc + rows[11], 0.5f + 200.0f, 1e-3f);
        check_near("lin_edge_u", rows[8] * (xc + 300.0f) + rows[11], 0.5f + 400.0f, 1e-3f);
        check_near("lin_center_v", rows[13] * yc + rows[15], 0.5f + 150.0f, 1e-3f);
        check_near("swz_screen_u", rows[16], 1.0f, 1e-7f);
    }

    if (fails) return 1;
    puts("zoom_scale_test: PASS");
    return 0;
}
`

func TestH35ZoomScope480pSizing(t *testing.T) {
	gcc, err := exec.LookPath("gcc")
	if err != nil {
		t.Skip("gcc not on PATH")
	}
	dir := t.TempDir()
	srcC := filepath.Join(dir, "driver.c")
	bin := filepath.Join(dir, "driver")
	if runtime.GOOS == "windows" {
		bin += ".exe"
	}
	if err := os.WriteFile(srcC, []byte(zoomScaleDriver), 0o644); err != nil {
		t.Fatal(err)
	}
	root := filepath.Join("..", "..")
	cmd := exec.Command(gcc, "-std=c99", "-O2", "-Wall", "-Wextra", "-Werror",
		"-I", filepath.Join(root, "src"), srcC, "-o", bin)
	var out bytes.Buffer
	cmd.Stdout = &out
	cmd.Stderr = &out
	if err := cmd.Run(); err != nil {
		t.Fatalf("gcc compile failed: %v\n%s", err, out.String())
	}
	out.Reset()
	run := exec.Command(bin)
	run.Stdout = &out
	run.Stderr = &out
	if err := run.Run(); err != nil {
		t.Fatalf("zoom_scale_test failed: %v\n%s", err, out.String())
	}
}

// #35: zoom_scale_c reads the linear-mask stage bitmaps (boff 0x08/0x28/0x34) of zoom_geometry's
// param_1 for EVERY stage whose mask is bound - not only for the 343GS cutscene (p1[0x23] != 0).
// The weapon zoom (p1[0x23] == 0) also binds the black inner-tick stages 1/2.  (zoom_scale_c itself
// dereferences fixed Xbox addresses, so the read gate is pinned at source level.)
func TestH35ZoomStageBitmapReadNotCutsceneGated(t *testing.T) {
	b, err := os.ReadFile(filepath.Join("..", "..", "src", "gpu_res.c"))
	if err != nil {
		t.Fatal(err)
	}
	src := strings.ReplaceAll(string(b), "\r\n", "\n")
	i := strings.Index(src, "void GC_FAST zoom_scale_c")
	if i < 0 {
		t.Fatal("zoom_scale_c not found")
	}
	body := src[i:]
	body = body[:strings.Index(body, "zoom_apply_mask_rows(rows, m")]
	if strings.Contains(body, "p1[0x23]") {
		t.Fatal("zoom_scale_c gates stage bitmap reads on the 343GS cutscene flag p1[0x23]")
	}
	rd := strings.Index(body, "if (p1 && m[s]) bmp = (const u8 *)(*(const u32 *)(p1 + boff[s]));")
	nn := strings.Index(body, "if (bmp && (bmp[0x0E] & 0x10u)) lin[s] = 1u;")
	if rd < 0 || nn < rd {
		t.Fatal("stage bitmap must be read when p1 && m[s] and null-checked before bmp[0x0E] & 0x10")
	}
}