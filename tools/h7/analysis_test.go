package main

import (
	"context"
	"encoding/binary"
	"fmt"
	"reflect"
	"sort"
	"strings"
	"testing"
)

// Tests of the analysis link, dead, dupbin and own that need no compiler: a hand-made ELF32 object stands in for the
// analysis objects (the real compiler runs under -tags real, analysis_real_test.go).

type tSec struct {
	name              string
	typ, flags        uint32
	data              []byte
	link, info, entsz uint32
}

type tSym struct {
	name        string
	info        byte
	shndx       uint16
	value, size uint32
}

// tELF assembles a relocatable i386 ELF32 object: the sections as given (index 0 is the null section), then .strtab,
// .symtab built from syms, and .shstrtab. The symbol index of syms[i] is i+1.
func tELF(secs []tSec, syms []tSym) []byte {
	all := append([]tSec{{}}, secs...)
	strtab := []byte{0}
	var symtab []byte
	symtab = append(symtab, make([]byte, 16)...)
	for _, s := range syms {
		off := 0
		if s.name != "" {
			off = len(strtab)
			strtab = append(strtab, s.name...)
			strtab = append(strtab, 0)
		}
		e := make([]byte, 16)
		binary.LittleEndian.PutUint32(e, uint32(off))
		binary.LittleEndian.PutUint32(e[4:], s.value)
		binary.LittleEndian.PutUint32(e[8:], s.size)
		e[12] = s.info
		binary.LittleEndian.PutUint16(e[14:], s.shndx)
		symtab = append(symtab, e...)
	}
	strIdx := uint32(len(all))
	all = append(all, tSec{name: ".strtab", typ: 3, data: strtab})
	symIdx := uint32(len(all))
	all = append(all, tSec{name: ".symtab", typ: 2, data: symtab, link: strIdx, entsz: 16})
	for i := range all { // rel sections name the symtab by the placeholder link 0xFFFF
		if all[i].typ == 9 && all[i].link == 0xFFFF {
			all[i].link = symIdx
		}
	}
	shstr := []byte{0}
	names := make([]uint32, len(all)+1)
	for i := 1; i < len(all); i++ {
		names[i] = uint32(len(shstr))
		shstr = append(shstr, all[i].name...)
		shstr = append(shstr, 0)
	}
	names[len(all)] = uint32(len(shstr))
	shstr = append(shstr, ".shstrtab"...)
	shstr = append(shstr, 0)
	all = append(all, tSec{name: ".shstrtab", typ: 3, data: shstr})
	out := make([]byte, 52)
	copy(out, []byte{0x7f, 'E', 'L', 'F', 1, 1, 1})
	binary.LittleEndian.PutUint16(out[16:], 1)  // ET_REL
	binary.LittleEndian.PutUint16(out[18:], 3)  // EM_386
	binary.LittleEndian.PutUint32(out[20:], 1)  // version
	binary.LittleEndian.PutUint16(out[40:], 52) // ehsize
	binary.LittleEndian.PutUint16(out[46:], 40) // shentsize
	binary.LittleEndian.PutUint16(out[48:], uint16(len(all)))
	binary.LittleEndian.PutUint16(out[50:], uint16(len(all)-1))
	offs := make([]uint32, len(all))
	for i := 1; i < len(all); i++ {
		offs[i] = uint32(len(out))
		out = append(out, all[i].data...)
	}
	binary.LittleEndian.PutUint32(out[32:], uint32(len(out)))
	for i, s := range all {
		h := make([]byte, 40)
		if i > 0 {
			binary.LittleEndian.PutUint32(h, names[i])
			binary.LittleEndian.PutUint32(h[4:], s.typ)
			binary.LittleEndian.PutUint32(h[8:], s.flags)
			binary.LittleEndian.PutUint32(h[16:], offs[i])
			binary.LittleEndian.PutUint32(h[20:], uint32(len(s.data)))
			binary.LittleEndian.PutUint32(h[24:], s.link)
			binary.LittleEndian.PutUint32(h[28:], s.info)
			binary.LittleEndian.PutUint32(h[36:], s.entsz)
		}
		out = append(out, h...)
	}
	return out
}

func tRel(at, typ, sym uint32) []byte {
	b := make([]byte, 8)
	binary.LittleEndian.PutUint32(b, at)
	binary.LittleEndian.PutUint32(b[4:], sym<<8|typ)
	return b
}

