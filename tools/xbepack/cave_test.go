package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/binary"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"testing"
)

// Tests of the swap code the game's cave carries (#827, #806 S4c). src/dev/swap.c includes the loader's own sources (check.c, live.c, stage.c, kfile.c) and the
// trampoline's bytes (tramp_blob.h); testdata/cave_swap.c compiles that file as the cave does, around a fake kernel, and the same x86 interpreter that runs probe1's
// code runs it. The kernel file is synthetic, the pin is made from them (-DKS_SIZE, -DKS_H0..7 as the h7 build gives the cave).

const (
	caveSrc  = "testdata/cave_swap.c"
	trapBase = 0xFFF00000
)

// buildCave compiles and links the harness for a pinned kernel file.
func buildCave(t *testing.T, kernel []byte) p1 { return buildCavePin(t, kernel, true) }

// buildCavePin: pin false is a build that carries no kernel pin (h7 build --no-kernel: no -DKS_SIZE).
func buildCavePin(t *testing.T, kernel []byte, pin bool) p1 {
	t.Helper()
	tl := tools(t)
	dir := t.TempDir()
	sum := sha256.Sum256(kernel)
	args := []string{"-std=gnu11", "-O2", "-Wall", "-ffreestanding", "-fno-pic", "-fno-pie", "-fno-stack-protector", "-fno-asynchronous-unwind-tables", "-fno-builtin",
		"-fno-tree-loop-distribute-patterns", "-march=i686", "-mno-mmx", "-mno-sse", "-mno-sse2", "-mno-80387", "-DDETCTR", "-DTELEM"}
	if pin {
		args = append(args, fmt.Sprintf("-DKS_SIZE=%d", len(kernel)))
		for i := 0; i < 8; i++ {
			args = append(args, fmt.Sprintf("-DKS_H%d=0x%08xu", i, binary.BigEndian.Uint32(sum[4*i:])))
		}
	}
	o := filepath.Join(dir, "cave.o")
	args = append(args, "-c", "-o", o, caveSrc)
	if _, err := run(tl.CC, args...); err != nil {
		t.Fatal(err)
	}
	elfPath := filepath.Join(dir, "cave.elf")
	if _, err := run(tl.LD, "-m", "elf_i386", "-T", filepath.Join(src1Dir, "probe1.ld"), "-nostdlib", "-z", "max-page-size=0x1000", "-o", elfPath, o); err != nil {
		t.Fatal(err)
	}
	segs, sym, err := loadSegs(elfPath)
	if err != nil {
		t.Fatal(err)
	}
	return p1{dir, elfPath, segs, sym}
}

// fakeKernel answers the harness's trap addresses: the file calls through fileTrap, the memory calls from the test's own maps, anything else fails.
type fakeKernel struct {
	calls fileCall
	file  func(c *cpu) bool
	hits  map[uint32]int
	valid func(va uint32) bool
	phys  func(va uint32) uint32
	alloc func(bytes, lo, hi uint32) uint32
}

func newFakeKernel(files map[string][]byte) *fakeKernel {
	k := &fakeKernel{hits: map[uint32]int{}}
	k.file = fileTrap(trapBase, files, &k.calls)
	k.valid = func(va uint32) bool { return va < memSize }
	k.phys = func(va uint32) uint32 { return va }
	return k
}

