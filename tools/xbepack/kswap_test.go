package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/binary"
	"os"
	"regexp"
	"strconv"
	"strings"
	"testing"
)

// Tests of the switch to our kernel from the game's cave (#841, S4d of #806; D-arch-311..313). src/dev/swap.c and src/dev/kread.c are compiled as the cave compiles them
// (testdata/cave_swap.c) and the code runs on the same x86 interpreter as probe1's: ks_front, ks_boot (the marker file, the no-op on our own kernel, the swap on every other kernel, D-arch-325),
// kswap_check (every refusal, the staged block) and ksw_text (the refusal screen's line). The kernel file is synthetic; the fake kernel
// answers the file and memory calls and counts them. What the tests cannot reach is the part that touches the machine (ksw_run, ksw_jump: CPU registers, the screen,
// the device quiesce), which is probe1's own code and ran in probe1's hardware proof; the trampoline's hand-over from the cave's stage block is cave_test.go's.

const (
	kwStruct  = 0x00F00800 // struct ksw
	kwGameAt  = 0x00F00100
	kwPD      = 0x00B00000 // the page directory through its self map: empty
	kwSecRaw  = 0x2000     // the section's raw offset inside the synthetic xbe
	idBlock   = 0x00F10000 // export 447
	imgName   = 0x00F10100 // export 326: a struct fx_astr
	iniAt     = 0x00F20000
	xbeHeader = 0x10000 // KS_HDR: the loader's image header in memory
)

// struct ksw's word offsets (the harness checks them with _Static_assert)
const (
	ofRam, ofCR3, ofCR4, ofSelf, ofPde                       = 0, 4, 8, 12, 16
	ofGdtB, ofGdtL, ofIdtB, ofIdtL                           = 20, 24, 28, 32
	ofFbLo, ofFbBytes, ofImgVA, ofImgBytes, ofSP             = 36, 40, 44, 48, 52
	ofFillJ, ofFillB, ofFillPG, ofGame, ofGameLen            = 56, 60, 64, 68, 72
	ofSecRaw, ofSecSize, ofTimeLo, ofTimeHi                  = 76, 80, 84, 88
	ofStageVA, ofStagePh, ofStageBytes, ofStageRegion, ofArg = 92, 96, 100, 104, 108
)

// kr reads the refusal codes from the enum in src/dev/swap.c, so a renumbering cannot leave the tests behind.
var kr = func() map[string]uint32 {
	b, err := os.ReadFile("../../src/dev/swap.c")
	if err != nil {
		panic(err)
	}
	m := regexp.MustCompile(`(?s)enum \{\s*KR_OK = 0,(.*?)\};`).FindSubmatch(b)
	if m == nil {
		panic("no KR_ enum in src/dev/swap.c")
	}
	out := map[string]uint32{"KR_OK": 0}
	next := uint32(1)
	for _, tok := range strings.Split(string(m[1]), ",") {
		tok = strings.TrimSpace(tok)
		if tok == "" {
			continue
		}
		name, val, hasVal := strings.Cut(tok, "=")
		name = strings.TrimSpace(name)
		if hasVal {
			n, err := strconv.ParseUint(strings.TrimSpace(val), 0, 32)
			if err != nil {
				panic(err)
			}
			next = uint32(n)
		}
		out[name] = next
		next++
	}
	return out
}()

// ksDefault is a machine that passes every check: 128 MB, PSE on, a self map, the game on the first hard disk, the section as big as the pin.
func ksDefault(game string) map[uint32]uint32 {
	return map[uint32]uint32{
		ofRam: 32768, ofCR3: 0x00700000, ofCR4: 0x10, ofSelf: 1, ofPde: kwPD,
		ofGdtB: 0x00800000, ofGdtL: 0x1F, ofIdtB: 0x00801000, ofIdtL: 0x7FF,
		ofFbLo: hFb, ofFbBytes: hFbDW * 4, ofImgVA: loaderVA, ofImgBytes: 0x4000, ofSP: stackTop - 0x200,
		ofFillJ: fillJump, ofFillB: fillBad, ofFillPG: fillPG, ofGame: kwGameAt, ofGameLen: uint32(len(game)),
		ofSecRaw: kwSecRaw, ofSecSize: synthImage, ofTimeLo: hTimeLo, ofTimeHi: hTimeHi,
	}
}

