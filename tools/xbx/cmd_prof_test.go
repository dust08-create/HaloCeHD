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

func TestProfAttributesSamplesToFunctions(t *testing.T) {
	proj := ftpProject(t)
	// slw_nop 3c9e80, pf_tsc 3c9e81 (nm); kernel_init 3b5000 (map)
	samples := dump(0x3c9e90, 0x3c9e90, 0x3c9e90, 0x3b5010, 0x80001234, 0, 0x3c9e90)
	p := filepath.Join(proj, "prof.bin")
	if err := os.WriteFile(p, samples, 0o644); err != nil {
		t.Fatal(err)
	}
	var out, errb bytes.Buffer
	if rc := realMain([]string{"prof", "--tag", "t746dev4", p}, &out, &errb); rc != 0 {
		t.Fatalf("rc %d: %s %s", rc, out.String(), errb.String())
	}
	s := out.String()
	for _, want := range []string{"samples 6", "pf_tsc", " 4 66.67%", "kernel_init", "kernel"} {
		if !strings.Contains(s, want) {
			t.Errorf("missing %q in:\n%s", want, s)
		}
	}
	// pf_tsc (4 samples) ranks above kernel_init
	if strings.Index(s, "pf_tsc") > strings.Index(s, "kernel_init") {
		t.Errorf("not sorted by samples:\n%s", s)
	}
	// --exclude drops the cave range, --n cuts the list
	out.Reset()
	if rc := realMain([]string{"prof", "--tag", "t746dev4", "--exclude", "3b5000-3b6000", p}, &out, &errb); rc != 0 || !strings.Contains(out.String(), "samples 5") || strings.Contains(out.String(), "kernel_init") {
		t.Errorf("exclude: %d\n%s", rc, out.String())
	}
	out.Reset()
	if rc := realMain([]string{"prof", "--tag", "t746dev4", "--n", "2", p}, &out, &errb); rc != 0 || !strings.Contains(out.String(), "samples 2") {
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

func TestProfFarSampleIsOther(t *testing.T) {
	tab := &SymTab{Syms: []Sym{{Addr: 0x1000, Name: "f", Src: "nm"}}}
	rows := attribute([]uint32{0x1004, 0x900000}, tab, 0x100)
	if len(rows) != 2 || rows[0].Name != "f" && rows[1].Name != "f" || !strings.HasPrefix(rows[1].Name, "other:") && !strings.HasPrefix(rows[0].Name, "other:") {
		t.Errorf("%+v", rows)
	}
}
