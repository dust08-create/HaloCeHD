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

// The probe's PCI access: function 0 of bus 0 only, and the only device-0 register it reads is 0x84. Looks at the source, since the linked code
// computes the addresses at run time.
func TestPCIAccessIsNarrow(t *testing.T) {
	hw, err := os.ReadFile(filepath.Join(srcDir, "hw.c"))
	if err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(string(hw), "(dev << 11)") || regexp.MustCompile(`<<\s*8\b`).MatchString(string(hw)) {
		t.Error("hw.c builds PCI addresses with function bits, or not from the device number alone")
	}
	mn, err := os.ReadFile(filepath.Join(srcDir, "main.c"))
	if err != nil {
		t.Fatal(err)
	}
	for _, m := range regexp.MustCompile(`pci_r32\(\s*([^,]+),\s*([^)]+)\)`).FindAllStringSubmatch(string(mn), -1) {
		dev, off := strings.TrimSpace(m[1]), strings.TrimSpace(m[2])
		switch dev {
		case "0":
			if off != "0x84" {
				t.Errorf("pci_r32 of device 0 at %s: only 0x84 may be read", off)
			}
		case "2", "3", "4", "6", "9", "dev", "devs[i]":
		default:
			t.Errorf("pci_r32 on device %q", dev)
		}
	}
	for _, m := range regexp.MustCompile(`pci_w16\(\s*([^,]+),`).FindAllStringSubmatch(string(mn), -1) {
		if d := strings.TrimSpace(m[1]); d != "devs[i]" {
			t.Errorf("pci_w16 on %q: only the listed bus masters may be written", d)
		}
	}
	if !strings.Contains(string(mn), "{2, 3, 4, 5, 6, 9}") {
		t.Error("the bus-master list changed: review it against the ticket (no 0:0, no codec reset)")
	}
}

// No access to the EEPROM (SMBus address 0xA8/0xA9), the disk or flash: the only SMBus address the probe writes is the SMC's 0x20 and it reads 0x21.
func TestNoForbiddenDevices(t *testing.T) {
	for _, f := range []string{"main.c", "hw.c", "gfx.c", "tramp.asm"} {
		b, err := os.ReadFile(filepath.Join(srcDir, f))
		if err != nil {
			t.Fatal(err)
		}
		s := strings.ToLower(string(b))
		for _, bad := range []string{"0xa8", "0xa9", "eeprom_", "0xfff00000", "0xffc00000", "0x1f0", "0x1f7", "0x170", "ntwritefile", "ntcreatefile", "halwritesmbus"} {
			if strings.Contains(s, bad) {
				t.Errorf("%s mentions %s", f, bad)
			}
		}
	}
}

// A mode word is only ever sent when it is the kernel's own current one or the one documented 480p word (stock spec 17 section 2a): gfx.c holds
// no other eight-digit mode-like literal.
func TestOnlyDocumentedModeWord(t *testing.T) {
	b, err := os.ReadFile(filepath.Join(srcDir, "gfx.c"))
	if err != nil {
		t.Fatal(err)
	}
	code := regexp.MustCompile(`(?s)/\*.*?\*/`).ReplaceAllString(string(b), "")
	for _, m := range regexp.MustCompile(`0x[0-9A-Fa-f]{8}\b`).FindAllString(code, -1) {
		if strings.ToLower(m) != "0x88070701" && !strings.HasPrefix(strings.ToLower(m), "0xfd") { // 0xFD... are NV2A register addresses
			t.Errorf("gfx.c holds the literal %s: only the documented 480p word may be sent", m)
		}
	}
	if !strings.Contains(code, "0x88070701") {
		t.Error("the documented 480p word is gone from gfx.c")
	}
}

// Nothing depends on the folder the file is started from: no path, drive, partition or file name is compared or built anywhere; the path is only
// read from the kernel and shown.
func TestNothingDependsOnTheLaunchFolder(t *testing.T) {
	for _, f := range []string{"main.c", "hw.c", "gfx.c", "tramp.asm"} {
		b, err := os.ReadFile(filepath.Join(srcDir, f))
		if err != nil {
			t.Fatal(err)
		}
		code := regexp.MustCompile(`(?s)/\*.*?\*/`).ReplaceAllString(string(b), "")
		for _, bad := range []string{"Harddisk", "Partition", "\\\\Device", "strcmp", "strncmp", "D:\\\\", ".xbe\""} {
			if strings.Contains(code, bad) {
				t.Errorf("%s uses %q", f, bad)
			}
		}
	}
	mn, _ := os.ReadFile(filepath.Join(srcDir, "main.c"))
	// S.path is written once (from the kernel) and read only to be drawn
	uses := regexp.MustCompile(`S\.path`).FindAllStringIndex(string(mn), -1)
	if len(uses) == 0 || len(uses) > 8 {
		t.Errorf("S.path appears %d times: re-check that it is only displayed", len(uses))
	}
}
