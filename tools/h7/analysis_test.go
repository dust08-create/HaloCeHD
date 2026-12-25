package main

import (
	"context"
	"encoding/binary"
	"fmt"
	"os"
	"path/filepath"
	"reflect"
	"sort"
	"strings"
	"testing"
)

// Tests of the analysis link that need no compiler: a hand-made ELF32 object stands in for the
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
	errIf(t, h["f1"] == h["f2"], "PC32 and PLT32 relocations hash alike")
	errIf(t, h["f1"] == h["f3"], "another byte (0x91) must change the hash")
	// constants of a mergeable string section are read: "a" and "b" differ, g1 and g3 point at the same "a"
	errIf(t, h["g1"] == h["g2"], "puts(\"a\") and puts(\"b\") hash alike")
	errIf(t, h["g1"] != h["g3"], "two functions with the same code and the same string are not told equal")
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
	errIf(t, !reflect.DeepEqual(got, want), "%+v", got)
	ld := "ld: removing unused section '.text.dead_fn' in file 'occ.o'\nld: removing unused section '.rodata.str1.1' in file 'occ.o'\n" +
		"ld: removing unused section '.data.old' in file 'libhal.a(rt.o)'\nld: removing unused section '.text.old' in file 'x.o'\n"
	c := gcCounts(ld)
	errIf(t, c["dead_fn"] != 1 || c["old"] != 2 || len(c) != 2, "%v", c)
	errIf(t, !cloneKept("f", []string{"f", "f.part.1", "g"}, map[string]bool{}) || cloneKept("f", []string{"f", "f.part.1"}, map[string]bool{"f.part.1": true}) ||
		cloneKept("f", []string{"f", "f.7"}, map[string]bool{}), "a linked clone of f means f is reached; a discarded clone, or a counter, does not")
}

func TestParseEntries(t *testing.T) {
	t.Parallel()
	m, err := parseEntries("# head\nshadows = []\nculler = [\"a\", \"b\"] # why\nlong = [\n  \"x\", # c ]\n  \"y\",\n]\n")
	if err != nil {
		t.Fatal(err)
	}
	errIf(t, len(m["shadows"]) != 0 || !reflect.DeepEqual(m["culler"], []string{"a", "b"}) || !reflect.DeepEqual(m["long"], []string{"x", "y"}) || len(m) != 3, "%v", m)
	for _, bad := range []string{"junk\n", "a = \"x\"\n", "a = [\"x\"\n", "a = []\na = []\n"} {
		if _, err := parseEntries(bad); err == nil {
			t.Errorf("%q must fail", bad)
		}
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

func TestAsmRefsIncludesImageTSV(t *testing.T) {
	t.Parallel()
	dir := t.TempDir()
	must := func(err error) {
		if err != nil {
			t.Fatal(err)
		}
	}
	must(os.MkdirAll(filepath.Join(dir, "src", "asm"), 0o755))
	must(os.MkdirAll(filepath.Join(dir, "src", "recipe"), 0o755))
	must(os.WriteFile(filepath.Join(dir, "src", "asm", "a.asm"), []byte("call OCC_from_asm ; comment OCC_ignored\n"), 0o644))
	must(os.WriteFile(filepath.Join(dir, "src", "recipe", "image.tsv"), []byte("# comment OCC_commented\nd32\t0x1830A1:0x0:OCC_gown_clear\nrel32\t0x100:0x200:ui_opts_init\n"), 0o644))
	refs, err := asmRefs(dir)
	must(err)
	errIf(t, !refs["from_asm"] || refs["ignored"], "asm refs: %v", refs)
	errIf(t, !refs["gown_clear"] || !refs["OCC_gown_clear"] || !refs["ui_opts_init"] || refs["commented"], "image.tsv refs: %v", refs)
}