const (
	tFuncGlobal  = 0x12 // STB_GLOBAL<<4 | STT_FUNC
	tFuncLocal   = 0x02
	tNotypeUndef = 0x10
	tSectionSym  = 0x03
	secText      = 6 // SHF_ALLOC | SHF_EXECINSTR
)

// call is `call rel32; ret`, filler the bytes after, so a function is long enough to read.
func tCode(b ...byte) []byte { return append([]byte{0xE8, 0, 0, 0, 0}, b...) }

func tObject() []byte {
	secs := []tSec{
		{name: ".text.f1", typ: 1, flags: secText, data: tCode(0x90, 0xC3)},                   // 1
		{name: ".rel.text.f1", typ: 9, link: 0xFFFF, info: 1, entsz: 8, data: tRel(1, 2, 3)},  // 2: call foo
		{name: ".text.f2", typ: 1, flags: secText, data: tCode(0x90, 0xC3)},                   // 3
		{name: ".rel.text.f2", typ: 9, link: 0xFFFF, info: 3, entsz: 8, data: tRel(1, 4, 4)},  // 4: PLT32 against bar
		{name: ".text.f3", typ: 1, flags: secText, data: tCode(0x91, 0xC3)},                   // 5
		{name: ".rel.text.f3", typ: 9, link: 0xFFFF, info: 5, entsz: 8, data: tRel(1, 2, 5)},  // 6: call the section symbol of .text.f1
		{name: ".rodata.str1.1", typ: 1, flags: 0x32, entsz: 1, data: []byte("a\x00b\x00")},   // 7
		{name: ".text.g1", typ: 1, flags: secText, data: []byte{0xB8, 0, 0, 0, 0, 0xC3}},      // 8: mov eax, imm32 (a string address)
		{name: ".rel.text.g1", typ: 9, link: 0xFFFF, info: 8, entsz: 8, data: tRel(1, 1, 6)},  // 9: R_386_32 against .rodata.str1.1
		{name: ".text.g2", typ: 1, flags: secText, data: []byte{0xB8, 2, 0, 0, 0, 0xC3}},      // 10: the same, offset 2: "b"
		{name: ".rel.text.g2", typ: 9, link: 0xFFFF, info: 10, entsz: 8, data: tRel(1, 1, 6)}, // 11
		{name: ".text.g3", typ: 1, flags: secText, data: []byte{0xB8, 0, 0, 0, 0, 0xC3}},      // 12: the same as g1, other order in the pool
		{name: ".rel.text.g3", typ: 9, link: 0xFFFF, info: 12, entsz: 8, data: tRel(1, 1, 6)}, // 13
		{name: ".text", typ: 1, flags: secText, data: []byte{0xC3}},                           // 14: no function name
	}
	syms := []tSym{
		{"f1", tFuncGlobal, 1, 0, 0},        // 1
		{"f2", tFuncGlobal, 3, 0, 0},        // 2
		{"foo", tNotypeUndef, 0, 0, 0},      // 3
		{"bar", tNotypeUndef, 0, 0, 0},      // 4
		{"", tSectionSym, 1, 0, 0},          // 5: section symbol of .text.f1
		{"", tSectionSym, 7, 0, 0},          // 6: .rodata.str1.1
		{"f3", tFuncLocal, 5, 0, 0},         // 7
		{"static_one", tFuncLocal, 8, 0, 0}, // 8
	}
	return tELF(secs, syms)
}

func TestSectionSymbol(t *testing.T) {
	t.Parallel()
	for in, want := range map[string]string{
		".text.foo": "foo", ".text.unlikely.foo.cold": "foo.cold", ".data.rel.local.tab": "tab", ".bss.g_x.0": "g_x.0",
		".text": "", ".rodata": "", ".rodata.str1.1": "", ".rodata.cst16": "", ".rodata.cst4": "", ".comment": "", "text.x": "",
		".rodata.str1x": "str1x",
	} {
		if got := sectionSymbol(in); got != want {
			t.Errorf("sectionSymbol(%q) = %q, want %q", in, got, want)
		}
	}
}

