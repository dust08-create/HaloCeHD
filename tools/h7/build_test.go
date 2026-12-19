package main

import (
	"bytes"
	"encoding/binary"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"
)

// Tests of h7 build and h7 cave that need no compiler. The real compilers run only under -tags real (build_real_test.go).

func loadReal(t *testing.T) *Recipe {
	t.Helper()
	r, err := LoadRecipe(recipeDir(t))
	if err != nil {
		t.Fatal(err)
	}
	return r
}

// toolpath.rs `each_lookup_rule`, rule by rule, on a fake machine.
func TestToolLookupRules(t *testing.T) {
	t.Parallel()
	run := func(kind string, env map[string]string, files []string, path []string, starts []string) string {
		fset := map[string]bool{}
		for _, f := range files {
			fset[f] = true
		}
		p := toolProbe{
			env:     func(k string) (string, bool) { v, ok := env[k]; return v, ok },
			isFile:  func(f string) bool { return fset[f] },
			onPath:  func(n string) bool { return slices.Contains(path, n) },
			starts:  starts,
			windows: true,
		}
		return toolProg(kind, p)
	}
	j := filepath.Join
	if got := run("cc", map[string]string{"H720_CC": "mycc"}, nil, nil, nil); got != "mycc" {
		t.Errorf("the env var of the tool wins: %s", got)
	}
	if got := run("cc", map[string]string{"H720_CC": " "}, nil, nil, nil); got != "gcc" {
		t.Errorf("a blank one does not: %s", got)
	}
	tc := j("T", "i686-elf-gcc.exe")
	if got := run("cc", map[string]string{"H720_TOOLCHAIN": "T"}, []string{tc}, nil, nil); got != tc {
		t.Errorf("H720_TOOLCHAIN: %s", got)
	}
	beside := j(string(filepath.Separator)+"p", "toolchain", "bin", "i686-elf-gcc.exe")
	if got := run("cc", map[string]string{"H720_TOOLCHAIN": "T"}, []string{beside}, nil, []string{string(filepath.Separator) + j("p", "wt")}); got != "gcc" {
		t.Errorf("H720_TOOLCHAIN is the only directory looked in (no fallthrough to the ancestors): %s", got)
	}
	// the S2 review item: a SET but empty variable is the directory "", not the default
	if got := run("cc", map[string]string{"H720_TOOLCHAIN": ""}, []string{beside}, nil, []string{string(filepath.Separator) + j("p", "wt")}); got != "gcc" {
		t.Errorf("an empty H720_TOOLCHAIN looks in no directory: %s", got)
	}
	i386 := j("T", "i386-elf-ld.exe")
	if got := run("ld", map[string]string{"H720_TOOLCHAIN": "T"}, []string{i386}, nil, nil); got != i386 {
		t.Errorf("the i386 prefix is the second choice: %s", got)
	}
	// no variable: the first toolchain/bin above the current directory, then above this program
	root := string(filepath.Separator) + "p"
	ld := j(root, "toolchain", "bin", "i686-elf-ld.exe")
	files := []string{j(root, "toolchain", "bin", "i686-elf-gcc.exe"), ld}
	if got := run("ld", nil, files, nil, []string{j(root, "wt", "458"), string(filepath.Separator) + "q"}); got != ld {
		t.Errorf("ancestors of the current directory: %s", got)
	}
	if got := run("ld", nil, files, nil, []string{j(string(filepath.Separator)+"q", "x"), j(root, "h7", "h7.exe")}); got != ld {
		t.Errorf("the exe ancestors are the second start: %s", got)
	}
	if got := run("nm", nil, nil, nil, []string{string(filepath.Separator) + "q"}); got != "nm" {
		t.Errorf("none found: the bare name: %s", got)
	}
	nl := `L\bin\NASM\nasm.exe`
	if got := run("nasm", map[string]string{"LOCALAPPDATA": "L"}, []string{nl}, []string{"nasm"}, nil); got != "nasm" {
		t.Errorf("nasm on PATH first: %s", got)
	}
	if got := run("nasm", map[string]string{"LOCALAPPDATA": "L"}, []string{nl, `C:\Program Files\NASM\nasm.exe`}, nil, nil); got != nl {
		t.Errorf("then LOCALAPPDATA: %s", got)
	}
	if got := run("nasm", map[string]string{"LOCALAPPDATA": "L"}, []string{`C:\Program Files\NASM\nasm.exe`}, nil, nil); got != `C:\Program Files\NASM\nasm.exe` {
		t.Errorf("then Program Files: %s", got)
	}
	if got := run("nasm", nil, nil, nil, nil); got != "nasm" {
		t.Errorf("else bare: %s", got)
	}
}

// The recipe fields `h7 info` does not print (S2 review item 1) are pinned here by literal (the old build's constants were compared with them until #757).
func TestImageFieldsPinned(t *testing.T) {
	t.Parallel()
	im := loadReal(t).Image
	errIf(t, im.StockSHA != "ed3a8e962351ad6c4b3b620768fb6a0bda658963390252439ea036d5ede3a3ac", "stock_sha %s", im.StockSHA)
	errIf(t, !bytes.Equal(im.HookOrig, []byte{0xe8, 0xaa, 0x0c, 0x04, 0x00}), "hook_orig % x", im.HookOrig)
	for name, p := range map[string][2]int64{"init_flags_off": {im.InitFlagsOff, 0x124}, "init_flags_clear": {im.InitFlagsClear, 0x4},
		"text_va": {im.TextVA, 0x11000}, "text_raw": {im.TextRaw, 0x1000}, "occ_max": {im.OccMax, 0x24000}, "hook_va": {im.HookVA, 0x15CB1}, "org": {im.Org, 0x3B5000}} {
		if p[0] != p[1] {
			t.Errorf("%s = 0x%x, want 0x%x", name, p[0], p[1])
		}
	}
	if loadReal(t).DevRegionBytes != 10*1024*1024 {
		t.Errorf("dev_region_bytes %d", loadReal(t).DevRegionBytes)
	}

}

