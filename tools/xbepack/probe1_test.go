package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/binary"
	"math/rand"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// Tests of probe1 (#780). The kernel file here is synthetic: random bytes behind a PE header of the shape CONTRACT.md gives and a key-block-shaped tail of
// random bytes. The real kernel file never enters the repository; TestRealKernelFileIfPresent runs the same checks on it when it is on this machine.

const (
	synthImage = 0x10000 // the image's length (SizeOfImage)
	synthEntry = 0x1234  // AddressOfEntryPoint
)

// synthKernel builds a file of the shape the loader accepts: random bytes behind a PE header (e_lfanew 0x80, ImageBase 0x80010000, an entry point,
// SizeOfImage = the file's size), as CONTRACT section 1 describes the real one.
func synthKernel(image int, seed int64) []byte {
	r := rand.New(rand.NewSource(seed))
	b := make([]byte, image)
	r.Read(b)
	binary.LittleEndian.PutUint32(b[0x3C:], 0x80)
	binary.LittleEndian.PutUint32(b[0x80:], 0x4550)
	binary.LittleEndian.PutUint32(b[0x80+0x28:], synthEntry)
	binary.LittleEndian.PutUint32(b[0x80+0x34:], 0x80010000)
	binary.LittleEndian.PutUint32(b[0x80+0x50:], uint32(image))
	return b
}

// synthKeys builds a file of the shape of a key block (CONTRACT section 2): 32 random bytes, "OXBK", a count, count x 40 random bytes. Nothing in it is a key.
func synthKeys(n int, seed int64) []byte {
	r := rand.New(rand.NewSource(seed))
	b := make([]byte, 40+40*n)
	r.Read(b)
	copy(b[32:], "OXBK")
	binary.LittleEndian.PutUint32(b[36:], uint32(n))
	return b
}

var testKeys = synthKeys(4, 1000)

type p1 struct {
	dir  string
	elf  string
	segs []elfSeg
	sym  map[string]uint32
}

func buildP1(t *testing.T, kernel []byte) p1 {
	t.Helper()
	tl := tools(t)
	dir := t.TempDir()
	elfPath, err := BuildProbe1(tl, src1Dir, dir, kernel, testKeys)
	if err != nil {
		t.Fatal(err)
	}
	segs, sym, err := loadSegs(elfPath)
	if err != nil {
		t.Fatal(err)
	}
	return p1{dir, elfPath, segs, sym}
}

func (p p1) fn(t *testing.T, name string) uint32 {
	t.Helper()
	a, ok := p.sym[name]
	if !ok {
		t.Fatalf("no symbol %s in the linked probe1", name)
	}
	return a
}

// The probe0 files must stay what the owner already ran on the console: sharing code with probe1 may not change one byte of them.
func TestProbe0StaysByteIdentical(t *testing.T) {
	tools(t)
	out := t.TempDir()
	if err := buildProbe0(srcDir, out); err != nil {
		t.Fatal(err)
	}
	for name, want := range map[string]string{
		"probe0.xbe":      "69ca92ba646d80d7e289c2c4f6f1ccbf4f00bc03d31844c37c95e341db201c7b",
		"probe0_jump.xbe": "abc51f3b4fbca5244ae5bd38316aaebd50f281190f942f7476c143df480982bf",
	} {
		b, err := os.ReadFile(filepath.Join(out, name))
		if err != nil {
			t.Fatal(err)
		}
		if got := sha256.Sum256(b); fmtHex(got[:]) != want {
			t.Errorf("%s is %x, the file the owner ran is %s", name, got, want)
		}
	}
}

func fmtHex(b []byte) string {
	const d = "0123456789abcdef"
	s := make([]byte, 0, len(b)*2)
	for _, c := range b {
		s = append(s, d[c>>4], d[c&15])
	}
	return string(s)
}

// The same kernel file and the same sources give the same xbe, byte for byte, from two different build directories.
func TestProbe1Reproducible(t *testing.T) {
	tools(t)
	k := filepath.Join(t.TempDir(), "kernel.bin")
	if err := os.WriteFile(k, synthKernel(synthImage, 1), 0o644); err != nil {
		t.Fatal(err)
	}
	kf := filepath.Join(t.TempDir(), "keys.bin")
	if err := os.WriteFile(kf, testKeys, 0o644); err != nil {
		t.Fatal(err)
	}
	var sums []string
	for i := 0; i < 2; i++ {
		out := t.TempDir()
		if err := buildProbe1(src1Dir, out, k, kf); err != nil {
			t.Fatal(err)
		}
		b, err := os.ReadFile(filepath.Join(out, "probe1.xbe"))
		if err != nil {
			t.Fatal(err)
		}
		sums = append(sums, fmtHex(b))
	}
	if sums[0] != sums[1] {
		t.Error("two builds of the same sources and kernel file differ")
	}
	// another kernel file changes the build (the size and hash are compiled in)
	k2 := filepath.Join(t.TempDir(), "kernel2.bin")
	os.WriteFile(k2, synthKernel(synthImage, 2), 0o644)
	out := t.TempDir()
	if err := buildProbe1(src1Dir, out, k2, kf); err != nil {
		t.Fatal(err)
	}
	b, _ := os.ReadFile(filepath.Join(out, "probe1.xbe"))
	if fmtHex(b) == sums[0] {
		t.Error("a different kernel file gave the same xbe: the hash is not compiled in")
	}
	// another key file too
	kf2 := filepath.Join(t.TempDir(), "keys2.bin")
	os.WriteFile(kf2, synthKeys(4, 2000), 0o644)
	out2 := t.TempDir()
	if err := buildProbe1(src1Dir, out2, k, kf2); err != nil {
		t.Fatal(err)
	}
	b2, _ := os.ReadFile(filepath.Join(out2, "probe1.xbe"))
	if fmtHex(b2) == sums[0] {
		t.Error("a different key file gave the same xbe: its hash is not compiled in")
	}
	// and neither file's bytes are in the xbe, only their size and hash
	if bytes.Contains(b, synthKernel(synthImage, 2)[0x1000:0x1040]) || bytes.Contains(b2, testKeys[:32]) || bytes.Contains(b, testKeys[:32]) {
		t.Error("bytes of the kernel file or of the key file are in the xbe")
	}
	// no file, no build
	if err := buildProbe1(src1Dir, t.TempDir(), k, ""); err == nil {
		t.Error("a build without a key file was made")
	}
}