// the game's xbe as the fake file system holds it: junk, then the kernel at the section's raw offset
func xbeWith(kernel []byte) []byte {
	x := make([]byte, kwSecRaw+len(kernel))
	for i := 0; i < kwSecRaw; i++ {
		x[i] = byte(i * 13)
	}
	copy(x[kwSecRaw:], kernel)
	return x
}

type ksResult struct {
	h  *handoff
	fk *fakeKernel
	rc uint32
}

func (r ksResult) word(off uint32) uint32 { return r.h.c.r32(kwStruct + off) }

// opened: the names of the files the cave asked the kernel for, partitions left out
func (r ksResult) opened(game string) (n int, others []string) {
	for _, o := range r.fk.calls.opens {
		if strings.EqualFold(o.name, game) {
			n++
		} else if !strings.HasPrefix(strings.ToLower(o.name), `\device\harddisk0\partition`) {
			others = append(others, o.name)
		}
	}
	return
}

// run: kswap_check on a struct ksw filled by hand. The machine is probe1's handoff machine with junk in every place the trampoline writes; the block at hPh
// (the first region whose entry is empty is region 5: region 4 is busy) is zeroed where the file lands, so only the cave's read can fill it.
func (cv p1) ksRun(t *testing.T, sha [32]byte, game string, xbe []byte, words map[uint32]uint32, fkEdit func(*fakeKernel)) ksResult {
	t.Helper()
	h := cv.newHandoff(t, sha)
	c := h.c
	for i := hPh + 0x3000; i < hPh+0x3000+synthImage; i++ {
		c.mem[i] = 0
	}
	files := map[string][]byte{}
	if xbe != nil {
		files[strings.ToLower(game)] = xbe
	}
	fk := newFakeKernel(files)
	caveMap(fk)
	fk.alloc = func(bytes, lo, hi uint32) uint32 {
		if lo>>22 == 5 {
			return lo
		}
		return lo + 0x1000
	}
	if fkEdit != nil {
		fkEdit(fk)
	}
	fk.install(c)
	if _, err := c.call(cv.fn(t, "swap_bind")); err != nil {
		t.Fatal(err)
	}
	c.w32(kwPD+4*4, 0xE3) // region 4 is in use
	copy(c.mem[kwGameAt:], game)
	for off, v := range words {
		c.w32(kwStruct+off, v)
	}
	rc, err := c.call(cv.fn(t, "kswap_check"), kwStruct)
	if err != nil {
		t.Fatal(err)
	}
	h.installIO()
	return ksResult{h, fk, rc}
}

const okGame = `\Device\Harddisk0\Partition1\Games\Halo\default.xbe`