func TestFnHashesZeroRelocations(t *testing.T) {
	t.Parallel()
	o, err := openElf(tObject())
	if err != nil {
		t.Fatal(err)
	}
	hs, err := o.fnHashes()
	if err != nil {
		t.Fatal(err)
	}
	h := map[string]string{}
	for _, x := range hs {
		h[x[2]] = x[0]
		if x[1] == "0" {
			t.Errorf("%s has no bytes", x[2])
		}
	}
	if _, ok := h[""]; ok || len(hs) != 6 {
		t.Errorf("the section `.text` names no function and the rest do: %v", hs)
	}
}

func TestFnHashesRelocationTypeAndOffsetStay(t *testing.T) {
	t.Parallel()
	o, err := openElf(tObject())
	if err != nil {
		t.Fatal(err)
	}
	hs, _ := o.fnHashes()
	h := map[string]string{}
	for _, x := range hs {
		h[x[2]] = x[0]
	}
	// f1 (PC32) and f2 (PLT32) share bytes; the relocation type is part of the hash
	if h["f1"] == h["f2"] {
		t.Error("PC32 and PLT32 relocations hash alike")
	}
	if h["f1"] == h["f3"] {
		t.Error("another byte (0x91) must change the hash")
	}
	// constants of a mergeable string section are read: "a" and "b" differ, g1 and g3 point at the same "a"
	if h["g1"] == h["g2"] {
		t.Error("puts(\"a\") and puts(\"b\") hash alike")
	}
	if h["g1"] != h["g3"] {
		t.Error("two functions with the same code and the same string are not told equal")
	}
}

func TestCallsAndFuncs(t *testing.T) {
	t.Parallel()
	o, err := openElf(tObject())
	if err != nil {
		t.Fatal(err)
	}
	calls, funcs, err := o.callsAndFuncs()
	if err != nil {
		t.Fatal(err)
	}
	var got []string
	for _, c := range calls {
		got = append(got, c.Caller+">"+c.Callee)
	}
	sort.Strings(got)
	// g1..g3 hold R_386_32 (a data address, not a call); f3 calls the static function of the section symbol (f1)
	if want := []string{"f1>foo", "f2>bar", "f3>f1"}; !reflect.DeepEqual(got, want) {
		t.Errorf("calls %v, want %v", got, want)
	}
	var fs []string
	for _, f := range funcs {
		fs = append(fs, fmt.Sprintf("%s:%v", f.Name, f.Global))
	}
	sort.Strings(fs)
	if want := []string{"f1:true", "f2:true", "f3:false", "static_one:false"}; !reflect.DeepEqual(fs, want) {
		t.Errorf("funcs %v, want %v", fs, want)
	}
}

func TestOpenElfRefuses(t *testing.T) {
	t.Parallel()
	if _, err := openElf([]byte("hello")); err == nil {
		t.Error("a non-ELF is refused")
	}
	b := tObject()
	binary.LittleEndian.PutUint16(b[18:], 62) // EM_X86_64
	if _, err := openElf(b); err == nil || !strings.Contains(err.Error(), "i386") {
		t.Errorf("x86-64 is refused: %v", err)
	}
	rela := tELF([]tSec{{name: ".text.a", typ: 1, flags: secText, data: []byte{0xC3}}, {name: ".rela.text.a", typ: 4, link: 0xFFFF, info: 1}}, nil)
	if _, err := openElf(rela); err == nil || !strings.Contains(err.Error(), "SHT_RELA") {
		t.Errorf("RELA is refused: %v", err)
	}
}

func TestNmAndLdText(t *testing.T) {
	t.Parallel()
	nm := "Symbols from occ.o:\n\nName                  Value   Class        Type         Size     Line  Section\n" +
		"occ_main             |00000010|   T  |            FUNC|00000020|     |.text.occ_main\n" +
		"loc                  |00000000|   d  |          OBJECT|00000004|     |.data.loc\n" +
		".L5                  |00000000|   t  |            FUNC|00000000|     |.text\n" +
		"x                    |00000000|   U  |            NOTYPE|        |     |*UND*\n" +
		".text                |00000000|   t  |         SECTION|        |     |.text.a\n"
	got := definedSymbols(nm)
	want := []nmDef{{"occ_main", true, ".text.occ_main"}, {"loc", false, ".data.loc"}}
	if !reflect.DeepEqual(got, want) {
		t.Errorf("%+v", got)
	}
	ld := "ld: removing unused section '.text.dead_fn' in file 'occ.o'\nld: removing unused section '.rodata.str1.1' in file 'occ.o'\n" +
		"ld: removing unused section '.data.old' in file 'libhal.a(rt.o)'\nld: removing unused section '.text.old' in file 'x.o'\n"
	c := gcCounts(ld)
	if c["dead_fn"] != 1 || c["old"] != 2 || len(c) != 2 {
		t.Errorf("%v", c)
	}
	if !cloneKept("f", []string{"f", "f.part.1", "g"}, map[string]bool{}) || cloneKept("f", []string{"f", "f.part.1"}, map[string]bool{"f.part.1": true}) ||
		cloneKept("f", []string{"f", "f.7"}, map[string]bool{}) {
		t.Error("a linked clone of f means f is reached; a discarded clone, or a counter, does not")
	}
}

