package main

import (
	"encoding/binary"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

// layoutKernel is a synthetic kernel PE for the layout check (synthPE's header holds three sections): .text holds the title-start call (and what else the
// test patches in), .data 0x20 bytes of initialiser, and a third section, by default the boot-only .xka. Raw data: .text at 0x200, .data 0x300, third 0x320.
func layoutKernel(patch func(text []byte), third ...synthSection) []byte {
	last := synthSection{name: ".xka", va: 0x600, vsize: 0x20, raw: 0x20, fill: 0x22}
	if len(third) > 0 {
		last = third[0]
	}
	d := synthPE(0x80010000, 0x200, 0x800, []synthSection{
		{name: ".text", va: 0x200, vsize: 0x100, raw: 0x100, fill: 0x90},
		{name: ".data", va: 0x400, vsize: 0x80, raw: 0x20, fill: 0x11},
		last,
	})
	patch(d[0x200 : 0x200+0x100])
	return d
}

func withTitleCall(text []byte) { copy(text[0x10:], titleCall) }

const layoutMapOK = ` Start         Length     Name                   Class
 0001:00000000 00000100H .text                   CODE
 0002:00000000 00000020H .xka$c1                 DATA
 0003:00000000       ?PrdTable@ide@hardware@xk@@3PAY0BB@DA 0000000080010100     ide.obj
 0002:00000000       _boot_fn 0000000080010600     splash.obj
`

func runLayout(t *testing.T, exe []byte, mapText string, objects []string, nm string) (string, error) {
	t.Helper()
	dir := t.TempDir()
	if err := os.WriteFile(filepath.Join(dir, "k.exe"), exe, 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "k.map"), []byte(mapText), 0o644); err != nil {
		t.Fatal(err)
	}
	return checkLayout(&layoutConfig{Exe: filepath.Join(dir, "k.exe"), Map: filepath.Join(dir, "k.map"), Nm: nm, Dir: dir, BootObjs: []string{"splash.obj"},
		BootEntries: []string{"boot_splash::StartSplash"}, DataCopy: 0x520, Objects: objects})
}

func TestLayoutPasses(t *testing.T) {
	sum, err := runLayout(t, layoutKernel(withTitleCall), layoutMapOK, nil, "")
	if err != nil {
		t.Fatal(err)
	}
	// title call at .text (0x200) + 0x10; .xka at RVA 0x600 -> the kept image ends at base+0x600: 2 pages, 0x800 spare.
	for _, want := range []string{"title-start call at 0x80010210", "1 boot-only symbols", "ends at 0x80010600, 1 pages, 2560 bytes spare"} {
		if !strings.Contains(sum, want) {
			t.Errorf("summary lacks %q:\n%s", want, sum)
		}
	}
}