func (k *fakeKernel) install(c *cpu) {
	c.stopAt = func(c *cpu) bool {
		if c.eip < trapBase {
			return false
		}
		k.hits[c.eip]++
		ret := c.ld(c.r[esp], 4)
		arg := func(i int) uint32 { return c.ld(c.r[esp]+4+uint32(4*i), 4) }
		switch c.eip {
		case trapBase + 0x40: // MmAllocateContiguousMemoryEx(bytes, lowest, highest, align, protect)
			c.r[eax] = k.alloc(arg(0), arg(1), arg(2))
			c.r[esp] += 4 + 4*5
			c.eip = ret
		case trapBase + 0x50: // MmGetPhysicalAddress(va)
			c.r[eax] = k.phys(arg(0))
			c.r[esp] += 4 + 4
			c.eip = ret
		case trapBase + 0x60: // MmIsAddressValid(va): the answer is AL
			c.r[eax] = 0
			if k.valid(arg(0)) {
				c.r[eax] = 1
			}
			c.r[esp] += 4 + 4
			c.eip = ret
		case trapBase + 0x10, trapBase + 0x20, trapBase + 0x30:
			return k.file(c)
		default:
			c.fail("the cave called a kernel entry it may not (trap %#x)", c.eip)
			return true
		}
		return false
	}
}

// swap_in, as src/dev/swap.c lays it out: all words.
const (
	siStageVA = iota
	siStagePh
	siStageBytes
	siImageLen
	siCR3
	siSelfmap
	siPde
	siGdtBase
	siGdtLim
	siIdtBase
	siIdtLim
	siFbLo
	siFbBytes
	siImgVA
	siImgBytes
	siSP
	siFillJump
	siFillBad
	siFillPG
	siGame
	siGameLen
	siParts
	siTimeLo
	siTimeHi
)

const (
	caveIn    = 0x00F00000 // the swap_in struct
	caveWhich = 0x00F00340
	caveGame  = 0x00F00100
	caveParts = 0x00F00200
)

// caveHandoff stages a synthetic machine and runs the cave's swap_prepare on it (edit changes the swap_in words before the call): the handoff and swap_prepare's result.
func (p p1) caveHandoff(t *testing.T, sha [32]byte, k *fakeKernel, edit func(w map[int]uint32)) (*handoff, uint32) {
	t.Helper()
	h := p.newHandoff(t, sha)
	h.stack = 0x4000
	kt := p.fn(t, "kthunk") - loaderVA + loaderPhys
	h.allow = [][2]uint32{{kt, kt + 4*20}} // swap_bind fills the thunk table
	c := h.c
	k.install(c)
	if _, err := c.call(p.fn(t, "swap_bind")); err != nil {
		t.Fatal(err)
	}
	copy(c.mem[caveGame:], hGame)
	for n, e := range hostTable() {
		for i, v := range e {
			c.w32(caveParts+uint32(40*n+4*i), v)
		}
	}
	w := map[int]uint32{
		siStageVA: hPh, siStagePh: hPh, siStageBytes: 0x3000 + synthImage + 0x1000, siImageLen: synthImage,
		siCR3: 0x00700000, siSelfmap: 0,
		siGdtBase: 0x00800000, siGdtLim: 0x1F, siIdtBase: 0x00801000, siIdtLim: 0x7FF,
		siFbLo: hFb, siFbBytes: hFbDW * 4, siImgVA: loaderVA, siImgBytes: 0x4000, siSP: stackTop - 0x200,
		siFillJump: fillJump, siFillBad: fillBad, siFillPG: fillPG, siGame: caveGame, siGameLen: uint32(len(hGame)), siParts: caveParts,
		siTimeLo: hTimeLo, siTimeHi: hTimeHi,
	}
	if edit != nil {
		edit(w)
	}
	for i, v := range w {
		c.w32(caveIn+uint32(4*i), v)
	}
	rc, err := c.call(p.fn(t, "swap_prepare"), caveIn, caveWhich)
	if err != nil {
		t.Fatal(err)
	}
	h.installIO()
	return h, rc
}

// the loader's image is where the host kernel keeps it: virtual 0x10000, physical loaderPhys
func caveMap(k *fakeKernel) {
	k.phys = func(va uint32) uint32 {
		if va >= loaderVA && va < loaderVA+0x100000 {
			return va - loaderVA + loaderPhys
		}
		return va
	}
}