// every check passed: the block is staged, the section was read once, read-only, from the running xbe, and nothing else was opened but the partitions (read-only too)
func TestKswapPassesAndStages(t *testing.T) {
	t.Parallel()
	k := synthKernel(synthImage, 10)
	sum := sha256.Sum256(k)
	cv := buildCave(t, k)
	r := cv.ksRun(t, sum, okGame, xbeWith(k), ksDefault(okGame), nil)
	c := r.h.c
	if r.rc != 0 || r.word(ofArg) != 0 {
		t.Fatalf("kswap_check returned %d (arg %d), want 0", r.rc, r.word(ofArg))
	}
	if r.word(ofStageVA) != hPh || r.word(ofStagePh) != hPh || r.word(ofStageBytes) != 0x3000+synthImage+0x1000 || r.word(ofStageRegion) != 5 {
		t.Errorf("stage block va %#x phys %#x bytes %#x region %d", r.word(ofStageVA), r.word(ofStagePh), r.word(ofStageBytes), r.word(ofStageRegion))
	}
	// the one read: the running xbe, once, at the section's raw offset, for the pin's size
	n, others := r.opened(okGame)
	if n != 1 || len(others) != 0 || r.fk.calls.reads != 1 || r.fk.calls.readOff != kwSecRaw || r.fk.calls.readLen != synthImage {
		t.Errorf("xbe opens %d, other opens %v, reads %d at %#x for %d bytes", n, others, r.fk.calls.reads, r.fk.calls.readOff, r.fk.calls.readLen)
	}
	const writeBits = 0x40000000 | 0x10000000 | 0x00010000 | 0x2 | 0x4 | 0x100
	for _, o := range r.fk.calls.opens {
		if o.access&writeBits != 0 || o.access&0x80000000 == 0 || o.disp != 1 || o.opts&0x1000 != 0 {
			t.Errorf("open of %q: access %#x disposition %d options %#x is not a read-only FILE_OPEN", o.name, o.access, o.disp, o.opts)
		}
	}
	for addr := range r.fk.hits {
		switch addr {
		case trapBase + 0x10, trapBase + 0x20, trapBase + 0x30, trapBase + 0x40, trapBase + 0x50, trapBase + 0x60:
		default:
			t.Errorf("trap %#x was called", addr)
		}
	}
	// the block: the kernel bytes from the file, the key argument 0, the record version 5 with the game's path, the pin's SHA and the host's time, the partitions as the host answered
	if !bytes.Equal(c.mem[hPh+0x3000:hPh+0x3000+synthImage], k) {
		t.Error("the staged kernel is not the section's bytes")
	}
	rec := uint32(hPh + 0x2000)
	if c.r32(hPh) != 0x31425250 || c.r32(hPh+8) != 0 || c.r32(rec) != 0x464B584F || c.r32(rec+8) != 5 {
		t.Errorf("block magic %#x keys %#x record magic %#x version %d", c.r32(hPh), c.r32(hPh+8), c.r32(rec), c.r32(rec+8))
	}
	if string(c.mem[rec+0x44:rec+0x44+uint32(len(okGame))]) != okGame || c.r32(rec+0x40) != uint32(len(okGame)) {
		t.Error("the record's game path is not the xbe's own")
	}
	if !bytes.Equal(c.mem[rec+0x2A0:rec+0x2C0], sum[:]) || c.r32(rec+0x294) != hTimeLo || c.r32(rec+0x298) != hTimeHi {
		t.Error("the record's SHA or time")
	}
	for n := uint32(1); n < 8; n++ { // the fake host has no partitions: parts_query ran and left its status
		if c.r32(rec+0x150+40*n) != 0xC0000034 || c.r32(rec+0x150+40*n+4) != 0 {
			t.Errorf("partition %d entry: status %#x flags %#x", n, c.r32(rec+0x150+40*n), c.r32(rec+0x150+40*n+4))
		}
	}
}