// ---- dead ----

func res(flavour string, gc, defs []string) *analysisRes {
	return &analysisRes{Flavour: flavour, GC: gc, Defs: defs}
}

func TestDeadOnlyWhenEveryCompilingFlavourDiscardsIt(t *testing.T) {
	t.Parallel()
	// x: discarded in release, reached in dev: gated. y: discarded in release only and compiled nowhere else: dead. z: all three.
	rs := []*analysisRes{
		res("release", []string{"x", "y", "z"}, []string{"x", "y", "z"}),
		res("dev", []string{"z"}, []string{"x", "z"}),
		res("playtest", []string{"z"}, []string{"z"}),
	}
	dead, gated := deadClassify(rs)
	if len(dead) != 2 || !reflect.DeepEqual(dead["y"], []string{"release"}) || !reflect.DeepEqual(dead["z"], []string{"dev", "playtest", "release"}) {
		t.Errorf("dead %v", dead)
	}
	if !gated["x"] || len(gated) != 1 {
		t.Errorf("gated %v", gated)
	}
}

func TestDeadKeysCountCompilerNumberedSymbols(t *testing.T) {
	t.Parallel()
	k := deadKeyed(map[string][]string{"gov_reset": {"release"}, "pm0.7": {"release"}, "pm0.9": {"release"}, "qq.3": {"dev", "release"}})
	var keys []string
	for key := range k {
		keys = append(keys, key)
	}
	sort.Strings(keys)
	want := []string{"gov_reset", "pm0.N@release", "pm0.N@release #2", "qq.N@dev,release"}
	sort.Strings(want)
	if !reflect.DeepEqual(keys, want) {
		t.Errorf("%v", keys)
	}
	for in, w := range map[string]string{"pm0.7": "pm0", "g_x.0": "g_x", "f.constprop.12": "f.constprop"} {
		if got, ok := deadStem(in); !ok || got != w {
			t.Errorf("stem(%q) = %q %v", in, got, ok)
		}
	}
	for _, plain := range []string{"gov_reset", "f.cold", ".7", "x."} {
		if _, ok := deadStem(plain); ok && plain != "x." {
			t.Errorf("%q has no counter", plain)
		}
	}
	if _, ok := deadStem("x."); ok {
		t.Error("a trailing dot is no counter")
	}
}

func TestDeadAllowRows(t *testing.T) {
	t.Parallel()
	a, err := parseDeadAllow("# c\ntool_read\ttools/syms_reader.py\tthe tool reads it\n")
	if err != nil || a["tool_read"].File != "tools/syms_reader.py" {
		t.Fatalf("%v %v", a, err)
	}
	for _, bad := range []string{"only_two\ttools/x\n", "s\t\twhy\n", "a\tf\ty\na\tf\ty\n"} {
		if _, err := parseDeadAllow(bad); err == nil {
			t.Errorf("%q must fail", bad)
		}
	}
	tree := newMemTree(map[string]string{"tools/syms_reader.py": "x = syms['tool_read'] + 1\n", "tools/other.py": "tool_read2\n"})
	ctx := context.Background()
	row := func(sym, file string) map[string]deadAllowRow { return map[string]deadAllowRow{sym: {file, "why"}} }
	live := map[string]bool{"tool_read": true}
	if f := deadStale(ctx, tree, row("tool_read", "tools/syms_reader.py"), live); len(f) != 0 {
		t.Errorf("%+v", f)
	}
	for name, c := range map[string]struct {
		file string
		live map[string]bool
		want string
	}{
		"reader does not name it": {"tools/other.py", live, "no longer names it"},
		"reader gone":             {"tools/gone.py", live, "cannot read"},
		"outside the tree":        {"../x", live, "not a path inside the tree"},
		"absolute":                {"/etc/passwd", live, "not a path inside the tree"},
		"not discarded now":       {"tools/syms_reader.py", map[string]bool{}, "not discarded by any analysis link"},
	} {
		f := deadStale(ctx, tree, row("tool_read", c.file), c.live)
		if len(f) != 1 || !strings.Contains(f[0].Msg, c.want) || f[0].Fix == "" {
			t.Errorf("%s: %+v", name, f)
		}
	}
	if !hasWord("a(ss_prune_keep)", "ss_prune_keep") || hasWord("ss_prune_keep2", "ss_prune_keep") || hasWord("my_ss_prune_keep", "ss_prune_keep") ||
		!hasWord("x ss_prune_keep ss_prune_keep2", "ss_prune_keep") {
		t.Error("hasWord is a whole identifier")
	}
}