// The import table, read back from the built file: exactly these kernel exports, by name, and none that writes a file, touches the settings (EEPROM) or the SMBus.
func TestProbe1Imports(t *testing.T) {
	b := buildP1(t, synthKernel(synthImage, 3))
	img, err := FromELF(b.elf, "kthunk", "PROBE1", 0x50524F44)
	if err != nil {
		t.Fatal(err)
	}
	x, err := Pack(img)
	if err != nil {
		t.Fatal(err)
	}
	p, err := Parse(x)
	if err != nil {
		t.Fatal(err)
	}
	allowed := []struct {
		ord  uint32
		name string
	}{
		{160, "KfRaiseIrql"}, {45, "HalReadSMBusValue"}, {49, "HalReturnToFirmware"}, {166, "MmAllocateContiguousMemoryEx"}, {173, "MmGetPhysicalAddress"},
		{174, "MmIsAddressValid"}, {181, "MmQueryStatistics"}, {177, "MmMapIoSpace"}, {183, "MmUnmapIoSpace"}, {324, "XboxKrnlVersion"},
		{326, "XeImageFileName"}, {2, "AvSendTVEncoderOption"}, {3, "AvSetDisplayMode"}, {190, "NtCreateFile"}, {219, "NtReadFile"}, {187, "NtClose"},
		{196, "NtDeviceIoControlFile"}, {154, "KeSystemTime"},
	}
	forbidden := map[uint32]string{236: "NtWriteFile", 226: "NtSetInformationFile", 24: "ExQueryNonVolatileSetting", 29: "ExSaveNonVolatileSetting",
		50: "HalWriteSMBusValue", 322: "XboxEEPROMKey", 323: "XboxHardwareInfo", 325: "XboxSignatureKey", 353: "XboxLANKey", 354: "XboxAlternateSignatureKeys"}
	d := p.Sections[len(p.Sections)-1]
	off := p.Thunk - d.VA
	for i, a := range allowed {
		got := binary.LittleEndian.Uint32(d.Data[int(off)+4*i:])
		if got != 0x80000000|a.ord {
			t.Errorf("thunk %d is %#x, want %s (ordinal %d)", i, got, a.name, a.ord)
		}
		if n, bad := forbidden[a.ord]; bad {
			t.Errorf("%s is imported", n)
		}
	}
	if binary.LittleEndian.Uint32(d.Data[int(off)+4*len(allowed):]) != 0 {
		t.Error("the thunk table has more entries than the allowed list")
	}
}

// The linked file: no x87 except the one fninit of the trampoline (after the point of no return), no MMX or SSE anywhere, no use of port 0xCF9, the
// trampoline has no relocation and fits its slot, and the detector really sees what it claims to see.
func TestProbe1BuildChecks(t *testing.T) {
	tl := tools(t)
	b := buildP1(t, synthKernel(synthImage, 4))
	if err := CheckNoSIMDExcept(tl, b.elf, "tramp_start", "fninit"); err != nil {
		t.Fatal(err)
	}
	if err := CheckNoSIMD(tl, b.elf); err == nil || !strings.Contains(err.Error(), "fninit") {
		t.Errorf("without the exception the one fninit must be reported, got %v", err)
	}
	if err := CheckNoSIMDExcept(tl, b.elf, "sha256", "fninit"); err == nil {
		t.Error("an exception for a function that holds no fninit was accepted")
	}
	if n := b.sym["tramp_end"] - b.sym["tramp_start"]; n == 0 || n > 0x700 {
		t.Errorf("the trampoline is %d bytes, its slot is 0x700", n)
	}
	out, err := run(tl.ObjDump, "-dr", filepath.Join(b.dir, "tramp.o"))
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(out, "R_386_") {
		t.Errorf("the trampoline has relocations:\n%s", out)
	}
	all, err := run(tl.ObjDump, "-d", "-M", "intel", b.elf)
	if err != nil {
		t.Fatal(err)
	}
	if namesPortCF9(all) {
		t.Error("the code names port 0xCF9")
	}
	// a second fninit elsewhere, or an SSE instruction next to the allowed fninit, is refused
	dir := t.TempDir()
	for name, body := range map[string]string{
		"fninit_elsewhere": "tramp_start:\n    fninit\n    ret\nother:\n    fninit\n    ret\n",
		"sse_in_tramp":     "tramp_start:\n    fninit\n    movaps xmm0, xmm1\n    ret\nother:\n    ret\n",
		"no_fninit":        "tramp_start:\n    ret\nother:\n    ret\n",
	} {
		asm := filepath.Join(dir, name+".asm")
		os.WriteFile(asm, []byte("bits 32\nsection .text\nglobal tramp_start\nglobal other\n"+body), 0o644)
		o, e := filepath.Join(dir, name+".o"), filepath.Join(dir, name+".elf")
		if _, err := run(tl.Nasm, "-f", "elf32", "-o", o, asm); err != nil {
			t.Fatal(err)
		}
		if _, err := run(tl.LD, "-m", "elf_i386", "-e", "tramp_start", "-o", e, o); err != nil {
			t.Fatal(err)
		}
		if err := CheckNoSIMDExcept(tl, e, "tramp_start", "fninit"); err == nil {
			t.Errorf("%s: accepted", name)
		}
	}
}

// ---- the interpreter runs the built code ----

func (p p1) machine(t *testing.T) *cpu {
	c := newCPU(p.segs)
	c.r[esp] = stackTop
	return c
}

// SHA-256 and the copy checksum, on the real code, against Go's SHA-256 and a reference of the sum.
func TestProbe1Sha256AndSum(t *testing.T) {
	p := buildP1(t, synthKernel(synthImage, 5))
	c := p.machine(t)
	rnd := rand.New(rand.NewSource(9))
	for _, n := range []int{0, 1, 3, 55, 56, 57, 63, 64, 65, 119, 120, 127, 128, 129, 1000, 4096, 65536 + 7} {
		data := make([]byte, n)
		rnd.Read(data)
		const src, dst = 0x00900000, 0x00A00000
		copy(c.mem[src:], data)
		if _, err := c.call(p.fn(t, "sha256"), src, uint32(n), dst); err != nil {
			t.Fatal(err)
		}
		want := sha256.Sum256(data)
		if !bytes.Equal(c.mem[dst:dst+32], want[:]) {
			t.Errorf("sha256 of %d bytes differs from Go's", n)
		}
	}
	data := make([]byte, 4096)
	rnd.Read(data)
	copy(c.mem[0x00900000:], data)
	got, err := c.call(p.fn(t, "sumdw"), 0x00900000, 4096)
	if err != nil {
		t.Fatal(err)
	}
	var want uint32
	for i := 0; i < len(data); i += 4 {
		want = (want<<1 | want>>31) + binary.LittleEndian.Uint32(data[i:])
	}
	if got != want {
		t.Errorf("sumdw %#x, reference %#x", got, want)
	}
}