func TestRecipeRefusesUnknownSwitchNames(t *testing.T) {
	t.Parallel()
	for _, c := range []struct{ file, from, to string }{
		{"flavours.tsv", "\t--playtest\t", "\t--playtst\t"},
		{"variants.tsv", "\t--owner-test\t", "\t--ownertest\t"},
		{"variants.tsv", "\tH720_RATE\t", "\tH720_RATES\t"},
	} {
		dir := t.TempDir()
		for _, n := range []string{"flavours", "image", "cflags", "sources", "variants", "memory"} {
			b, _ := os.ReadFile(filepath.Join(recipeDir(t), n+".tsv"))
			s := string(b)
			if n+".tsv" == c.file {
				fatalIf(t, !strings.Contains(s, c.from), "%s has no %q", c.file, c.from)
				s = strings.Replace(s, c.from, c.to, 1)
			}
			os.WriteFile(filepath.Join(dir, n+".tsv"), []byte(s), 0o644)
		}
		if _, err := LoadRecipe(dir); err == nil || !strings.Contains(err.Error(), " not ") {
			t.Errorf("%s %q: %v", c.file, c.to, err)
		}
	}
}

// The tag and flavour rules of the build (formerly tools/build.py).
func TestTagRules(t *testing.T) {
	t.Parallel()
	r := loadReal(t)
	try := func(tag, flavour string, owner, dbg bool, opt string) error {
		a := &buildArgs{flavour: flavour, ownerTest: owner, dbgStats: dbg}
		if opt != "" {
			a.opt, a.optSet = opt, true
		}
		_, err := resolve(a, r, "/x", flavour, tag)
		return err
	}
	ok := []struct {
		tag, fl string
		o, d    bool
	}{
		{"t1", "release", false, false}, {"x1dev", "dev", false, false}, {"x1odev", "dev", true, false}, {"t215cop", "playtest", true, false},
		{"t381dp", "playtest", false, true}, {"t381d", "release", false, true}, {"t381do", "playtest", true, true},
	}
	for _, c := range ok {
		if err := try(c.tag, c.fl, c.o, c.d, ""); err != nil {
			t.Errorf("%+v: %v", c, err)
		}
	}
	bad := []struct {
		tag, fl string
		o, d    bool
		want    string
	}{
		{"xdev", "release", false, false, `the tag contains "dev"`},
		{"x", "dev", false, false, `must contain "dev"`},
		{"xo", "release", true, false, "never release"},
		{"xdev", "dev", true, false, `ending in "o"`},
		{"t381ddev", "dev", false, true, "not supported on the dev flavour"},
		{"t381", "release", false, true, `ending in "d"`},
	}
	for _, c := range bad {
		if err := try(c.tag, c.fl, c.o, c.d, ""); err == nil || !strings.Contains(err.Error(), c.want) {
			t.Errorf("%+v: %v", c, err)
		}
	}
	// the level suffix: an explicit level owns -o2/-os/-o3, a contradiction is refused, bad names are refused
	sp, err := resolve(&buildArgs{opt: "O3", optSet: true}, r, "/x", "", "t1")
	errIf(t, err != nil || sp.tag != "t1-o3" || sp.cave != r.Flavours[0].CaveO3, "O3: %+v %v", sp, err)
	if _, err := resolve(&buildArgs{opt: "Os", optSet: true}, r, "/x", "", "t1-o3"); err == nil || !strings.Contains(err.Error(), "conflicts with --opt Os") {
		t.Errorf("conflict: %v", err)
	}
	if _, err := resolve(&buildArgs{opt: "O4", optSet: true}, r, "/x", "", "t1"); err == nil || !strings.Contains(err.Error(), "unsupported optimization O4") {
		t.Errorf("O4: %v", err)
	}
	if _, err := resolve(&buildArgs{rate: "zz", ownerTest: true, playtest: true}, r, "/x", "", "t1o"); err == nil {
		t.Errorf("a bad lever is accepted")
	}
	if _, err := resolve(&buildArgs{rate: "ip"}, r, "/x", "", "t1"); err == nil || !strings.Contains(err.Error(), "owner-test") {
		t.Errorf("a rating build needs owner-test playtest: %v", err)
	}
	// a rating build's defines and asm text (variants.tsv, #330)
	sp, err = resolve(&buildArgs{rate: "ip", ownerTest: true}, r, "/x", "playtest", "t1op")
	errIf(t, err != nil || !slices.Contains(sp.defines, "RATE_LEV=6") || !strings.Contains(sp.asm, "%define IP_EN_SRC OCC_rate_ip_en\n") || strings.Contains(sp.asm, "g_ip_en"), "rate: %v %v %q", err, sp.defines, sp.asm)
	// the --all tags
	pt := &r.Flavours[1]
	if got := r.flavourTag("t1", pt, true, false, false); got != "t1op" {
		t.Errorf("flavourTag %s", got)
	}
	if got := r.flavourTag("t1", &r.Flavours[2], false, true, false); got != "t1ddev" {
		t.Errorf("flavourTag %s", got)
	}
	errIf(t, r.excluded(&r.Flavours[0], true, false, false) == "" || r.excluded(&r.Flavours[2], false, true, false) == "" || r.excluded(pt, true, true, false) != "", "--all exclusions: owner-test skips release, dbg-stats skips dev")
	// --det-ctr (#779): dev only, the tag gets a c before the owner marker and the flavour suffix
	if got := r.flavourTag("t1", &r.Flavours[2], true, false, true); got != "t1codev" {
		t.Errorf("det-ctr flavourTag %s", got)
	}
	errIf(t, r.excluded(&r.Flavours[0], false, false, true) == "" || r.excluded(pt, false, false, true) == "" || r.excluded(&r.Flavours[2], false, false, true) != "", "--all exclusions: det-ctr is dev only")
	sp, err = resolve(&buildArgs{detCtr: true}, r, "/x", "dev", "t1cdev")
	errIf(t, err != nil || !slices.Contains(sp.defines, "DETCTR") || !sp.detCtr, "det-ctr dev: %v %v", err, sp.defines)
	if _, err = resolve(&buildArgs{detCtr: true}, r, "/x", "dev", "t1dev"); err == nil {
		t.Errorf("det-ctr without the c marker must be refused")
	}
	if _, err = resolve(&buildArgs{detCtr: true}, r, "/x", "playtest", "t1cp"); err == nil {
		t.Errorf("det-ctr on playtest must be refused")
	}
	sp, err = resolve(&buildArgs{}, r, "/x", "dev", "t1dev")
	errIf(t, err != nil || slices.Contains(sp.defines, "DETCTR"), "a normal dev build has no DETCTR: %v %v", err, sp.defines)
	// --dbg (#1020): dev only, emits sorted deduplicated H7_DBG_* defines; empty leaves baseline untouched
	sp, err = resolve(&buildArgs{dbg: ""}, r, "/x", "dev", "t1dev")
	errIf(t, err != nil || len(sp.dbg) != 0, "empty --dbg: %v %v", err, sp.dbg)
	sp, err = resolve(&buildArgs{dbg: "nv2a,flight,nv2a"}, r, "/x", "dev", "t1dev")
	errIf(t, err != nil || !slices.Equal(sp.dbg, []string{"H7_DBG_FLIGHT", "H7_DBG_NV2A"}) || !slices.Contains(sp.defines, "H7_DBG_FLIGHT") || !slices.Contains(sp.defines, "H7_DBG_NV2A"), "dbg subset: %v %v %v", err, sp.dbg, sp.defines)
	spAll, err := resolve(&buildArgs{dbg: "all"}, r, "/x", "dev", "t1dev")
	wantAll := []string{"H7_DBG_ARENA", "H7_DBG_D3D", "H7_DBG_FLIGHT", "H7_DBG_MEMGUARD", "H7_DBG_NV2A", "H7_DBG_STACK"}
	errIf(t, err != nil || !slices.Equal(spAll.dbg, wantAll), "dbg all: %v %v", err, spAll.dbg)
	for _, w := range wantAll {
		errIf(t, !slices.Contains(spAll.defines, w), "dbg all missing %s in %v", w, spAll.defines)
	}
	for _, c := range []struct{ fl, tag, dbg, want string }{
		{"release", "t1", "flight", "dev-flavour"},
		{"playtest", "t1p", "flight", "dev-flavour"},
		{"dev", "t1dev", "bogus", "unknown probe"},
		{"dev", "t1dev", "flight,", "unknown probe"},
	} {
		if _, err = resolve(&buildArgs{dbg: c.dbg}, r, "/x", c.fl, c.tag); err == nil || !strings.Contains(err.Error(), c.want) {
			t.Errorf("dbg %+v: got %v, want %q", c, err, c.want)
		}
	}
	// #889 S5e: every flavour carries H7BOOT (bootVA != 0) and the kernel pin (KS_SIZE, KS_H0..7)
	repoRoot := filepath.Join("..", "..")
	for _, c := range []struct{ fl, tag string }{{"release", "t1"}, {"playtest", "t1p"}, {"dev", "t1dev"}} {
		sp, err = resolve(&buildArgs{}, r, repoRoot, c.fl, c.tag)
		errIf(t, err != nil || sp.bootVA() == 0 || !strings.Contains(strings.Join(sp.defines, ","), "KS_SIZE="),
			"%s: bootVA 0x%x, defines %v, err %v", c.fl, sp.bootVA(), sp.defines, err)
	}
}

