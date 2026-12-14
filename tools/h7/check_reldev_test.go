package main

import (
	"context"
	"encoding/binary"
	"fmt"
	"sort"
	"strings"
	"testing"
)

// Fast tests of the reldev check (#750): the C definition scanner, the asm views, the map and the image readers, the
// judgement. The compiler views over a fixture tree are in check_reldev_real_test.go (-tags real), and the parity with
// reldev.rs on the real tree too. Ports of the unit tests of reldev.rs where the rule is the same.

func relSet(v ...string) map[string]bool {
	m := map[string]bool{}
	for _, s := range v {
		m[s] = true
	}
	return m
}

func keys(m map[string]int) []string {
	var s []string
	for k := range m {
		s = append(s, k)
	}
	sort.Strings(s)
	return s
}

func TestReldevMapNamesReadValueNameRowsOnly(t *testing.T) {
	t.Parallel()
	got := reldevMapNames("-- Symbols --\nValue Name\n0042BD3C  OCC_x\n00000005  GOR\nzzzz  nothex\n0042BD3C  two names\n")
	if len(got) != 2 || !got["OCC_x"] || !got["GOR"] {
		t.Errorf("%v", got)
	}
}

func TestReldevCScannerFindsDefinitionsNotDeclarations(t *testing.T) {
	t.Parallel()
	// what `gcc -E` leaves: no directives, no comments, macros expanded
	src := "static int s1;\nextern int e1;\nint g1;\nint g2 = 3, g3[4] = {1,2};\nvoid proto(int);\n" +
		"void def(int a) { int local; local = a; }\nstatic void sdef(void) {}\nstruct t { int a; };\nstruct t tv;\nstruct { int q; } anon;\n" +
		"typedef struct { int z; } ty;\nvoid (*fp)(int);\nconst char *msg = \"a;b{\";\n" +
		"u32 __attribute__((aligned(4))) attr_fn(void) { return 1; }\n" +
		"__attribute__((section(\"xldata\"))) static struct { u32 until, on; } xq_hold[4];\n" +
		"static inline __attribute__((always_inline)) void inl(void) { }\n" +
		"u32 tab[1u + 2u * (3 - 1u)];\n" +
		"__asm__(\".text\\nslw_nop:\\n    ret\\n\");\n" +
		"__asm__(\".text\\n.globl fa_s_c87\\n\" \"fa_s_c87\" \":\\n    pushl $\" \"1\" \"\\n    jmp pf_post\\n\");\n" +
		"__asm__(\"b42_tick:\\n    call x\");\n" +
		"const char *label = \"hp:\";\n"
	got := cDefsAt(src)
	for _, n := range []string{"g1", "g2", "g3", "def", "tv", "anon", "fp", "msg", "attr_fn", "s1", "sdef", "xq_hold", "inl", "tab", "slw_nop", "fa_s_c87", "b42_tick"} {
		if _, ok := got[n]; !ok {
			t.Errorf("%s missing in %v", n, keys(got))
		}
	}
	for _, n := range []string{"e1", "proto", "local", "t", "ty", "a", "q", "z", "pf_post", "section", "x"} {
		if _, ok := got[n]; ok {
			t.Errorf("%s wrongly in %v", n, keys(got))
		}
	}
	// the line of a definition is the line its statement starts on
	if got["g1"] != 2 || got["def"] != 5 || got["fa_s_c87"] != 18 {
		t.Errorf("lines: g1 %d def %d fa_s_c87 %d", got["g1"], got["def"], got["fa_s_c87"])
	}
}

func TestReldevLabelOf(t *testing.T) {
	t.Parallel()
	for line, want := range map[string]string{
		"live_a:":         "live_a",
		"DEV_EQ equ 5":    "DEV_EQ",
		"tab dd 1, 2":     "tab",
		"buf resb 16":     "buf",
		"mov eax, 1":      "",
		".local:":         "",
		"1abc:":           "",
		"db 5":            "",
		"x equ_not":       "",
		"name: mov ax, 1": "name",
		"":                "",
		"labelonly":       "",
	} {
		if got := reldevLabelOf(line); got != want {
			t.Errorf("%q: %q, want %q", line, got, want)
		}
	}
}

