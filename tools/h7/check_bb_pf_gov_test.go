package main

import "testing"

func TestBBPfGovScanner(t *testing.T) {
	files := map[string]string{
		"src/pf.c":    "int x = pf_cyc[0];\n",
		"src/feat_a.c": "void a(void) { PF_SPAN(PQ_SHD); int l = gov_level(GOV_LEV_SHD); }\n",
		"src/feat_b.c": "void b(void) { PF_SPAN(PQ_SHD); int m = pf_mean[0]; }\n",
		"src/bad_sh.c": "static u32 my_cyc_avg = 0;\n",
		"src/gov.c": "static const lr_t lr_tab[] = {\n" +
			"  { GOV_LEV_SHD, GPU, 5, shd_apply, PQ_SHD },\n" +
			"  { GOV_LEV_DEC, CPU, 3, dec_apply, PQ_SHD },\n" +
			"  { GOV_LEV_TL, GPU, 2, NULL, PQ_REST },\n" +
			"};\n",
	}
	sites, findings := bbPfGovScan(files)
	if sites["src/pf.c"] != 0 || sites["src/feat_a.c"] != 0 {
		t.Fatalf("unexpected sites in clean files: %v", sites)
	}
	if sites["src/feat_b.c"] != 1 || sites["src/bad_sh.c"] != 1 {
		t.Fatalf("expected 1 site each in feat_b/bad_sh, got %v", sites)
	}
	if len(findings) < 4 {
		t.Fatalf("expected multi-writer + overlap + NULL/REST + unwired findings, got %d: %v", len(findings), findings)
	}
	list, bad := parseBBGovList("src/stale.c\tgov\t1\n")
	out := judgeBBPfGov(sites, list, append(bad, findings...))
	if len(out) < 7 {
		t.Fatalf("expected combined findings >= 7, got %d: %v", len(out), out)
	}
}