// every refusal, by reason: the code, its argument, and what the cave had asked the kernel for until then (nothing is written: opens are read-only and the checks that need no file come first)
func TestKswapRefusals(t *testing.T) {
	t.Parallel()
	if testing.Short() {
		t.Skip("long: run without -short")
	}
	k := synthKernel(synthImage, 10)
	sum := sha256.Sum256(k)
	cv := buildCave(t, k)
	bad := append([]byte(nil), k...)
	bad[0x4000] ^= 1
	badHeader := synthKernel(synthImage, 10)
	badHeader[0x3C] = 0 // the pin of that build is made from this very file, so only the header check can refuse it
	cvHdr := buildCave(t, badHeader)
	badGame := "\\Device\\Harddisk0\\Partition1\\a\x01.xbe"
	short := xbeWith(k)[:kwSecRaw+synthImage-100]
	for _, tc := range []struct {
		name    string
		cave    p1
		sha     [32]byte
		game    string
		xbe     []byte
		edit    func(w map[uint32]uint32)
		fkEdit  func(fk *fakeKernel)
		want    string
		arg     uint32
		xbeOpen int  // opens of the xbe expected
		anyOpen bool // the partitions are asked for (parts_query ran)
	}{
		{"ram", cv, sum, okGame, xbeWith(k), func(w map[uint32]uint32) { w[ofRam] = 16384 }, nil, "KR_RAM", 64, 0, false},
		{"path", cv, sum, `\Device\Harddisk1\Partition1\h.xbe`, xbeWith(k), nil, nil, "KR_PATH", 0, 0, false},
		{"path too short", cv, sum, `\Device\Harddisk0`, xbeWith(k), nil, nil, "KR_PATH", 0, 0, false},
		{"no section", cv, sum, okGame, xbeWith(k), func(w map[uint32]uint32) { w[ofSecSize] = 0 }, nil, "KR_NOSEC", 0, 0, false},
		{"section too small", cv, sum, okGame, xbeWith(k), func(w map[uint32]uint32) { w[ofSecSize] = synthImage - 4 }, nil, "KR_SECSMALL", 0, 0, false},
		{"no self map", cv, sum, okGame, xbeWith(k), func(w map[uint32]uint32) { w[ofSelf] = 0 }, nil, "KR_SELFMAP", 0, 0, false},
		{"no PSE", cv, sum, okGame, xbeWith(k), func(w map[uint32]uint32) { w[ofCR4] = 0 }, nil, "KR_PSE", 0, 0, false},
		{"no region", cv, sum, okGame, xbeWith(k), nil, func(fk *fakeKernel) { fk.alloc = func(b, lo, hi uint32) uint32 { return 0 } }, "KR_NOREGION", 0, 0, true},
		{"bad block", cv, sum, okGame, xbeWith(k), nil, func(fk *fakeKernel) { fk.alloc = func(b, lo, hi uint32) uint32 { return lo - 0x1000 } }, "KR_BADBLOCK", 0, 0, true},
		{"xbe does not open", cv, sum, okGame, nil, nil, nil, "KR_READ", 0xC0000034, 1, true},
		{"short read", cv, sum, okGame, short, nil, nil, "KR_SHORT", 0, 1, true},
		{"hash", cv, sum, okGame, xbeWith(bad), nil, nil, "KR_HASH", 0, 1, true},
		{"header", cvHdr, sha256.Sum256(badHeader), okGame, xbeWith(badHeader), nil, nil, "KR_HEADER", 0, 1, true},
		{"live range in the block", cv, sum, okGame, xbeWith(k), nil, func(fk *fakeKernel) {
			fk.phys = func(va uint32) uint32 {
				if va == 0x00800000 { // the GDT lies inside the staging block
					return hPh + 0x6000
				}
				return va
			}
		}, "KR_LIVE", 99, 1, true},
		{"too many live ranges", cv, sum, okGame, xbeWith(k), func(w map[uint32]uint32) { w[ofImgBytes] = 750 * 0x1000 }, func(fk *fakeKernel) {
			fk.phys = func(va uint32) uint32 {
				if va >= loaderVA && va < loaderVA+750*0x1000 {
					return 0x00500000 + (va-loaderVA)&^0xFFF*2
				}
				return va
			}
		}, "KR_FULL", 0, 1, true},
		{"screen buffer on a copy target", cv, sum, okGame, xbeWith(k), func(w map[uint32]uint32) { w[ofFbLo] = 0x10000 }, nil, "KR_FB_TARGET", 0, 1, true},
		{"game path with a control character", cv, sum, badGame, xbeWith(k), nil, nil, "KR_BAD_GAME", 0, 1, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			w := ksDefault(tc.game)
			if tc.edit != nil {
				tc.edit(w)
			}
			r := tc.cave.ksRun(t, tc.sha, tc.game, tc.xbe, w, tc.fkEdit)
			if r.rc != kr[tc.want] {
				t.Fatalf("kswap_check returned %d, want %s %d", r.rc, tc.want, kr[tc.want])
			}
			if tc.arg == 99 {
				if r.word(ofArg) > 16 {
					t.Errorf("which = %d", r.word(ofArg))
				}
			} else if r.word(ofArg) != tc.arg {
				t.Errorf("arg %#x, want %#x", r.word(ofArg), tc.arg)
			}
			n, others := r.opened(tc.game)
			if n != tc.xbeOpen || len(others) != 0 {
				t.Errorf("xbe opens %d (want %d), other opens %v", n, tc.xbeOpen, others)
			}
			if !tc.anyOpen && len(r.fk.calls.opens) != 0 {
				t.Errorf("a refusal before any file is needed still opened %v", r.fk.calls.opens)
			}
			if tc.anyOpen && len(r.fk.calls.opens) < 7 {
				t.Errorf("only %d opens: the partitions were not asked for", len(r.fk.calls.opens))
			}
			const writeBits = 0x40000000 | 0x10000000 | 0x00010000 | 0x2 | 0x4 | 0x100
			for _, o := range r.fk.calls.opens {
				if o.access&writeBits != 0 || o.disp != 1 {
					t.Errorf("open of %q: access %#x disposition %d", o.name, o.access, o.disp)
				}
			}
			if tc.xbeOpen == 0 && r.fk.calls.reads != 0 {
				t.Error("a read happened before the xbe was needed")
			}
			if tc.want != "KR_HASH" && tc.want != "KR_HEADER" && tc.want != "KR_LIVE" && tc.want != "KR_FULL" && tc.want != "KR_FB_TARGET" && tc.want != "KR_BAD_GAME" {
				return
			}
			// refused by a check of the staged block: the record is not built (the layout refusals) or only by the checks that passed
			if tc.want != "KR_BAD_GAME" && r.h.c.r32(hPh+0x2000) == 0x464B584F {
				t.Errorf("%s: a refused layout or file still got a record", tc.want)
			}
		})
	}
	// a build that carries no pin refuses before it looks at anything
	np := buildCavePin(t, k, false)
	if r := np.ksRun(t, sum, okGame, xbeWith(k), ksDefault(okGame), nil); r.rc != kr["KR_NOPIN"] || len(r.fk.calls.opens) != 0 {
		t.Errorf("no pin: returned %d (KR_NOPIN %d) with %d opens", r.rc, kr["KR_NOPIN"], len(r.fk.calls.opens))
	}
}