// the asm regions follow the guards: the labels of a dev view minus the release view's, a file of src/dev is dev whole.
func TestReldevAsmViewsFollowTheGuards(t *testing.T) {
	t.Parallel()
	tr := newMemTree(map[string]string{
		"src/halo720.asm": "live_a:\n%ifdef TELEM\ndev_a:\nDEV_EQ equ 5\n%else\nelse_live:\n%endif\n%ifndef PLAYTEST\nrel_only:\n%else\npt_only:\n%endif\n" +
			"%ifdef OTHER\nother_live:\n%endif\n%ifndef TELEM\nboth:\n%else\nboth:\n%endif\n%include \"dev/d.asm\"\n",
		"src/dev/d.asm": "whole_dev:\n",
	})
	acc := newReldevAcc()
	for _, d := range []struct {
		dev  bool
		defs map[string]bool
	}{{false, map[string]bool{}}, {true, map[string]bool{"TELEM": true}}, {true, map[string]bool{"PLAYTEST": true}}} {
		v, err := allocAsmView(context.Background(), tr, "src/halo720.asm", d.defs, "t")
		if err != nil {
			t.Fatal(err)
		}
		acc.add(d.dev, reldevLabels(v))
	}
	only, both := acc.only()
	var got []string
	for n := range only {
		got = append(got, n)
	}
	sort.Strings(got)
	if want := "DEV_EQ dev_a pt_only whole_dev"; strings.Join(got, " ") != want {
		t.Errorf("dev only %v, want %s", got, want)
	}
	if only["whole_dev"].File != "src/dev/d.asm" || only["dev_a"].Line != 3 {
		t.Errorf("sites: %+v %+v", only["whole_dev"], only["dev_a"])
	}
	if strings.Join(both, " ") != "both" {
		t.Errorf("both %v", both)
	}
}

func TestReldevAccNamesDefinedInDevAndLiveAreExempt(t *testing.T) {
	t.Parallel()
	a := newReldevAcc()
	site := func(f string, l int) reldevSite { return reldevSite{f, l} }
	a.add(false, map[string]reldevSite{"OCC_shared": site("src/a.c", 1), "OCC_live": site("src/a.c", 2), "OCC_inwhole": site("src/dev/w.c", 1)})
	a.add(true, map[string]reldevSite{"OCC_shared": site("src/a.c", 1), "OCC_live": site("src/a.c", 2), "OCC_inwhole": site("src/dev/w.c", 1),
		"OCC_devonly": site("src/a.c", 9), "OCC_dup": site("src/a.c", 20), "OCC_dupb": site("src/a.c", 30)})
	a.add(false, map[string]reldevSite{"OCC_dup": site("src/b.c", 4)})
	only, both := a.only()
	var got []string
	for n := range only {
		got = append(got, n)
	}
	sort.Strings(got)
	// shared and live are in both view kinds; inwhole is defined in a dev folder, so it is dev even where the release defines it
	if want := "OCC_devonly OCC_dupb OCC_inwhole"; strings.Join(got, " ") != want {
		t.Errorf("dev only %v, want %s", got, want)
	}
	if strings.Join(both, " ") != "OCC_dup" {
		t.Errorf("both %v", both)
	}
}

// ---- the image ----

// relXBE is a tiny XBE: a header with the kernel thunk table of ords in one section at VA 0x20000 (file offset 0x400).
func relXBE(ords ...uint32) []byte {
	d := make([]byte, 0x400+4*(len(ords)+1))
	copy(d, "XBEH")
	w := func(o int, v uint32) { binary.LittleEndian.PutUint32(d[o:], v) }
	w(0x104, 0x10000)
	w(0x11C, 1)
	w(0x120, 0x10000+0x200)
	w(0x158, 0x20000^0x5B6D40B6)
	w(0x200+4, 0x20000)
	w(0x200+8, 0x1000)
	w(0x200+12, 0x400)
	for k, o := range ords {
		w(0x400+4*k, 0x80000000|o)
	}
	return d
}

