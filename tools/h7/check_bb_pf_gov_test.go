package main

import (
	"strings"
	"testing"
)

func TestBBPfGovScanner(t *testing.T) {
	files := map[string]string{
		"src/pf.c":     "int x = pf_cyc[0];\n",
		"src/feat_a.c": "void a(void) { PF_SPAN(PQ_SHD); int l = gov_level(GOV_LEV_SHD); }\n",
		"src/feat_b.c": "void b(void) { PF_SPAN(PQ_SHD); int m = pf_mean[0]; gov_cache_register(&h, 1, 0, 100, 1, 2, 1, (u8)PQ_UNWRITTEN); }\n",
		"src/bad_sh.c": "static u32 my_cyc_avg = 0;\n",
		"src/gov.c": "static const lr_t lr_tab[] = {\n" +
			"  { GOV_LEV_SHD, GPU, 5, shd_apply, PQ_SHD },\n" +
			"  { GOV_LEV_DEC, CPU, 3, dec_apply, PQ_SHD },\n" +
			"  { GOV_LEV_TL, GPU, 2, NULL, PQ_REST },\n" +
			"  { LR_FPATH, 1, LR_CPU, LR_GPU, LV_NONE, PQ_CULL, PQ_NONE, 0, 0 },\n" +
			"};\n",
	}
	sites, findings := bbPfGovScan(files)
	if sites["src/pf.c"] != 0 || sites["src/feat_a.c"] != 0 {
		t.Fatalf("unexpected sites in clean files: %v", sites)
	}
	if sites["src/feat_b.c"] != 1 || sites["src/bad_sh.c"] != 1 {
		t.Fatalf("expected 1 site each in feat_b/bad_sh, got %v", sites)
	}
	if len(findings) < 6 {
		t.Fatalf("expected multi-writer + unwritten cache meter + overlap + NULL/REST + unwired + missing GPU path meter, got %d: %v", len(findings), findings)
	}
	list, bad := parseBBGovList("src/stale.c\tgov\t1\n")
	out := judgeBBPfGov(sites, list, append(bad, findings...))
	if len(out) < 9 {
		t.Fatalf("expected combined findings >= 9, got %d: %v", len(out), out)
	}
}

func hasGovFinding(fs sxFindings, substr string) bool {
	for _, f := range fs {
		if strings.Contains(f.Msg, substr) {
			return true
		}
	}
	return false
}

func TestBBPfGovStandardization(t *testing.T) {
	t.Run("clean_positive", func(t *testing.T) {
		files := sxStrMap{
			"src/gov.c": `
static const struct lr lr_tab[] = {
	{ LR_FCL, LR_CPU, 4, apply_dec, PQ_DEC, PQ_NONE, GOV_LEV_DEC },
};
void gov_tick(void) { gov_lv[0] = 1; mem_gov_step(0, 0, 0, 0); }`,
			"src/fx.c": `
void fx_draw(void) { PF_SPAN(PQ_DEC); if (gov_lv[GOV_LEV_DEC] == 1) return; }`,
			"src/playtest/pt_rate.c": `void rate_apply(void) { gov_lv[0] = 1; }`,
		}
		_, fs := bbPfGovScan(files)
		if len(fs) != 0 {
			t.Fatalf("expected 0 findings, got %+v", fs)
		}
	})

	t.Run("ban_direct_gov_lv_write", func(t *testing.T) {
		files := sxStrMap{
			"src/fx.c": `void bad(void) { gov_lv[GL_DEC] = 2; }`,
		}
		_, fs := bbPfGovScan(files)
		if !hasGovFinding(fs, "direct write to gov_lv[]") {
			t.Fatalf("expected gov_lv[] write finding, got %+v", fs)
		}
	})

	t.Run("ban_prefix_gov_lv_write", func(t *testing.T) {
		files := sxStrMap{
			"src/fx.c": `void bad(void) { ++gov_lv[GL_DEC]; }`,
		}
		_, fs := bbPfGovScan(files)
		if !hasGovFinding(fs, "direct write to gov_lv[]") {
			t.Fatalf("expected prefix gov_lv[] write finding, got %+v", fs)
		}
	})

	t.Run("ban_raw_mem_gov_step", func(t *testing.T) {
		files := sxStrMap{
			"src/occ.c": `void bad(void) { mem_gov_step(&h, 4096, 1, 0); }`,
		}
		_, fs := bbPfGovScan(files)
		if !hasGovFinding(fs, "raw mem_gov_step() call") {
			t.Fatalf("expected mem_gov_step() finding, got %+v", fs)
		}
	})

	t.Run("require_pq_stage_on_lr_tab_row", func(t *testing.T) {
		files := sxStrMap{
			"src/gov.c": `
static const struct lr lr_tab[] = {
	{ LR_VIS, LR_GPU, 2, apply_foo, PQ_NONE, PQ_NONE, GOV_LEV_FOO },
};`,
			"src/fx.c": `int r(void) { return GOV_LEV_FOO; }`,
		}
		_, fs := bbPfGovScan(files)
		if !hasGovFinding(fs, "missing dedicated PQ_* stage cost") {
			t.Fatalf("expected missing PQ_* finding, got %+v", fs)
		}
	})

	t.Run("ban_l1_upward_calls_and_direct_pf_array_writes", func(t *testing.T) {
		files := sxStrMap{
			"src/pf_q.h":   `enum { PQ_OK = 1 };`,
			"src/memory.c": `void m(void) { ui_notify(); }`,
			"src/pf.c":     `void p(void) { rl_boot(); }`,
			"src/fx.c":     `void f(void) { pf_med3[0] = 5; pf_ps[0] += 1; PF_SPAN(PQ_BOGUS); }`,
		}
		_, fs := bbPfGovScan(files)
		for _, want := range []string{
			"L1 memory upward call",
			"L1 profiling upward call",
			"direct write to pf_med3[]",
			"direct write to pf_ps[]",
			"undeclared profiler pass ID PQ_BOGUS",
		} {
			if !hasGovFinding(fs, want) {
				t.Fatalf("missing expected finding %q in %+v", want, fs)
			}
		}
	})
}