func TestTrampBlobIsCurrent(t *testing.T) {
	t.Parallel()
	tl := tools(t)
	b, err := TrampBlob(tl, src1Dir, t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	got, err := os.ReadFile(filepath.Join(src1Dir, "tramp_blob.h"))
	if err != nil {
		t.Fatal(err)
	}
	if string(got) != TrampBlobHeader(b) {
		t.Error("loader/probe1/tramp_blob.h is not what tramp.asm assembles to: run `xbepack tramp-blob` (go run ./tools/xbepack tramp-blob) and commit the file")
	}
	if bytes.Contains(got, []byte("\r")) {
		t.Error("tramp_blob.h has CR bytes")
	}
}

// the flat binary the cave carries is the same bytes as probe1's linked trampoline
func TestTrampBlobIsProbe1sText(t *testing.T) {
	t.Parallel()
	tl := tools(t)
	b, err := TrampBlob(tl, src1Dir, t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	p := buildP1(t, synthKernel(synthImage, 3))
	c := p.machine(t)
	lo, hi := p.fn(t, "tramp_start"), p.fn(t, "tramp_end")
	if int(hi-lo) != len(b) {
		t.Fatalf("probe1's trampoline is %d bytes, the flat binary %d", hi-lo, len(b))
	}
	if !bytes.Equal(c.mem[lo-loaderVA+loaderPhys:hi-loaderVA+loaderPhys], b) {
		t.Error("probe1's linked trampoline differs from the flat binary: it has a relocation or a different encoding")
	}
}

// the stage block the cave builds is byte for byte probe1's for the same inputs: page 0 (parameters, GDT, trampoline), the zero page, the record
func TestCaveStageBlockIsProbe1s(t *testing.T) {
	t.Parallel()
	if testing.Short() {
		t.Skip("long: run without -short")
	}
	k := synthKernel(synthImage, 10)
	sum := sha256.Sum256(k)
	p := buildP1(t, k)
	cv := buildCave(t, k)
	h1 := p.setupHandoffSha(t, 0, sum)
	fk := newFakeKernel(nil)
	caveMap(fk)
	h2, rc := cv.caveHandoff(t, sum, fk, nil)
	if rc != 0 {
		t.Fatalf("swap_prepare returned %d (which %d)", rc, h2.c.r32(caveWhich))
	}
	a, b := h1.c.mem[hPh:hPh+0x2400], h2.c.mem[hPh:hPh+0x2400]
	if !bytes.Equal(a, b) {
		for i := range a {
			if a[i] != b[i] {
				t.Fatalf("the stage blocks differ at offset %#x: probe1 %#x, the cave %#x", i, a[i], b[i])
			}
		}
	}
	if !bytes.Equal(h1.c.mem[hPh+0x3000:hPh+0x3000+synthImage], h2.c.mem[hPh+0x3000:hPh+0x3000+synthImage]) {
		t.Error("the kernel file in the stage block was touched")
	}
	// the live list was written in the block, at ST_LIVE (probe1's block has none: it never ran its main)
	if h2.c.r32(hPh+0x2400) == 0 {
		t.Error("no live range at ST_LIVE")
	}
}

// the cave's trampoline, from its own stage, reaches the contract's entry state with the record handed over; the record's SHA-256 is the pin
func TestCaveTrampolineHandsOver(t *testing.T) {
	t.Parallel()
	k := synthKernel(synthImage, 10)
	sum := sha256.Sum256(k)
	cv := buildCave(t, k)
	fk := newFakeKernel(nil)
	caveMap(fk)
	h, rc := cv.caveHandoff(t, sum, fk, nil)
	if rc != 0 {
		t.Fatalf("swap_prepare returned %d", rc)
	}
	checkHandsOver(t, h, 0)
	// the record's SHA is the pin the cave was built with (-DKS_H0..7 are the words of this very sum)
	rec := h.c.mem[hPh+0x2000+0x2A0 : hPh+0x2000+0x2C0]
	if !bytes.Equal(rec, sum[:]) {
		t.Errorf("record SHA % x, pin % x", rec, sum[:])
	}
}

// a kernel file that is not the pin is refused before anything is staged
func TestCaveRefusesAFileThatIsNotThePin(t *testing.T) {
	t.Parallel()
	if testing.Short() {
		t.Skip("long: run without -short")
	}
	k := synthKernel(synthImage, 10)
	cv := buildCave(t, k)
	badHeader := synthKernel(synthImage, 10)
	badHeader[0x3C] = 0 // e_lfanew below 0x40: no PE header; the pin of this build is made from this very file, so only the header check can refuse it
	for _, tc := range []struct {
		name     string
		cave     p1
		file     []byte
		flip     bool
		imageLen uint32
		want     uint32
	}{{"hash", cv, k, true, synthImage, 2}, {"size", cv, k, false, synthImage - 4, 1}, {"header", buildCave(t, badHeader), badHeader, false, synthImage, 3}} {
		t.Run(tc.name, func(t *testing.T) {
			h := tc.cave.newHandoff(t, sha256.Sum256(tc.file))
			c := h.c
			copy(c.mem[hPh+0x3000:], tc.file)
			if tc.flip {
				c.mem[hPh+0x3000+0x4000] ^= 1
			}
			for i, v := range map[int]uint32{siStageVA: hPh, siStagePh: hPh, siStageBytes: 0x14000, siImageLen: tc.imageLen} {
				c.w32(caveIn+uint32(4*i), v)
			}
			rc, err := c.call(tc.cave.fn(t, "swap_prepare"), caveIn, caveWhich)
			if err != nil {
				t.Fatal(err)
			}
			if rc != tc.want {
				t.Errorf("swap_prepare returned %d, want %d", rc, tc.want)
			}
			if c.r32(hPh) != 0 || c.r32(hPh+0x2000) == 0x464B584F {
				t.Error("a refused file still got a stage block")
			}
		})
	}
}

// 750 pages of the game, in a few physical runs (and one run laid out backwards), come to fewer than 16 ranges with everything else live; a list that cannot hold
// them all refuses instead of checking against a short one
func TestCaveLiveRangesMerge(t *testing.T) {
	t.Parallel()
	k := synthKernel(synthImage, 10)
	cv := buildCave(t, k)
	const pages = 750
	// the game's pages: runs of 200, 200, 150 and 200 pages at three places, the last one backwards
	runs := []struct {
		first, n int
		at       uint32
		back     bool
	}{{0, 200, 0x00500000, false}, {200, 200, 0x00A00000, false}, {400, 150, 0x01000000, false}, {550, 200, 0x01C00000, true}}
	phys := func(va uint32) uint32 {
		if va < loaderVA || va >= loaderVA+pages*0x1000 {
			return va
		}
		pg := int(va-loaderVA) >> 12
		for _, r := range runs {
			if pg >= r.first && pg < r.first+r.n {
				i := pg - r.first
				if r.back {
					i = r.n - 1 - i
				}
				return r.at + uint32(i)<<12 + va&0xFFF
			}
		}
		return va
	}
	run := func(phys func(uint32) uint32, imgBytes uint32) (n, max uint32, list [][2]uint32) {
		fk := newFakeKernel(nil)
		fk.phys = phys
		sha := sha256.Sum256(k)
		h := cv.newHandoff(t, sha)
		h.stack = 0x4000
		c := h.c
		fk.install(c)
		if _, err := c.call(cv.fn(t, "swap_bind")); err != nil {
			t.Fatal(err)
		}
		const lv, in = 0x00F00400, 0x00F00500 // struct live {r, n, max}, struct live_in
		c.w32(lv, hPh+0x2400)
		c.w32(lv+4, 0)
		c.w32(lv+8, uint32(probe1Layout(t)["LIVE_MAX"]))
		for i, v := range []uint32{0x00700000, 0, 0, 0x00800000, 0x1F, 0x00801000, 0x7FF, hFb, hFbDW * 4, loaderVA, imgBytes, stackTop - 0x200} {
			c.w32(in+uint32(4*i), v)
		}
		if _, err := c.call(cv.fn(t, "live_gather"), lv, in); err != nil {
			t.Fatal(err)
		}
		n, max = c.r32(lv+4), c.r32(lv+8)
		for i := uint32(0); i < n && i < max; i++ {
			list = append(list, [2]uint32{c.r32(hPh + 0x2400 + 8*i), c.r32(hPh + 0x2400 + 8*i + 4)})
		}
		return
	}
	n, max, list := run(phys, pages*0x1000)
	t.Logf("750 pages: %d ranges", n)
	if n >= 16 {
		t.Errorf("750 pages gave %d ranges, want fewer than 16: %x", n, list)
	}
	if lm := uint32(probe1Layout(t)["LIVE_MAX"]); max != lm || lm != 384 {
		t.Errorf("the list holds %d entries, layout.h says LIVE_MAX %d (384 expected)", max, lm)
	}
	// every page of the image is inside a range, and no range is empty or touches another
	for pg := 0; pg < pages; pg++ {
		pa := phys(loaderVA+uint32(pg)<<12) &^ 0xFFF
		in := false
		for _, r := range list {
			if pa >= r[0] && pa+0xFFF <= r[1] {
				in = true
			}
		}
		if !in {
			t.Fatalf("page %d (physical %#x) is in no range: %x", pg, pa, list)
		}
	}
	for i, a := range list {
		if a[0] > a[1] {
			t.Errorf("range %d is empty: %x", i, a)
		}
		for j, b := range list {
			if i != j && a[0] <= b[1]+1 && b[0] <= a[1]+1 {
				t.Errorf("ranges %d and %d overlap or touch: %x %x", i, j, a, b)
			}
		}
	}
	// the same pages, every other physical page: 750 separate runs, more than the list holds
	scattered := func(va uint32) uint32 {
		if va >= loaderVA && va < loaderVA+pages*0x1000 {
			return 0x00500000 + (va-loaderVA)&^0xFFF*2 + va&0xFFF
		}
		return va
	}
	n, max, _ = run(scattered, pages*0x1000)
	if n <= max {
		t.Errorf("750 scattered pages left %d of %d entries: the overflow is not reported", n, max)
	}
	// the old probe1 list (160 one-page entries) could not have held the game at all
	if pages <= 160 {
		t.Fatal("test image too small")
	}
}

// a live page inside the staging block, and a full list, are refusals of swap_prepare, with nothing staged
func TestCaveRefusesAStageOnLiveMemory(t *testing.T) {
	t.Parallel()
	k := synthKernel(synthImage, 10)
	cv := buildCave(t, k)
	sum := sha256.Sum256(k)
	fk := newFakeKernel(nil)
	fk.phys = func(va uint32) uint32 {
		if va == 0x00800000 { // the GDT lies inside the staging block
			return hPh + 0x6000
		}
		return va
	}
	h, rc := cv.caveHandoff(t, sum, fk, nil)
	if rc != 16+5 { // 16 + LAY_LIVE
		t.Errorf("swap_prepare returned %d, want %d (a live range in the staging block)", rc, 16+5)
	}
	if h.c.r32(hPh) != 0 {
		t.Error("a refused layout still got a stage block")
	}
	fk = newFakeKernel(nil)
	fk.phys = func(va uint32) uint32 {
		if va >= loaderVA && va < loaderVA+750*0x1000 {
			return 0x00500000 + (va-loaderVA)&^0xFFF*2
		}
		return va
	}
	h, rc = cv.caveHandoff(t, sum, fk, func(w map[int]uint32) { w[siImgBytes] = 750 * 0x1000 })
	if rc != 16+1 { // 16 + LAY_FULL
		t.Errorf("swap_prepare returned %d, want %d (a full list)", rc, 16+1)
	}
	if h.c.r32(hPh) != 0 {
		t.Error("a refused layout still got a stage block")
	}
}

// the cave's kernel calls come from the export table, one trap per ordinal of probe1's import list, and the file read is read access and FILE_OPEN only
func TestCaveBindsTheImportList(t *testing.T) {
	t.Parallel()
	cv := buildCave(t, synthKernel(synthImage, 10))
	var ords []uint32
	for _, f := range []string{filepath.Join(commonDir, "common_imports.h"), filepath.Join(src1Dir, "imports.h")} {
		b, err := os.ReadFile(f)
		if err != nil {
			t.Fatal(err)
		}
		for _, m := range regexp.MustCompile(`X\(K_\w+,\s*(\d+)\)`).FindAllStringSubmatch(string(b), -1) {
			v, _ := strconv.Atoi(m[1])
			ords = append(ords, uint32(v))
		}
	}
	if len(ords) != 18 {
		t.Fatalf("%d imports found in the headers", len(ords))
	}
	fk := newFakeKernel(nil)
	c := cv.machine(t)
	fk.install(c)
	if _, err := c.call(cv.fn(t, "swap_bind")); err != nil {
		t.Fatal(err)
	}
	thunk := cv.fn(t, "kthunk") - loaderVA + loaderPhys
	for i, o := range ords {
		want := uint32(0xFFF01000 + o*16)
		switch o {
		case 190:
			want = trapBase + 0x10
		case 219:
			want = trapBase + 0x20
		case 187:
			want = trapBase + 0x30
		case 166:
			want = trapBase + 0x40
		case 173:
			want = trapBase + 0x50
		case 174:
			want = trapBase + 0x60
		case 326:
			want = 0x00F10100 // XeImageFileName: the harness's memory (#841)
		}
		if got := c.r32(thunk + uint32(4*i)); got != want {
			t.Errorf("kthunk[%d] (ordinal %d) is %#x, want %#x", i, o, got, want)
		}
	}
}

func TestCaveReadsReadOnlyWithFileOpen(t *testing.T) {
	t.Parallel()
	cv := buildCave(t, synthKernel(synthImage, 10))
	game := `\Device\Harddisk0\Partition2\Games\Halo\default.xbe`
	file := make([]byte, 0x6000)
	for i := range file {
		file[i] = byte(i * 7)
	}
	const pathAt, bufAt, gotAt = 0x00800000, 0x00900000, 0x00F00000
	for _, off := range []uint32{0, 0x1800} {
		fk := newFakeKernel(map[string][]byte{strings.ToLower(game): file})
		c := cv.machine(t)
		fk.install(c)
		if _, err := c.call(cv.fn(t, "swap_bind")); err != nil {
			t.Fatal(err)
		}
		copy(c.mem[pathAt:], game)
		st, err := c.call(cv.fn(t, "read_file_at"), pathAt, uint32(len(game)), off, bufAt, 0x1000, gotAt)
		if err != nil {
			t.Fatal(err)
		}
		if st != 0 || c.r32(gotAt) != 0x1000 {
			t.Fatalf("offset %#x: status %#x, read %d bytes", off, st, c.r32(gotAt))
		}
		if !bytes.Equal(c.mem[bufAt:bufAt+0x1000], file[off:off+0x1000]) {
			t.Errorf("offset %#x: the bytes read are not the file's at that offset", off)
		}
		fc := fk.calls
		const writeBits = 0x40000000 | 0x10000000 | 0x00010000 | 0x2 | 0x4 | 0x100 // GENERIC_WRITE, GENERIC_ALL, DELETE, FILE_WRITE_DATA, FILE_APPEND_DATA, FILE_WRITE_ATTRIBUTES
		if fc.access&writeBits != 0 || fc.access&0x80000000 == 0 {
			t.Errorf("access %#x: not read only", fc.access)
		}
		if fc.disp != 1 {
			t.Errorf("disposition %d, want FILE_OPEN (1)", fc.disp)
		}
		if fc.opts&0x1 != 0 /* FILE_DIRECTORY_FILE */ || fc.opts&0x1000 != 0 /* FILE_DELETE_ON_CLOSE */ || fc.share != 1 {
			t.Errorf("options %#x share %#x", fc.opts, fc.share)
		}
		if fc.name != game || fc.readOff != off || !fc.closed {
			t.Errorf("name %q offset %#x closed %v", fc.name, fc.readOff, fc.closed)
		}
		// the kernel was asked for these three file calls and nothing else
		for addr := range fk.hits {
			switch addr {
			case trapBase + 0x10, trapBase + 0x20, trapBase + 0x30:
			default:
				t.Errorf("trap %#x was called", addr)
			}
		}
	}
	// a name the host does not have: a status, no read, no handle left
	fk := newFakeKernel(nil)
	c := cv.machine(t)
	fk.install(c)
	if _, err := c.call(cv.fn(t, "swap_bind")); err != nil {
		t.Fatal(err)
	}
	copy(c.mem[pathAt:], game)
	st, err := c.call(cv.fn(t, "read_file_at"), pathAt, uint32(len(game)), 0, bufAt, 16, gotAt)
	if err != nil {
		t.Fatal(err)
	}
	if st != 0xC0000034 || fk.hits[trapBase+0x20] != 0 {
		t.Errorf("a missing file: status %#x, reads %d", st, fk.hits[trapBase+0x20])
	}
}

// the staging allocation: the first region with an empty page-directory entry that the kernel can give a block in, none when there is no room
func TestCaveStageAlloc(t *testing.T) {
	t.Parallel()
	cv := buildCave(t, synthKernel(synthImage, 10))
	for _, tc := range []struct {
		name     string
		busy     map[int]bool
		wantRgn  uint32
		wantWhy  string
		refuseAt int // the kernel refuses regions below this
	}{{"first", nil, 4, "", 0}, {"busy regions are skipped", map[int]bool{4: true, 5: true}, 6, "", 0}, {"the kernel has no room before 8", nil, 8, "", 8}, {"none", map[int]bool{4: true, 5: true, 6: true, 7: true, 8: true, 9: true, 10: true, 11: true, 12: true, 13: true, 14: true}, 0, "NO FREE REGION", 0}} {
		t.Run(tc.name, func(t *testing.T) {
			fk := newFakeKernel(nil)
			fk.alloc = func(bytes, lo, hi uint32) uint32 {
				if int(lo>>22) < tc.refuseAt {
					return 0
				}
				return lo + 0x1000 // a page aligned block at the region's start plus a page
			}
			c := cv.machine(t)
			fk.install(c)
			if _, err := c.call(cv.fn(t, "swap_bind")); err != nil {
				t.Fatal(err)
			}
			const pde, phys, rgn, why = 0x00B00000, 0x00F00000, 0x00F00004, 0x00F00008
			for r := 0; r < 1024; r++ {
				if tc.busy[r] {
					c.w32(pde+uint32(4*r), 0xE3)
				}
			}
			va, err := c.call(cv.fn(t, "stage_alloc"), 0x14000, 0x00700000, pde, phys, rgn, why)
			if err != nil {
				t.Fatal(err)
			}
			if tc.wantWhy != "" {
				p := c.r32(why)
				if va != 0 || p == 0 || cString(c, p) != tc.wantWhy {
					t.Errorf("va %#x why %q, want 0 and %q", va, cString(c, p), tc.wantWhy)
				}
				return
			}
			if want := tc.wantRgn<<22 + 0x1000; va != want || c.r32(phys) != want || c.r32(rgn) != tc.wantRgn || c.r32(why) != 0 {
				t.Errorf("va %#x phys %#x region %d why %#x, want %#x in region %d", va, c.r32(phys), c.r32(rgn), c.r32(why), want, tc.wantRgn)
			}
		})
	}
}

func cString(c *cpu, va uint32) string {
	if va == 0 {
		return ""
	}
	pa := va - loaderVA + loaderPhys
	end := bytes.IndexByte(c.mem[pa:], 0)
	return string(c.mem[pa : pa+uint32(end)])
}