// layout_check on the real code with good and bad layouts, and the kernel's own forbidden table read out of the linked file and compared with layout.h.
func TestProbe1LayoutCheck(t *testing.T) {
	p := buildP1(t, synthKernel(synthImage, 7))
	v := probe1Layout(t)
	c := p.machine(t)
	// the table the program uses, from the linked file
	tab := p.fn(t, "kernel_forbid")
	want := [][2]uint64{{v["FORBID_A_LO"], v["FORBID_A_HI"]}, {v["FORBID_B_LO"], v["FORBID_B_HI"]}, {v["FORBID_C_LO"], v["FORBID_C_HI"]}, {v["FORBID_D_LO"], v["FORBID_D_HI"]}}
	for i, w := range want {
		pa := tab - loaderVA + loaderPhys + uint32(8*i)
		if lo, hi := uint64(c.r32(pa)), uint64(c.r32(pa+4)); lo != w[0] || hi != w[1] {
			t.Errorf("forbidden range %d in the program is %#x-%#x, layout.h says %#x-%#x", i, lo, hi, w[0], w[1])
		}
	}
	forbid := [][2]uint32{{0, 0xFFFFF}, {0x400000, 0x405FFF}, {0xC00000, 0xC3FFFF}, {0x3FE0000, 0xFFFFFFFF}}
	target := [][2]uint32{{0x10000, 0x10000 + synthImage - 1}, {0x2000, 0x2FFF}, {0xF000, 0xFFFF}}
	live := [][2]uint32{{0xF000, 0xFFFF}, {0x01100000, 0x01100FFF}, {0x01500000, 0x01500FFF}, {0x01800000, 0x018FFFFF}, {0x02800000, 0x02840000}}
	const lay, rl = 0x00F00000, 0x00F01000 // the struct lay and the ranges' arrays
	build := func(stage [2]uint32, win [2]uint32, f, tg, lv [][2]uint32) (int, uint32) {
		put := func(off uint32, rs [][2]uint32) {
			for i, r := range rs {
				c.w32(off+uint32(8*i), r[0])
				c.w32(off+uint32(8*i)+4, r[1])
			}
		}
		put(rl, f)
		put(rl+0x100, tg)
		put(rl+0x200, lv)
		for i, w := range []uint32{stage[0], stage[1], win[0], win[1], rl, uint32(len(f)), rl + 0x100, uint32(len(tg)), rl + 0x200, uint32(len(lv))} {
			c.w32(lay+uint32(4*i), w)
		}
		rc, err := c.call(p.fn(t, "layout_check"), lay, rl+0x300)
		if err != nil {
			t.Fatal(err)
		}
		return int(rc), c.r32(rl + 0x300)
	}
	win := [2]uint32{uint32(v["STAGE_WIN_LO"]), uint32(v["STAGE_WIN_HI"])}
	const ok, window, forb, targ, liv = 0, 1, 2, 3, 4
	type tc struct {
		name  string
		stage [2]uint32
		want  int
		idx   uint32
	}
	for _, x := range []tc{
		{"a good block", [2]uint32{0x01400000, 0x0145FFFF}, ok, 0},
		{"a block at the window's first byte", [2]uint32{0x01000000, 0x0105FFFF}, ok, 0},
		{"a block at the window's last byte", [2]uint32{0x03B90000, 0x03BFFFFF}, ok, 0},
		{"below the window", [2]uint32{0x00FF0000, 0x0104FFFF}, window, 0},
		{"above the window", [2]uint32{0x03BF0000, 0x03C0FFFF}, window, 0},
		{"backwards", [2]uint32{0x01400010, 0x01400000}, window, 0},
		{"on page 2", [2]uint32{0x00002000, 0x0000FFFF}, window, 0},
		{"on the 2BL's old area", [2]uint32{0x00400000, 0x0045FFFF}, window, 0},
		{"on the GPU's top 4 MB", [2]uint32{0x03FE0000, 0x0401FFFF}, window, 0},
		{"on a live page table", [2]uint32{0x01100000, 0x0115FFFF}, liv, 1},
		{"overlapping the screen buffer", [2]uint32{0x01880000, 0x018EFFFF}, liv, 3},
		{"on the loader", [2]uint32{0x02830000, 0x02870000}, liv, 4},
	} {
		rc, idx := build(x.stage, win, forbid, target, live)
		if rc != x.want || (rc != ok && rc != window && idx != x.idx) {
			t.Errorf("%s: rc %d index %d, want rc %d index %d", x.name, rc, idx, x.want, x.idx)
		}
	}
	// with a window wide enough that the forbidden and target lists are the ones that refuse
	wide := [2]uint32{0, 0xFFFFFFFF}
	for _, x := range []tc{
		{"in the first megabyte", [2]uint32{0x00080000, 0x000FFFFF}, forb, 0},
		{"on 0x400000", [2]uint32{0x003F0000, 0x0040FFFF}, forb, 1},
		{"on the splash area", [2]uint32{0x00C20000, 0x00C50000}, forb, 2},
		{"above 0x3FE0000", [2]uint32{0x04000000, 0x0400FFFF}, forb, 3},
		{"just above the first megabyte", [2]uint32{0x00100000, 0x00110000}, ok, 0}, // control: nothing there is forbidden
	} {
		rc, idx := build(x.stage, wide, forbid, target, live)
		if rc != x.want || (rc != ok && idx != x.idx) {
			t.Errorf("%s: rc %d index %d, want rc %d index %d", x.name, rc, idx, x.want, x.idx)
		}
	}
	// the copy targets as the only list: the block on the image's last byte, on page 2, on the page directory
	for _, x := range []tc{
		{"on the kernel image's last byte", [2]uint32{0x10000 + synthImage - 1, 0x10000 + synthImage + 0x1000}, targ, 0},
		{"on page 2", [2]uint32{0x2800, 0x2900}, targ, 1},
		{"on the page directory", [2]uint32{0xE000, 0xF000}, targ, 2},
		{"just above the image", [2]uint32{0x10000 + synthImage, 0x10000 + synthImage + 0xFFF}, ok, 0},
	} {
		rc, idx := build(x.stage, wide, nil, target, nil)
		if rc != x.want || (rc != ok && idx != x.idx) {
			t.Errorf("%s: rc %d index %d, want rc %d index %d", x.name, rc, idx, x.want, x.idx)
		}
	}
}

func probe1Layout(t *testing.T) map[string]uint64 {
	t.Helper()
	b, err := os.ReadFile(filepath.Join(src1Dir, "layout.h"))
	if err != nil {
		t.Fatal(err)
	}
	_, v, err := LayoutDefines(string(b))
	if err != nil {
		t.Fatal(err)
	}
	return v
}

