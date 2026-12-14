package main

import (
	"debug/elf"
	"encoding/binary"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"testing"
)

const srcDir = "../../loader/probe0"

func tools(t *testing.T) Tools {
	t.Helper()
	tl, err := FindTools()
	if err != nil {
		t.Skip("toolchain not found: ", err)
	}
	return tl
}

func symbols(t *testing.T, path string) map[string]uint32 {
	t.Helper()
	f, err := elf.Open(path)
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close()
	ss, err := f.Symbols()
	if err != nil {
		t.Fatal(err)
	}
	m := map[string]uint32{}
	for _, s := range ss {
		m[s.Name] = uint32(s.Value)
	}
	return m
}

// Both builds, from the real sources with the real tools: the SIMD check of the disassembly, the header read back from the file, the import
// table, the trampoline's size and position independence, and no use of port 0xCF9.
func TestRealBuild(t *testing.T) {
	t.Parallel()
	tl := tools(t)
	v := loadLayout(t)
	for _, jump := range []bool{false, true} {
		name := map[bool]string{false: "report", true: "jump"}[jump]
		t.Run(name, func(t *testing.T) {
			dir := t.TempDir()
			elfPath, err := BuildELF(tl, srcDir, dir, jump)
			if err != nil {
				t.Fatal(err)
			}
			if err := CheckNoSIMD(tl, elfPath); err != nil {
				t.Fatal(err)
			}
			sym := symbols(t, elfPath)
			// trampoline fits its slot
			if n := sym["tramp_end"] - sym["tramp_start"]; n == 0 || uint64(n) > v["TR_CODE_MAX"] {
				t.Errorf("trampoline is %d bytes, slot is %d", n, v["TR_CODE_MAX"])
			}
			// the trampoline object has no relocation: it runs from a copy at an address the linker never saw
			out, err := run(tl.ObjDump, "-dr", filepath.Join(dir, "tramp.o"))
			if err != nil {
				t.Fatal(err)
			}
			if strings.Contains(out, "R_386_") {
				t.Errorf("trampoline has relocations:\n%s", out)
			}
			// no use of port 0xCF9 anywhere in the linked code
			all, err := run(tl.ObjDump, "-d", "-M", "intel", elfPath)
			if err != nil {
				t.Fatal(err)
			}
			if namesPortCF9(all) {
				t.Error("the code names port 0xCF9")
			}
			// pack, then read the entry point and the import table back from the built file
			img, err := FromELF(elfPath, "kthunk", "PROBE0", 0x50524F42)
			if err != nil {
				t.Fatal(err)
			}
			b, err := Pack(img)
			if err != nil {
				t.Fatal(err)
			}
			p, err := Parse(b)
			if err != nil {
				t.Fatal(err)
			}
			if p.Entry != sym["_start"] || p.Thunk != sym["kthunk"] {
				t.Errorf("file says entry %#x thunk %#x, ELF says %#x %#x", p.Entry, p.Thunk, sym["_start"], sym["kthunk"])
			}
			if len(p.Sections) != 2 || p.Sections[0].Flags&secExec == 0 || p.Sections[1].Flags&secWritable == 0 {
				t.Fatalf("sections: %+v", p.Sections)
			}
			d := p.Sections[1]
			off := p.Thunk - d.VA
			// no ExQueryNonVolatileSetting (24), ExSaveNonVolatileSetting (29) or file call: the table holds exactly these, so the probe cannot
			// reach the EEPROM through the kernel's settings calls; 2 and 3 are the video calls (AvSendTVEncoderOption, AvSetDisplayMode).
			want := []uint32{160, 45, 49, 166, 173, 174, 181, 177, 183, 324, 326, 2, 3}
			for i, o := range want {
				got := binary.LittleEndian.Uint32(d.Data[int(off)+4*i:])
				if got != 0x80000000|o {
					t.Errorf("thunk %d is %#x, want ordinal %d", i, got, o)
				}
			}
			if binary.LittleEndian.Uint32(d.Data[int(off)+4*len(want):]) != 0 {
				t.Error("thunk table does not end with 0")
			}
		})
	}
}

