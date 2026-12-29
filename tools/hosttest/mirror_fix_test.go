package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func TestMirrorObliqueFixReal(t *testing.T) {
	raw, err := os.ReadFile(filepath.Join("..", "..", "src", "gpu_timing.c"))
	if err != nil {
		t.Fatalf("read gpu_timing.c: %v", err)
	}
	s := string(raw)
	bIdx := strings.Index(s, "/* MIRROR_OBLIQUE_SLICE_BEGIN */")
	eIdx := strings.Index(s, "/* MIRROR_OBLIQUE_SLICE_END */")
	if bIdx < 0 || eIdx <= bIdx {
		t.Fatalf("MIRROR_OBLIQUE_SLICE markers not found in src/gpu_timing.c")
	}
	slice := s[bIdx:eIdx]

	driver := `
#include <stdio.h>
#include <stdint.h>
#include <math.h>
` + slice + `

static float eval_z_ndc(const float p[16], float x, float y, float z) {
    float zc = x*p[2] + y*p[6] + z*p[10] + p[14];
    float wc = x*p[3] + y*p[7] + z*p[11] + p[15];
    return zc / wc;
}

static int fails;
static void chk(const char *n, int ok, float got) {
    if (!ok) { printf("FAIL %s got=%.6f\n", n, got); fails++; }
}

int main(void) {
    float p[16];
    float p00 = 0.803f, p11 = 1.428f, zf = 100.0f;

    /* 1. Standard non-oblique plane (0, 0, 1, -0.1) reproduces RH D3D [0,1] near=0.1, far=100 */
    float std_pl[4] = { 0.0f, 0.0f, 1.0f, -0.1f };
    chk("std_ret", mirror_oblique_fill(p, std_pl, p00, p11, 0.0f, 0.0f, zf) == 1, 0.0f);
    float z_near_std = eval_z_ndc(p, 0.0f, 0.0f, -0.1f);
    float z_far_std  = eval_z_ndc(p, 0.0f, 0.0f, -100.0f);
    chk("std_near_eps", z_near_std > 0.0f && z_near_std < 0.03f, z_near_std);
    chk("std_far_1", fabsf(z_far_std - 1.0f) < 1e-4f, z_far_std);

    /* 2. Dead-horizontal floor mirror (pz == 0, c40_reflect_jump): zero NaN/Inf and smooth across pz = +0.02 -> 0 -> -0.02 */
    float z_samples[3];
    float pzs[3] = { 0.02f, 0.0f, -0.02f };
    for (int i = 0; i < 3; i++) {
        float pl[4] = { 0.0f, 1.0f, pzs[i], 1.5f };
        chk("horiz_ok", mirror_oblique_fill(p, pl, p00, p11, 0.0f, 0.0f, zf) == 1, pzs[i]);
        for (int k = 0; k < 16; k++) chk("horiz_finite", isfinite(p[k]), p[k]);
        z_samples[i] = eval_z_ndc(p, 0.0f, 2.5f, -10.0f);
        chk("horiz_in_range", z_samples[i] > 0.0f && z_samples[i] < 1.0f, z_samples[i]);
    }
    chk("horiz_smooth_01", fabsf(z_samples[1] - z_samples[0]) < 0.05f, z_samples[1] - z_samples[0]);
    chk("horiz_smooth_12", fabsf(z_samples[2] - z_samples[1]) < 0.05f, z_samples[2] - z_samples[1]);

    /* 3. Tilted wall/door mirror (c40_reflect): behind-mirror door < 0 (clipped), floor > 0 (+eps), reflected room (0, 1] */
    float tilt_pl[4] = { 0.0f, 0.2588f, 0.9659f, -5.0f };
    chk("tilt_ok", mirror_oblique_fill(p, tilt_pl, p00, p11, 0.0f, 0.0f, zf) == 1, 0.0f);
    float z_behind = eval_z_ndc(p, 0.0f, 0.0f, -4.5f);
    float z_floor  = eval_z_ndc(p, 0.0f, 0.0f, -5.1765f);
    float z_front  = eval_z_ndc(p, 0.0f, 0.0f, -20.0f);
    chk("tilt_behind_clip", z_behind < 0.0f, z_behind);
    chk("tilt_floor_pos",   z_floor > 0.0f && z_floor < 0.01f, z_floor);
    chk("tilt_front_valid", z_front > z_floor && z_front <= 1.01f, z_front);

    /* 4. 1080I FIELD aspect scaling (p00 doubled via g_ana_k = 2.0f) stays exact */
    float side_pl[4] = { 0.5f, 0.0f, 0.866f, -5.0f };
    chk("field_ok", mirror_oblique_fill(p, side_pl, p00 * 2.0f, p11, 0.0f, 0.0f, zf) == 1, 0.0f);
    float z_corner = eval_z_ndc(p, -zf / (p00 * 2.0f), 0.0f, -zf);
    chk("field_far_corner_1", fabsf(z_corner - 1.0f) < 1e-4f, z_corner);

    return fails ? 1 : 0;
}
`
	dir := t.TempDir()
	src := filepath.Join(dir, "driver.c")
	bin := filepath.Join(dir, "driver.exe")
	if err := os.WriteFile(src, []byte(driver), 0644); err != nil {
		t.Fatal(err)
	}
	cmd := exec.Command("gcc", "-O2", "-Wall", "-Wextra", src, "-o", bin, "-lm")
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("compile failed: %v\n%s", err, out)
	}
	if out, err := exec.Command(bin).CombinedOutput(); err != nil {
		t.Fatalf("run failed: %v\n%s", err, out)
	}
}