// The numbers in layout.h: the window avoids what the kernel keeps, every 4 MB region the block may use does too, the largest block fits a region, and
// the parts of page 0 do not overlap.
func TestProbe1LayoutH(t *testing.T) {
	v := probe1Layout(t)
	need := func(n string) uint64 {
		x, ok := v[n]
		if !ok {
			t.Fatalf("layout.h has no %s", n)
		}
		return x
	}
	forbid := []rng{{"A", need("FORBID_A_LO"), need("FORBID_A_HI")}, {"B", need("FORBID_B_LO"), need("FORBID_B_HI")}, {"C", need("FORBID_C_LO"), need("FORBID_C_HI")},
		{"D", need("FORBID_D_LO"), need("FORBID_D_HI")}}
	for _, a := range []uint64{0x2000, 0xF000, 0x10000, 0x400000, 0x405FFF, 0xC00000, 0xC3FFFF, 0x3FE0000} {
		hit := false
		for _, f := range forbid {
			if a >= f.lo && a <= f.hi {
				hit = true
			}
		}
		if !hit {
			t.Errorf("address %#x (CONTRACT section 5) is not in a forbidden range", a)
		}
	}
	win := rng{"window", need("STAGE_WIN_LO"), need("STAGE_WIN_HI")}
	block := need("ST_IMAGE") + (need("FILE_MAX")+0xFFF)&^0xFFF + need("STAGE_SLACK")
	if block > 0x400000 {
		t.Errorf("the largest block (%#x) does not fit one 4 MB region", block)
	}
	for _, f := range forbid {
		if overlap(win, f) {
			t.Errorf("the staging window overlaps %s", f.name)
		}
	}
	for r := need("STAGE_REGION_FIRST"); r <= need("STAGE_REGION_LAST"); r++ {
		reg := rng{"region", r << 22, r<<22 + 0x3FFFFF}
		if reg.lo < win.lo || reg.hi > win.hi {
			t.Errorf("region %d is outside the window", r)
		}
	}
	// page 0 of the block
	parts := []rng{
		{"parameters", need("PB_MAGIC"), need("PB_HOLD_GOOD") + 3},
		{"GDT", need("PB_GDT"), need("PB_GDT") + 23},
		{"GDTR", need("PB_GDTR"), need("PB_GDTR") + 5},
		{"trampoline", need("TR_CODE"), need("TR_CODE") + need("TR_CODE_MAX") - 1},
		{"stack", need("PB_STACK_LOW"), need("PB_STACK_TOP") - 1},
		{"zero page", need("ST_ZERO"), need("ST_ZERO") + 0xFFF},
		{"record", need("ST_RECORD"), need("ST_RECORD") + need("REC_SIZE") - 1},
		{"file", need("ST_IMAGE"), need("ST_IMAGE") + need("FILE_MAX") - 1},
	}
	for i, a := range parts {
		for _, b := range parts[i+1:] {
			if overlap(a, b) {
				t.Errorf("%s and %s overlap", a.name, b.name)
			}
		}
	}
	// what the trampoline writes: the kernel image, page 2 and the page directory do not overlap each other, nor the trampoline's own place
	k := rng{"kernel", need("K_PHYS"), need("K_PHYS") + need("FILE_MAX") - 1}
	p2 := rng{"page 2", need("PAGE2_PHYS"), need("PAGE2_PHYS") + need("PAGE2_LEN") - 1}
	pd := rng{"page directory", need("PD_PHYS"), need("PD_PHYS") + need("PD_LEN") - 1}
	for _, pair := range [][2]rng{{k, p2}, {k, pd}, {p2, pd}} {
		if overlap(pair[0], pair[1]) {
			t.Errorf("%s and %s overlap", pair[0].name, pair[1].name)
		}
	}
	for _, f := range []rng{k, p2, pd} {
		if overlap(f, win) {
			t.Errorf("%s is inside the staging window", f.name)
		}
	}
	if need("REC_SIZE") != 0x2C4 || need("REC_VERSION") != 5 || need("REC_SHA_AT") != 0x2A0 || need("REC_SHA_END_AT") != 0x2C0 || need("REC_SHA_END_MAGIC") != 0x494B584F || need("REC_TIME_AT") != 0x294 || need("REC_TIME_END_AT") != 0x29C || need("REC_TIME_END_MAGIC") != 0x444B584F || need("REC_PARTS_AT") != 0x148 || need("REC_PART_TABLE") != 0x150 || need("REC_END_AT") != 0x290 ||
		need("REC_PARTS_MAGIC") != 0x504B584F || need("REC_END_MAGIC") != 0x454B584F || need("REC_PARTS_COUNT") != 8 || need("REC_PART_BYTES") != 40 || need("REC_TERM") != 0x544B584F || need("K_PHYS") != 0x10000 || need("K_BASE") != 0x80010000 || need("ARG_OXOS") != 0x534F584F || need("PD_PHYS") != 0xF000 {
		t.Error("a number of CONTRACT.md changed: re-read the contract")
	}
}

// ---- the file call, on the interpreter with the three kernel calls answered by the test ----

// kernelStubs puts the kernel's file calls where the thunk table points: reaching one ends in Go code that reads the stdcall arguments, like the
// kernel would, and returns. The code under test is the real read_kernel_file.
type fileCall struct {
	access, share, disp, opts uint32
	name                      string
	attr                      uint32
	readLen                   uint32
	closed                    bool
	readOff                   uint32 // the byte offset NtReadFile was given (0: none)
}

func (p p1) installKernel(t *testing.T, c *cpu, files map[string][]byte, calls *fileCall) {
	thunk := p.fn(t, "kthunk")
	slot := func(i int) uint32 { return thunk - loaderVA + loaderPhys + uint32(4*i) }
	const base = 0xFFF00000
	// order of imports: 13 common, then NtCreateFile, NtReadFile, NtClose
	c.w32(slot(13), base+0x10)
	c.w32(slot(14), base+0x20)
	c.w32(slot(15), base+0x30)
	c.stopAt = fileTrap(base, files, calls)
}

// fileTrap answers the three file calls of kfile.c at base+0x10 (NtCreateFile), +0x20 (NtReadFile) and +0x30 (NtClose) from the files given (names in lower case)
// and records what was asked. Used by probe1's tests (through its thunk table) and the cave's (through its export table, #827).
func fileTrap(base uint32, files map[string][]byte, calls *fileCall) func(c *cpu) bool {
	var cur []byte
	return func(c *cpu) bool {
		if c.eip < base || c.eip >= base+0x100 {
			return false
		}
		ret := c.ld(c.r[esp], 4)
		arg := func(i int) uint32 { return c.ld(c.r[esp]+4+uint32(4*i), 4) }
		switch c.eip {
		case base + 0x10: // NtCreateFile(h*, access, oattr*, iosb*, alloc, attrs, share, disp, opts)
			oa := arg(2)
			as := c.ld(oa+4, 4)
			n := c.ld(as, 2)
			name := string(c.mem[c.ld(as+4, 4) : c.ld(as+4, 4)+n])
			calls.name = name
			calls.attr = c.ld(oa+8, 4)
			calls.access, calls.share, calls.disp, calls.opts = arg(1), arg(6), arg(7), arg(8)
			f, ok := files[strings.ToLower(name)]
			if !ok {
				c.r[eax] = 0xC0000034 // STATUS_OBJECT_NAME_NOT_FOUND
			} else {
				cur = f
				c.st(arg(0), 4, 0x1234)
				c.r[eax] = 0
			}
			c.r[esp] += 4 + 4*9
		case base + 0x20: // NtReadFile(h, ev, apc, ctx, iosb*, buf, len, off*)
			calls.readLen = arg(6)
			data := cur
			if off := arg(7); off != 0 { // a LARGE_INTEGER byte offset (#827: the cave reads the kernel from inside the game's xbe)
				calls.readOff = c.ld(off, 4)
				if c.ld(off+4, 4) != 0 || int(calls.readOff) > len(cur) {
					c.fail("NtReadFile offset %#x:%#x", c.ld(off+4, 4), calls.readOff)
				} else {
					data = cur[calls.readOff:]
				}
			}
			n := uint32(len(data))
			if arg(6) < n {
				n = arg(6)
			}
			copy(c.mem[arg(5):], data[:n])
			c.st(arg(4)+4, 4, n)
			c.r[eax] = 0
			c.r[esp] += 4 + 4*8
		case base + 0x30:
			calls.closed = arg(0) == 0x1234
			c.r[eax] = 0
			c.r[esp] += 4 + 4
		}
		c.eip = ret
		return false
	}
}

