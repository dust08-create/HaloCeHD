package main

import (
	"bytes"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

const fnHeader = "entry\tname\tsize\tcalling_convention\tsignature\tcaller_count\tcallee_count\tnamespace\tsource\n"

// fixture writes a small synthetic export plus a names.tsv beside it and returns the export dir.
func fixture(t *testing.T, names string) string {
	t.Helper()
	root := t.TempDir()
	exp := filepath.Join(root, "export")
	if err := os.MkdirAll(filepath.Join(exp, "decomp"), 0o755); err != nil {
		t.Fatal(err)
	}
	w := func(rel, body string) {
		if err := os.WriteFile(filepath.Join(root, rel), []byte(body), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	w("export/functions.tsv", fnHeader+
		"0x00001000\tmain_game\t32\tunknown\tundefined main_game(void)\t0\t2\tGlobal\tuser\n"+
		"0x00002000\tq_helper_one\t16\tunknown\tundefined q_helper_one(void)\t1\t0\tGlobal\tuser\n"+
		"0x00003000\tq_helper_two\t16\tunknown\tundefined q_helper_two(void)\t1\t0\tGlobal\tuser\n")
	w("export/xrefs.tsv", "from_func\tfrom_addr\tto_func\tto_addr\ttype\n"+
		"0x00001000\t0x00001010\t0x00002000\t0x00002000\tcall\n"+
		"0x00001000\t0x00001020\t0x00003000\t0x00003000\tcall\n"+
		"0x00001000\t0x00001030\t0x00003000\t0x00003000\tcall\n"+
		"\t0x00009000\t\t0x00005000\tdata\n"+
		"0x00001000\t0x00001040\t\t0x00005000\tdata\n")
	w("export/strings.tsv", "addr\tlength\ttext\treferencing_funcs\n0x00005000\t5\tHello\\tWorld\t0x00001000\n")
	w("export/meta.json", `{"functions": 3, "name": "snap", "ok": true, "list": [1, "a"], "none": null}`)
	w("export/decomp/00001000.c", "line one\r\nline two\nline three\n")
	w("names.tsv", names)
	return exp
}

const goodNames = "addr\tname\tsignature\tcomment\ttrust\tevidence\tkind\n" +
	"0x00001000\tmain_game\tvoid main_game(void)\tentry\\npoint\thw-verified\ttask 1: hardware\tfunc\n"

func run(t *testing.T, args ...string) (string, string, int) {
	t.Helper()
	var out, errw bytes.Buffer
	code := realMain(args, &out, &errw)
	return out.String(), errw.String(), code
}

func TestFnShowsLedgerOverExportAndDecomp(t *testing.T) {
	exp := fixture(t, goodNames)
	out, errs, code := run(t, "--export", exp, "fn", "0x1000")
	if code != 0 {
		t.Fatalf("code %d: %s", code, errs)
	}
	want := []string{
		"0x00001000 main_game size=32 cc=unknown callers=0 callees=2",
		"namespace=Global source=user",
		"export metadata trust=provisional evidence=Ghidra export: functions.tsv (size/cc/edge counts)",
		"trust=hw-verified evidence=task 1: hardware",
		"signature: void main_game(void)",
		"comment: entry\\npoint",
		"callers: (none)",
		"callees: 0x00002000 q_helper_one [trust=provisional evidence=Ghidra export: functions.tsv; no git evidence] [edge trust=provisional evidence=Ghidra export: xrefs.tsv]; 0x00003000 q_helper_two [trust=provisional evidence=Ghidra export: functions.tsv; no git evidence] [edge trust=provisional evidence=Ghidra export: xrefs.tsv]",
		"decomp trust=provisional evidence=Ghidra export: decomp/00001000.c (analysis snapshot)",
		"line one", "line two", "line three",
	}
	if got := strings.Split(strings.TrimRight(out, "\n"), "\n"); strings.Join(got, "\n") != strings.Join(want, "\n") {
		t.Fatalf("got:\n%s\nwant:\n%s", strings.Join(got, "\n"), strings.Join(want, "\n"))
	}
}

func TestLinesTrimsDecomp(t *testing.T) {
	exp := fixture(t, goodNames)
	out, _, _ := run(t, "fn", "main_game", "--export", exp, "--lines", "1")
	if !strings.Contains(out, "line one\n... decomp trimmed to 1 lines (increase --lines or use --full)\n") || strings.Contains(out, "line two") {
		t.Fatalf("not trimmed:\n%s", out)
	}
}

func TestCallersCalleesDistinct(t *testing.T) {
	exp := fixture(t, goodNames)
	out, _, _ := run(t, "--export", exp, "callers", "q_helper_two")
	if strings.Count(out, "\n") != 1 || !strings.HasPrefix(out, "0x00001000 main_game [trust=hw-verified") {
		t.Fatalf("callers: %q", out)
	}
	out, _, _ = run(t, "--export", exp, "callees", "main_game")
	if strings.Count(out, "\n") != 2 {
		t.Fatalf("callees must be distinct (2 lines): %q", out)
	}
}

func TestXrefsTakesDataAddresses(t *testing.T) {
	exp := fixture(t, goodNames)
	out, _, _ := run(t, "--export", exp, "xrefs", "0x5000")
	if strings.Count(out, "\n") != 2 || !strings.Contains(out, "data ?  [trust=provisional") {
		t.Fatalf("xrefs: %q", out)
	}
	if !strings.Contains(out, "data 0x00001000 main_game [trust=hw-verified evidence=task 1: hardware] @0x00001040 -> ?") {
		t.Fatalf("xrefs: %q", out)
	}
}

func TestFindSearchesFunctionsAndStrings(t *testing.T) {
	exp := fixture(t, goodNames)
	out, _, _ := run(t, "--export", exp, "find", "HELPER")
	if strings.Count(out, "\nfn ")+1 != 2 {
		t.Fatalf("find fn: %q", out)
	}
	out, _, _ = run(t, "--export", exp, "find", "hello")
	if out != "str 0x00005000 Hello\\tWorld <- 0x00001000 [trust=provisional evidence=Ghidra export: strings.tsv]\n" {
		t.Fatalf("find str: %q", out)
	}
	if out, _, code := run(t, "--export", exp, "find", "nothing-here"); out != "" || code != 0 {
		t.Fatalf("no match must print nothing: %q %d", out, code)
	}
}

func TestStatsKeepsKeyOrderAndPythonSpelling(t *testing.T) {
	exp := fixture(t, goodNames)
	out, _, _ := run(t, "--export", exp, "stats")
	want := "trust=provisional evidence=Ghidra export: meta.json; snapshot statistics\nfunctions: 3\nname: snap\nok: True\nlist: [1, \"a\"]\nnone: None\n"
	if out != want {
		t.Fatalf("got %q\nwant %q", out, want)
	}
}

func TestResolveErrors(t *testing.T) {
	exp := fixture(t, goodNames)
	_, errs, code := run(t, "--export", exp, "fn", "q_helper")
	if code != 1 || !strings.HasPrefix(errs, "re: ambiguous function: 0x00002000 q_helper_one, 0x00003000 q_helper_two") {
		t.Fatalf("ambiguous: %d %q", code, errs)
	}
	_, errs, code = run(t, "--export", exp, "fn", "nope")
	if code != 1 || errs != "re: no function: nope (use an entry address or find TEXT)\n" {
		t.Fatalf("none: %d %q", code, errs)
	}
}

func TestOutputCapsAtSixtyLines(t *testing.T) {
	exp := fixture(t, goodNames)
	var sb strings.Builder
	for i := 0; i < 100; i++ {
		fmt.Fprintf(&sb, "line %d\n", i)
	}
	os.WriteFile(filepath.Join(exp, "decomp", "00002000.c"), []byte(sb.String()), 0o644)
	out, _, _ := run(t, "--export", exp, "fn", "q_helper_one", "--lines", "100")
	lines := strings.Split(strings.TrimRight(out, "\n"), "\n")
	if len(lines) != 60 || lines[59] != "... output capped at 60 lines; use --full" {
		t.Fatalf("%d lines, last %q", len(lines), lines[len(lines)-1])
	}
	out, _, _ = run(t, "--export", exp, "fn", "q_helper_one", "--lines", "100", "--full")
	if strings.Count(out, "\n") != 9+100 {
		t.Fatalf("--full must not cap: %d lines", strings.Count(out, "\n"))
	}
}

func TestLedgerErrorsAreReported(t *testing.T) {
	for name, tc := range map[string]struct{ names, want string }{
		"duplicate address": {goodNames + "0x00001000\tother\t\t\treviewed\te\tfunc\n", "duplicate address or empty name: 0x00001000"},
		"name at two":       {goodNames + "0x00002000\tmain_game\t\t\treviewed\te\tfunc\n", "name main_game used at two addresses: 00001000, 00002000"},
		"q_ must be prov":   {goodNames + "0x00002000\tq_x\t\t\treviewed\te\tfunc\n", "q_ names must remain provisional"},
		"bad kind":          {goodNames + "0x00002000\tx\t\t\treviewed\te\tbogus\n", "invalid kind: bogus"},
		"empty evidence":    {goodNames + "0x00002000\tx\t\t\treviewed\t\tfunc\n", "invalid trust or empty evidence"},
	} {
		exp := fixture(t, tc.names)
		_, errs, code := run(t, "--export", exp, "stats")
		if code != 1 || !strings.Contains(errs, tc.want) {
			t.Errorf("%s: code %d err %q, want %q", name, code, errs, tc.want)
		}
	}
}

func TestLegacyFourColumnLedger(t *testing.T) {
	exp := fixture(t, "0x00002000\tlegacy_name\tvoid legacy_name(void)\tnote\n0x00003000\tq_guess\t\t\n")
	out, _, code := run(t, "--export", exp, "fn", "0x2000", "--lines", "0")
	if code != 0 || !strings.Contains(out, "legacy_name size=16") || !strings.Contains(out, "trust=reviewed evidence=names.tsv: legacy row") {
		t.Fatalf("%d %q", code, out)
	}
	out, _, _ = run(t, "--export", exp, "fn", "0x3000", "--lines", "0")
	if !strings.Contains(out, "trust=provisional evidence=librarian q_: legacy suggestion") {
		t.Fatalf("%q", out)
	}
}

func TestUnescapeAndCompactRoundTrip(t *testing.T) {
	for _, s := range []string{"plain", "a\tb", "a\\b", "a\nb\r", "\\t literal"} {
		if got := unescape(compact(s)); got != s {
			t.Errorf("round trip %q -> %q", s, got)
		}
	}
	if unescape(`\x`) != `\x` || unescape(`end\`) != `end\` {
		t.Error("unknown escapes stay literal")
	}
}

func TestAddress(t *testing.T) {
	for in, want := range map[string]bool{"0x56960": true, "56960": true, "face": true, "main": false, "": false, "0x": false, "0xZZ": false} {
		if _, ok := address(in); ok != want {
			t.Errorf("address(%q) ok=%v", in, ok)
		}
	}
}

func TestUsageErrors(t *testing.T) {
	for _, args := range [][]string{{}, {"nosuch"}, {"fn"}, {"fn", "a", "b"}, {"stats", "x"}, {"--lines", "-1", "stats"}, {"--lines", "x", "stats"}, {"--bogus", "stats"}} {
		if _, _, code := run(t, args...); code != 2 {
			t.Errorf("%v: code %d, want 2", args, code)
		}
	}
	if out, _, code := run(t, "--help"); code != 0 || !strings.Contains(out, "usage: re") {
		t.Error("--help")
	}
}

func TestAsmRejectsMissingXbe(t *testing.T) {
	exp := fixture(t, goodNames)
	_, errs, code := run(t, "--export", exp, "asm", "0x1000", "--xbe", filepath.Join(t.TempDir(), "none.xbe"))
	if code != 1 || !strings.Contains(errs, "asm: no xbe at") {
		t.Fatalf("%d %q", code, errs)
	}
	if _, errs, code = run(t, "--export", exp, "asm", "zz"); code != 1 || !strings.Contains(errs, "need a hex address") {
		t.Fatalf("%d %q", code, errs)
	}
}

func TestCapstoneNumbers(t *testing.T) {
	for in, want := range map[string]string{"0x8": "8", "0xa": "0xa", "0xffffffff": "-1", "0xfffffff8": "-8", "0xffffff80": "-0x80", "0x209030": "0x209030"} {
		if got := capstoneNumber(in, true); got != want {
			t.Errorf("%s -> %s, want %s", in, got, want)
		}
	}
	// Addresses, displacements and branch targets keep their hex form.
	for in, want := range map[string]string{
		"mov eax,[0xffffff80]":               "mov eax, [0xffffff80]",
		"mov eax,dword ptr [esi+0xfffffff8]": "mov eax, dword ptr [esi + 0xfffffff8]",
		"call 0xffffff90":                    "call 0xffffff90",
		"or eax,0xffffffff":                  "or eax, -1",
	} {
		if got := intelSpacing(in); got != want {
			t.Errorf("%q -> %q, want %q", in, got, want)
		}
	}
	if got := intelSpacing("call DWORD PTR [eax*4+0x209030]"); got != "call dword ptr [eax*4 + 0x209030]" {
		t.Error(got)
	}
	if got := intelSpacing("ret"); got != "ret " {
		t.Errorf("%q", got)
	}
}

// The objdump path against the real local xbe (skipped when base/ or the toolchain objdump is absent).
func TestAsmRealXbe(t *testing.T) {
	xbe := findUp(filepath.Join("base", "defaultHaloCE.xbe"))
	if xbe == "" {
		t.Skip("base/defaultHaloCE.xbe not present")
	}
	if _, err := findObjdump(); err != nil {
		t.Skip(err.Error())
	}
	exp := fixture(t, goodNames)
	db, err := newDatabase(exp, "")
	if err != nil {
		t.Fatal(err)
	}
	list := func(lines []string) (n int) {
		for _, l := range lines {
			if !strings.HasPrefix(l, ";") {
				n++
			}
		}
		return
	}
	lines, err := disassemble(db, "0xCBD20", 8, xbe)
	if err != nil {
		t.Fatal(err)
	}
	if list(lines) != 8 || !strings.Contains(strings.Join(lines, "\n"), "call dword ptr [eax*4 + 0x209030]") {
		t.Fatalf("dispatcher:\n%s", strings.Join(lines, "\n"))
	}
	// A run of zero bytes must list every instruction (objdump collapses it without -z).
	secs, err := loadXBE(xbe)
	if err != nil {
		t.Fatal(err)
	}
	zero := ^uint64(0)
	for _, s := range secs {
		run := 0
		for i, b := range s.data {
			if b != 0 {
				run = 0
				continue
			}
			if run++; run >= 64 {
				zero = uint64(s.va) + uint64(i-63)
				break
			}
		}
		if zero != ^uint64(0) {
			break
		}
	}
	if zero == ^uint64(0) {
		t.Skip("no 64-byte zero run in the xbe")
	}
	lines, err = disassemble(db, fmt.Sprintf("%#x", zero), 32, xbe)
	if err != nil || list(lines) != 32 {
		t.Fatalf("zero run: %d instructions, err %v\n%s", list(lines), err, strings.Join(lines, "\n"))
	}
}