func TestReldevImportsEqualStockPassExtraFailsAllowWaivesAndGoesStale(t *testing.T) {
	t.Parallel()
	stock, err := reldevImports(relXBE(1, 2, 3))
	if err != nil || len(stock) != 3 || !stock[1] || !stock[3] {
		t.Fatalf("%v %v", stock, err)
	}
	set := &reldevSet{C: map[string]reldevSite{"OCC_a": {}}, Asm: map[string]reldevSite{"b": {}}, Known: relSet("OCC_a")}
	in := func(xbe []byte, allow string) reldevOut {
		return reldevJudge(reldevIn{set: set, relMap: relMapText(), devMaps: []string{relMapText("OCC_a", "b")}, xbe: xbe, stock: relXBE(1, 2, 3), allow: allow, minC: 1, minAsm: 1})
	}
	if o := in(relXBE(3, 2, 1), ""); len(o.findings) != 0 {
		t.Errorf("same set: %+v", o.findings)
	}
	o := in(relXBE(1, 2, 3, 99), "")
	if len(o.findings) != 1 || !strings.Contains(o.findings[0].Msg, "ordinal 99") || o.findings[0].File != reldevAllowFile {
		t.Errorf("extra: %+v", o.findings)
	}
	if o := in(relXBE(1, 2, 3, 99), "# c\n99\tneeded for x\n"); len(o.findings) != 0 {
		t.Errorf("allowed: %+v", o.findings)
	}
	o = in(relXBE(3, 2, 1), "99\tneeded for x\n")
	if len(o.findings) != 1 || !strings.Contains(o.findings[0].Fix, "delete the row") {
		t.Errorf("stale: %+v", o.findings)
	}
	for _, bad := range []string{"99\t\n", "x\twhy\n", "1\ta\n1\tb\n", "99 no tab\n"} {
		if _, err := reldevAllow(bad); err == nil {
			t.Errorf("allow %q accepted", bad)
		}
	}
	if _, err := reldevImports([]byte("nope")); err == nil {
		t.Error("not an XBE accepted")
	}
	// a thunk table that runs off the image
	d := relXBE(1, 2, 3)
	binary.LittleEndian.PutUint32(d[0x400+12:], 7)
	if _, err := reldevImports(d[:0x400+12]); err == nil {
		t.Error("truncated table accepted")
	}
	if o := in([]byte("nope"), ""); len(o.findings) != 1 || !strings.Contains(o.findings[0].Msg, "release image") {
		t.Errorf("bad image: %+v", o.findings)
	}
}

// ---- the judgement ----

// relMapText is a map of 120 filler symbols plus syms.
func relMapText(syms ...string) string {
	var sb strings.Builder
	sb.WriteString("Value     Name\n")
	for i := 0; i < 120; i++ {
		fmt.Fprintf(&sb, "%08X  f%d\n", 0x1000+i, i)
	}
	for i, s := range syms {
		fmt.Fprintf(&sb, "%08X  %s\n", 0x2000+i, s)
	}
	return sb.String()
}

func relFixtureSet() *reldevSet {
	at := func(n int) reldevSite { return reldevSite{"src/dev/d.c", n} }
	return &reldevSet{
		C:     map[string]reldevSite{"OCC_dev_var": at(1), "OCC_dev_fn": at(2), "OCC_fc_wnd": at(3), "OCC_else_dev": at(4)},
		Asm:   map[string]reldevSite{"dev_l": at(5), "expr_dev": at(6)},
		Known: relSet("OCC_dev_var", "OCC_dev_fn", "OCC_fc_wnd", "OCC_else_dev", "OCC_live_g"),
	}
}

var relDevNames = []string{"OCC_dev_var", "OCC_dev_fn", "OCC_fc_wnd", "OCC_else_dev", "dev_l", "expr_dev"}

func relRun(set *reldevSet, rel []string, dev []string, ords ...uint32) reldevOut {
	return reldevJudge(reldevIn{set: set, relMap: relMapText(rel...), devMaps: []string{relMapText(append(append([]string{}, rel...), dev...)...)},
		xbe: relXBE(ords...), stock: relXBE(1, 2, 3), minC: 3, minAsm: 1})
}