func TestProbe1ReadsReadOnlyFromItsOwnFolder(t *testing.T) {
	k := synthKernel(synthImage, 8)
	p := buildP1(t, k)
	folder := "\\Device\\Harddisk0\\Partition2\\Games\\Halo720\\"
	const fol, nm, buf, got = 0x00800000, 0x00800400, 0x00900000, 0x00F00000
	for _, f := range []struct {
		name string
		data []byte
	}{{"oxos_probe1_kernel.bin", k}, {"oxos_probe1_keys.bin", testKeys}} {
		c := p.machine(t)
		var fc fileCall
		p.installKernel(t, c, map[string][]byte{strings.ToLower(folder + f.name): f.data}, &fc)
		copy(c.mem[fol:], folder)
		copy(c.mem[nm:], f.name)
		rc, err := c.call(p.fn(t, "read_boot_file"), fol, uint32(len(folder)), nm, uint32(len(f.name)), buf, uint32(len(f.data)+1), got)
		if err != nil {
			t.Fatal(err)
		}
		if rc != 0 || c.r32(got) != uint32(len(f.data)) || !bytes.Equal(c.mem[buf:buf+uint32(len(f.data))], f.data) {
			t.Fatalf("%s: read: status %#x got %d", f.name, rc, c.r32(got))
		}
		if fc.name != folder+f.name {
			t.Errorf("opened %q, want %q", fc.name, folder+f.name)
		}
		if fc.access != 0x80100000 || fc.access&0x40000002 != 0 { // GENERIC_READ|SYNCHRONIZE; not GENERIC_WRITE, not FILE_WRITE_DATA
			t.Errorf("access %#x is not read-only", fc.access)
		}
		if fc.disp != 1 {
			t.Errorf("disposition %d is not FILE_OPEN", fc.disp)
		}
		if fc.share != 1 || fc.opts != 0x60 || fc.attr != 0x40 || fc.readLen != uint32(len(f.data)+1) || !fc.closed {
			t.Errorf("call: %+v", fc)
		}
	}
	// the names the loader uses are the ones layout.h gives
	lay, _ := os.ReadFile(filepath.Join(src1Dir, "layout.h"))
	for _, n := range []string{`"oxos_probe1_kernel.bin"`, `"oxos_probe1_keys.bin"`} {
		if !strings.Contains(string(lay), n) {
			t.Errorf("layout.h does not name %s", n)
		}
	}
	// a missing file: the status comes back, nothing was read
	c := p.machine(t)
	var fc fileCall
	p.installKernel(t, c, map[string][]byte{}, &fc)
	copy(c.mem[fol:], folder)
	copy(c.mem[nm:], "oxos_probe1_kernel.bin")
	rc, err := c.call(p.fn(t, "read_boot_file"), fol, uint32(len(folder)), nm, 22, buf, 100, got)
	if err != nil {
		t.Fatal(err)
	}
	if rc != 0xC0000034 || c.r32(got) != 0 || fc.readLen != 0 {
		t.Errorf("missing file: status %#x got %d read %d", rc, c.r32(got), fc.readLen)
	}
}

// ---- the stage builder and the trampoline: one run from stage_build to the call into the kernel ----

type smbWrite struct{ reg, val uint32 }

type handoff struct {
	c        *cpu
	ph, fb   uint32
	k        []byte
	sha      [32]byte // the kernel file's SHA-256 the stage was built with
	allow    [][2]uint32 // more of memory the code that built the stage may have written (the cave's kthunk table and its swap_in at 0xF00000)
	stack    uint32   // how much of the stack's top the code that built the stage may have used (0: 0x100)
	writes   []smbWrite
	ports    map[uint16]int
	snapshot []byte
}

const (
	hPh      = 0x01400000
	hFb      = 0x01800000
	hFbDW    = 0x1000
	hEntry   = 0x80011234
	hJunk    = 0xA5
	fillJump = 0x00000000 // black: nothing is shown when the kernel is called
	fillBad  = 0x00E00000
	fillPG   = 0x000000E0
	hGame    = `\Device\Harddisk0\Partition2\Games\Halo\default.xbe`
	hTimeLo  = 0x89ABCDEF // the host's system time handed to stage_build (a made-up value: the test only checks that it arrives in the record)
	hTimeHi  = 0x01DC0123
)

var hSha = [32]byte{0xA0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 0xBF}

// setupHandoff builds the stage with the real stage_build around a synthetic file, with junk in every place the trampoline writes.
func (p p1) setupHandoff(t *testing.T, bssLen uint32) *handoff {
	return p.setupHandoffSha(t, bssLen, hSha)
}

// newHandoff is the machine with the synthetic kernel file and key block staged at hPh and junk in every place the trampoline writes; the snapshot is taken.
func (p p1) newHandoff(t *testing.T, sha [32]byte) *handoff {
	c := p.machine(t)
	k := synthKernel(synthImage, 10)
	h := &handoff{c: c, ph: hPh, fb: hFb, k: k, sha: sha, ports: map[uint16]int{}}
	copy(c.mem[hPh+0x3000:], k) // ST_IMAGE: the kernel file as read
	copy(c.mem[hPh+0x2400:], testKeys) // ST_KEYS: the key block file as read
	for _, r := range [][2]uint32{{0x2000, 0x1000}, {0xF000, 0x1000}, {0x10000, synthImage + 0x400}, {hFb, hFbDW * 4}} {
		for i := uint32(0); i < r[1]; i++ {
			c.mem[r[0]+i] = hJunk
		}
	}
	c.cr[4] = 0x10
	h.snapshot = append([]byte(nil), c.mem...)
	return h
}

