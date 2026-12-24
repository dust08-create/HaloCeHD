package main

import (
	"bytes"
	"encoding/binary"
	"os"
	"path/filepath"
	"slices"
	"strings"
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

// #1234: a full 40-char HEAD names receipts/<first 8>.json (h7 merge's lookup) while the
// JSON keeps the full head_sha.
func TestBenchFullSHAShortReceiptName(t *testing.T) {
	const full = "0123456789abcdef0123456789abcdef01234567"
	old := benchGitSHA
	benchGitSHA = func() string { return full }
	t.Cleanup(func() { benchGitSHA = old })
	if got := benchSHA(""); len(got) != 40 {
		t.Fatalf("benchSHA = %q", got)
	}
	state := t.TempDir()
	t.Setenv("H7_STATE", state)
	p, err := saveBenchReceipt(full, M{"head_sha": full})
	if want := filepath.Join(state, "receipts", "01234567.json"); err != nil || p != want {
		t.Fatalf("receipt path %q %v, want %q", p, err, want)
	}
	if b, err := os.ReadFile(p); err != nil || !strings.Contains(string(b), full) {
		t.Fatalf("receipt body lost the full head_sha: %s %v", b, err)
	}
}

// #1234: only non-dev src/*.c lines survive, minus dev-only TELEM/DETCTR blocks.
func TestParseCovDiffFilters(t *testing.T) {
	file := func(p, body string) string {
		return "diff --git a/" + p + " b/" + p + "\n--- a/" + p + "\n+++ b/" + p + "\n@@ -0,0 +1,9 @@\n" + body
	}
	diff := file("tools/hosttest/x.go", "+\tx()\n") + file("docs/a.md", "+text\n") +
		file("src/dev/d.c", "+\td();\n") + file("src/playtest/p.c", "+\tp();\n") +
		file("src/asm/a.asm", "+\tmov eax, 1\n") + file("src/recipe/r.tsv", "+a\tb\n") + file("src/h.h", "+\th();\n") +
		file("src/real.c", "+\ta();\n+#ifdef TELEM\n+\tt();\n+#if X\n+\tu();\n+#endif\n+#endif\n+\tb();\n+#ifndef DETCTR\n") +
		file("src/features/f.c", "+#if defined(DETCTR)\n+\td();\n+#else\n+\te();\n+#endif\n")
	got := parseCovDiff(diff)
	want := map[string]bool{"src/real.c:1": true, "src/real.c:8": true, "src/features/f.c:4": true}
	if len(got) != len(want) {
		t.Fatalf("parseCovDiff = %v, want %v", got, want)
	}
	for k := range want {
		if !got[k] {
			t.Fatalf("parseCovDiff = %v, missing %s", got, k)
		}
	}
}

// #1234: covInstrLines finds call sites of __sanitizer_cov_trace_pc in a minimal ELF32.
func TestCovInstrLinesELF(t *testing.T) {
	var b bytes.Buffer
	w := func(v ...any) {
		for _, x := range v {
			binary.Write(&b, binary.LittleEndian, x)
		}
	}
	text := append([]byte{0xE8, 0x0B, 0, 0, 0}, bytes.Repeat([]byte{0x90}, 27)...)
	shstr, str := "\x00.text\x00.symtab\x00.strtab\x00.shstrtab\x00", "\x00__sanitizer_cov_trace_pc\x00"
	w([]byte{0x7f, 'E', 'L', 'F', 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0}, uint16(2), uint16(3), uint32(1), uint32(0), uint32(0), uint32(176),
		uint32(0), uint16(52), uint16(0), uint16(0), uint16(40), uint16(5), uint16(4))
	w(text, make([]byte, 16), uint32(1), uint32(0x1010), uint32(0), uint8(0x12), uint8(0), uint16(1), []byte(str), []byte(shstr), make([]byte, 176-142-len(shstr)))
	sh := func(v ...uint32) { w(v) }
	sh(0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
	sh(1, 1, 6, 0x1000, 52, 32, 0, 0, 4, 0)
	sh(7, 2, 0, 0, 84, 32, 3, 1, 4, 16)
	sh(15, 3, 0, 0, 116, uint32(len(str)), 0, 0, 1, 0)
	sh(23, 3, 0, 0, 142, uint32(len(shstr)), 0, 0, 1, 0)
	p := filepath.Join(t.TempDir(), "t.elf")
	if err := os.WriteFile(p, b.Bytes(), 0o644); err != nil {
		t.Fatal(err)
	}
	// No DWARF: covInstrLines MUST fail closed (never return empty map, nil).
	if _, err := covInstrLines(p); err == nil {
		t.Fatal("ELF with no DWARF lines accepted")
	}
	// Missing symbol / uninstrumented ELF: fail closed.
	p2 := filepath.Join(t.TempDir(), "nosym.elf")
	raw := bytes.ReplaceAll(b.Bytes(), []byte("__sanitizer_cov_trace_pc"), []byte("__other_symbol_name_here"))
	if err := os.WriteFile(p2, raw, 0o644); err != nil {
		t.Fatal(err)
	}
	if _, err := covInstrLines(p2); err == nil || !strings.Contains(err.Error(), "no __sanitizer_cov_trace_pc") {
		t.Fatalf("uninstrumented ELF err = %v", err)
	}
	if _, err := covInstrLines(filepath.Join(t.TempDir(), "none.elf")); err == nil {
		t.Fatal("missing ELF accepted")
	}
	// covFilterInstr: prunes decl lines in instrumented file, refuses uninstrumented file.
	ch := xmb{"src/a.c:1": true, "src/a.c:2": true}
	inst := xmb{"src/a.c:2": true}
	if err := covFilterInstr(ch, inst, "x.elf"); err != nil || len(ch) != 1 || !ch["src/a.c:2"] {
		t.Fatalf("covFilterInstr = %v, %v", ch, err)
	}
	if err := covFilterInstr(xmb{"src/b.c:5": true}, inst, "x.elf"); err == nil {
		t.Fatal("uninstrumented file in diff accepted")
	}
}