func TestLayoutXkfReclaimRules(t *testing.T) {
	// synthPE headers (0x170..0x200) hold up to 3 sections; test alignment, overlap, map markers, xkfPadAsm, and llvm-nm caller guard.
	okExe := layoutKernel(withTitleCall, synthSection{name: ".xkf_dvd", va: 0x1000, vsize: 0x1000, raw: 0x1000, fill: 0x90})
	okMap := layoutMapOK + " 0003:00000000 00001000H .xkf_dvd$a              CODE\n 0003:00000000       _xkf_dvd_start 0000000080011000     xkf_sections.obj\n 0003:00001000       _xkf_dvd_end 0000000080012000     xkf_sections.obj\n"
	if sum, err := runLayout(t, okExe, okMap, nil, ""); err != nil || !strings.Contains(sum, "1 reclaimable .xkf_* pages") {
		t.Fatalf("aligned .xkf_dvd failed: %v\n%s", err, sum)
	}
	// Unaligned .xkf_dvd and page-sharing with .data both fail closed.
	badExe := layoutKernel(withTitleCall, synthSection{name: ".xkf_dvd", va: 0x620, vsize: 0x1000, raw: 0x1000, fill: 0x90})
	if _, err := runLayout(t, badExe, layoutMapOK, nil, ""); err == nil || !strings.Contains(err.Error(), "not 4 KB page-aligned") || !strings.Contains(err.Error(), "shares a 4 KB page") {
		t.Fatalf("unaligned/aliasing .xkf_dvd was accepted: %v", err)
	}
	// Overlapping .xkf_dvd and .xkf_exf fail closed.
	ovPE, err := parsePE("ov", synthPE(0x80010000, 0x200, 0x4000, []synthSection{
		{name: ".text", va: 0x200, vsize: 0x100, raw: 0x100},
		{name: ".xkf_dvd", va: 0x1000, vsize: 0x2000, raw: 0x2000},
		{name: ".xkf_exf", va: 0x2000, vsize: 0x1000, raw: 0x1000},
	}))
	if err != nil {
		t.Fatal(err)
	}
	if xErrs, _, err := xkfErrors(&layoutConfig{}, ovPE, nil); err != nil || !strings.Contains(strings.Join(xErrs, "\n"), "overlaps") {
		t.Fatalf("overlapping .xkf_* not rejected: %v %v", err, xErrs)
	}
	// Unaligned _xkf_dvd_end map marker fails closed.
	badMap := layoutMapOK + " 0003:00000000 00001000H .xkf_dvd$a              CODE\n 0003:00000000       _xkf_dvd_start 0000000080011000     xkf_sections.obj\n 0003:00000f80       _xkf_dvd_end 0000000080011f80     xkf_sections.obj\n"
	if _, err := runLayout(t, okExe, badMap, nil, ""); err == nil || !strings.Contains(err.Error(), "_xkf_dvd_start.._xkf_dvd_end") {
		t.Fatalf("unaligned _xkf_dvd_end was accepted: %v", err)
	}
	// xkfPadAsm returns empty when .xkf_* sections are absent, and exact 4 KB pads when present.
	dir := t.TempDir()
	noXkf := filepath.Join(dir, "noxkf.exe")
	os.WriteFile(noXkf, synthKernel(), 0o644)
	if asm, err := xkfPadAsm(noXkf); err != nil || asm != "" {
		t.Fatalf("xkfPadAsm without xkf: %q %v", asm, err)
	}
	// Guarded caller check via real llvm-nm: unallowlisted object referencing a .xkf_dvd symbol fails closed (<=8-char name for coffObject).
	nm := findNm(t)
	os.WriteFile(filepath.Join(dir, "bad_caller.obj"), coffObject("_xkf_fn1"), 0o644)
	os.WriteFile(filepath.Join(dir, "dvd_drive.obj"), coffObject("_xkf_fn1"), 0o644)
	cMap := okMap + " 0003:00000010       _xkf_fn1 0000000080011010     dvd_drive.obj\n"
	c := layoutConfig{Exe: filepath.Join(dir, "k.exe"), Map: filepath.Join(dir, "k.map"), Nm: nm, Dir: dir, BootObjs: []string{"splash.obj"}, DataCopy: 0x520}
	os.WriteFile(c.Exe, okExe, 0o644)
	os.WriteFile(c.Map, []byte(cMap), 0o644)
	c.Objects = []string{"dvd_drive.obj"}
	if _, err := checkLayout(&c); err != nil {
		t.Fatalf("allowlisted caller failed: %v", err)
	}
	c.Objects = []string{"bad_caller.obj"}
	if _, err := checkLayout(&c); err == nil || !strings.Contains(err.Error(), "referenced outside guarded wrappers") {
		t.Fatalf("unguarded caller accepted: %v", err)
	}
}