func TestSymsInc(t *testing.T) {
	t.Parallel()
	nm := "003c5300 t pf_pre\r\n003c5354 T fa_s_tick\n003c53ad d .LC0\n003c53b0 b my.sym\n003c53b1 U undefd\n003c53b2 R rodata_x\nshort\n003c53b3 T 1bad-name\n003c53b4 T Ünicode\n"
	got := symsInc(0x10300, 0x3c5300, 0x5c3e0, strings.ReplaceAll(nm, "\r\n", "\n"))
	want := "; generated by tools/build_c.py\nOCC_OFF equ 0x10300\nOCC_VA equ 0x3c5300\nOCC_SIZE equ 0x5c3e0\nOCC_pf_pre equ 0x003c5300\nOCC_fa_s_tick equ 0x003c5354\nOCC_rodata_x equ 0x003c53b2\nOCC_1bad equ"
	errIf(t, !strings.HasPrefix(got, want[:strings.Index(want, "OCC_1bad")]) || strings.Contains(got, "my.sym") || strings.Contains(got, "undefd") || strings.Contains(got, ".LC0"), "syms.inc:\n%s", got)
	errIf(t, strings.Contains(got, "1bad-name") || strings.Contains(got, "nicode"), "names with other characters are dropped:\n%s", got)
}

func TestManifestJSONIsPython(t *testing.T) {
	t.Parallel()
	v := obj{{"tag", "t\u00e9\"1"}, {"n", int64(-3)}, {"flags", obj{{"a", true}, {"b", nil}}}, {"e", obj{}}}
	want := "{\n  \"tag\": \"t\\u00e9\\\"1\",\n  \"n\": -3,\n  \"flags\": {\n    \"a\": true,\n    \"b\": null\n  },\n  \"e\": {}\n}"
	if got := prettyJSON(v); got != want {
		t.Errorf("got\n%s\nwant\n%s", got, want)
	}
}

func TestAsmEndAndOverflow(t *testing.T) {
	t.Parallel()
	if v, ok := asmEnd("Source file: x\n  3CC8C0  3CC8C0  asm_end\n"); !ok || v != 0x3CC8C0 {
		t.Errorf("asmEnd %x %v", v, ok)
	}
	if _, ok := asmEnd("3CC8C0 asm_end\n"); ok {
		t.Error("two fields are not a map line")
	}
	errIf(t, caveOver(0x1000, 0x1000) != 0 || caveOver(0x1000, 0x1001) != 1 || caveOver(0x1000, 0xfff) != 0, "exactly full fits, one byte more is over by one")
	if got := fitLine("dev", 0xba000, 0xb2ae4); got != "cave dev: size 0xba000, used 0xb2ae4, free 29980 B" {
		t.Error(got)
	}
}

// A small valid XBE: one section (.text), the header blob after the names.
func miniXBE() []byte {
	d := make([]byte, 0x3000)
	put := func(o int, v uint32) { binary.LittleEndian.PutUint32(d[o:], v) }
	base := uint32(0x10000)
	put(0x104, base)
	put(0x108, 0x400)  // header size
	put(0x10C, 0x3000) // image size
	put(0x11C, 1)
	put(0x120, base+0x200)
	put(0x14C, base+0x2c0)
	// section 0 at 0x200: flags, va, vs, raw, rawsize, name, refcnt, head, tail
	for i, v := range []uint32{6, base + 0x1000, 0x2000, 0x1000, 0x2000, base + 0x260, 1, base + 0x238, base + 0x23a} {
		put(0x200+4*i, v)
	}
	copy(d[0x260:], ".text\x00")
	copy(d[0x2c0:], "debug\x00")
	for i := 0x1000; i < 0x3000; i++ {
		d[i] = byte(i)
	}
	return d
}

