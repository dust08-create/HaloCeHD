package main

import (
	"bytes"
	"encoding/binary"
	"slices"
	"testing"
)

// #1099 slice 2a branch-coverage read-back helpers.

func TestCovBranchParseTable(t *testing.T) {
	tbl := make([]byte, 8+12)
	le := binary.LittleEndian
	le.PutUint32(tbl, 3)
	le.PutUint32(tbl[4:], 2)
	for i, pc := range []uint32{0x1000, 0x2000, 0x3000} {
		le.PutUint32(tbl[8+4*i:], pc)
	}
	pcs, overflow, err := parseCovTable(tbl)
	if err != nil || overflow != 2 || !slices.Equal(pcs, []uint32{0x1000, 0x2000, 0x3000}) {
		t.Fatalf("parseCovTable = %v, %d, %v", pcs, overflow, err)
	}
	if _, _, err := parseCovTable(tbl[:10]); err == nil {
		t.Fatal("short read-back accepted")
	}
	le.PutUint32(tbl, covN+1)
	if _, _, err := parseCovTable(tbl); err == nil {
		t.Fatal("oversized n accepted")
	}
}

func TestCovBranchDiffAndBlocks(t *testing.T) {
	diff := "diff --git a/src/present_pacing.c b/src/present_pacing.c\n" +
		"--- a/src/present_pacing.c\n" +
		"+++ b/src/present_pacing.c\n" +
		"@@ -111,0 +112,5 @@\n" +
		"+\tif (x) {\n" +
		"+\t\ty();\n" +
		"+\t}\n" +
		"+\t// a comment\n" +
		"+\tz();\n" +
		"@@ -200 +205 @@\n" +
		"-old();\n" +
		"+new();\n"
	changed := parseCovDiff(diff)
	want := map[string]bool{
		"src/present_pacing.c:112": true,
		"src/present_pacing.c:113": true,
		"src/present_pacing.c:116": true,
		"src/present_pacing.c:205": true,
	}
	if len(changed) != len(want) {
		t.Fatalf("changed = %v, want %v", changed, want)
	}
	for k := range want {
		if !changed[k] {
			t.Fatalf("changed missing %s: %v", k, changed)
		}
	}
	hitLines := parseAddr2line("0x00001000\n" +
		"present_tick\n" +
		"C:\\proj\\HaloCeHD\\src\\present_pacing.c:112\n" +
		"inlined_helper\n" +
		"/proj/HaloCeHD/src/present_pacing.c:113 (discriminator 2)\n" +
		"0x00002000\n" +
		"??\n" +
		"??:0\n")
	hit, missed := covBlocks(changed, hitLines)
	if !slices.Equal(hit, []string{"src/present_pacing.c:112", "src/present_pacing.c:113"}) {
		t.Fatalf("hit = %v", hit)
	}
	if !slices.Equal(missed, []string{"src/present_pacing.c:116", "src/present_pacing.c:205"}) {
		t.Fatalf("missed = %v", missed)
	}
	// No diff: every executed line is a hit block, nothing missed.
	hit, missed = covBlocks(nil, hitLines)
	if len(hit) != 2 || len(missed) != 0 || hit == nil || missed == nil {
		t.Fatalf("no-diff covBlocks = %v, %v", hit, missed)
	}
	// Cover isCodeSym branches and covAddr2line empty / missing-ELF paths.
	if !isCodeSym(Sym{Src: "nm", Kind: "T"}) || !isCodeSym(Sym{Src: "map", Kind: "label"}) || !isCodeSym(Sym{Src: "names", Kind: "func"}) || isCodeSym(Sym{Src: "other", Kind: "D"}) {
		t.Fatal("isCodeSym mismatch")
	}
	if m, err := covAddr2line("", nil); err != nil || len(m) != 0 {
		t.Fatalf("empty covAddr2line = %v %v", m, err)
	}
	if _, err := covAddr2line("__no_such_elf__.elf", []uint32{0x1000}); err == nil {
		t.Fatal("expected error for missing elf")
	}
	// Cover normalizeCovPath, parseXBESections short/non-XBEH, and CLI validation errors.
	if got := normalizeCovPath(`C:\repo\src\foo.c`); got != "src/foo.c" {
		t.Fatalf("normalizeCovPath = %q", got)
	}
	if got := normalizeCovPath("plain.c"); got != "plain.c" {
		t.Fatalf("normalizeCovPath plain = %q", got)
	}
	if secs := parseXBESections([]byte("NOPE")); len(secs) != 0 {
		t.Fatalf("bad magic secs = %v", secs)
	}
	if rc := realMain([]string{"bench", "--cov-branch-diff", "x.diff"}, &bytes.Buffer{}, &bytes.Buffer{}); rc != ExitRefused {
		t.Fatalf("diff without elf rc = %d", rc)
	}
	if rc := realMain([]string{"bench", "--cov-branch-elf", "a.elf", "--cov-branch-diff", "__missing__.diff"}, &bytes.Buffer{}, &bytes.Buffer{}); rc != ExitRefused {
		t.Fatalf("missing diff rc = %d", rc)
	}
	if rc := realMain([]string{"bench", "--samples", "0"}, &bytes.Buffer{}, &bytes.Buffer{}); rc != ExitRefused {
		t.Fatalf("samples=0 rc = %d", rc)
	}
	if rc := realMain([]string{"bench", "--base", "a.xbe"}, &bytes.Buffer{}, &bytes.Buffer{}); rc != ExitRefused {
		t.Fatalf("half ab rc = %d", rc)
	}
	if rc := realMain([]string{"bench", "--cover-funcs", "foo"}, &bytes.Buffer{}, &bytes.Buffer{}); rc != ExitRefused {
		t.Fatalf("cover without ab rc = %d", rc)
	}
	if rc := realMain([]string{"bench", "extra"}, &bytes.Buffer{}, &bytes.Buffer{}); rc != ExitRefused {
		t.Fatalf("pos arg rc = %d", rc)
	}
}