// the refusal screen's first line: 'KSWAP REFUSED: <reason>' for every code, short enough for two rows
func TestKswapRefusalText(t *testing.T) {
	t.Parallel()
	cv := buildCave(t, synthKernel(synthImage, 10))
	ln, lnN := cv.fn(t, "ln")-loaderVA+loaderPhys, cv.fn(t, "ln_n")-loaderVA+loaderPhys
	for _, tc := range []struct {
		code string
		arg  uint32
		want string
	}{
		{"KR_SIZE", 0, "KERNEL SIZE DIFFERS FROM THE PIN"},
		{"KR_HASH", 0, "SHA-256 OF THE SECTION DIFFERS FROM THE PIN"},
		{"KR_HEADER", 0, "SECTION IS NOT A KERNEL IMAGE AT 80010000"},
		{"KR_NOPIN", 0, "THIS BUILD CARRIES NO KERNEL PIN"},
		{"KR_FULL", 0, "TOO MANY LIVE RANGES TO CHECK"},
		{"KR_WINDOW", 0, "STAGING BLOCK OUTSIDE ITS WINDOW"},
		{"KR_FORBID", 2, "STAGING BLOCK IN A RANGE THE KERNEL KEEPS #2"},
		{"KR_TARGET", 1, "STAGING BLOCK ON A COPY TARGET #1"},
		{"KR_LIVE", 12, "STAGING BLOCK ON A LIVE RANGE #12"},
		{"KR_FB_TARGET", 0, "SCREEN BUFFER ON A COPY TARGET"},
		{"KR_FB_STAGE", 0, "STAGING BLOCK ON THE SCREEN BUFFER"},
		{"KR_TRAMP_BIG", 0, "TRAMPOLINE TOO BIG"},
		{"KR_TRAMP_COPY", 0, "TRAMPOLINE COPY DIFFERS"},
		{"KR_BAD_GAME", 0, "GAME PATH CANNOT GO INTO THE RECORD"},
		{"KR_NO_PARTS", 0, "NO PARTITION TABLE FOR THE RECORD"},
		{"KR_NO_SHA", 0, "NO KERNEL ID FOR THE RECORD"},
		{"KR_RAM", 64, "RAM IS 64 MB, NEED 128"},
		{"KR_PATH", 0, "NOT STARTED FROM THE FIRST HARD DISK"},
		{"KR_SELFMAP", 0, "NO SELF MAP"},
		{"KR_PSE", 0, "CR4 PSE OFF"},
		{"KR_NOREGION", 0, "NO FREE REGION FOR THE STAGING BLOCK"},
		{"KR_BADBLOCK", 0, "BAD STAGING BLOCK"},
		{"KR_NOSEC", 0, "NO SECTION H7KRNL IN THIS XBE"},
		{"KR_SECSMALL", 0, "SECTION H7KRNL SMALLER THAN THE PIN"},
		{"KR_READ", 0xC0000034, "CANNOT READ THE XBE, STATUS C0000034"},
		{"KR_SHORT", 0, "READ OF THE SECTION CAME BACK SHORT"},
		{"KR_NOFB", 0, "NO FRAME BUFFER"},
		{"KR_IDE_BASE", 0, "IDE BUS MASTER BASE UNEXPECTED"},
		{"KR_IDE_BUSY", 0, "IDE NOT IDLE"},
		{"KR_CHANGED", 0, "STAGED KERNEL CHANGED AFTER STAGING"},
	} {
		c := cv.machine(t)
		if _, err := c.call(cv.fn(t, "ksw_text"), kr[tc.code], tc.arg); err != nil {
			t.Fatal(err)
		}
		n := c.r32(lnN)
		got := string(c.mem[ln : ln+n])
		want := "KSWAP REFUSED: " + tc.want
		if got != want || n > 79 || c.mem[ln+n] != 0 {
			t.Errorf("%s: %q (%d characters), want %q", tc.code, got, n, want)
		}
	}
	// every code of the enum has a line of its own (an unlisted code would show UNKNOWN REASON)
	for name, v := range kr {
		if name == "KR_OK" {
			continue
		}
		c := cv.machine(t)
		if _, err := c.call(cv.fn(t, "ksw_text"), v, 0); err != nil {
			t.Fatal(err)
		}
		if got := string(c.mem[ln : ln+c.r32(lnN)]); strings.Contains(got, "UNKNOWN") {
			t.Errorf("%s has no text", name)
		}
	}
}