func TestAddSectionLayout(t *testing.T) {
	t.Parallel()
	d := miniXBE()
	x, info, err := addSection(d, ".cave", 0x1800, 7)
	if err != nil {
		t.Fatal(err)
	}
	// the section lands after the last one, page aligned, and the size is a page multiple
	errIf(t, info.va != 0x13000, "va 0x%x", info.va)
	errIf(t, info.vs != 0x2000 || info.raw != 0x3000 || info.rs != 0x2000, "%+v", info)
	u := func(o int) uint32 { return binary.LittleEndian.Uint32(x[o:]) }
	if u(0x11C) != 2 || u(0x10C) != 0x5000 { // exact size of image: align(maxVA+VS) - base
		t.Errorf("section count %d, size of image 0x%x", u(0x11C), u(0x10C))
	}
	if len(x) != len(d)+0x2000 || !bytes.Equal(x[0x1000:0x3000], d[0x1000:0x3000]) {
		t.Errorf("file grew by 0x%x, or the old sections moved", len(x)-len(d))
	}
	// the new entry is the second one: .cave name present after .text, pointer into the shifted blob fixed
	errIf(t, !bytes.Contains(x[0x200:0x400], []byte(".cave\x00")), "no .cave name")
	if p := u(0x14C); !bytes.HasPrefix(x[p-0x10000:], []byte("debug\x00")) {
		t.Errorf("the debug path pointer (0x%x) no longer reaches its string", p)
	}
	if _, _, err := addSection(d[:0x100], ".cave", 0x1000, 7); err == nil {
		t.Errorf("a truncated image is accepted")
	}
	// #900: a section the game loads and frees (executable, not preloaded) shares no page-ref word with its neighbour (else its head page is never freed)
	b, _, _ := addSection(x, "H7BOOT", 0x1000, 5)
	k, ref := int64(binary.LittleEndian.Uint32(b[0x11C:]))-1, func(i, w int64) uint32 {
		return binary.LittleEndian.Uint32(b[int64(binary.LittleEndian.Uint32(b[0x120:]))-0x10000+i*0x38+4*w:])
	}
	errIf(t, ref(k, 7) == ref(k-1, 8) || ref(k, 8) == ref(k-1, 7), "H7BOOT shares a ref word with .cave")
}

// #843 slice 1: trailing zero pages leave the file (RawSize) but not RAM (VirtualSize, SizeOfImage, next VA).
func TestCaveRawSizeTrim(t *testing.T) {
	t.Parallel()
	cave := make([]byte, 0x5000)
	cave[0], cave[0x1fff] = 1, 2 // non-zero in the first two pages only
	errIf(t, caveRawSize(cave, 0x5000) != 0x2000, "trailing zero pages trimmed: 0x%x", caveRawSize(cave, 0x5000))
	errIf(t, caveRawSize(make([]byte, 0x5000), 0x5000) != 0x1000, "all-zero cave keeps one raw page")
	cave[0x4fff] = 3
	errIf(t, caveRawSize(cave, 0x5000) != 0x5000, "non-zero last byte keeps the whole cave")
	errIf(t, caveRawSize(cave, 0x3000) != 0x3000, "RawSize never exceeds VirtualSize")
	cave[0x4fff] = 0

	d := miniXBE()
	full, _, err := addSection(d, ".cave", 0x5000, 7)
	if err != nil {
		t.Fatal(err)
	}
	x, info, err := addSectionRS(d, ".cave", 0x5000, caveRawSize(cave, 0x5000), 7)
	if err != nil {
		t.Fatal(err)
	}
	errIf(t, info.va != 0x13000 || info.vs != 0x5000 || info.raw != 0x3000 || info.rs != 0x2000, "%+v", info)
	errIf(t, len(full)-len(x) != 0x3000, "file shrinks by the trimmed pages: 0x%x", len(full)-len(x))
	u := func(b []byte, o int) uint32 { return binary.LittleEndian.Uint32(b[o:]) }
	errIf(t, u(x, 0x10C) != u(full, 0x10C), "SizeOfImage changed: 0x%x != 0x%x", u(x, 0x10C), u(full, 0x10C))
	copy(x[info.raw:info.raw+info.rs], cave)
	errIf(t, x[info.raw] != 1 || x[info.raw+0x1fff] != 2, "cave prefix not copied intact")

	// the next sections keep their VA (after VirtualSize) and land page-aligned right after the trimmed raw bytes
	bb := bytes.Repeat([]byte{0xbb}, 0x1000)
	x, boot, err := addSection(x, "H7BOOT", int64(len(bb)), 5)
	if err != nil {
		t.Fatal(err)
	}
	copy(x[boot.raw:], bb)
	errIf(t, boot.va != 0x18000 || boot.raw != 0x5000 || boot.rs != 0x1000, "H7BOOT %+v", boot)
	kb := bytes.Repeat([]byte{0xcc}, 0x1000)
	x, kern, err := addSection(x, "H7KRNL", int64(len(kb)), 7)
	if err != nil {
		t.Fatal(err)
	}
	copy(x[kern.raw:], kb)
	errIf(t, kern.va != 0x19000 || kern.raw != 0x6000, "H7KRNL %+v", kern)
	errIf(t, x[info.raw] != 1 || x[info.raw+0x1fff] != 2 || !bytes.Equal(x[boot.raw:boot.raw+0x1000], bb) || !bytes.Equal(x[kern.raw:kern.raw+0x1000], kb),
		"a later section corrupted an earlier one's bytes")
	_, _, secs, err := xbeSections(x)
	if err != nil {
		t.Fatal(err)
	}
	errIf(t, len(secs) != 4 || secs[1].words[2] != 0x5000 || secs[1].words[4] != 0x2000 || secs[2].words[3] != 0x5000 || secs[3].words[3] != 0x6000,
		"section table round trip: %+v", secs)
}

