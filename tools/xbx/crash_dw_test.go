package main

import (
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

// the dw report header (src/dw/dw_boot.c dw_text): id, cause, drill, and the site from eip=.
const dwSample = "H7 CRASH REPORT v1 id=C0012-5A33 build=t671pta2\n" +
	"cause=HANG code=00000000 irql=00000000 drill=3 (PASSIVE spin) presents=000004DC tick=00142A7A\n" +
	"eip=003D3D2F cs=00000008 eflags=00000202 esp=D00A2A6C\n" +
	"stack n=00000004\n003D3D2F 00000000 00000000 00000000\n"

func TestDwHeader(t *testing.T) {
	id, cause, drill := dwHeader(dwSample)
	if id != "C0012-5A33" || cause != "HANG" || drill != "3 PASSIVE spin" {
		t.Fatalf("dwHeader = %q %q %q", id, cause, drill)
	}
	if id, _, _ := dwHeader("BUG040 KBC build t1\n"); id != "" {
		t.Errorf("an old-format report has no dw id, got %q", id)
	}
	// drill=0 is no drill: a real crash names none
	if _, _, drill := dwHeader(strings.Replace(dwSample, "drill=3 (PASSIVE spin)", "drill=0 (none)", 1)); drill != "" {
		t.Errorf("drill=0 reads as %q, want none", drill)
	}
}

func TestDecodeDwReportNamesSite(t *testing.T) {
	st := &SymTab{Tag: "t671pta2", Syms: []Sym{{Addr: 0x3D3D00, Name: "dw_drill_spin", Src: "nm", Kind: "t"}}}
	d := decodeCrash([]byte(dwSample), st)
	if d.ID != "C0012-5A33" || d.Cause != "HANG" || d.Tag != "t671pta2" {
		t.Fatalf("decoded %+v", d)
	}
	if !strings.HasPrefix(d.Site, "dw_drill_spin") {
		t.Errorf("site = %q, want the drill function", d.Site)
	}
}

func TestCrashIDs(t *testing.T) {
	files := []LsEntry{
		{Path: "crash.log"}, {Path: "crashes/crash0001.txt"},
		{Path: "crashes/C0001-AC55", Dir: true}, {Path: "crashes/C0001-AC55/report.txt"},
		{Path: "crashes/C0002-5a33", Dir: true}, {Path: "crashes/Cabc-1234", Dir: true}, {Path: "crashes/C0003-12", Dir: true},
	}
	want := []string{"C0001-AC55", "C0002-5a33"}
	if got := crashIDs(files); !reflect.DeepEqual(got, want) {
		t.Errorf("crashIDs = %v, want %v", got, want)
	}
}

// a pulled tree (agent/crash/<tag>_<time>/crashes/<id>/report.txt) is found by crash decode, and so is a folder given directly.
func TestCrashFilesWalksCrashFolders(t *testing.T) {
	root := t.TempDir()
	mk := func(rel, body string) {
		p := filepath.Join(root, filepath.FromSlash(rel))
		if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(p, []byte(body), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	mk("crashes/C0001-AC55/report.txt", strings.Replace(dwSample, "C0012-5A33", "C0001-AC55", 1))
	mk("crashes/C0002-5A33/report.txt", strings.Replace(dwSample, "C0012-5A33", "C0002-5A33", 1))
	mk("crashes/other/report.txt", "x")
	mk("crash.log", "x")
	got, err := crashFiles([]string{root})
	if err != nil {
		t.Fatal(err)
	}
	var reports int
	for _, f := range got {
		if filepath.Base(f) == "report.txt" {
			reports++
			if strings.Contains(f, "other") {
				t.Errorf("a folder that is no crash id was read: %s", f)
			}
		}
	}
	if reports != 2 {
		t.Errorf("found %d report.txt files, want 2 (%v)", reports, got)
	}
	text, list := decodeFiles(got, "", "")
	if len(list) < 2 || !strings.Contains(text, "ID: C0001-AC55") {
		t.Errorf("decode output lacks the ids:\n%s", text)
	}
}

// regs_valid=0: the report holds no captured registers, so decode names no site (the eip= of such a report is only the caller hint).
func TestDecodeNoRegistersNamesNoSite(t *testing.T) {
	st := &SymTab{Tag: "t671pta2", Syms: []Sym{{Addr: 0x3D3D00, Name: "dw_drill_spin", Src: "nm", Kind: "t"}}}
	txt := strings.Replace(dwSample, "stack n=", "kernel=1.0.5838.1 regs_valid=00000000\nstack n=", 1)
	d := decodeCrash([]byte(txt), st)
	if d.Site != "" || !strings.Contains(d.Why, "regs_valid=0") {
		t.Errorf("site = %q why = %q, want no site", d.Site, d.Why)
	}
	txt = strings.Replace(txt, "regs_valid=00000000", "regs_valid=00000001", 1)
	if d := decodeCrash([]byte(txt), st); !strings.HasPrefix(d.Site, "dw_drill_spin") {
		t.Errorf("with registers the site must come back, got %q", d.Site)
	}
}

func TestCrashIDsSortBySequence(t *testing.T) {
	files := []LsEntry{
		{Path: "crashes/C10000-AAAA", Dir: true}, {Path: "crashes/C9999-BBBB", Dir: true}, {Path: "crashes/C0002-CCCC", Dir: true},
	}
	want := []string{"C0002-CCCC", "C9999-BBBB", "C10000-AAAA"}
	if got := crashIDs(files); !reflect.DeepEqual(got, want) {
		t.Errorf("crashIDs = %v, want %v", got, want)
	}
}

// crash pull skips the dumps and the in-progress dump.tmp by default; --dumps adds dump.h7d but never dump.tmp.
func TestPullFilter(t *testing.T) {
	list := []LsEntry{
		{Path: "crashes/c1"}, {Path: "crashes/c1/report.txt"},
		{Path: "crashes/c1/dump.h7d"}, {Path: "crashes/c1/dump.tmp"},
		{Path: "crashes/c1/input.bin"}, {Path: "crashes/c1/snap.bin"},
	}
	list[0].Dir = true
	pickB := func(dumps, bundles bool) []string {
		var got []string
		for _, e := range list {
			if pullable(e, dumps, bundles) {
				got = append(got, e.Path)
			}
		}
		return got
	}
	pick := func(dumps bool) []string { return pickB(dumps, false) }
	if got := pick(false); !reflect.DeepEqual(got, []string{"crashes/c1/report.txt"}) {
		t.Fatalf("default pull: %v", got)
	}
	if got := pick(true); !reflect.DeepEqual(got, []string{"crashes/c1/report.txt", "crashes/c1/dump.h7d", "crashes/c1/input.bin", "crashes/c1/snap.bin"}) {
		t.Fatalf("--dumps pull: %v", got)
	}
	if got := pickB(false, true); !reflect.DeepEqual(got, []string{"crashes/c1/report.txt", "crashes/c1/input.bin", "crashes/c1/snap.bin"}) {
		t.Fatalf("--bundles pull: %v", got)
	}
}

// decodeFiles never reads a dump or dump.tmp.
func TestDecodeSkipsDumps(t *testing.T) {
	dir := t.TempDir()
	for _, n := range []string{"dump.h7d", "dump.tmp"} {
		p := filepath.Join(dir, n)
		if err := os.WriteFile(p, []byte("junk"), 0o644); err != nil {
			t.Fatal(err)
		}
		if txt, list := decodeFiles([]string{p}, "", ""); txt != "" || len(list) != 0 {
			t.Fatalf("%s was read: %q %v", n, txt, list)
		}
	}
}