// The detector must see what it claims to see: an object with an x87 and an SSE instruction in it is refused.
func TestSIMDCheckSeesRealInstructions(t *testing.T) {
	t.Parallel()
	tl := tools(t)
	dir := t.TempDir()
	for name, line := range map[string]string{"x87": "fld1", "sse": "movaps xmm0, xmm1", "mmx": "paddb mm0, mm1", "emms": "emms"} {
		asm := filepath.Join(dir, name+".asm")
		if err := os.WriteFile(asm, []byte("bits 32\nsection .text\nglobal _start\n_start:\n    "+line+"\n    ret\n"), 0o644); err != nil {
			t.Fatal(err)
		}
		o, e := filepath.Join(dir, name+".o"), filepath.Join(dir, name+".elf")
		if _, err := run(tl.Nasm, "-f", "elf32", "-o", o, asm); err != nil {
			t.Fatal(err)
		}
		if _, err := run(tl.LD, "-m", "elf_i386", "-o", e, o); err != nil {
			t.Fatal(err)
		}
		if err := CheckNoSIMD(tl, e); err == nil {
			t.Errorf("%s: CheckNoSIMD passed an object holding %q", name, line)
		}
	}
	// and a clean integer object passes
	asm := filepath.Join(dir, "ok.asm")
	os.WriteFile(asm, []byte("bits 32\nsection .text\nglobal _start\n_start:\n    rep movsb\n    mov eax, [esp]\n    wbinvd\n    ret\n"), 0o644)
	o, e := filepath.Join(dir, "ok.o"), filepath.Join(dir, "ok.elf")
	if _, err := run(tl.Nasm, "-f", "elf32", "-o", o, asm); err != nil {
		t.Fatal(err)
	}
	if _, err := run(tl.LD, "-m", "elf_i386", "-o", e, o); err != nil {
		t.Fatal(err)
	}
	if err := CheckNoSIMD(tl, e); err != nil {
		t.Errorf("integer-only object refused: %v", err)
	}
}

func namesPortCF9(disasm string) bool {
	return regexp.MustCompile(`\b0xcf9\b`).MatchString(strings.ToLower(disasm))
}

// The port-0xCF9 detector finds a real use of the port in real objdump output, and ignores the flat-code descriptor 0x00CF9A00.
func TestPortCF9DetectorSeesTheRealThing(t *testing.T) {
	t.Parallel()
	tl := tools(t)
	dir := t.TempDir()
	asm := filepath.Join(dir, "r.asm")
	os.WriteFile(asm, []byte("bits 32\nsection .text\nglobal _start\n_start:\n    mov dx, 0xCF9\n    mov al, 0x0E\n    out dx, al\n    mov dword [esp], 0x00CF9A00\n    ret\n"), 0o644)
	o, e := filepath.Join(dir, "r.o"), filepath.Join(dir, "r.elf")
	if _, err := run(tl.Nasm, "-f", "elf32", "-o", o, asm); err != nil {
		t.Fatal(err)
	}
	if _, err := run(tl.LD, "-m", "elf_i386", "-o", e, o); err != nil {
		t.Fatal(err)
	}
	out, err := run(tl.ObjDump, "-d", "-M", "intel", e)
	if err != nil {
		t.Fatal(err)
	}
	if !namesPortCF9(out) {
		t.Error("an object that writes 0xCF9 was not flagged")
	}
	var desc []string
	for _, l := range strings.Split(out, "\n") {
		if strings.Contains(l, "0xcf9a00") {
			desc = append(desc, l)
		}
	}
	if len(desc) == 0 {
		t.Fatal("the descriptor constant is not in the disassembly")
	}
	if namesPortCF9(strings.Join(desc, "\n")) {
		t.Error("the descriptor constant 0xcf9a00 was taken for the port")
	}
}