func TestCaveBssOverlap(t *testing.T) {
	t.Parallel()
	const org, vs = int64(0x3B5000), int64(0x5000)
	cave := make([]byte, 0x3000)
	cave[0], cave[0x1fff] = 1, 2 // RawSize = 0x2000
	raw := caveRawSize(cave, vs)
	m := newFacts(nil, "", "", "  3B8000  3B8000  asm_bss_start\n").Map
	errIf(t, caveBssCheck("release", org, 0x3000, raw, m) != nil, "exact fit at asm_bss_start - org must pass")
	err := caveBssCheck("release", org, 0x3001, raw, m)
	errIf(t, err == nil || !strings.Contains(err.Error(), "asm_bss_start"), "occ end past asm_bss_start must fail even if trailing bss bytes are zero: %v", err)
	errIf(t, !strings.Contains((&caveOverflow{flavour: "dev", used: 2, room: 1}).Error(), "cave overflow"), "plain caveOverflow Error")
	errIf(t, caveBssCheck("release", org, 0x3001, raw, nasmMap{}) != nil, "missing asm_bss_start must pass")
	// non-page-aligned asm_bss_start: occ fits, but RawSize rounds up past asm_bss_start
	m2 := newFacts(nil, "", "", "  3B6800  3B6800  asm_bss_start\n").Map
	errIf(t, caveBssCheck("release", org, 0x1500, raw, m2) == nil, "RawSize exceeding asm_bss_start - org must fail")
}

// The C .bss is a separate NOLOAD section: occ.bin carries only the initialized prefix, but every bound
// (OCC_SIZE, caveBssCheck, cave usage) still uses the virtual size including .bss.
func TestOccNoloadBss(t *testing.T) {
	t.Parallel()
	script := occLinkScript(0x3d0000, 0x3c5300)
	for _, want := range []string{
		"*boot_sec.o(.text.boot_entry) *boot_sec.o(.text* .rodata* .data* .bss* COMMON)", // the boot object's .bss stays in .boot, claimed first
		". = 0x3c5300; .all : { *(.text*) *(.rodata*) *(.data*) }",
		".bss (NOLOAD) : { *(.bss*) *(COMMON) } _occ_bss_start = ADDR(.bss); _occ_bss_end = ADDR(.bss) + SIZEOF(.bss);",
	} {
		errIf(t, !strings.Contains(script, want), "link script missing %q:\n%s", want, script)
	}
	errIf(t, strings.Index(script, ".boot") > strings.Index(script, ".bss (NOLOAD)"), "boot claim must precede the cave .bss:\n%s", script)
	errIf(t, strings.Contains(occLinkScript(0, 0x3c5300), ".boot"), "no boot VA, no .boot section")

	// va 0x3c5300, occ.bin (initialized) 0x1000, .bss end 0x3e7000: the virtual size is 0x21d00, not 0x1000
	mem, err := occMemSize("003c5300 T pf_pre\n003e7000 B _occ_bss_end\n", 0x3c5300, 0x1000)
	errIf(t, err != nil || mem != 0x21d00, "occMemSize 0x%x %v", mem, err)
	// an empty .bss (end at the initialized end) and an initialized orphan past it both keep the blob size
	mem, err = occMemSize("003c6300 T _occ_bss_end\n", 0x3c5300, 0x1000)
	errIf(t, err != nil || mem != 0x1000, "empty .bss: 0x%x %v", mem, err)
	mem, err = occMemSize("003c6300 B _occ_bss_end\n", 0x3c5300, 0x1800)
	errIf(t, err != nil || mem != 0x1800, "orphan past .bss: 0x%x %v", mem, err)
	// no symbol (or a nonsense one) must fail, never fall back to the smaller file size
	_, err = occMemSize("003c5300 T pf_pre\n", 0x3c5300, 0x1000)
	errIf(t, err == nil, "missing _occ_bss_end accepted")
	_, err = occMemSize("003c0000 B _occ_bss_end\n", 0x3c5300, 0x1000)
	errIf(t, err == nil, "_occ_bss_end below the module VA accepted")

	// OCC_SIZE is the virtual size and the linker's .bss bounds are exported to NASM for entry zeroing
	inc := symsInc(0x10300, 0x3c5300, 0x21d00, "003c5300 T pf_pre\n003e6000 B _occ_bss_start\n003e7000 B _occ_bss_end\n")
	errIf(t, !strings.Contains(inc, "OCC_SIZE equ 0x21d00\n") || !strings.Contains(inc, "OCC__occ_bss_start equ 0x003e6000\n") || !strings.Contains(inc, "OCC__occ_bss_end equ 0x003e7000\n"), "syms.inc:\n%s", inc)

	// caveBssCheck catches the C .bss growing into asm_bss_start even though occ.bin and RawSize are small:
	// org 0x3b5000, asm_bss_start at org+0x3000, OCC_OFF 0x1000, occ.bin 0x800 (fits), virtual end 0x3001 (does not)
	const org = int64(0x3b5000)
	m := newFacts(nil, "", "", "  3B8000  3B8000  asm_bss_start\n").Map
	errIf(t, caveBssCheck("release", org, 0x1000+0x800, 0x2000, m) != nil, "initialized prefix alone fits")
	err = caveBssCheck("release", org, 0x1000+0x2001, 0x2000, m)
	errIf(t, err == nil || !strings.Contains(err.Error(), "asm_bss_start"), "virtual .bss end past asm_bss_start must fail: %v", err)
	errIf(t, caveBssCheck("release", org, 0x1000+0x2000, 0x2000, m) != nil, "virtual end exactly at asm_bss_start must pass")
}

func TestManifestAndInstall(t *testing.T) {
	t.Parallel()
	r := loadReal(t)
	sp, err := resolve(&buildArgs{detCtr: true}, r, "/x", "dev", "t1cdev")
	fatalIf(t, err != nil, "%v", err)
	errIf(t, sp.bootVA() == 0 || (&spec{r: r}).bootVA() != r.Image.Org, "bootVA")
	got := prettyJSON(sp.manifest(&buildArgs{}, &gitState{}, false, &toolVersions{nasm: "n", gcc: "g", ld: "l"}, "b", "o", "out.xbe", &artifacts{}))
	errIf(t, !strings.Contains(got, "\"commit\": null") || !strings.Contains(got, "\"flavour\": \"dev\""), "manifest: %s", got)
	errIf(t, strings.Contains(got, "\"dbg\":"), "baseline manifest must omit dbg: %s", got)
	spDbg, err := resolve(&buildArgs{dbg: "flight,nv2a"}, r, "/x", "dev", "t1dev")
	fatalIf(t, err != nil, "%v", err)
	gotDbg := prettyJSON(spDbg.manifest(&buildArgs{}, &gitState{}, false, &toolVersions{nasm: "n", gcc: "g", ld: "l"}, "b", "o", "out.xbe", &artifacts{}))
	errIf(t, !strings.Contains(gotDbg, "\"dbg\": \"H7_DBG_FLIGHT,H7_DBG_NV2A\""), "dbg manifest: %s", gotDbg)

	d := t.TempDir()
	f1, f2 := filepath.Join(d, "a"), filepath.Join(d, "b")
	os.WriteFile(f2, []byte("old"), 0o644)
	errIf(t, install([][]byte{[]byte("new"), nil}, []string{f1, f2}) != nil, "install")
	b, _ := os.ReadFile(f1)
	_, err = os.Stat(f2)
	errIf(t, string(b) != "new" || !os.IsNotExist(err), "install result: %q %v", b, err)
}

