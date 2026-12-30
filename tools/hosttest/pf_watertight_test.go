package hosttest

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// #1225: static invariant tests for watertight profiler accounting.
func TestWatertightProfilerInvariants(t *testing.T) {
	root := filepath.Join("..", "..")
	read := func(rel string) string {
		t.Helper()
		b, err := os.ReadFile(filepath.Join(root, rel))
		if err != nil {
			t.Fatalf("read %s: %v", rel, err)
		}
		return string(b)
	}

	// 1. Flare visibility spin (0x063460 @ 0x0604DA) must be hooked into WL_FLARE -> g_gw_gpu + PQ_FLARE_WAIT.
	img := read("src/recipe/image.tsv")
	if !strings.Contains(img, "rel32\t0x0604DB:0x063460:OCC_ld_flare") {
		t.Fatalf("image.tsv missing OCC_ld_flare rel32 hook at 0x0604DB:0x063460")
	}
	waits := read("src/frame_waits.c")
	if !strings.Contains(waits, "ld_flare:") || !strings.Contains(waits, "if (k <= WL_FLARE)") || !strings.Contains(waits, "PF_ADD(FLARE_WAIT, book);") || !strings.Contains(waits, "nested = g_ld_gpu - wl_g0;") || !strings.Contains(waits, "g_gw_gpu += book;") {
		t.Fatalf("frame_waits.c must hook ld_flare and book WL_FLARE (net of nested GPU waits) into g_gw_gpu and PF_ADD(FLARE_WAIT, book)")
	}

	// 2. PQ_GPU_MIRR & PQ_SHD_GPU registered in pf_q.h, populated in gpu_markers.c, and averaged in pf.c.
	pfq := read("src/pf_q.h")
	if !strings.Contains(pfq, "X(GPU_MIRR,") || !strings.Contains(pfq, "X(SHD_GPU,") {
		t.Fatalf("pf_q.h missing GPU_MIRR or SHD_GPU row")
	}
	gm := read("src/gpu_markers.c")
	if !strings.Contains(gm, "pf_ps[PQ_GPU_MIRR] += pf_prewin_us;") || !strings.Contains(gm, "pf_pn[PQ_GPU_MIRR]++;") {
		t.Fatalf("gpu_markers.c missing PQ_GPU_MIRR accumulation")
	}
	if !strings.Contains(gm, "pf_ps[PQ_SHD_GPU] += osh_gpu_us;") || !strings.Contains(gm, "pf_pn[PQ_SHD_GPU]++;") {
		t.Fatalf("gpu_markers.c missing PQ_SHD_GPU accumulation")
	}
	pf := read("src/pf.c")
	if !strings.Contains(pf, "pf_close_row(PQ_FLARE_WAIT, k);") || !strings.Contains(pf, "pf_mean[PQ_GPU_MIRR]") || !strings.Contains(pf, "pf_mean[PQ_SHD_GPU]") {
		t.Fatalf("pf.c missing per-frame PQ_FLARE_WAIT close or PQ_GPU_MIRR / PQ_SHD_GPU window mean")
	}

	// 3. Detailed overlay: IDLE = PACE + VBL only (no FLARE_WAIT), WAIT GPU shows (FLARE ...), L3 shows 1:1 CLR/SKY/PREP/OBJ/BSP1/FLR/SHD/LIT(...)/WLDN(...)/MIRR/FX(...)/POST(...)/HUD/PRES/CULL/TFILT, STARVE phase.
	ov := read("src/pf_ov.c")
	if strings.Contains(ov, "OV_W(PACE_WAIT) + OV_W(VBL_WAIT) + OV_W(FLARE_WAIT)") {
		t.Fatalf("pf_ov.c still folds FLARE_WAIT into IDLE")
	}
	for _, want := range []string{
		`ov_lab(d, " (FLARE ", OV_W(FLARE_WAIT))`,
		`ov_ph(d, a, " CLR ", 0, 1)`,
		`ov_ph(d, a, " SKY ", 1, 1)`,
		`ov_ph(d, a, " PREP ", 2, 1)`,
		`ov_ph(d, a, " BSP1 ", 4, 1)`,
		`ov_ph(d, a, " FLR ", 5, 1)`,
		`ov_ph(d, a, " SHD ", PF_GPH_OSH, 1)`,
		`pf_put(d, " (LGT ")`,
		`pf_put(d, " DEC1 ")`,
		`pf_put(d, " DIFF ")`,
		`pf_put(d, " DEC2 ")`,
		`pf_put(d, " SPEC ")`,
		`pf_put(d, " MIRR ")`,
		`pf_put(d, " POST ")`,
		`pf_put(d, " (SUN ")`,
		`pf_put(d, " GEAA ")`,
		`pf_put(d, " SCOPE ")`,
		`pf_put(d, " CULL ")`,
		`pf_put(d, " TFILT ")`,
		`ov_starve_tag(d)`,
	} {
		if !strings.Contains(ov, want) {
			t.Fatalf("pf_ov.c missing expected detailed stat formatter piece: %s", want)
		}
	}
}