// ks_front and ks_boot on every kernel the cave can find itself on
func (cv p1) ksMachine(t *testing.T, sha [32]byte, id string) (*cpu, *fakeKernel) {
	t.Helper()
	c := cv.machine(t)
	fk := newFakeKernel(nil)
	fk.alloc = func(b, lo, hi uint32) uint32 { return 0x00E00000 }
	fk.install(c)
	if _, err := c.call(cv.fn(t, "swap_bind")); err != nil {
		t.Fatal(err)
	}
	block := make([]byte, 48)
	binary.LittleEndian.PutUint32(block[0:], 0x494B584F)
	binary.LittleEndian.PutUint32(block[4:], 48)
	binary.LittleEndian.PutUint32(block[8:], 1)
	binary.LittleEndian.PutUint32(block[12:], 1)
	copy(block[16:], sha[:])
	switch id {
	case "ours":
	case "other":
		block[20] ^= 0xFF
	case "none": // no export 447: stock, Cerbios
		block = make([]byte, 48)
	case "nosha":
		block[12] = 0
	case "oddblock":
		block[8] = 2
	}
	copy(c.mem[idBlock:], block)
	name := []byte(okGame)
	copy(c.mem[idBlock+0x200:], name)
	c.w32(imgName, uint32(len(name))|uint32(len(name)+1)<<16)
	c.w32(imgName+4, idBlock+0x200)
	return c, fk
}

func (cv p1) sym32(t *testing.T, c *cpu, name string) uint32 {
	return c.r32(cv.fn(t, name) - loaderVA + loaderPhys)
}

func TestKswapFrontOnEveryKernel(t *testing.T) {
	t.Parallel()
	k := synthKernel(synthImage, 10)
	sum := sha256.Sum256(k)
	cv := buildCave(t, k)
	const (
		none, noop, goSwap = 0, 1, 3
	)
	for _, tc := range []struct {
		id    string
		ksID  uint32
		want  [2]uint32 // by mode 0 (marker file), 1 (swap)
		state [2]uint32
	}{
		{"ours", 1, [2]uint32{noop, noop}, [2]uint32{9, 9}},
		{"other", 2, [2]uint32{none, goSwap}, [2]uint32{0, 0}},
		{"nosha", 4, [2]uint32{none, goSwap}, [2]uint32{0, 0}},
		{"oddblock", 5, [2]uint32{none, goSwap}, [2]uint32{0, 0}},
		{"none", 3, [2]uint32{none, goSwap}, [2]uint32{0, 0}},
	} {
		for mode := 0; mode < 2; mode++ {
			c, fk := cv.ksMachine(t, sum, tc.id)
			act, err := c.call(cv.fn(t, "ks_front"), uint32(mode))
			if err != nil {
				t.Fatal(err)
			}
			if act != tc.want[mode] || cv.sym32(t, c, "ks_state") != tc.state[mode] || cv.sym32(t, c, "ks_id") != tc.ksID {
				t.Errorf("%s mode %d: action %d state %d id %d, want action %d state %d id %d", tc.id, mode, act, cv.sym32(t, c, "ks_state"), cv.sym32(t, c, "ks_id"), tc.want[mode], tc.state[mode], tc.ksID)
			}
			if len(fk.hits) != 0 {
				t.Errorf("%s mode %d: the kernel was called (%v) to decide", tc.id, mode, fk.hits)
			}
		}
	}
	// a build without a pin: nothing without a swap asked; a swap asked goes to the refusal path (KR_NOPIN), never the host kernel
	np := buildCavePin(t, k, false)
	for mode := uint32(0); mode < 2; mode++ {
		c, _ := np.ksMachine(t, sum, "none")
		want := uint32(none)
		if mode > 0 {
			want = goSwap
		}
		if act, err := c.call(np.fn(t, "ks_front"), mode); err != nil || act != want || np.sym32(t, c, "ks_id") != 8 {
			t.Errorf("no pin, mode %d: action %d id %d (%v), want action %d id 8", mode, act, np.sym32(t, c, "ks_id"), err, want)
		}
	}
}