func (p p1) setupHandoffSha(t *testing.T, bssLen uint32, sha [32]byte) *handoff {
	h := p.newHandoff(t, sha)
	c := h.c
	// the stage args struct at 0x00F00000: P, ph, entry, image_len, bss_len, fb_phys, fb_dwords, fill_jump, fill_bad, fill_pg, game, game_len
	const sa = 0x00F00000
	copy(c.mem[sa+0x40:], hGame)
	copy(c.mem[sa+0x380:], sha[:]) // the kernel file's SHA-256, a made-up value: the test checks that it arrives in the record
	for n, e := range hostTable() { // the host's partitions, as parts.c leaves them (struct host_part, 40 bytes each)
		for i, v := range e {
			c.w32(sa+0x200+uint32(40*n+4*i), v)
		}
	}
	for i, v := range []uint32{hPh, hPh, hEntry, synthImage, bssLen, hFb, hFbDW, fillJump, fillBad, fillPG, sa + 0x40, uint32(len(hGame)), sa + 0x200, hTimeLo, hTimeHi, sa + 0x380} {
		c.w32(sa+uint32(4*i), v)
	}
	rc, err := c.call(p.fn(t, "stage_build"), sa)
	if err != nil {
		t.Fatal(err)
	}
	if rc != 0 {
		t.Fatalf("stage_build returned %d", rc)
	}
	h.installIO()
	return h
}

// installIO answers the ports the trampoline may use (the PM timer and the SMC's SMBus registers) and fails on any other.
func (h *handoff) installIO() {
	c := h.c
	c.io = func(write bool, port uint16, size int, val uint32) uint32 {
		h.ports[port]++
		switch {
		case !write && port == 0x8008:
			return uint32(c.steps) * 4000 // the PM timer runs fast, so the waits end
		case !write && port == 0xC000:
			return 0x10 // SMBus: transaction complete
		case write && port == 0xC000, write && port == 0xC004, write && port == 0xC006, write && port == 0xC008:
			if port == 0xC004 && val != 0x20 {
				c.fail("SMBus address %#x written: only the SMC (0x20) may be", val)
			}
			if port == 0xC008 {
				h.writes = append(h.writes, smbWrite{reg: val})
			}
			if port == 0xC006 && len(h.writes) > 0 {
				h.writes[len(h.writes)-1].val = val
			}
			return 0
		case write && port == 0xC002:
			if val != 0x0A {
				c.fail("SMBus control %#x written", val)
			}
			return 0
		}
		c.fail("port %#x (write %v, size %d) is not one the trampoline may use", port, write, size)
		return 0
	}
}

// enter runs the trampoline from its staged copy, entered the way the loader enters it: a near call with the block's address on the stack.
func (h *handoff) enter(budget int) {
	c := h.c
	c.push(h.ph)
	c.push(0xDEAD0000) // the return address of the call, never used
	c.eip = h.ph + 0x100
	c.stopAt = func(c *cpu) bool { return c.eip >= 0x80000000 }
	c.run(budget)
}

func TestProbe1TrampolineHandsOver(t *testing.T) {
	p := buildP1(t, synthKernel(synthImage, 10))
	checkHandsOver(t, p.setupHandoff(t, 0x100), 0x100)
}

