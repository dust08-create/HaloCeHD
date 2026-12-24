package main

import "testing"

// #1099 slice 2a branch-coverage build planning and merge gate.

func TestCovBranchPlan(t *testing.T) {
	layers := []string{"src/hal/video.c", "src/features/shadows.c"}
	dev := []string{"TELEM"}

	// No covFiles: no coverage, whatever the flavour.
	if lc, occ, err := covPlan(nil, layers, nil); err != nil || lc != nil || occ {
		t.Fatalf("empty covPlan = %v, %v, %v", lc, occ, err)
	}
	// Release/playtest (no TELEM) refuses rather than changing bytes.
	if _, _, err := covPlan([]string{"src/hal/video.c"}, layers, nil); err == nil {
		t.Fatal("non-TELEM coverage accepted")
	}
	// A layer file is instrumented individually; a unity-TU file flags occ.
	lc, occ, err := covPlan([]string{"src/hal/video.c", "src/present_pacing.c"}, layers, dev)
	if err != nil || !lc["src/hal/video.c"] || lc["src/present_pacing.c"] || !occ {
		t.Fatalf("covPlan = %v, %v, %v", lc, occ, err)
	}
	// Layer-only coverage does not instrument the unity TU.
	if _, occ, err := covPlan([]string{`src\hal\video.c`}, layers, dev); err != nil || occ {
		t.Fatalf("layer-only covPlan occ=%v err=%v", occ, err)
	}
	for _, bad := range []string{"src/foo.h", "../src/foo.c", "/src/foo.c", ""} {
		if _, _, err := covPlan([]string{bad}, layers, dev); err == nil {
			t.Fatalf("bad covFile %q accepted", bad)
		}
	}
}

func TestCovBranchBlocksWhy(t *testing.T) {
	if why := covBlocksWhy(&hwReceipt{}); why != "" {
		t.Fatalf("empty receipt refused: %s", why)
	}
	// Overflow alone is not a refusal (it can only hide a hit).
	if why := covBlocksWhy(&hwReceipt{CovOverflow: 9}); why != "" {
		t.Fatalf("overflow-only receipt refused: %s", why)
	}
	why := covBlocksWhy(&hwReceipt{MissedBlocks: []string{"src/a.c:2", "src/a.c:1"}, CovOverflow: 3})
	if why == "" {
		t.Fatal("missed blocks accepted")
	}
}

func TestFilterOccCovAsm(t *testing.T) {
	asm := "" +
		"\t.file 1 \"src/occ.c\"\n" +
		"\t.file 2 \"src\" \"occ_hyb.c\"\n" +
		"\t.file 3 \"src/dev/telem.c\"\n" +
		"\t.loc 1 10 0\n" +
		"\tcall\t__sanitizer_cov_trace_pc\n" +
		"\tmovl\t$1, %eax\n" +
		"\t.loc 2 42 0\n" +
		"\tcall\t__sanitizer_cov_trace_pc\n" +
		"\taddl\t$2, %eax\n" +
		"\t.loc 3 99 0\n" +
		"\tcall\t__sanitizer_cov_trace_pc\n" +
		"\tret\n"
	got := filterOccCovAsm(asm, map[string]bool{"src/occ_hyb.c": true})
	if want := 1; len(got) == 0 || countSubstr(got, "__sanitizer_cov_trace_pc") != want {
		t.Fatalf("expected exactly %d cov call kept for src/occ_hyb.c, got:\n%s", want, got)
	}
	r := &Recipe{Flavours: []Flavour{{OccWhen: "-", OccPrio: 0, OccOff: 0x13680}}}
	if off := r.occOff([]string{"TELEM", "DEV_COV_BRANCH"}); off != 0xA000 {
		t.Fatalf("occOff(DEV_COV_BRANCH) = 0x%x, want 0xA000", off)
	}
	if s := (hwProofReceipt{Head: []byte(`"abc1234"`)}).headString(); s != "abc1234" {
		t.Fatalf("headString(string) = %q", s)
	}
	if s := (hwProofReceipt{Head: []byte(`{"frame_us":10}`)}).headString(); s != "" {
		t.Fatalf("headString(object) = %q", s)
	}
}

func countSubstr(s, sub string) int {
	n := 0
	for i := 0; i+len(sub) <= len(s); i++ {
		if s[i:i+len(sub)] == sub {
			n++
		}
	}
	return n
}