// the xbe header's section table with H7KRNL in it, as ks_find reads it at 0x10000
func xbeHeaderAt(c *cpu, raw, size uint32) {
	h := c.mem[loaderPhys : loaderPhys+0x1000] // (the harness image is linked at 0x11000: the page below it, virtual 0x10000, is the xbe header the cave reads)
	for i := range h {
		h[i] = 0
	}
	binary.LittleEndian.PutUint32(h[0x108:], 0x1000)
	binary.LittleEndian.PutUint32(h[0x10C:], 0x40000)
	binary.LittleEndian.PutUint32(h[0x11C:], 2)
	binary.LittleEndian.PutUint32(h[0x120:], xbeHeader+0x200)
	copy(h[0x300:], "HALO\x00")
	copy(h[0x310:], "H7KRNL\x00")
	for i, nm := range []uint32{xbeHeader + 0x300, xbeHeader + 0x310} {
		s := h[0x200+0x38*i:]
		binary.LittleEndian.PutUint32(s[12:], raw+uint32(1-i)*0x100) // (the first row is some other section: its raw offset differs)
		binary.LittleEndian.PutUint32(s[16:], size)
		binary.LittleEndian.PutUint32(s[20:], nm)
	}
}

func TestKswapBootMarkerFileAndActs(t *testing.T) {
	t.Parallel()
	k := synthKernel(synthImage, 10)
	sum := sha256.Sum256(k)
	cv := buildCave(t, k)
	for _, tc := range []struct {
		name   string
		id     string
		marker bool   // the file D:\kswap.skip exists
		state  uint32 // ks_state after
		goRun  bool   // ksw_run reached
		s1     uint32 // S1's open calls
		mOpens uint32 // opens of the marker file
		nopin  bool   // a build that carries no kernel pin (ks_id 8)
	}{
		{"no pin, marker: stays, no swap, no S1 open (ks_state 8)", "none", true, 8, false, 0, 1, true},
		{"no pin, no marker: the swap path (it refuses with KR_NOPIN)", "none", false, 0, true, 0, 1, true},
		{"our kernel, no marker: nothing, no file opened", "ours", false, 9, false, 0, 0, false},
		{"our kernel, marker: nothing, no file opened", "ours", true, 9, false, 0, 0, false},
		{"another OXOS, no marker: the swap runs (D-arch-325)", "other", false, 0, true, 0, 1, false},
		{"another OXOS, marker: S1 as before", "other", true, 3, false, 1, 1, false},
		{"host, no marker: the swap runs", "none", false, 0, true, 0, 1, false},
		{"host, marker: stays, S1 as before", "none", true, 3, false, 1, 1, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			cv := cv
			if tc.nopin {
				cv = buildCavePin(t, k, false)
			}
			c, fk := cv.ksMachine(t, sum, tc.id)
			xbeHeaderAt(c, kwSecRaw, synthImage)
			thunk := cv.fn(t, "kthunk") - loaderVA + loaderPhys
			for i := uint32(0); i < 20; i++ {
				c.w32(thunk+4*i, 0) // ksMachine bound the table for the other tests: here ks_boot must be the one that does it, and only on the way to the swap
			}
			if tc.marker {
				c.w32(cv.fn(t, "h_marker")-loaderVA+loaderPhys, 1)
			}
			run := cv.fn(t, "ksw_run")
			reached := false
			inner := c.stopAt
			c.stopAt = func(c *cpu) bool {
				if c.eip == run {
					reached = true
					return true
				}
				return inner(c)
			}
			if _, err := c.call(cv.fn(t, "h_ks_boot")); err != nil {
				t.Fatal(err)
			}
			if cv.sym32(t, c, "h_marker_bad") != 0 {
				t.Error("the marker was opened with other than the full path \\??\\D:\\kswap.skip, FILE_OPEN and read-only access")
			}
			if reached != tc.goRun || cv.sym32(t, c, "ks_state") != tc.state || cv.sym32(t, c, "h_fx_open") != tc.s1 || cv.sym32(t, c, "h_marker_opens") != tc.mOpens {
				t.Errorf("ksw_run reached %v, ks_state %d, S1 opens %d, marker opens %d; want %v, %d, %d, %d", reached, cv.sym32(t, c, "ks_state"), cv.sym32(t, c, "h_fx_open"), cv.sym32(t, c, "h_marker_opens"), tc.goRun, tc.state, tc.s1, tc.mOpens)
			}
			if bound := c.r32(thunk+4*3) == trapBase+0x40; bound != tc.goRun { // K_MMALLOC is entry 3: swap_bind ran
				t.Errorf("thunk table bound %v, want %v (bound only on the way to ksw_run)", bound, tc.goRun)
			}
			if tc.state == 9 || tc.state == 10 {
				if len(fk.hits) != 0 || cv.sym32(t, c, "h_fx_io") != 0 || cv.sym32(t, c, "h_free") != 0 {
					t.Errorf("a no-op or a report touched the kernel (%v) or S1's read", fk.hits)
				}
			}
		})
	}
}