func TestLayoutFaults(t *testing.T) {
	crossing := strings.Replace(layoutMapOK, "0000000080010100", "000000008001fff0", 1)
	cases := []struct {
		name string
		exe  []byte
		map_ string
		want string
	}{
		{"no title call", layoutKernel(func([]byte) {}), layoutMapOK, "0 title-start calls"},
		{"two title calls", layoutKernel(func(t []byte) { withTitleCall(t); copy(t[0x40:], titleCall) }), layoutMapOK, "2 title-start calls"},
		{"dashboard call", layoutKernel(func(t []byte) { withTitleCall(t); copy(t[0x40:], otherCalls[1]) }), layoutMapOK, "dashboards would patch it"},
		{"static constructors", layoutKernel(withTitleCall, synthSection{name: ".CRT", va: 0x700, vsize: 8, raw: 0x20, fill: 0}), layoutMapOK, "static constructors (8 bytes"},
		{"table crossing 64 KB", layoutKernel(withTitleCall), crossing, "crosses a 64 KB boundary"},
		{"table missing", layoutKernel(withTitleCall), strings.Replace(layoutMapOK, "?PrdTable", "?Other", 1), "is not in the map"},
	}
	for _, c := range cases {
		_, err := runLayout(t, c.exe, c.map_, nil, "")
		if err == nil || !strings.Contains(err.Error(), c.want) {
			t.Errorf("%s: error %v, want one with %q", c.name, err, c.want)
		}
	}
	// The call in a boot-only section: put the title call into .xkb itself.
	exe := layoutKernel(func([]byte) {}, synthSection{name: ".xkb", va: 0x700, vsize: 0x20, raw: 0x20, fill: 0x90})
	copy(exe[0x320:], titleCall) // .xkb's raw data
	if _, err := runLayout(t, exe, layoutMapOK, nil, ""); err == nil || !strings.Contains(err.Error(), "in a boot-only section") {
		t.Errorf("title call in .xkb: %v", err)
	}
	// An initialiser larger than the quick-reboot copy.
	withData := func(raw uint32) []byte {
		k := layoutKernel(withTitleCall)
		binary.LittleEndian.PutUint32(k[0x78+24+0xE0+40+16:], raw)  // .data raw size
		binary.LittleEndian.PutUint32(k[0x78+24+0xE0+40+8:], 0x800) // .data virtual size
		return append(k, make([]byte, 0x600)...)
	}
	if _, err := runLayout(t, withData(0x520), layoutMapOK, nil, ""); err != nil {
		t.Errorf("an initialiser equal to the copy size: %v", err)
	}
	for _, raw := range []uint32{0x530, 0x600} {
		if _, err := runLayout(t, withData(raw), layoutMapOK, nil, ""); err == nil || !strings.Contains(err.Error(), "the initialised .data is") {
			t.Errorf("initialiser %#x over the copy size: %v", raw, err)
		}
	}
	// PrdTable (0x108 bytes) ending exactly at a 64 KB boundary passes, one byte further crosses.
	at := func(addr string) string { return strings.Replace(layoutMapOK, "0000000080010100", addr, 1) }
	if _, err := runLayout(t, layoutKernel(withTitleCall), at("000000008001fef8"), nil, ""); err != nil {
		t.Errorf("a table ending at the boundary: %v", err)
	}
	if _, err := runLayout(t, layoutKernel(withTitleCall), at("000000008001fef9"), nil, ""); err == nil || !strings.Contains(err.Error(), "crosses a 64 KB boundary") {
		t.Errorf("a table one byte over the boundary: %v", err)
	}
	if _, err := runLayout(t, []byte("not a PE"), layoutMapOK, nil, ""); err == nil {
		t.Error("a non-PE kernel was accepted")
	}
}

// coffObject is an i386 COFF object with no section and undefined external symbols: what llvm-nm lists as "U name".
func coffObject(undefined ...string) []byte {
	le := binary.LittleEndian
	d := make([]byte, 20+18*len(undefined))
	le.PutUint16(d, 0x14C)
	le.PutUint32(d[8:], 20) // symbol table at 20
	le.PutUint32(d[12:], uint32(len(undefined)))
	for i, n := range undefined {
		s := d[20+18*i:]
		copy(s, n) // names up to 8 bytes
		s[16] = 2  // external
	}
	return append(d, 4, 0, 0, 0) // an empty string table
}

func findNm(t *testing.T) string {
	for _, p := range []string{"llvm-nm", "llvm-nm.exe", "C:/Program Files/LLVM/bin/llvm-nm.exe"} {
		if f, err := exec.LookPath(p); err == nil {
			return f
		}
	}
	t.Skip("llvm-nm not found")
	return ""
}

