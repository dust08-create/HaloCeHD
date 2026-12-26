package main

import (
	"strings"
	"testing"
)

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
}