// #893: the record carries the launch's D: as "root;rest" (ks_recpath), and kswap_check puts it into the record in place of the xbe's own path.
func TestKswapRecordCarriesRootAndRest(t *testing.T) {
	t.Parallel()
	k := synthKernel(synthImage, 10)
	sum := sha256.Sum256(k)
	cv := buildCave(t, k)
	const root = `\Device\Harddisk0\Partition1\Games\Halo`
	img := root + `\h720dev\xbx\default.xbe`
	rp := func(root, img string) string { // ks_recpath on its own: "" when it returns 0
		r := cv.ksRun(t, sum, okGame, xbeWith(k), ksDefault(okGame), nil)
		c := r.h.c
		const rootAt, imgAt, outAt = kwGameAt + 0x800, kwGameAt + 0xA00, kwGameAt + 0xC00
		copy(c.mem[rootAt:], root+"\x00")
		copy(c.mem[imgAt:], img+"\x00")
		n, err := c.call(cv.fn(t, "h_ks_recpath"), outAt, 272, rootAt, uint32(len(root)), imgAt, uint32(len(img)))
		if err != nil {
			t.Fatal(err)
		}
		if n == 0 {
			return ""
		}
		return string(c.mem[outAt : outAt+n])
	}
	if got, want := rp(root, img), root+`;h720dev\xbx\default.xbe`; got != want {
		t.Errorf("root;rest = %q, want %q", got, want)
	}
	if got := rp(strings.ToUpper(root), root+`\test.xbe`); got != root+`;test.xbe` {
		t.Errorf("case-insensitive root: %q", got)
	}
	for name, c := range map[string][2]string{
		"no root":        {"", img},
		"other root":     {`\Device\Harddisk0\Partition1\Games\Other`, img},
		"root is prefix": {root + `\h7`, img},
		"image is root":  {root, root},
		"semicolon":      {root, root + `\a;b.xbe`},
		"root + name":    {root, root + "x.xbe"},
	} {
		if got := rp(c[0], c[1]); got != "" {
			t.Errorf("%s: %q, want the xbe's own path (0)", name, got)
		}
	}
	// into the record: the rec pointer and length in struct ksw (after the eight partition entries), the string in the struct's own page
	const ofRec, ofRecLen, strOff = 112 + 8*40, 112 + 8*40 + 4, 0x400
	rec := root + `;h720dev\xbx\default.xbe`
	w := ksDefault(okGame)
	w[ofRec], w[ofRecLen] = kwStruct+strOff, uint32(len(rec))
	padded := append([]byte(rec), 0, 0, 0, 0)
	for i := 0; i+4 <= len(padded); i += 4 {
		w[strOff+uint32(i)] = binary.LittleEndian.Uint32(padded[i:])
	}
	r := cv.ksRun(t, sum, okGame, xbeWith(k), w, nil)
	if r.rc != 0 {
		t.Fatalf("kswap_check returned %d (arg %d)", r.rc, r.word(ofArg))
	}
	at := uint32(hPh + 0x2000)
	if string(r.h.c.mem[at+0x44:at+0x44+uint32(len(rec))]) != rec || r.h.c.r32(at+0x40) != uint32(len(rec)) {
		t.Error("the record's game path is not root;rest")
	}
	if n, others := r.opened(okGame); n != 1 || len(others) != 0 {
		t.Errorf("the xbe is read through its own path: opens %d, others %v", n, others)
	}
}