// TestLayoutBootOnlyUse runs the real llvm-nm over two synthetic objects: kept code that uses a boot-only symbol is a fault, a boot object may.
func TestLayoutBootOnlyUse(t *testing.T) {
	nm := findNm(t)
	dir := t.TempDir()
	for name, undef := range map[string][]string{"kept.obj": {"_boot_fn"}, "splash.obj": {"_boot_fn"}, "other.obj": {"_other"}} {
		if err := os.WriteFile(filepath.Join(dir, name), coffObject(undef...), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	exe := layoutKernel(withTitleCall)
	run := func(objs ...string) error {
		c := layoutConfig{Exe: filepath.Join(dir, "k.exe"), Map: filepath.Join(dir, "k.map"), Nm: nm, Dir: dir, BootObjs: []string{"splash.obj"}, DataCopy: 0x520, Objects: objs}
		os.WriteFile(c.Exe, exe, 0o644)
		os.WriteFile(c.Map, []byte(layoutMapOK), 0o644)
		_, err := checkLayout(&c)
		return err
	}
	if err := run("splash.obj", "other.obj"); err != nil {
		t.Errorf("a boot object using a boot-only symbol: %v", err)
	}
	err := run("kept.obj", "splash.obj")
	if err == nil || !strings.Contains(err.Error(), "_boot_fn (boot-only, from splash.obj) is used by kept.obj") {
		t.Errorf("kept code using a boot-only symbol: %v", err)
	}
	if err := run("missing.obj"); err == nil {
		t.Error("an object nm cannot read was accepted")
	}
}

func TestLayoutQualifiedName(t *testing.T) {
	for in, want := range map[string]string{
		"?StartSplash@boot_splash@xk@@YAXXZ": "boot_splash::StartSplash",
		"?F@a@b@@YAXXZ":                      "b::a::F",
		"_plain":                             "",
		"??_C@_04HJHCEFN@OXOS?$AA@":          "",
	} {
		if got := layoutQualifiedName(in); got != want {
			t.Errorf("%q: %q, want %q", in, got, want)
		}
	}
}

func TestLayoutFromTree(t *testing.T) {
	dir := t.TempDir()
	os.MkdirAll(filepath.Join(dir, "src", "arch"), 0o755)
	os.WriteFile(filepath.Join(dir, "Makefile"), []byte("BOOT_OBJS := a.obj,b.obj\nBOOT_OBJS := $(BOOT_OBJS),c.obj\nBOOT_ENTRIES := x::F\nBOOT_ENTRIES := $(BOOT_ENTRIES),y::G\n"), 0o644)
	os.WriteFile(filepath.Join(dir, "src", "arch", "entry.S"), []byte("#define KI_DATA_COPY_SIZE 0x520\n"), 0o644)
	var c layoutConfig
	if err := layoutFromTree(dir, &c); err != nil {
		t.Fatal(err)
	}
	if strings.Join(c.BootObjs, ",") != "a.obj,b.obj,c.obj" || strings.Join(c.BootEntries, ",") != "x::F,y::G" || c.DataCopy != 0x520 {
		t.Errorf("read %v %v %#x", c.BootObjs, c.BootEntries, c.DataCopy)
	}
	os.WriteFile(filepath.Join(dir, "Makefile"), []byte("all:\n"), 0o644)
	if err := layoutFromTree(dir, &layoutConfig{}); err == nil {
		t.Error("a Makefile without the lists was accepted")
	}
	for name, mk := range map[string]string{
		"continuation": "BOOT_OBJS := a.obj,\\\nb.obj\nBOOT_ENTRIES := x::F\n",
		"comment":      "BOOT_OBJS := a.obj # more\nBOOT_ENTRIES := x::F\n",
		"variable":     "BOOT_OBJS := $(OTHER),a.obj\nBOOT_ENTRIES := x::F\n",
		"mid variable": "BOOT_OBJS := a.obj\nBOOT_OBJS := $(BOOT_OBJS),$(MORE)\nBOOT_ENTRIES := x::F\n",
		"plus equals":  "BOOT_OBJS := a.obj\nBOOT_OBJS += b.obj\nBOOT_ENTRIES := x::F\n",
		"equals":       "BOOT_OBJS = a.obj\nBOOT_ENTRIES := x::F\n",
	} {
		os.WriteFile(filepath.Join(dir, "Makefile"), []byte(mk), 0o644)
		if err := layoutFromTree(dir, &layoutConfig{}); err == nil || !strings.Contains(err.Error(), "kernel/Makefile") {
			t.Errorf("%s: %v", name, err)
		}
	}
}