func TestReldevCleanReleasePasses(t *testing.T) {
	t.Parallel()
	o := relRun(relFixtureSet(), []string{"live_l", "OCC_live_g"}, relDevNames, 1, 2, 3)
	if len(o.findings) != 0 || !strings.Contains(o.info[0], "none of 6 dev symbol(s)") {
		t.Errorf("%+v %v", o.findings, o.info)
	}
}

func TestReldevPlantedDevSymbolsFail(t *testing.T) {
	t.Parallel()
	for _, plant := range relDevNames {
		o := relRun(relFixtureSet(), []string{"live_l", plant}, relDevNames, 1, 2, 3)
		if len(o.findings) != 1 || !strings.Contains(o.findings[0].Msg, "dev symbol "+plant+" is in the release link map") || o.findings[0].File != "src/dev/d.c" || o.findings[0].Line == 0 {
			t.Errorf("%s: %+v", plant, o.findings)
		}
	}
}

func TestReldevScanThatFindsNothingInTheDevMapsFails(t *testing.T) {
	t.Parallel()
	for name, dev := range map[string][]string{"nothing": {"unrelated"}, "half": relDevNames[:2]} {
		o := relRun(relFixtureSet(), []string{"live_l"}, dev, 1, 2, 3)
		found := false
		for _, f := range o.findings {
			found = found || strings.Contains(f.Msg, "reads too little")
		}
		if !found {
			t.Errorf("%s: %+v", name, o.findings)
		}
	}
}

func TestReldevEmptyDerivationAndMissingDevMapsFail(t *testing.T) {
	t.Parallel()
	empty := &reldevSet{Known: relSet()}
	o := relRun(empty, []string{"live_l"}, nil, 1, 2, 3)
	var msgs []string
	for _, f := range o.findings {
		msgs = append(msgs, f.Msg)
	}
	if j := strings.Join(msgs, "|"); !strings.Contains(j, "it reads nothing") {
		t.Errorf("%v", msgs)
	}
	o = reldevJudge(reldevIn{set: relFixtureSet(), relMap: relMapText(), xbe: relXBE(1, 2, 3), stock: relXBE(1, 2, 3)})
	if len(o.findings) == 0 || !strings.Contains(o.findings[0].Msg, "no dev map") {
		t.Errorf("%+v", o.findings)
	}
	// a release "map" that is not a map
	o = reldevJudge(reldevIn{set: relFixtureSet(), relMap: "Value Name\n", xbe: relXBE(1, 2, 3), stock: relXBE(1, 2, 3)})
	if len(o.findings) != 1 || !strings.Contains(o.findings[0].Msg, "not a NASM map") {
		t.Errorf("%+v", o.findings)
	}
}

func TestReldevCoverageGuardAndKeywordGuard(t *testing.T) {
	t.Parallel()
	set := relFixtureSet()
	// the dev maps hold OCC_ names no view defined: the scan reads too little
	unknown := append([]string{"OCC_mystery1", "OCC_mystery2", "OCC_mystery3", "OCC_mystery4"}, relDevNames...)
	o := relRun(set, []string{"live_l"}, unknown, 1, 2, 3)
	found := false
	for _, f := range o.findings {
		found = found || strings.Contains(f.Msg, "the C scan knows")
	}
	if !found {
		t.Errorf("coverage: %+v", o.findings)
	}
	kw := relFixtureSet()
	kw.C["OCC_while"] = reldevSite{"src/dev/d.c", 9}
	o = relRun(kw, []string{"live_l"}, append([]string{"OCC_while"}, relDevNames...), 1, 2, 3)
	found = false
	for _, f := range o.findings {
		found = found || strings.Contains(f.Msg, "OCC_while is a C keyword")
	}
	if !found {
		t.Errorf("keyword: %+v", o.findings)
	}
}

func TestReldevAllowFileHeaderRowsAreComments(t *testing.T) {
	t.Parallel()
	al, err := reldevAllow("# kernel imports the release image may hold\n\n12\tneeded\n")
	if err != nil || len(al) != 1 || al[12] != "needed" {
		t.Errorf("%v %v", al, err)
	}
}