func TestCachePutGetPrune(t *testing.T) {
	t.Setenv("H7_CACHE", t.TempDir())
	c := openCache()
	a := &artifacts{Xbe: []byte("x"), Map: []byte("m"), Syms: []byte("s"), Nm: nil, CaveUsed: 5, AsmUsed: 6, OccSize: 7, ImageEnd: 8, CaveRS: 9, VA: 10, Raw: 11}
	keys := make([]string, cacheKeep+2)
	for i := range keys {
		keys[i] = "k" + strconv.Itoa(i)
		c.put(keys[i], a)
		past := time.Now().Add(-time.Duration(len(keys)-i) * time.Minute)
		os.Chtimes(filepath.Join(c.dir, keys[i]), past, past)
	}
	c.prune()
	errIf(t, c.get(keys[0]) != nil || c.get(keys[1]) != nil, "the two oldest entries survived (keep %d)", cacheKeep)
	g := c.get(keys[2])
	errIf(t, g == nil || string(g.Xbe) != "x" || g.Nm != nil || g.CaveUsed != 5 || g.AsmUsed != 6 || g.OccSize != 7 || g.ImageEnd != 8 || g.CaveRS != 9 || g.VA != 10 || g.Raw != 11, "round trip: %+v", g)
	errIf(t, c.get(keys[len(keys)-1]) == nil, "the newest entry is kept")
	t.Setenv("H7_CACHE", "off")
	errIf(t, openCache() != nil, "H7_CACHE=off still opens a cache")
}

// A damaged entry is a miss: a changed output, a changed size, an unparsable or incomplete facts file.
func TestCacheDamagedEntryIsAMiss(t *testing.T) {
	t.Setenv("H7_CACHE", t.TempDir())
	c := openCache()
	a := &artifacts{Xbe: []byte("xbe"), Map: []byte("map"), Syms: []byte("syms"), Nm: []byte("nm"), CaveUsed: 5, AsmUsed: 6, OccSize: 7, ImageEnd: 8, CaveRS: 9, VA: 10, Raw: 11}
	c.put("k", a)
	fatalIf(t, c.get("k") == nil, "fresh entry misses")
	d := filepath.Join(c.dir, "k")
	for name, damage := range map[string]func(){
		"flipped byte": func() { os.WriteFile(filepath.Join(d, "xbe"), []byte("xbf"), 0o644) },
		"truncated":    func() { os.WriteFile(filepath.Join(d, "map"), []byte("ma"), 0o644) },
		"missing file": func() { os.Remove(filepath.Join(d, "syms")) },
		"bad number": func() {
			f, _ := os.ReadFile(filepath.Join(d, "facts"))
			os.WriteFile(filepath.Join(d, "facts"), []byte(strings.Replace(string(f), "caveused 5", "caveused five", 1)), 0o644)
		},
		"no facts": func() { os.WriteFile(filepath.Join(d, "facts"), nil, 0o644) },
	} {
		os.RemoveAll(d)
		c.put("k", a)
		damage()
		errIf(t, c.get("k") != nil, "%s: a damaged entry hit", name)
	}
	if es, _ := os.ReadDir(c.dir); len(es) != 1 {
		t.Errorf("put left temp directories behind: %v", es)
	}
}

// --recipe DIR must not hit the entry of another recipe: the sha of the loaded files is in the key.
func TestRecipeSHAFollowsContent(t *testing.T) {
	t.Parallel()
	r1 := loadReal(t)
	dir := t.TempDir()
	for _, n := range []string{"flavours", "image", "cflags", "sources", "variants", "memory"} {
		b, _ := os.ReadFile(filepath.Join(recipeDir(t), n+".tsv"))
		os.WriteFile(filepath.Join(dir, n+".tsv"), b, 0o644)
	}
	r2, err := LoadRecipe(dir)
	fatalIf(t, err != nil || r2.SHA != r1.SHA || len(r1.SHA) != 64, "same files, same sha: %v %q %q", err, r1.SHA, r2.SHA)
	b, _ := os.ReadFile(filepath.Join(dir, "memory.tsv"))
	os.WriteFile(filepath.Join(dir, "memory.tsv"), append(b, []byte("# a comment\n")...), 0o644)
	r3, err := LoadRecipe(dir)
	errIf(t, err != nil || r3.SHA == r1.SHA, "a changed recipe file keeps the sha: %v", err)
	mk := func(r *Recipe) string {
		sp, err := resolve(&buildArgs{}, r, "/x", "", "t1")
		if err != nil {
			t.Fatal(err)
		}
		return sp.cacheKey("tree", "stock", &toolVersions{})
	}
	errIf(t, mk(r1) == mk(r3), "the cache key ignores the recipe")
}

// The refusals that happen before any tool runs, on a fixture repository.
func TestBuildRefusals(t *testing.T) {
	dir := t.TempDir()
	for _, n := range []string{"flavours", "image", "cflags", "sources", "variants", "memory"} {
		b, _ := os.ReadFile(filepath.Join(recipeDir(t), n+".tsv"))
		write(t, dir, "src/recipe/"+n+".tsv", string(b))
	}
	write(t, dir, "src/halo720.asm", "; asm\n")
	git(t, dir, okEmail, "init", "-q")
	git(t, dir, okEmail, "add", "-A")
	git(t, dir, okEmail, "commit", "-q", "-m", "x")
	t.Setenv("H7_CACHE", "off")
	run := func(args ...string) (int, string) {
		var o, e bytes.Buffer
		c := realMain(append([]string{"build", "--root", dir}, args...), &o, &e)
		return c, o.String() + e.String()
	}
	if c, out := run("t1", "--owner-test"); c != ExitRefused || !strings.Contains(out, "never release") {
		t.Errorf("owner-test on release: %d %s", c, out)
	}
	if c, out := run(); c != ExitRefused || !strings.Contains(out, "a tag is required") {
		t.Errorf("no tag: %d %s", c, out)
	}
	if c, out := run("t1", "--flavour", "ptagent"); c != ExitRefused || !strings.Contains(out, "unknown flavour") {
		t.Errorf("an old flavour: %d %s", c, out)
	}
	if c, out := run("t1", "--all", "--flavour", "dev"); c != ExitRefused {
		t.Errorf("--all with --flavour: %d %s", c, out)
	}
	write(t, dir, "src/halo720.asm", "; changed\n")
	if c, out := run("t1"); c != ExitRefused || !strings.Contains(out, "working tree is dirty") || !strings.Contains(out, "src/halo720.asm") {
		t.Errorf("a dirty tree: %d %s", c, out)
	}
	git(t, dir, okEmail, "commit", "-q", "-am", "y")
	write(t, dir, "src/new.c", "int x;\n") // untracked under src/: a warning, not a refusal
	out := filepath.Join(dir, "o", "t1.xbe")
	write(t, dir, "o/t1.map", "")
	if c, msg := run("t1", "--out", out); c != ExitRefused || !strings.Contains(msg, "refusing to overwrite") {
		t.Errorf("an existing output: %d %s", c, msg)
	}
}