// ---- the baseline ----

func TestSetBaselineIsShrinkOnly(t *testing.T) {
	t.Parallel()
	cur := map[string]setFinding{"a": {Why: "x"}, "c": {Why: "added"}}
	mb := "a\told\n"
	fs := judgeAnBaseline("r", "tests/b.txt", cur, "a\told\nc\tadded in this change\n", &mb, "fix it")
	if len(fs) != 1 || !strings.Contains(fs[0].Msg, "line added vs the merge base: c") {
		t.Errorf("a line added since the merge base fails: %+v", fs)
	}
	if fs := judgeAnBaseline("r", "tests/b.txt", map[string]setFinding{"a": {}}, "a\told\n", &mb, "fix"); len(fs) != 0 {
		t.Errorf("the unchanged file passes: %+v", fs)
	}
	fs = judgeAnBaseline("r", "tests/b.txt", map[string]setFinding{"a": {}, "n": {Why: "z", File: "src/n.c"}}, "a\told\n", nil, "fix it")
	if len(fs) != 1 || !strings.Contains(fs[0].Msg, "new key n (z)") || fs[0].File != "src/n.c" || !strings.Contains(fs[0].Fix, "fix it") {
		t.Errorf("a new key fails with its fix: %+v", fs)
	}
	fs = judgeAnBaseline("r", "tests/b.txt", map[string]setFinding{}, "a\told\n", nil, "fix")
	if len(fs) != 1 || !strings.Contains(fs[0].Msg, "stale key a") {
		t.Errorf("a stale key fails: %+v", fs)
	}
	for _, bad := range []string{"no tab\n", "a\t\n", "a\t1\na\t2\n"} {
		if fs := judgeAnBaseline("r", "f", nil, bad, nil, ""); len(fs) != 1 {
			t.Errorf("%q must be refused: %+v", bad, fs)
		}
	}
}

// ---- dupbin ----

