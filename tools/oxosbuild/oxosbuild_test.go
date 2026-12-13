package main

import (
	"encoding/binary"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// synthPE builds a small PE32 file shaped like lld-link's output (e_lfanew 0x78, 0x20 alignment) with the given sections; section data is filled with
// the section's marker byte, and the raw data padded with pad.
type synthSection struct {
	name      string
	va, vsize uint32
	raw       uint32 // raw size in the file
	fill, pad byte
	flags     uint32
}

func synthPE(base, entry, soi uint32, secs []synthSection) []byte {
	const nt, opt = 0x78, 0xE0
	hdrs := uint32(0x200)
	d := make([]byte, hdrs)
	d[0], d[1] = 'M', 'Z'
	le := binary.LittleEndian
	le.PutUint32(d[0x3C:], nt)
	le.PutUint32(d[nt:], 0x4550)
	le.PutUint16(d[nt+6:], uint16(len(secs)))
	le.PutUint32(d[nt+8:], 0x5EADBEEF) // TimeDateStamp
	le.PutUint16(d[nt+20:], opt)
	le.PutUint32(d[nt+0x28:], entry)
	le.PutUint32(d[nt+0x34:], base)
	le.PutUint32(d[nt+0x50:], soi)
	le.PutUint32(d[nt+0x54:], hdrs)
	le.PutUint16(d[nt+0x5C:], 1) // native
	at := hdrs
	for i, s := range secs {
		h := nt + 24 + opt + 40*i
		copy(d[h:], s.name)
		le.PutUint32(d[h+8:], s.vsize)
		le.PutUint32(d[h+12:], s.va)
		le.PutUint32(d[h+16:], s.raw)
		le.PutUint32(d[h+20:], at)
		le.PutUint32(d[h+36:], s.flags)
		body := make([]byte, s.raw)
		for j := range body {
			body[j] = s.pad
			if uint32(j) < s.vsize {
				body[j] = s.fill
			}
		}
		d = append(d, body...)
		at += s.raw
	}
	return d
}

func synthKernel() []byte {
	return synthPE(0x80010000, 0x400, 0x600, []synthSection{
		{name: ".text", va: 0x200, vsize: 0x1F0, raw: 0x200, fill: 0x90, pad: 0xCC},
		{name: ".data", va: 0x400, vsize: 0x1C0, raw: 0x40, fill: 0x11, pad: 0},
	})
}

func synthModules() []byte {
	return synthPE(modulesBase, 0x240, 0x260, []synthSection{
		{name: ".text", va: 0x200, vsize: 0x50, raw: 0x60, fill: 0x22, pad: 0xCC},
	})
}

func TestFlatSynthetic(t *testing.T) {
	flat, err := flatKernel(synthKernel(), synthModules(), defaultFlashCopy)
	if err != nil {
		t.Fatal(err)
	}
	le := binary.LittleEndian
	if len(flat)%flatAlign != 0 {
		t.Errorf("size %#x is not a multiple of %#x", len(flat), flatAlign)
	}
	// Kernel SizeOfImage 0x600, header at 0x600, 20 bytes, modules image 0x260 -> 0x874 -> 0x880.
	if len(flat) != 0x880 {
		t.Errorf("size %#x, want 0x880", len(flat))
	}
	p, err := parsePE("flat", flat)
	if err != nil {
		t.Fatal(err)
	}
	if p.sizeOfImage() != uint32(len(flat)) {
		t.Errorf("SizeOfImage %#x, file %#x", p.sizeOfImage(), len(flat))
	}
	if le.Uint16(flat[p.nt+ntOffsetSubsystem:]) != subsystemXbox {
		t.Error("subsystem not Xbox")
	}
	for _, s := range p.sections {
		if s.rawpt != s.va {
			t.Errorf("%s: file offset %#x, RVA %#x", s.name, s.rawpt, s.va)
		}
	}
	// .text keeps its 0xCC padding; .data BSS is zero in the file.
	if flat[0x200] != 0x90 || flat[0x3F0] != 0xCC || flat[0x400] != 0x11 || flat[0x440] != 0 || flat[0x5FF] != 0 {
		t.Error("section bytes are not where the RVAs say")
	}
	if le.Uint32(flat[dosFieldBSS:]) != 0x180 || le.Uint32(flat[dosFieldInitLen:]) != 0x40 || le.Uint32(flat[dosFieldFlash:]) != defaultFlashCopy ||
		le.Uint32(flat[dosFieldDataVA:]) != 0x80010400 || le.Uint32(flat[dosFieldModulesAt:]) != 0x600 {
		t.Errorf("DOS words %x", flat[0x28:0x3C])
	}
	h := flat[0x600:]
	if le.Uint32(h) != modulesMagic || le.Uint32(h[4:]) != 0x5EADBEEF || le.Uint32(h[8:]) != modulesBase || le.Uint32(h[12:]) != 0x260 || le.Uint32(h[16:]) != 0x240 {
		t.Errorf("modules header %x", h[:20])
	}
	m := h[20:]
	if m[0] != 'M' || m[0x200] != 0x22 || m[0x200+0x4F] != 0x22 || m[0x200+0x50] != 0 {
		t.Error("modules image is not mapped at its RVAs, or keeps the raw padding")
	}
	// The stored checksum is the PE checksum of the file with the field zero.
	stored := le.Uint32(flat[p.nt+ntOffsetChecksum:])
	if want := peChecksum(flat, p.nt+ntOffsetChecksum); stored != want || stored == 0 {
		t.Errorf("checksum %#x, want %#x", stored, want)
	}
}

func TestFlatRejects(t *testing.T) {
	if _, err := flatKernel([]byte("MZ"), synthModules(), 0); err == nil {
		t.Error("a truncated kernel was accepted")
	}
	badBase := synthPE(0xA0000000, 0x240, 0x260, []synthSection{{name: ".text", va: 0x200, vsize: 0x50, raw: 0x60}})
	if _, err := flatKernel(synthKernel(), badBase, 0); err == nil || !strings.Contains(err.Error(), "image base") {
		t.Errorf("wrong modules base: %v", err)
	}
	noData := synthPE(0x80010000, 0x240, 0x260, []synthSection{{name: ".text", va: 0x200, vsize: 0x50, raw: 0x60}})
	if _, err := flatKernel(noData, synthModules(), 0); err == nil || !strings.Contains(err.Error(), ".data") {
		t.Errorf("kernel without .data: %v", err)
	}
	badEntry := synthPE(modulesBase, 0x300, 0x260, []synthSection{{name: ".text", va: 0x200, vsize: 0x50, raw: 0x60}})
	if _, err := flatKernel(synthKernel(), badEntry, 0); err == nil {
		t.Error("modules entry outside the image was accepted")
	}
}

// TestFlatCraftedKernel: a crafted PE is an error, never a panic or a huge allocation.
func TestFlatCraftedKernel(t *testing.T) {
	// SizeOfImage near 4 GB: over the cap (and the uint32 sums below it would wrap).
	for _, soi := range []uint32{kernelMaxBytes + 1, 0xFFFFFFE0, 0xFFFFFFFF} {
		huge := synthPE(0x80010000, 0x400, soi, []synthSection{{name: ".data", va: 0x400, vsize: 0x10, raw: 0x10}})
		if _, err := flatKernel(huge, synthModules(), 0); err == nil || !strings.Contains(err.Error(), "limit") {
			t.Errorf("SizeOfImage %#x: %v", soi, err)
		}
	}
	// A section table far behind a tiny SizeOfImage: its headers do not fit in the flat file.
	d := synthPE(0x80010000, 0x400, 0x200, nil)
	le := binary.LittleEndian
	le.PutUint16(d[0x78+6:], 40)
	d = append(d, make([]byte, 0x800)...)
	copy(d[0x78+24+0xE0:], ".data") // entry 0: an empty .data
	for _, soi := range []uint32{0x200} {
		le.PutUint32(d[0x78+0x50:], soi)
		if _, err := flatKernel(d, synthModules(), 0); err == nil || !strings.Contains(err.Error(), "outside the flat file") {
			t.Errorf("section table outside the flat file: %v", err)
		}
	}
	// Truncations of a good kernel at every length: an error or a result, never a panic.
	good := synthKernel()
	for n := 0; n < len(good); n += 7 {
		flatKernel(good[:n], synthModules(), 0)
	}
	// e_lfanew and section counts pointing outside the file.
	for _, at := range []int{0x3C, 0x78 + 6, 0x78 + 20, 0x78 + 0x50, 0x78 + 0x54} {
		for _, v := range []uint32{0xFFFFFFFF, 0x7FFFFFFF, 0x10000} {
			c := append([]byte{}, good...)
			le.PutUint32(c[at:], v)
			flatKernel(c, synthModules(), 0)
		}
	}
}

func TestPEChecksum(t *testing.T) {
	// Words 0x0001 0x0002 and an odd tail byte 0x03, field skipped (offset 0..3): sum of the rest.
	d := []byte{9, 9, 9, 9, 1, 0, 2, 0, 3}
	if got := peChecksum(d, 0); got != 1+2+3+uint32(len(d)) {
		t.Errorf("checksum %d", got)
	}
	// End-around carry: 0xFFFF + 0x0002 = 0x10001 -> 0x0002, plus the length.
	d = []byte{0, 0, 0, 0, 0xFF, 0xFF, 2, 0}
	if got := peChecksum(d, 0); got != 2+uint32(len(d)) {
		t.Errorf("carry: checksum %d", got)
	}
}

func TestVersionHeader(t *testing.T) {
	h, v := versionHeader("")
	if v != "DEV" || !strings.Contains(h, `XK_VERSION_TEXT "DEV"`) || !strings.Contains(h, "XK_RELEASE_VERSION 0") {
		t.Errorf("dev header %q %q", h, v)
	}
	h, v = versionHeader("0.6.9")
	if v != "0.6.9" || !strings.Contains(h, `XK_VERSION_TEXT "v0.6.9"`) || !strings.Contains(h, `XK_VERSION_NUMBER "0.6.9"`) || !strings.Contains(h, "XK_RELEASE_VERSION 1") {
		t.Errorf("release header %q %q", h, v)
	}
}

// ucodeFile makes a 2048-byte update with header version 1, the given platform flags and a checksum word that makes the words sum to zero.
func ucodeFile(pf uint32, corrupt bool) []byte {
	d := make([]byte, 2048)
	le := binary.LittleEndian
	le.PutUint32(d[0:], 1)
	le.PutUint32(d[4:], 0x84)       // revision
	le.PutUint32(d[8:], 0x20010203) // date
	le.PutUint32(d[12:], 0x686)     // signature
	le.PutUint32(d[24:], pf)
	le.PutUint32(d[100:], 0xAABBCCDD)
	var sum uint32
	for i := 0; i < 512; i++ {
		sum += le.Uint32(d[4*i:])
	}
	le.PutUint32(d[16:], -sum)
	if corrupt {
		d[100] ^= 1
	}
	return d
}

func TestUcode(t *testing.T) {
	dir := t.TempDir()
	a, b := filepath.Join(dir, "a"), filepath.Join(dir, "b")
	os.WriteFile(a, append(ucodeFile(0x10, false), ucodeFile(0x01, false)...), 0o644)
	out := filepath.Join(dir, "ucode.inc")
	if err := mkUcode(out, []string{a}); err != nil {
		t.Fatal(err)
	}
	got, _ := os.ReadFile(out)
	if n := strings.Count(string(got), "// signature 0x686, revision 132, date 20010203, platforms 0x10\n{"); n != 1 || strings.Count(string(got), "},") != 1 {
		t.Errorf("only the platform-4 update belongs in the include:\n%.200s", got)
	}
	if !strings.Contains(string(got), "0xaabbccdd") {
		t.Error("update words missing")
	}
	os.WriteFile(b, ucodeFile(0x10, true), 0o644)
	if err := mkUcode(out, []string{b}); err == nil || !strings.Contains(err.Error(), "bad checksum") {
		t.Errorf("corrupt update: %v", err)
	}
	os.WriteFile(b, ucodeFile(0x01, false), 0o644)
	if err := mkUcode(out, []string{b}); err == nil || !strings.Contains(err.Error(), "no update for platform 4") {
		t.Errorf("no platform 4: %v", err)
	}
}

func TestQualifiedName(t *testing.T) {
	for in, want := range map[string]string{
		"?OpenFile@io@xk@@YAJXZ": "xk::io::OpenFile",
		"_memcpy":                "",
		"??0Foo@@QAE@XZ":         "",
		"?x@?$T@H@@YAXXZ":        "",
		"?f@@YAXXZ":              "f",
	} {
		if got := qualifiedName(in); got != want {
			t.Errorf("qualifiedName(%q) = %q, want %q", in, got, want)
		}
	}
}

func TestGenDef(t *testing.T) {
	dir := t.TempDir()
	table := filepath.Join(dir, "exports.txt")
	os.WriteFile(table, []byte("ordinal name conv args kind\n1 _KeFoo@8 stdcall 8 func\n2 _KeData@0 stdcall - data\n3 _Dbg@4 stdcall 4 debug\n\n4 _Alias@0 cdecl - func _KeFoo@8\n"), 0o644)
	out := filepath.Join(dir, "k.def")
	if err := genDef(table, out, "", nil); err != nil {
		t.Fatal(err)
	}
	got, _ := os.ReadFile(out)
	want := "LIBRARY oxoskrnl.exe\nEXPORTS\n    _KeFoo@8                                 @1 NONAME\n    _KeData@0                                @2 NONAME DATA\n    _KeFoo@8                                 @4 NONAME\n"
	if string(got) != want {
		t.Errorf("def:\n%q\nwant\n%q", got, want)
	}
	os.WriteFile(table, []byte("h\n1 a b c wrong\n"), 0o644)
	if err := genDef(table, out, "", nil); err == nil || !strings.Contains(err.Error(), "unknown kind") {
		t.Errorf("bad kind: %v", err)
	}
	os.WriteFile(table, []byte("h\n1 a b c func xk::io::OpenFile\n"), 0o644)
	if err := genDef(table, out, "", nil); err == nil || !strings.Contains(err.Error(), "-nm") {
		t.Errorf("C++ symbol without nm: %v", err)
	}
	os.WriteFile(table, []byte("h\n1 a b\n"), 0o644)
	if err := genDef(table, out, "", nil); err == nil || !strings.Contains(err.Error(), "columns") {
		t.Errorf("short row: %v", err)
	}
}

func TestCheckCLibraryUse(t *testing.T) {
	root := t.TempDir()
	write := func(rel, text string) {
		p := filepath.Join(root, filepath.FromSlash(rel))
		os.MkdirAll(filepath.Dir(p), 0o755)
		os.WriteFile(p, []byte(text), 0o644)
	}
	write("kernel/src/runtime/rtl.cpp", "void f() { RtlCopyMemory(a, b, 1); }\n") // implements them: allowed
	write("kernel/src/core/ok.cpp", "// RtlCopyMemory(a)\nXBAPI void RtlZeroMemory(void*);\nvoid g() { memcpy(a, b, 1); }\n")
	if err := checkCLibraryUse(root); err != nil {
		t.Fatalf("clean tree: %v", err)
	}
	write("kernel/src/core/bad.cpp", "void h() {\n  RtlZeroMemory (p, 4);\n}\n")
	err := checkCLibraryUse(root)
	if err == nil || !strings.Contains(err.Error(), "kernel/src/core/bad.cpp:2") {
		t.Errorf("title-only call not found: %v", err)
	}
}