func TestCaveAndBuildAreRegistered(t *testing.T) {
	t.Parallel()
	for _, n := range []string{"build", "cave", "info"} {
		errIf(t, registry[n] == nil, "command %s is not registered", n)
	}
	var o, e bytes.Buffer
	if realMain([]string{"cave", "--root", ".", "--recipe", recipeDir(t), "ptagent"}, &o, &e) != ExitRefused {
		t.Errorf("h7 cave accepted an old flavour: %s", e.String())
	}
}

// --all and h7 cave skip the flavours a variant excludes with a WARN on stderr, and refuse (exit 2) when nothing is left.
func TestAllAndCaveSkipLikeEachOther(t *testing.T) {
	t.Setenv("H7_CACHE", "off")
	rd := recipeDir(t)
	var o, e bytes.Buffer
	// only release is named and owner-test needs playtest: nothing to check
	if c := realMain([]string{"cave", "--root", ".", "--recipe", rd, "release", "--owner-test"}, &o, &e); c != ExitRefused ||
		!strings.Contains(e.String(), "WARN: release: skipped") || !strings.Contains(e.String(), "nothing to check") {
		t.Errorf("cave: %d %s", c, e.String())
	}
	o.Reset()
	e.Reset()
	if c := realMain([]string{"cave", "--root", ".", "--recipe", rd, "dev", "--dbg-stats"}, &o, &e); c != ExitRefused || !strings.Contains(e.String(), "WARN: dev: skipped") {
		t.Errorf("cave dbg-stats on dev: %d %s", c, e.String())
	}
	r := loadReal(t)
	sp, err := resolve(&buildArgs{}, r, "/x", "dev", "t1dev")
	errIf(t, err != nil || sp.caveRS() != sp.cave, "caveRS %v %v", err, sp)
	sp.cave = 0x1800
	if sp.caveRS() != 0x2000 {
		t.Errorf("a cave of 0x1800 is a 0x2000 section: 0x%x", sp.caveRS())
	}
}

// #833: the build-time byte patches of image.tsv: parsed, applied to a synthetic XBE via xbeSections,
// and refused on stock mismatch, duplicate, header, BSS-tail, .cave, kernel-thunk, or missing-symbol errors.
func TestBytePatches(t *testing.T) {
	t.Parallel()
	mkXBE := func(size int) []byte {
		d := make([]byte, size)
		put := func(o int, v uint32) { binary.LittleEndian.PutUint32(d[o:], v) }
		const base = uint32(0x10000)
		type sec struct {
			name            string
			va, vs, raw, rs uint32
		}
		secs := []sec{
			{".text", 0x11000, 0x15F000, 0x1000, 0x15F000},
			{".d3d", 0x170000, 0x20000, 0x160000, 0x18000},  // BSS tail at [0x188000, 0x190000)
			{".kthunk", 0x1D6000, 0x1000, 0x178000, 0x1000}, // spans xbeOrigThunkVA (0x1D6620)
			{".cave", 0x3B5000, 0x10000, 0x179000, 0x10000},
		}
		put(0x104, base)
		put(0x108, 0x400)
		put(0x11C, uint32(len(secs)))
		put(0x120, base+0x200)
		nameOff := 0x380
		for i, s := range secs {
			o := 0x200 + i*xbeSecSize
			put(o+0x00, 7)
			put(o+0x04, s.va)
			put(o+0x08, s.vs)
			put(o+0x0C, s.raw)
			put(o+0x10, s.rs)
			put(o+0x14, base+uint32(nameOff))
			copy(d[nameOff:], s.name)
			nameOff += len(s.name) + 1
		}
		return d
	}
	p, err := parsePatch("0x2DB8A:75,08:90,90", "patch")
	fatalIf(t, err != nil || p.VA != 0x2DB8A || !bytes.Equal(p.Stock, []byte{0x75, 0x08}) || !bytes.Equal(p.New, []byte{0x90, 0x90}), "parse: %+v %v", p, err)
	for _, bad := range []string{"0x1:75", "0x1:75:90,90", "zz:75:90", "0x1:7g:90"} {
		if _, err := parsePatch(bad, "patch"); err == nil {
			t.Errorf("%q parsed", bad)
		}
	}
	d3dPatch := BytePatch{VA: 0x170100, Stock: []byte{0x75, 0x08}, New: []byte{0x90, 0x90}}
	im := &Image{Patches: []BytePatch{p, {VA: 0x12000, Stock: []byte{0x75}, New: []byte{0xEB}}, d3dPatch}}
	x := mkXBE(0x189000)
	x[0x1000+0x2DB8A-0x11000], x[0x1000+0x2DB8A-0x11000+1] = 0x75, 0x08
	x[0x1000+0x12000-0x11000] = 0x75
	x[0x160100], x[0x160101] = 0x75, 0x08
	if err := applyBytePatches(x, im); err != nil {
		t.Fatal(err)
	}
	at := 0x1000 + 0x2DB8A - 0x11000
	if !bytes.Equal(x[at:at+2], []byte{0x90, 0x90}) || x[0x2000] != 0xEB || !bytes.Equal(x[0x160100:0x160102], []byte{0x90, 0x90}) {
		t.Errorf("not applied: % x %x % x", x[at:at+2], x[0x2000], x[0x160100:0x160102])
	}
	y := mkXBE(0x189000) // stock bytes absent: refused, and nothing written
	y[0x2000] = 0x75
	if err := applyBytePatches(y, im); err == nil || y[0x2000] != 0x75 {
		t.Errorf("a stock mismatch was not refused cleanly: %v", err)
	}
	if err := applyBytePatches(make([]byte, 0x100), im); err == nil {
		t.Error("an address past the image was accepted")
	}
	// #847: a rel32 row parses to the stock operand (orig_target - (va + 4)) and applies as sym - (va + 4);
	// duplicate, header, BSS-tail, .cave, kernel-thunk, missing-symbol, no-map and wrong-stock rows are refused with nothing written.
	r, err := parsePatch("0x12001:0x13000:hook", "rel32")
	fatalIf(t, err != nil || !bytes.Equal(r.Stock, []byte{0xFB, 0x0F, 0, 0}), "rel32 parse: %+v %v", r, err)
	for _, bad := range []string{"0x1:zz:hook", "0x1:0x2:"} {
		if _, err := parsePatch(bad, "rel32"); err == nil {
			t.Errorf("rel32 %q parsed", bad)
		}
	}
	m := nasmMap{Labels: []fSym{{Name: "hook", VA: 0x3B5000}}}
	z := mkXBE(0x189000)
	copy(z[0x2001:], r.Stock)
	rim := &Image{Patches: []BytePatch{r}}
	if err := applyBytePatches(z, rim, m); err != nil || !bytes.Equal(z[0x2001:0x2005], []byte{0xFB, 0x2F, 0x3A, 0}) {
		t.Errorf("rel32 apply: %v % x", err, z[0x2001:0x2005])
	}
	for name, ps := range map[string][]BytePatch{
		"duplicate":      {r, r},
		"in header":      {{VA: 0x10100, Stock: le32(0), Sym: "hook"}},
		"bss tail":       {{VA: 0x188000, Stock: le32(0), Sym: "hook"}},
		"straddles bss":  {{VA: 0x187FFE, Stock: le32(0), Sym: "hook"}},
		"in .cave":       {{VA: 0x3B5010, Stock: le32(0), Sym: "hook"}},
		"kernel thunk":   {{VA: int64(xbeOrigThunkVA), Stock: le32(0), Sym: "hook"}},
		"missing symbol": {{VA: 0x12001, Stock: r.Stock, Sym: "nope"}},
		"wrong stock":    {{VA: 0x12001, Stock: le32(1), Sym: "hook"}},
	} {
		w := mkXBE(0x189000)
		copy(w[0x2001:], r.Stock)
		if err := applyBytePatches(w, &Image{Patches: ps}, m); err == nil || !bytes.Equal(w[0x2001:0x2005], r.Stock) {
			t.Errorf("rel32 %s: %v % x", name, err, w[0x2001:0x2005])
		}
	}
	if err := applyBytePatches(z, rim); err == nil {
		t.Error("rel32 without a map was accepted")
	}
}