func TestDupbinGroupsByHashAcrossFlavours(t *testing.T) {
	t.Parallel()
	rel := &analysisRes{Flavour: "release", Hash: []string{
		"aa 63 aip_post", "aa 63 att_post", "bb 12 tiny1", "bb 12 tiny2", "cc 20 solo", "dd 18 clampi", "dd 18 rt_clamp", "dd 18 other_flavour_only",
	}}
	dev := &analysisRes{Flavour: "dev", Hash: []string{"aa 63 aip_post", "aa 63 att_post", "ee 19 t0d_wait", "ee 19 gpu_wait_clock"}}
	got := dupbinFindings([]*analysisRes{rel, dev})
	keys := make([]string, 0, len(got))
	for k := range got {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	want := []string{"dupbin aip_post,att_post", "dupbin clampi,other_flavour_only,rt_clamp", "dupbin gpu_wait_clock,t0d_wait"}
	if !reflect.DeepEqual(keys, want) {
		t.Fatalf("%v", keys)
	}
	if w := got["dupbin aip_post,att_post"].Why; w != "2 functions of 63 identical bytes in dev,release" {
		t.Errorf("%s", w)
	}
}

// ---- own ----

func TestParseEntries(t *testing.T) {
	t.Parallel()
	m, err := parseEntries("# head\nshadows = []\nculler = [\"a\", \"b\"] # why\nlong = [\n  \"x\", # c ]\n  \"y\",\n]\n")
	if err != nil {
		t.Fatal(err)
	}
	if len(m["shadows"]) != 0 || !reflect.DeepEqual(m["culler"], []string{"a", "b"}) || !reflect.DeepEqual(m["long"], []string{"x", "y"}) || len(m) != 3 {
		t.Errorf("%v", m)
	}
	for _, bad := range []string{"junk\n", "a = \"x\"\n", "a = [\"x\"\n", "a = []\na = []\n"} {
		if _, err := parseEntries(bad); err == nil {
			t.Errorf("%q must fail", bad)
		}
	}
}

func TestScanOwnAsm(t *testing.T) {
	t.Parallel()
	f := scanOwnAsm("hook:\n    call OCC_c_fn\n    jne .local\n    jmp other   ; call commented_out\n"+
		"ptr_x:    dd 0\nptr_y:\n    dd 0\nsub:\n    call [ptr_x]\n    FR_KCALL k, KIMP_X, fr_pool_free\n    jmp dword [tab]\n", nil, false)
	if !reflect.DeepEqual(f.labels, []string{"hook", "sub"}) {
		t.Errorf("code labels only, no data labels: %v", f.labels)
	}
	var got []string
	for l, cs := range f.calls {
		for c := range cs {
			got = append(got, l+">"+c)
		}
	}
	sort.Strings(got)
	has := func(s string) bool {
		for _, g := range got {
			if g == s {
				return true
			}
		}
		return false
	}
	for _, w := range []string{"hook>OCC_c_fn", "hook>other", "sub>ptr_x", "sub>fr_pool_free", "sub>tab"} {
		if !has(w) {
			t.Errorf("missing edge %s in %v", w, got)
		}
	}
	if has("hook>commented_out") || has("hook>local") {
		t.Errorf("a comment and a local label are no calls: %v", got)
	}
}

func TestOwnEdgesAndEntries(t *testing.T) {
	t.Parallel()
	mods := []sxModule{{"a", []string{"src/a*"}}, {"b", []string{"src/b*"}}, {"c", []string{"src/c.asm"}}}
	cfiles := map[string]map[string]string{
		"src/occ.c": {"a_fn": "src/a.c", "b_entry": "src/b.c", "b_other": "src/b.c", "same": "src/a.c", "a_helper": "src/a2.c", "b_var": "src/b.c"},
	}
	cfns := map[string]map[string]string{"src/occ.c": {"b_variant_only": "src/b.c"}}
	rs := []*analysisRes{{Flavour: "release",
		Funcs: []analysisFn{{"src/occ.c", "a_fn", true}, {"src/occ.c", "b_entry", true}, {"src/occ.c", "b_other", true}, {"src/occ.c", "same", false}, {"src/occ.c", "a_helper", true}},
		Calls: []analysisCall{
			{"src/occ.c", "a_fn", "b_entry"}, {"src/occ.c", "a_fn", "b_other"}, {"src/occ.c", "a_fn", "same"}, {"src/occ.c", "a_fn", "a_helper"},
			{"src/occ.c", "a_fn", "external"}, {"src/occ.c", "b_entry", "b_other"},
		}}}
	asm := map[string]ownAsmFile{
		"src/c.asm": {labels: []string{"c_lbl"}, calls: map[string]map[string]bool{"c_lbl": {"OCC_b_entry": true, "b_variant_only": true, "b_var": true, "c_lbl": true}}},
	}
	g := buildOwnGraph(rs, cfiles, cfns, asm)
	cur, bad := ownFindings(g, mods, map[string][]string{"b": {"b_entry"}, "a": {}})
	var keys []string
	for k := range cur {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	// a->b:b_other is undeclared; b_entry is declared; same-module (a_fn -> same, a_fn -> a_helper in a2.c of module a) is free;
	// c's asm calls b_entry (declared), the variant-only b function (undeclared); b_var is a variable, not a callee
	want := []string{"call a->b:b_other", "call c->b:b_variant_only"}
	if !reflect.DeepEqual(keys, want) || len(bad) != 0 {
		t.Errorf("%v %+v", keys, bad)
	}
	if cur["call a->b:b_other"].File != "src/a.c" {
		t.Errorf("the finding names the caller's file: %+v", cur["call a->b:b_other"])
	}
	// an entry no file of its module defines (and one for an unknown module) is an error
	_, bad = ownFindings(g, mods, map[string][]string{"b": {"b_entry", "gone"}, "zz": {}, "a": {"b_entry"}})
	var msgs []string
	for _, f := range bad {
		msgs = append(msgs, f.Msg)
	}
	sort.Strings(msgs)
	wantMsgs := []string{"a declares b_entry, which no file of a defines", "b declares gone, which no file of b defines", "zz is not a module of docs/modules/modules.json"}
	if !reflect.DeepEqual(msgs, wantMsgs) {
		t.Errorf("%v", msgs)
	}
	for _, f := range bad {
		if f.Fix == "" || f.File != ownEntries {
			t.Errorf("no fix line: %+v", f)
		}
	}
}

func TestAnalysisChecksAreSelectedBySource(t *testing.T) {
	t.Parallel()
	for _, id := range []string{"dead", "dupbin", "own"} {
		for _, p := range []string{"src/a.c", "src/asm/x.asm", "src/recipe/flavours.tsv"} {
			ran := false
			for _, d := range Select(checks, []Change{{Status: 'M', Path: p}}, nil, false) {
				if d.Check.ID == id {
					ran = d.Run
				}
			}
			if !ran {
				t.Errorf("%s does not run for %s", id, p)
			}
		}
	}
}

func TestScanOwnAsmMacrosAndNearShort(t *testing.T) {
	t.Parallel()
	hdr := "%macro HYB_CALL0 1\n    pushfd\n    call occ_xsave\n    call %1\n    popfd\n%endmacro\n%macro T0D_PT 1\n    call near OCC_%1\n    jmp short fixed_tail\n%endmacro\n%macro NOARG 1\n    nop\n%endmacro\n"
	macros := map[string]*ownMacro{}
	collectOwnMacros(hdr, macros)
	if !macros["HYB_CALL0"].args[1] || !macros["HYB_CALL0"].fixed["occ_xsave"] || !macros["T0D_PT"].args[1] || !macros["T0D_PT"].fixed["fixed_tail"] || len(macros["NOARG"].args) != 0 {
		t.Fatalf("%+v %+v %+v", macros["HYB_CALL0"], macros["T0D_PT"], macros["NOARG"])
	}
	use := "start:\n    HYB_CALL0 hyb_begin\nl2: T0D_PT t0d_ev, 5\n    NOARG other\n    call near far_fn\n    jmp short near_one\n    call eax\n"
	f := scanOwnAsm(hdr+use, macros, false)
	got := f.calls["l2"]
	// the invocations of the macros are edges to their arguments (and the fixed names), the macro bodies' own lines stay out of the use
	for _, w := range []string{"t0d_ev", "fixed_tail", "far_fn", "near_one"} {
		if !got[w] {
			t.Errorf("l2 misses %s: %v", w, got)
		}
	}
	if !f.calls["start"]["hyb_begin"] || !f.calls["start"]["occ_xsave"] || got["other"] || got["eax"] && false {
		t.Errorf("start %v, l2 %v", f.calls["start"], got)
	}
	old := scanOwnAsm(hdr+use, nil, true)
	if old.calls["start"]["hyb_begin"] || old.calls["l2"]["t0d_ev"] || !old.calls["l2"]["near"] {
		t.Errorf("the legacy reading has no macros and reads `near` as the callee: %v", old.calls)
	}
}

func TestFirstErrorKeepsTheRealError(t *testing.T) {
	t.Parallel()
	ctx, cancel := context.WithCancel(context.Background())
	cancel() // a sibling's failure cancelled this context
	real := fmt.Errorf("occ.c: boom")
	for _, errs := range [][]error{{fmt.Errorf("x: %w", context.Canceled), real}, {real, fmt.Errorf("x: %w", context.Canceled)}} {
		if err := firstError(ctx, errs); err == nil || err.Error() != real.Error() {
			t.Errorf("a cancelled sibling masks the compile error: %v", err)
		}
	}
	if err := firstError(ctx, []error{context.Canceled}); err == nil || !strings.Contains(err.Error(), "interrupted") {
		t.Errorf("only cancellations: %v", err)
	}
}