// checkHandsOver runs the staged trampoline and checks the entry state of CONTRACT.md section 4, the record and everything the hand-over writes (bssLen: what the
// stage was built to clear above the image). Shared by probe1's stage and the game's cave's (#827).
func checkHandsOver(t *testing.T, h *handoff, bssLen uint32) {
	c := h.c
	h.enter(500_000_000)
	if c.err != nil {
		t.Fatal(c.err)
	}
	v := probe1Layout(t)
	// the entry state of CONTRACT.md section 4
	if c.eip != hEntry {
		t.Errorf("called %#x, want %#x", c.eip, uint32(hEntry))
	}
	if c.cr[0] != 0x80010031 || c.cr[3] != 0xF000 || c.cr[4]&0x610 != 0x610 {
		t.Errorf("CR0 %#x CR3 %#x CR4 %#x", c.cr[0], c.cr[3], c.cr[4])
	}
	if c.seg[1] != 0x08 || c.seg[3] != 0x10 || c.seg[0] != 0x10 || c.seg[2] != 0x10 || c.seg[4] != 0x10 || c.seg[5] != 0x10 {
		t.Errorf("segments es %#x cs %#x ss %#x ds %#x fs %#x gs %#x", c.seg[0], c.seg[1], c.seg[2], c.seg[3], c.seg[4], c.seg[5])
	}
	if c.gdtrBase != hPh+0x80 || c.gdtrLim != 23 {
		t.Errorf("GDTR %#x:%#x", c.gdtrBase, c.gdtrLim)
	}
	gdt := c.mem[hPh+0x80 : hPh+0x98]
	if binary.LittleEndian.Uint64(gdt[8:]) != 0x00CF9A000000FFFF || binary.LittleEndian.Uint64(gdt[16:]) != 0x00CF92000000FFFF || binary.LittleEndian.Uint64(gdt) != 0 {
		t.Errorf("GDT % x", gdt)
	}
	sp := c.r[esp]
	if sp < hPh+uint32(v["PB_STACK_LOW"]) || sp+16 > hPh+uint32(v["PB_STACK_TOP"]) {
		t.Errorf("ESP %#x is not in the block's stack page", sp)
	}
	keys, rec := c.r32(sp+8), c.r32(sp+12)
	if c.r32(sp+4) != 0x534F584F || keys != hPh+0x2400 || rec != hPh+0x2000 {
		t.Errorf("arguments %#x %#x %#x", c.r32(sp+4), keys, rec)
	}
	if keys&3 != 0 || keys < 0x100000 || keys > 0x0FFFFFFF || rec&3 != 0 || rec < 0x100000 || rec > 0x04000000-0x2C4 {
		t.Errorf("key block %#x or record %#x outside what the kernel accepts", keys, rec)
	}
	if !bytes.Equal(c.mem[keys:keys+uint32(len(testKeys))], testKeys) {
		t.Error("the key block pointer does not point at the file's tail")
	}
	if c.r32(rec) != 0x464B584F || c.r32(rec+4) != rec || c.r32(rec+8) != 5 || c.r32(rec+12) != 0 || c.r32(rec+16) != 0 {
		t.Errorf("record header % x", c.mem[rec:rec+20])
	}
	if got := string(bytes.TrimRight(c.mem[rec+0x14:rec+0x2C], "\x00")); got != "H720 probe1 loader" || len(got) > 23 {
		t.Errorf("record text %q", got)
	}
	for _, b := range c.mem[rec+0x2C : rec+0x3C] {
		if b != 0 {
			t.Errorf("record tail is not zero: % x", c.mem[rec+0x2C:rec+0x3C])
			break
		}
	}
	// version 3: Length, PathLength, Path (NUL-terminated, the rest zero), Terminator 'OXKT', the partition table, 'OXKE'; the kernel's checks
	// (kernel/src/titles/hand_over_record.h)
	if c.r32(rec+0x3C) != 0x2C4 || c.r32(rec+0x40) != uint32(len(hGame)) || c.r32(rec+0x144) != 0x544B584F {
		t.Errorf("record length %#x, path length %d, terminator %#x", c.r32(rec+0x3C), c.r32(rec+0x40), c.r32(rec+0x144))
	}
	if got := string(c.mem[rec+0x44 : rec+0x44+uint32(len(hGame))]); got != hGame {
		t.Errorf("record path %q", got)
	}
	for _, b := range c.mem[rec+0x44+uint32(len(hGame)) : rec+0x144] {
		if b != 0 {
			t.Error("the path is not followed by zeros")
			break
		}
	}
	// the table: 'OXKP', 8, eight entries as handed in (entry 0 and the reserved words zero whatever was passed), 'OXKE' last
	if c.r32(rec+0x148) != 0x504B584F || c.r32(rec+0x14C) != 8 || c.r32(rec+0x290) != 0x454B584F {
		t.Errorf("table magic %#x count %d end %#x", c.r32(rec+0x148), c.r32(rec+0x14C), c.r32(rec+0x290))
	}
	// version 4 (#805): the host's system time after the table's end mark, then 'OXKD' (kernel: HandOverSystemTime)
	if c.r32(rec+0x294) != hTimeLo || c.r32(rec+0x298) != hTimeHi || c.r32(rec+0x29C) != 0x444B584F {
		t.Errorf("record time %#x:%#x end %#x, want %#x:%#x end 0x444b584f", c.r32(rec+0x298), c.r32(rec+0x294), c.r32(rec+0x29C), hTimeHi, hTimeLo)
	}
	// version 5 (#817): the kernel file's SHA-256 handed in, then 'OXKI' (kernel: HandOverKernelSha)
	if !bytes.Equal(c.mem[rec+0x2A0:rec+0x2C0], h.sha[:]) || c.r32(rec+0x2C0) != 0x494B584F {
		t.Errorf("record SHA % x end %#x, want % x end 0x494b584f", c.mem[rec+0x2A0:rec+0x2C0], c.r32(rec+0x2C0), h.sha[:])
	}
	for n, e := range hostTable() {
		for i, v := range e {
			want := v
			if n == 0 || i == 7 || i == 9 {
				want = 0
			}
			if got := c.r32(rec + 0x150 + uint32(40*n+4*i)); got != want {
				t.Errorf("entry %d word %d is %#x, want %#x", n, i, got, want)
			}
		}
	}
	// the kernel at 0x10000 is the file's image, byte for byte; the bss above it is cleared (junk was there); page 2 is zero; the page directory
	if !bytes.Equal(c.mem[0x10000:0x10000+synthImage], h.k[:synthImage]) {
		t.Error("the copy at 0x10000 differs from the file's image")
	}
	for _, b := range c.mem[0x10000+synthImage : 0x10000+synthImage+bssLen] {
		if b != 0 {
			t.Error("the bss was not cleared")
			break
		}
	}
	if c.mem[0x10000+synthImage+bssLen] != hJunk {
		t.Error("the bss clear went past its length")
	}
	for _, b := range c.mem[0x2000:0x3000] {
		if b != 0 {
			t.Error("page 2 is not zero")
			break
		}
	}
	for i := uint32(0); i < 1024; i++ {
		var want uint32
		switch {
		case i < 0x40, i >= 0x200 && i < 0x240:
			want = (i & 0x3F) << 22 | 0xE3
		case i == 0x300:
			want = 0xF063
		case i >= 0x3F4 && i <= 0x3F7:
			want = 0xFD000000 + (i-0x3F4)<<22 | 0xFB // 0xFD0000FB, 0xFD4000FB, 0xFD8000FB, 0xFDC000FB
		case i == 0x3FF:
			want = 0xFFC000E3
		}
		if got := c.r32(0xF000 + 4*i); got != want {
			t.Errorf("page directory entry %#x is %#x, want %#x", i, got, want)
			break
		}
	}
	// the signs right before the jump: LED pattern (register 7 = 1, register 8 = the jump pattern) and the screen colour; no power cycle
	if len(h.writes) != 2 || h.writes[0] != (smbWrite{7, 1}) || h.writes[1] != (smbWrite{8, 0xF5}) {
		t.Errorf("SMC writes %v", h.writes)
	}
	for i := uint32(0); i < hFbDW; i++ {
		if c.r32(hFb+4*i) != fillJump {
			t.Errorf("screen word %d is %#x, not the jump colour", i, c.r32(hFb+4*i))
			break
		}
	}
	if c.fninit != 1 || c.clts != 1 || c.wbinvd < 2 || c.r32(hPh+uint32(v["PB_RESULT"])) != 2 {
		t.Errorf("fninit %d clts %d wbinvd %d result %d", c.fninit, c.clts, c.wbinvd, c.r32(hPh+uint32(v["PB_RESULT"])))
	}
	if c.df {
		t.Error("the direction flag is set at the call")
	}
	// nothing else in memory changed: only the block, the kernel and its bss, page 2, the directory, the screen
	allowed := [][2]uint32{{hPh, hPh + 0x3000 + 0x1000}, {0x2000, 0x3000}, {0xF000, 0x10000}, {0x10000, 0x10000 + synthImage + bssLen}, {hFb, hFb + 4*hFbDW},
		{0x00F00000, 0x00F00400}, {stackTop - max(h.stack, 0x100), stackTop}}
	allowed = append(allowed, h.allow...)
	diffOutside(t, h.snapshot, c.mem, allowed)
	// the ports: only the SMC's SMBus registers and the PM timer were used
	for port := range h.ports {
		switch port {
		case 0x8008, 0xC000, 0xC002, 0xC004, 0xC006, 0xC008:
		default:
			t.Errorf("port %#x used", port)
		}
	}
}

func diffOutside(t *testing.T, before, after []byte, allowed [][2]uint32) {
	t.Helper()
	i := 0
	for i < len(before) {
		if before[i] == after[i] {
			i++
			continue
		}
		in := false
		for _, a := range allowed {
			if uint32(i) >= a[0] && uint32(i) < a[1] {
				in = true
			}
		}
		if !in {
			t.Errorf("memory changed at %#x outside everything the trampoline may write", i)
			return
		}
		i++
	}
}

