package hosttest

import (
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"testing"
)

// #1225: static invariant tests for watertight profiler accounting and per-knob governor metering.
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
	if !strings.Contains(img, "rel32\t0x0604DB:0x063460:ld_flare") {
		t.Fatalf("image.tsv missing ld_flare rel32 hook at 0x0604DB:0x063460")
	}
	asm := read("src/asm/47_waits_limiter.asm")
	if !strings.Contains(asm, "%define WL_FLARE 3") || !strings.Contains(asm, "ld_flare:") || !strings.Contains(asm, "WL_END  WL_FLARE, g_gw_gpu") {
		t.Fatalf("47_waits_limiter.asm missing WL_FLARE / ld_flare -> g_gw_gpu wiring")
	}
	waits := read("src/gov_waits.c")
	if !strings.Contains(waits, "if (k <= WL_FLARE)") || !strings.Contains(waits, "PF_ADD(FLARE_WAIT, book);") || !strings.Contains(waits, "nested = g_ld_gpu - wl_g0;") {
		t.Fatalf("gov_waits.c must book WL_FLARE (net of nested GPU waits) into GPU waits and PF_ADD(FLARE_WAIT, book)")
	}

	// 2. PQ_GPU_MIRR registered in pf_q.h, populated in gpu_markers.c, and averaged in pf.c.
	pfq := read("src/pf_q.h")
	if !strings.Contains(pfq, "X(GPU_MIRR,") {
		t.Fatalf("pf_q.h missing GPU_MIRR row")
	}
	gm := read("src/gpu_markers.c")
	if !strings.Contains(gm, "pf_ps[PQ_GPU_MIRR] += gov_prewin_us;") || !strings.Contains(gm, "pf_pn[PQ_GPU_MIRR]++;") {
		t.Fatalf("gpu_markers.c missing PQ_GPU_MIRR accumulation")
	}
	pf := read("src/pf.c")
	if !strings.Contains(pf, "pf_close_row(PQ_FLARE_WAIT, k);") || !strings.Contains(pf, "pf_mean[PQ_GPU_MIRR]") {
		t.Fatalf("pf.c missing per-frame PQ_FLARE_WAIT close or PQ_GPU_MIRR window mean")
	}

	// 3. Detailed overlay: IDLE = PACE + VBL only (no FLARE_WAIT), WAIT GPU shows (FLARE ...), L3 shows LIT(LGT/SHD/LMAP/DEC), MIRR, CULL, STARVE phase.
	ov := read("src/pf_ov.c")
	if strings.Contains(ov, "OV_W(PACE_WAIT) + OV_W(VBL_WAIT) + OV_W(FLARE_WAIT)") {
		t.Fatalf("pf_ov.c still folds FLARE_WAIT into IDLE")
	}
	for _, want := range []string{
		`ov_lab(d, " (FLARE ", OV_W(FLARE_WAIT))`,
		`pf_put(d, "GPU SUB: LGT ")`,
		`pf_put(d, " SHD ")`,
		`pf_put(d, " LMAP ")`,
		`pf_put(d, " DEC ")`,
		`pf_put(d, " MIRR ")`,
		`pf_put(d, " CULL ")`,
		`ov_starve_tag(d)`,
	} {
		if !strings.Contains(ov, want) {
			t.Fatalf("pf_ov.c missing expected detailed stat formatter piece: %s", want)
		}
	}

	// 4. Every governor knob in lr_tab must have a non-empty CPU and/or GPU meter matching its cost bits,
	//    and lr_own must consume both pf_wph_cpu (CPU phase fallback) and lr_tab[id].q_gpu (isolated GPU meter).
	gov := read("src/gov.c")
	if !strings.Contains(gov, "s += pf_wph_cpu[i];") || !strings.Contains(gov, "qg = lr_tab[id].q_gpu;") || !strings.Contains(gov, "s = pf_mean[qg];") || !strings.Contains(gov, "lr_own_ok(") {
		t.Fatalf("gov.c lr_own / lr_own_ok missing pf_wph_cpu CPU metering, q_gpu GPU metering, or freshness gate")
	}
	reRow := regexp.MustCompile(`\{\s*LR_F\w+,\s*[^,]+,\s*([^,]+),\s*[^,]+,\s*[^,]+,\s*(PQ_\w+),\s*(PQ_\w+),\s*0,\s*([^}]+)\}`)
	rows := reRow.FindAllStringSubmatch(gov, -1)
	if len(rows) < 12 {
		t.Fatalf("expected 12 lr_tab rows in src/gov.c, parsed %d", len(rows))
	}
	for idx, m := range rows {
		cost, qCPU, qGPU, ph := strings.TrimSpace(m[1]), strings.TrimSpace(m[2]), strings.TrimSpace(m[3]), strings.TrimSpace(m[4])
		if strings.Contains(cost, "LR_CPU") && qCPU == "PQ_NONE" && ph == "0" {
			t.Errorf("lr_tab[%d] has LR_CPU cost but neither q nor ph meter", idx)
		}
		if strings.Contains(cost, "LR_GPU") && qGPU == "PQ_NONE" && ph == "0" {
			t.Errorf("lr_tab[%d] has LR_GPU cost but neither q_gpu nor ph meter", idx)
		}
	}
}
