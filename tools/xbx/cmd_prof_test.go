package main

import (
	"bytes"
	"encoding/binary"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func dump(vals ...uint32) []byte {
	b := make([]byte, 4*len(vals))
	for i, v := range vals {
		binary.LittleEndian.PutUint32(b[4*i:], v)
	}
	return b
}

// exportDir writes a small Ghidra export: q_a 0x11000+0x40, an unnamed function 0x11040+0x20, 0x11060+0x10 whose
// entry also has a build symbol, and a long function 0x20000+0x10000 (so a far sample inside it is still its own).
func exportDir(t *testing.T) string {
	d := filepath.Join(t.TempDir(), "export")
	mkfile(t, filepath.Join(d, "functions.tsv"), "entry\tname\tsize\tcalling_convention\n"+
		"0x00011000\tq_a\t64\tx\n0x00011040\t\t32\tx\n0x00011060\tghidra_name\t16\tx\n0x00020000\tbig\t65536\tx\n")
	return d
}

func TestProfAttributesSamplesToFunctions(t *testing.T) {
	proj := ftpProject(t)
	// nm: slw_nop 3c9e80 (t), pf_tsc 3c9e81 (T), a data symbol at 0x11060 would be wrong; map: kernel_init 3b5000 label, OCC_OFF 14e80 equate
	mkfile(t, filepath.Join(proj, "agent", "ftp", "default.nm"), "003c9e80 t slw_nop\n003c9e81 T pf_tsc\n00011060 T nm_name\n00030000 D some_data\n")
	// 3 in q_a (0x11010), 2 in the unnamed one, 1 at a function with a build symbol, 1 deep inside "big",
	// 2 in the cave (pf_tsc), 1 on an equate-only address (no code symbol), 1 kernel, 1 empty slot
	samples := dump(0x11010, 0x11020, 0x11030, 0x11044, 0x11058, 0x11064, 0x2f000, 0x3c9e90, 0x3c9e90, 0x500000, 0x80001234, 0)
	p := filepath.Join(proj, "prof.bin")
	if err := os.WriteFile(p, samples, 0o644); err != nil {
		t.Fatal(err)
	}
	var out, errb bytes.Buffer
	if rc := realMain([]string{"prof", "--tag", "t746dev4", "--export", exportDir(t), "--xbe", "none.xbe", p}, &out, &errb); rc != 0 {
		t.Fatalf("rc %d: %s %s", rc, out.String(), errb.String())
	}
	s := out.String()
	for _, want := range []string{"samples 11", " 3 27.27%", "q_a", "FUN_00011040", "nm_name", "big", "pf_tsc", "kernel", "other:500000", "image       ", "kernel     "} {
		if !strings.Contains(s, want) {
			t.Errorf("missing %q in:\n%s", want, s)
		}
	}
	// a sample in a function is not credited to a symbol behind it, and an equate is no bucket
	for _, bad := range []string{"OCC_OFF", "some_data", "slw_nop", "ghidra_name", "WARN"} {
		if strings.Contains(s, bad) {
			t.Errorf("unexpected %q in:\n%s", bad, s)
		}
	}
	// the second sample group (q_a, 3 samples) outranks FUN_00011040 (2)
	if strings.Index(s, "q_a") > strings.Index(s, "FUN_00011040") {
		t.Errorf("not sorted by samples:\n%s", s)
	}
	// --exclude drops the cave range, --n cuts the list
	out.Reset()
	if rc := realMain([]string{"prof", "--tag", "t746dev4", "--export", exportDir(t), "--exclude", "3c0000-3d0000", p}, &out, &errb); rc != 0 || !strings.Contains(out.String(), "samples 9") || strings.Contains(out.String(), "pf_tsc") {
		t.Errorf("exclude: %d\n%s", rc, out.String())
	}
	out.Reset()
	if rc := realMain([]string{"prof", "--tag", "t746dev4", "--export", exportDir(t), "--n", "2", p}, &out, &errb); rc != 0 || !strings.Contains(out.String(), "samples 2") {
		t.Errorf("n: %d\n%s", rc, out.String())
	}
}

func TestProfRefusals(t *testing.T) {
	ftpProject(t)
	var out, errb bytes.Buffer
	if rc := realMain([]string{"prof"}, &out, &errb); rc != ExitRefused {
		t.Errorf("no file: rc %d", rc)
	}
	if rc := realMain([]string{"prof", "--exclude", "zz", "x.bin"}, &out, &errb); rc != ExitRefused {
		t.Errorf("bad range: rc %d", rc)
	}
	if _, err := parseRanges("5-3"); err == nil {
		t.Error("an inverted range must fail")
	}
}

// With no export the nearest code symbol answers, equates and data are skipped, and the output says it is approximate.
func TestProfWithoutExportIsApproximateAndSkipsEquates(t *testing.T) {
	tab := &SymTab{Syms: []Sym{
		{Addr: 0x1000, Name: "f", Src: "nm", Kind: "T"},
		{Addr: 0x1010, Name: "OCC_SIZE", Src: "map"},
		{Addr: 0x1020, Name: "buf", Src: "nm", Kind: "D"},
	}}
	rows := attribute([]uint32{0x1030, 0x900000}, nil, codeOnly(tab), 0x100)
	if len(rows) != 2 || rows[0].Name != "f" || !strings.HasPrefix(rows[1].Name, "other:") {
		t.Errorf("%+v", rows)
	}
	// the stand-alone command: an explicit export dir without functions.tsv fails, none found warns
	if got := findExport("x"); got != "x" {
		t.Errorf("--export wins: %q", got)
	}
}

func TestProfNoExportWarns(t *testing.T) {
	proj := ftpProject(t)
	wd, _ := os.Getwd()
	t.Setenv("XBX_DATA", filepath.Join(wd, "data"))
	// run from a folder with no re/export above it (the project folder has none and HaloCeHD is absent)
	if err := os.Chdir(proj); err != nil {
		t.Fatal(err)
	}
	defer os.Chdir(wd)
	p := filepath.Join(proj, "prof.bin")
	if err := os.WriteFile(p, dump(0x3c9e90), 0o644); err != nil {
		t.Fatal(err)
	}
	var out, errb bytes.Buffer
	if rc := realMain([]string{"prof", "--tag", "t746dev4", p}, &out, &errb); rc != 0 || !strings.Contains(out.String(), "WARN: no Ghidra export") || !strings.Contains(out.String(), "pf_tsc") {
		t.Errorf("rc %d\n%s%s", rc, out.String(), errb.String())
	}
}
