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

// #1252 Fix 1: verbatim-C hosttest extracting struct lsc_plane + lsc_clip_poly()
// from src/occ_cull.c and lsc_ltab[6] from src/lights.c, compiling and running
// them directly so integer -1 (NaN) / +1 (denormal) in lsc_ltab can never regress.
func TestLightClipPlaneTable(t *testing.T) {
	cc := os.Getenv("CC")
	if cc == "" {
		cc = "gcc"
	}
	if _, err := exec.LookPath(cc); err != nil {
		t.Skipf("no host C compiler (%s): %v", cc, err)
	}

	repo := filepath.Join("..", "..")
	occCullBytes, err := os.ReadFile(filepath.Join(repo, "src", "occ_cull.c"))
	if err != nil {
		t.Fatalf("read src/occ_cull.c: %v", err)
	}
	lightsBytes, err := os.ReadFile(filepath.Join(repo, "src", "lights.c"))
	if err != nil {
		t.Fatalf("read src/lights.c: %v", err)
	}
	occCull := string(occCullBytes)
	lights := string(lightsBytes)

	// Extract verbatim struct lsc_plane and lsc_clip_poly from src/occ_cull.c.
	planeIdx := strings.Index(occCull, "struct lsc_plane {")
	if planeIdx < 0 {
		t.Fatalf("struct lsc_plane not found in src/occ_cull.c")
	}
	planeEnd := strings.Index(occCull[planeIdx:], "};")
	if planeEnd < 0 {
		t.Fatalf("struct lsc_plane end not found")
	}
	planeDef := occCull[planeIdx : planeIdx+planeEnd+2]

	clipIdx := strings.Index(occCull, "u32 lsc_clip_poly(")
	if clipIdx < 0 {
		t.Fatalf("lsc_clip_poly not found in src/occ_cull.c")
	}
	clipBody := occCull[clipIdx:]

	// Extract verbatim lsc_ltab definition from src/lights.c.
	ltabIdx := strings.Index(lights, "struct lsc_plane lsc_ltab[6]")
	if ltabIdx < 0 {
		t.Fatalf("struct lsc_plane lsc_ltab[6] not found in src/lights.c (must use float signs, not s32 -1/+1)")
	}
	ltabEnd := strings.Index(lights[ltabIdx:], "};")
	if ltabEnd < 0 {
		t.Fatalf("lsc_ltab end not found in src/lights.c")
	}
	ltabDef := lights[ltabIdx : ltabIdx+ltabEnd+2]

	driver := `#include <stdio.h>
#include <stdint.h>
#include <math.h>
typedef uint32_t u32;
` + planeDef + "\n" + ltabDef + "\n" + clipBody + `
static int fails;
static void check(const char *n, int cond) {
	if (!cond) { printf("FAIL %s\n", n); fails++; }
}
int main(void) {
	u32 p, i, n;
	float pa[30], pb[30];

	/* 1. Every plane sign must be exact IEEE-754 -1.0f or +1.0f (never NaN / denormal). */
	check("ltab_size_72", sizeof(lsc_ltab) == 72u);
	for (p = 0; p < 6u; p++) {
		float s = lsc_ltab[p].sign;
		check("sign_finite", isfinite(s));
		check("sign_unit", s == -1.0f || s == 1.0f);
		check("axis_aligned", lsc_ltab[p].axis_off == 0u || lsc_ltab[p].axis_off == 4u || lsc_ltab[p].axis_off == 8u);
	}

	/* Set up a +-5.0 unit light cube (matching lgt_volume_c omni path, rr = 1.0f). */
	lsc_ltab[0].off_scale = lsc_ltab[1].off_scale = lsc_ltab[2].off_scale = lsc_ltab[3].off_scale = 5.0f;
	lsc_ltab[4].off_scale = 5.0f;
	lsc_ltab[5].off_scale = 5.0f;

	/* 2. Triangle strictly inside the light cube -> must keep all 3 vertices (never 0 / NaN). */
	pa[0] = -1.0f; pa[1] = -1.0f; pa[2] = 0.0f;
	pa[3] =  1.0f; pa[4] = -1.0f; pa[5] = 0.0f;
	pa[6] =  0.0f; pa[7] =  1.0f; pa[8] = 1.0f;
	n = lsc_clip_poly(pa, pb, lsc_ltab, 1.0f);
	check("inside_kept_ge3", n >= 3u);
	for (i = 0; i < n * 3u; i++) {
		check("inside_finite", isfinite(pa[i]));
		check("inside_bounds", pa[i] >= -5.001f && pa[i] <= 5.001f);
	}

	/* 3. Triangle straddling the +X plane -> clipped cleanly to >= 3 vertices within cube. */
	pa[0] =  2.0f; pa[1] =  0.0f; pa[2] = 0.0f;
	pa[3] =  8.0f; pa[4] =  0.0f; pa[5] = 0.0f;
	pa[6] =  2.0f; pa[7] =  3.0f; pa[8] = 0.0f;
	n = lsc_clip_poly(pa, pb, lsc_ltab, 1.0f);
	check("straddle_kept_ge3", n >= 3u);
	for (i = 0; i < n * 3u; i++) {
		check("straddle_finite", isfinite(pa[i]));
		check("straddle_bounds", pa[i] >= -5.001f && pa[i] <= 5.001f);
	}

	/* 4. Triangle completely outside the light cube (+X > 5) -> returns 0. */
	pa[0] =  6.0f; pa[1] = 0.0f; pa[2] = 0.0f;
	pa[3] =  9.0f; pa[4] = 0.0f; pa[5] = 0.0f;
	pa[6] =  7.0f; pa[7] = 2.0f; pa[8] = 0.0f;
	n = lsc_clip_poly(pa, pb, lsc_ltab, 1.0f);
	check("outside_clipped_0", n == 0u);

	if (fails) return 1;
	puts("ok");
	return 0;
}
`

	dir := t.TempDir()
	cpath := filepath.Join(dir, "lights_clip_driver.c")
	if err := os.WriteFile(cpath, []byte(driver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "lights_clip_driver")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	args := []string{"-O2", "-std=c11", "-Wall", "-Wextra", "-Werror", cpath, "-o", exe}
	if out, err := exec.Command(cc, args...).CombinedOutput(); err != nil {
		t.Fatalf("compile failed: %v\n%s", err, out)
	}
	var out, errb bytes.Buffer
	cmd := exec.Command(exe)
	cmd.Stdout, cmd.Stderr = &out, &errb
	if err := cmd.Run(); err != nil {
		t.Fatalf("run failed: %v\nstdout:\n%s\nstderr:\n%s", err, out.String(), errb.String())
	}
	if got := strings.TrimSpace(strings.ReplaceAll(out.String(), "\r\n", "\n")); got != "ok" {
		t.Errorf("output = %q, want %q", got, "ok")
	}
}