func TestExtendKernelThunks(t *testing.T) {
	t.Parallel()
	// Build a minimal XBE whose .text spans xbeOrigThunkVA (0x1D6620) with 134 ordinals, then add .cave.
	d := make([]byte, 0x2000)
	put := func(b []byte, o int, v uint32) { binary.LittleEndian.PutUint32(b[o:], v) }
	const base = uint32(0x10000)
	put(d, 0x104, base)
	put(d, 0x108, 0x400)
	put(d, 0x10C, 0x1E0000)
	put(d, 0x11C, 1)
	put(d, 0x120, base+0x200)
	put(d, 0x128, xbeOrigEntryVA^xbeEntryKey)
	put(d, 0x14C, base+0x2c0)
	put(d, 0x158, xbeOrigThunkVA^xbeThunkKey)
	for i, v := range []uint32{6, xbeOrigThunkVA - 0x20, 0x1000, 0x1000, 0x1000, base + 0x260, 1, base + 0x238, base + 0x23a} {
		put(d, 0x200+4*i, v)
	}
	copy(d[0x260:], ".text\x00")
	copy(d[0x2c0:], "debug\x00")
	for i := 0; i < xbeOrigThunkCnt; i++ {
		put(d, 0x1020+i*4, 0x80000001+uint32(i))
	}
	x, cave, err := addSection(d, ".cave", 0x1000, 7)
	fatalIf(t, err != nil, "%v", err)
	m := nasmMap{
		Labels: []fSym{{Name: "h7_xbe_entry", VA: cave.va + 0x10}},
		Equ:    map[string]int64{"OCC_h7_kthunk": cave.va + 0x100},
	}
	fatalIf(t, extendKernelThunks(x, cave, m) != nil, "extendKernelThunks failed")
	u := func(o int64) uint32 { v, _ := u32At(x, o); return v }
	errIf(t, u(0x128)^xbeEntryKey != uint32(cave.va+0x10), "EntryPoint 0x%x", u(0x128)^xbeEntryKey)
	errIf(t, u(0x158)^xbeThunkKey != uint32(cave.va+0x100), "KernelImageThunkAddress 0x%x", u(0x158)^xbeThunkKey)
	off := cave.raw + 0x100
	errIf(t, u(off) != 0x80000001 || u(off+int64(xbeOrigThunkCnt*4)) != (0x80000000|extraKernelOrdinals[0]) ||
		u(off+int64((xbeOrigThunkCnt+len(extraKernelOrdinals))*4)) != 0, "thunk slots mismatch")

	// Error cases: missing symbols, mismatched header fields, out-of-cave addresses.
	errIf(t, extendKernelThunks(x, cave, nasmMap{}) == nil, "missing h7_xbe_entry")
	errIf(t, extendKernelThunks(x, cave, nasmMap{Labels: m.Labels}) == nil, "missing OCC_h7_kthunk")
	bad := bytes.Clone(x)
	put(bad, 0x128, 0)
	errIf(t, extendKernelThunks(bad, cave, m) == nil, "bad EntryPoint")
	bad = bytes.Clone(x)
	put(bad, 0x158, 0)
	errIf(t, extendKernelThunks(bad, cave, m) == nil, "bad KernelImageThunkAddress")
	errIf(t, extendKernelThunks(d, cave, nasmMap{Labels: m.Labels, Equ: map[string]int64{"OCC_h7_kthunk": cave.va + 0xF00}}) == nil, "kthunk overflow")
}