// A copy that does not check out ends in a red screen, the LED pattern, and the SMC power cycle: the kernel is never called.
func TestProbe1TrampolineRefusesABadCopy(t *testing.T) {
	p := buildP1(t, synthKernel(synthImage, 10))
	v := probe1Layout(t)
	for name, mutate := range map[string]func(h *handoff){
		"checksum differs": func(h *handoff) { h.c.w32(hPh+uint32(v["PB_SUM"]), h.c.r32(hPh+uint32(v["PB_SUM"]))^1) },
		"page 2 not zero":  func(h *handoff) { h.c.mem[hPh+uint32(v["ST_ZERO"])+0x10] = 1 },
	} {
		t.Run(name, func(t *testing.T) {
			h := p.setupHandoff(t, 0)
			mutate(h)
			h.enter(500_000_000)
			c := h.c
			if c.err == nil || !strings.Contains(c.err.Error(), "hlt") {
				t.Fatalf("the run must end on the stop loop after the power cycle write, got %v", c.err)
			}
			if c.eip >= 0x80000000 {
				t.Fatal("the kernel was called")
			}
			if c.r32(hPh+uint32(v["PB_RESULT"])) != 3 {
				t.Errorf("result %d, want 3", c.r32(hPh+uint32(v["PB_RESULT"])))
			}
			want := []smbWrite{{7, 1}, {8, 0xF0}, {2, 0x40}}
			if len(h.writes) != 3 || h.writes[0] != want[0] || h.writes[1] != want[1] || h.writes[2] != want[2] {
				t.Errorf("SMC writes %v, want %v", h.writes, want)
			}
			for i := uint32(0); i < hFbDW; i++ {
				if c.r32(hFb+4*i) != fillBad {
					t.Errorf("screen word %d is %#x, not red", i, c.r32(hFb+4*i))
					break
				}
			}
			if c.cr[3] == 0xF000 && c.cr[0] == 0x80010031 {
				t.Error("paging was switched on again after the failed check")
			}
		})
	}
}

// With a real kernel file on this machine, the same file check runs on it. The file holds keys: nothing of it is printed.
func TestRealKernelFileIfPresent(t *testing.T) {
	path := filepath.Join("..", "..", "..", "..", "agent", "oxos", "probe1", "oxos_probe1_kernel.bin")
	k, err := os.ReadFile(path)
	if err != nil {
		t.Skip("no real kernel file at agent/oxos/probe1/oxos_probe1_kernel.bin on this machine: nothing to check (the file is never in the repository)")
	}
	p := buildP1(t, k)
	c := p.machine(t)
	const fbuf, ebuf, kbuf = 0x00900000, 0x03000000, 0x03001000
	if len(k) > 0x200000 {
		t.Fatalf("the file is %d bytes: over the loader's limit", len(k))
	}
	copy(c.mem[fbuf:], k)
	sum := sha256.Sum256(k)
	c.w32(ebuf, uint32(len(k)))
	copy(c.mem[ebuf+4:], sum[:])
	rc, err := c.call(p.fn(t, "kfile_check"), fbuf, uint32(len(k)), ebuf, kbuf)
	if err != nil {
		t.Fatal(err)
	}
	if rc != 0 {
		t.Fatalf("kfile_check on the real file: %d (1 size, 2 hash, 3 header)", rc)
	}
	t.Logf("real kernel file: %d bytes, SizeOfImage %d, entry %#x", len(k), c.r32(kbuf), c.r32(kbuf+4))
}

// The game is found from the loader's own path alone: <game folder>h720dev\xbx\ gives <game folder>default.xbe, on any partition and below any folders,
// whatever the case; anything else is refused (probe1/game.c).
func TestProbe1FindsTheGameFromItsOwnPath(t *testing.T) {
	p := buildP1(t, synthKernel(synthImage, 8))
	const pathAt, outAt, folAt = 0x00800000, 0x00800400, 0x00800800
	cases := []struct {
		folder, game string // the loader's folder (ending in a backslash); "" for a refusal
	}{
		{`\Device\Harddisk0\Partition2\Games\Halo\h720dev\xbx\`, `\Device\Harddisk0\Partition2\Games\Halo\default.xbe`},
		{`\Device\Harddisk0\Partition1\H720DEV\XBX\`, `\Device\Harddisk0\Partition1\default.xbe`},
		{`\device\harddisk0\partition2\a\b\c\d\h720Dev\Xbx\`, `\device\harddisk0\partition2\a\b\c\d\default.xbe`},
		{`\Device\Harddisk0\Partition2\Games\Halo\xbx\`, ""},                  // not below h720dev
		{`\Device\Harddisk0\Partition2\Games\Halo\h720dev\`, ""},              // no xbx
		{`\Device\Harddisk0\Partition2\Games\Halo\h720dev\xbx\sub\`, ""},      // deeper
		{`\Device\Harddisk0\Partition2\Games\Halo\h720dev2\xbx\`, ""},         // a longer name
		{`\Device\Harddisk0\Partition2\Games\Halo\h720de\xbx\`, ""},           // a shorter one
		{`\Device\CdRom0\Games\Halo\h720dev\xbx\`, ""},                        // not the hard disk
		{`\Device\Harddisk0\h720dev\xbx\`, ""},                                // no partition and no game folder
		{`\Device\Harddisk0\Partition2\h720dev\xbx\`, `\Device\Harddisk0\Partition2\default.xbe`}, // the partition's root
	}
	for _, x := range cases {
		c := p.machine(t)
		for i := uint32(0); i < 0x400; i++ {
			c.mem[outAt+i] = 0xEE
		}
		path := x.folder + "probe1.xbe"
		copy(c.mem[pathAt:], path)
		c.mem[pathAt+uint32(len(path))] = 0
		rc, err := c.call(p.fn(t, "game_from_loader"), pathAt, uint32(len(x.folder)), outAt, 256, folAt)
		if err != nil {
			t.Fatal(err)
		}
		if x.game == "" {
			if rc != 0 || c.mem[outAt] != 0 {
				t.Errorf("%q: returned %d, out %q: want a refusal", x.folder, rc, c.mem[outAt:outAt+8])
			}
			continue
		}
		got := string(c.mem[outAt : outAt+uint32(len(x.game))])
		if rc != uint32(len(x.game)) || got != x.game || c.mem[outAt+uint32(len(x.game))] != 0 {
			t.Errorf("%q: returned %d, game %q, want %q", x.folder, rc, got, x.game)
		}
		if gf := c.r32(folAt); gf != uint32(len(x.game)-len("default.xbe")) {
			t.Errorf("%q: game folder length %d", x.folder, gf)
		}
	}
	// a path that does not fit the record is refused, not cut
	c := p.machine(t)
	long := `\Device\Harddisk0\Partition2\` + strings.Repeat("a", 230) + `\h720dev\xbx\`
	copy(c.mem[pathAt:], long+"probe1.xbe")
	rc, err := c.call(p.fn(t, "game_from_loader"), pathAt, uint32(len(long)), outAt, 256, folAt)
	if err != nil || rc != 0 {
		t.Errorf("too long: returned %d (%v)", rc, err)
	}
}
