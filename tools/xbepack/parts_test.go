package main

import (
	"bytes"
	"encoding/binary"
	"math/bits"
	"os"
	"strings"
	"testing"
)

// Tests of the loader's partition query (#780 level 2 of D-arch-277): loader/probe1/parts.c, run as built on the interpreter with the kernel's four calls
// answered by the test. What the host answers is synthetic; no Microsoft byte and no key is in any of it.

// hostTable is a host's answer as parts.c leaves it in struct host_part (10 words each): entry 0 and the reserved words carry junk on purpose, stage_build must
// zero them in the record.
func hostTable() [8][10]uint32 {
	var t [8][10]uint32
	t[0] = [10]uint32{0xDEAD0000, 0xF, 1, 2, 3, 4, 5, 6, 7, 8}
	t[1] = [10]uint32{0, 0xF, 0x55F400, 0, 0x9896B0, 0, 0x1234, 0xBAD, 1, 0xBAD}                      // E: as the retail layout has it
	t[2] = [10]uint32{0, 0xF, 0x465400, 0, 0xFA000, 0, 0x5678, 0, 2, 0}                               // C:
	t[3] = [10]uint32{0, 0xD, 0, 0, 0x177000, 0, 0x9ABC, 0, 0, 0}                                     // X: a host that gives only a length and a checksum
	t[4] = [10]uint32{0xC0000034, 0, 0, 0, 0, 0, 0, 0, 0, 0}                                          // Y: not there
	t[5] = [10]uint32{0, 0xB, 0x400 + 2*0x177000, 0, 0x177000, 0, 0, 0, 5, 0}                         // Z:
	t[6] = [10]uint32{0, 0xB, 0xEE8AB0, 0x1, 0x1234567, 0x2, 0, 0, 6, 0}                              // F: a 64-bit start and length
	t[7] = [10]uint32{0xC0000010, 0, 0, 0, 0, 0, 0, 0, 0, 0}                                          // G: opened, the information request failed
	return t
}

func refSum(s []byte) uint32 {
	sum := uint32(0x3237484C)
	for i := 0; i < 128; i++ {
		sum = bits.RotateLeft32(sum, 5) + binary.LittleEndian.Uint32(s[4*i:])
		sum ^= uint32(i)
	}
	return sum
}

func TestProbe1PartSum(t *testing.T) {
	p := buildP1(t, synthKernel(synthImage, 20))
	sector := make([]byte, 512)
	for i := range sector {
		sector[i] = byte(i*7 + 3)
	}
	const at = 0x00F20000
	for name, data := range map[string][]byte{"pattern": sector, "zeros": make([]byte, 512), "ones": bytes.Repeat([]byte{0xFF}, 512)} {
		c := p.machine(t)
		copy(c.mem[at:], data)
		got, err := c.call(p.fn(t, "part_sum"), at)
		if err != nil {
			t.Fatal(err)
		}
		if got != refSum(data) {
			t.Errorf("%s: sum %#x, reference %#x", name, got, refSum(data))
		}
	}
	// the same value the kernel's host test holds for the same sector (kernel tests/unit/hand_over_record_sim.cpp)
	c := p.machine(t)
	copy(c.mem[at:], sector)
	if got, _ := c.call(p.fn(t, "part_sum"), at); got != 0x595B5C73 {
		t.Errorf("the test sector's sum is %#x, the kernel's test expects 0x595b5c73", got)
	}
	// one changed bit anywhere changes it
	sector[300] ^= 0x10
	c = p.machine(t)
	copy(c.mem[at:], sector)
	if got, _ := c.call(p.fn(t, "part_sum"), at); got == 0x595B5C73 {
		t.Error("a changed bit left the sum as it was")
	}
}

func info(start, length uint64, number uint32) []byte {
	b := make([]byte, 32)
	binary.LittleEndian.PutUint64(b, start)
	binary.LittleEndian.PutUint64(b[8:], length)
	binary.LittleEndian.PutUint32(b[20:], number)
	return b
}

func TestProbe1PartFromInfo(t *testing.T) {
	p := buildP1(t, synthKernel(synthImage, 21))
	const out, in = 0x00F30000, 0x00F31000
	cases := []struct {
		name  string
		info  []byte
		got   uint32
		flags uint32
		start uint64
		len   uint64
		num   uint32
	}{
		{"start and length", info(0x55F400*512, 0x9896B0*512, 1), 28, 0xB, 0x55F400, 0x9896B0, 1},
		{"length only", info(0, 0x177000*512, 0), 28, 0x9, 0, 0x177000, 0},
		{"a 64-bit start", info(0x100000000*512, 0x200000000*512, 6), 28, 0xB, 0x100000000, 0x200000000, 6},
		{"start not a whole sector", info(0x55F400*512+1, 0x9896B0*512, 1), 28, 0x9, 0, 0x9896B0, 1},
		{"length not a whole sector", info(0x55F400*512, 0x9896B0*512+511, 1), 28, 0xA, 0x55F400, 0, 1},
		{"length 0", info(0x55F400*512, 0, 1), 28, 0xA, 0x55F400, 0, 1},
		{"nothing reported", info(0, 0, 0), 28, 0x8, 0, 0, 0},
		{"too short an answer", info(0x55F400*512, 0x9896B0*512, 1), 23, 0, 0, 0, 0},
		{"no answer", info(0x55F400*512, 0x9896B0*512, 1), 0, 0, 0, 0, 0},
		{"a number over 255", info(0x55F400*512, 0x9896B0*512, 0x100), 28, 0xB, 0x55F400, 0x9896B0, 0},
		{"the largest sector count", info(0xFFFFFFFFFFFFFE00, 0xFFFFFFFFFFFFFE00, 7), 28, 0xB, 0x7FFFFFFFFFFFFF, 0x7FFFFFFFFFFFFF, 7},
	}
	for _, tc := range cases {
		c := p.machine(t)
		for i := uint32(0); i < 40; i++ {
			c.mem[out+i] = 0
		}
		copy(c.mem[in:], tc.info)
		if _, err := c.call(p.fn(t, "part_from_info"), out, in, tc.got); err != nil {
			t.Fatal(err)
		}
		w := func(i uint32) uint32 { return c.r32(out + 4*i) }
		start, length := uint64(w(3))<<32|uint64(w(2)), uint64(w(5))<<32|uint64(w(4))
		if w(1) != tc.flags || start != tc.start || length != tc.len || w(8) != tc.num || w(0) != 0 || w(7) != 0 || w(9) != 0 {
			t.Errorf("%s: flags %#x start %#x length %#x number %d, want %#x %#x %#x %d", tc.name, w(1), start, length, w(8), tc.flags, tc.start, tc.len, tc.num)
		}
	}
}

// What the host's calls were asked, per partition.
type partCall struct {
	opened, closed         map[uint32]bool
	access, share, disp    []uint32
	opts                   []uint32
	codes                  []uint32
	outLens, readLens      []uint32
	names                  []string
	badOutput, writeAccess bool
}

type hostPart struct {
	openStatus  uint32 // NtCreateFile fails with it
	ioctlStatus uint32 // the information request fails with it
	info        []byte // what it returns (28 bytes)
	sector      []byte // the first sector, nil: the read fails
}

func (p p1) installHost(t *testing.T, c *cpu, host map[string]hostPart, calls *partCall) {
	thunk := p.fn(t, "kthunk")
	slot := func(i int) uint32 { return thunk - loaderVA + loaderPhys + uint32(4*i) }
	const base = 0xFFF00000
	// import order: 13 common, NtCreateFile, NtReadFile, NtClose, NtDeviceIoControlFile
	c.w32(slot(13), base+0x10)
	c.w32(slot(14), base+0x20)
	c.w32(slot(15), base+0x30)
	c.w32(slot(16), base+0x40)
	calls.opened, calls.closed = map[uint32]bool{}, map[uint32]bool{}
	byHandle := map[uint32]hostPart{}
	c.stopAt = func(c *cpu) bool {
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
			name := string(c.mem[c.phys(c.ld(as+4, 4)) : c.phys(c.ld(as+4, 4))+n])
			calls.names = append(calls.names, name)
			calls.access = append(calls.access, arg(1))
			calls.share = append(calls.share, arg(6))
			calls.disp = append(calls.disp, arg(7))
			calls.opts = append(calls.opts, arg(8))
			if arg(1)&0x40000002 != 0 { // GENERIC_WRITE or FILE_WRITE_DATA
				calls.writeAccess = true
			}
			h, ok := host[strings.ToLower(name)]
			switch {
			case !ok:
				c.r[eax] = 0xC0000034
			case h.openStatus != 0:
				c.r[eax] = h.openStatus
			default:
				handle := 0x100 + uint32(len(calls.opened))
				calls.opened[handle] = true
				byHandle[handle] = h
				c.st(arg(0), 4, handle)
				c.r[eax] = 0
			}
			c.r[esp] += 4 + 4*9
		case base + 0x40: // NtDeviceIoControlFile(h, ev, apc, ctx, iosb*, code, in, inlen, out, outlen)
			calls.codes = append(calls.codes, arg(5))
			calls.outLens = append(calls.outLens, arg(9))
			h := byHandle[arg(0)]
			if arg(5) != 0x74004 || arg(9) < 28 || arg(6) != 0 || arg(7) != 0 {
				calls.badOutput = true
			}
			if h.ioctlStatus != 0 {
				c.r[eax] = h.ioctlStatus
			} else {
				copy(c.mem[c.phys(arg(8)):], h.info)
				c.st(arg(4)+4, 4, uint32(len(h.info)))
				c.r[eax] = 0
			}
			c.r[esp] += 4 + 4*10
		case base + 0x20: // NtReadFile(h, ev, apc, ctx, iosb*, buf, len, off*)
			calls.readLens = append(calls.readLens, arg(6))
			h := byHandle[arg(0)]
			if h.sector == nil || arg(6) != 512 {
				c.r[eax] = 0xC0000185 // STATUS_IO_DEVICE_ERROR
			} else {
				copy(c.mem[c.phys(arg(5)):], h.sector)
				c.st(arg(4)+4, 4, 512)
				c.r[eax] = 0
			}
			c.r[esp] += 4 + 4*8
		case base + 0x30:
			calls.closed[arg(0)] = true
			c.r[eax] = 0
			c.r[esp] += 4 + 4
		}
		c.eip = ret
		return false
	}
}

func TestProbe1AsksTheHostForItsPartitions(t *testing.T) {
	p := buildP1(t, synthKernel(synthImage, 22))
	sec := func(seed byte) []byte {
		b := make([]byte, 512)
		for i := range b {
			b[i] = byte(i)*seed + 1
		}
		return b
	}
	sectors := map[int][]byte{1: sec(3), 2: sec(5), 6: sec(11)}
	host := map[string]hostPart{
		`\device\harddisk0\partition1`: {info: info(0x55F400*512, 0x9896B0*512, 1)[:28], sector: sectors[1]},
		`\device\harddisk0\partition2`: {info: info(0, 0xFA000*512, 0)[:28], sector: sectors[2]},
		// 3 is not there at all: no entry in the map
		`\device\harddisk0\partition4`: {ioctlStatus: 0xC0000010, sector: sec(7)},
		`\device\harddisk0\partition5`: {info: info(0x400*512, 0x177000*512, 5)[:28]}, // the read fails
		`\device\harddisk0\partition6`: {info: info(0xEE8AB0*512, 0x1000000*512, 6)[:28], sector: sectors[6]},
		`\device\harddisk0\partition7`: {openStatus: 0xC0000022},
	}
	c := p.machine(t)
	var calls partCall
	p.installHost(t, c, host, &calls)
	const out = 0x00F40000
	for i := uint32(0); i < 320; i++ {
		c.mem[out+i] = 0xA5 // junk: every entry must be written
	}
	if _, err := c.call(p.fn(t, "parts_query"), out); err != nil {
		t.Fatal(err)
	}
	w := func(n, i uint32) uint32 { return c.r32(out + 40*n + 4*i) }
	for i := uint32(0); i < 10; i++ {
		if w(0, i) != 0 {
			t.Errorf("entry 0 word %d is %#x", i, w(0, i))
		}
	}
	// partition 1: everything; 2: a length and a sum, no start; 3: not there; 4: the request failed; 5: no sum; 6: all; 7: open failed
	type want struct{ status, flags, startLo, lenLo, sum, number uint32 }
	wants := map[uint32]want{
		1: {0, 0xF, 0x55F400, 0x9896B0, refSum(sectors[1]), 1},
		2: {0, 0xD, 0, 0xFA000, refSum(sectors[2]), 0},
		3: {0xC0000034, 0, 0, 0, 0, 0},
		4: {0xC0000010, 0, 0, 0, 0, 0},
		5: {0, 0xB, 0x400, 0x177000, 0, 5},
		6: {0, 0xF, 0xEE8AB0, 0x1000000, refSum(sectors[6]), 6},
		7: {0xC0000022, 0, 0, 0, 0, 0},
	}
	for n, e := range wants {
		got := want{w(n, 0), w(n, 1), w(n, 2), w(n, 4), w(n, 6), w(n, 8)}
		if got != e || w(n, 3) != 0 || w(n, 5) != 0 || w(n, 7) != 0 || w(n, 9) != 0 {
			t.Errorf("partition %d: %+v (words 3,5,7,9: %#x %#x %#x %#x), want %+v", n, got, w(n, 3), w(n, 5), w(n, 7), w(n, 9), e)
		}
	}
	// what was asked: seven opens, read access only, FILE_OPEN, no directory flag, one information request each on those that opened, 512-byte reads, all closed
	if len(calls.names) != 7 {
		t.Fatalf("%d opens, want 7", len(calls.names))
	}
	for i, n := range calls.names {
		if n != `\Device\Harddisk0\Partition`+string(rune('1'+i)) {
			t.Errorf("open %d is %q", i, n)
		}
		if calls.access[i] != 0x80100000 || calls.disp[i] != 1 || calls.opts[i] != 0x20 || calls.share[i] != 3 {
			t.Errorf("open %d: access %#x share %d disposition %d options %#x", i, calls.access[i], calls.share[i], calls.disp[i], calls.opts[i])
		}
	}
	if calls.writeAccess || calls.badOutput {
		t.Errorf("a write access was asked for (%v) or a device control other than the partition information (%v)", calls.writeAccess, calls.badOutput)
	}
	for _, code := range calls.codes {
		if code != 0x74004 {
			t.Errorf("device control %#x", code)
		}
	}
	if len(calls.codes) != 5 || len(calls.readLens) != 4 { // opened: 1, 2, 4, 5, 6; read after a good answer: 1, 2, 5, 6
		t.Errorf("%d device controls and %d reads, want 5 and 4", len(calls.codes), len(calls.readLens))
	}
	for _, l := range calls.readLens {
		if l != 512 {
			t.Errorf("a read of %d bytes", l)
		}
	}
	if len(calls.opened) != 5 || len(calls.closed) != 5 {
		t.Errorf("%d handles opened, %d closed", len(calls.opened), len(calls.closed))
	}
	for h := range calls.opened {
		if !calls.closed[h] {
			t.Errorf("handle %#x was not closed", h)
		}
	}
	// no sector is left in memory
	sec0 := p.fn(t, "sector") - loaderVA + loaderPhys
	for _, b := range c.mem[sec0 : sec0+512] {
		if b != 0 {
			t.Error("the first sector is still in the loader's memory")
			break
		}
	}
}

// The dry build: it builds beside probe1.xbe, does not depend on the kernel file, has its result block, imports no more than probe1, and the real build has none of
// the dry code.
func TestProbe1DryBuild(t *testing.T) {
	tl := tools(t)
	dir1, dir2 := t.TempDir(), t.TempDir()
	e1, err := BuildProbe1Dry(tl, src1Dir, dir1, synthKernel(synthImage, 30), testKeys)
	if err != nil {
		t.Fatal(err)
	}
	e2, err := BuildProbe1Dry(tl, src1Dir, dir2, synthKernel(synthImage, 31), synthKeys(4, 3000))
	if err != nil {
		t.Fatal(err)
	}
	pack := func(path string) []byte {
		img, err := FromELF(path, "kthunk", "PROBE1 PARTITIONS DRY", 0x50524F45)
		if err != nil {
			t.Fatal(err)
		}
		b, err := Pack(img)
		if err != nil {
			t.Fatal(err)
		}
		return b
	}
	if !bytes.Equal(pack(e1), pack(e2)) {
		t.Error("the dry build differs with the kernel file or the key file: it must not depend on them")
	}
	if err := CheckNoSIMDExcept(tl, e1, "tramp_start", "fninit"); err != nil {
		t.Error(err)
	}
	a, err := ElfSymbol(e1, "dry_result")
	if err != nil || a < 0x11000 || a&3 != 0 {
		t.Errorf("dry_result at %#x: %v", a, err)
	}
	real := buildP1(t, synthKernel(synthImage, 32))
	if _, err := ElfSymbol(real.elf, "dry_result"); err == nil {
		t.Error("the real loader holds the dry result block")
	}
	// #786: none of the drive-mode code (IDENTIFY through the pass-through, the timing registers, the speed read) is in the real loader, and it asks for no
	// pass-through request: the code 0x4D028 and the 128 KB read buffer are not in its file
	for _, sym := range []string{"ata_identify", "ata_timing", "ata_speed", "ata_udma_max", "ata_udma_selected", "ata_cable80", "ata_udma_byte", "ident", "big"} {
		if _, err := ElfSymbol(real.elf, sym); err == nil {
			t.Errorf("the real loader holds %s", sym)
		}
		if _, err := ElfSymbol(e1, sym); err != nil {
			t.Errorf("the dry loader lacks %s: %v", sym, err)
		}
	}
	if f, err := os.ReadFile(real.elf); err != nil {
		t.Fatal(err)
	} else if bytes.Contains(f, []byte{0x28, 0xD0, 0x04, 0x00}) {
		t.Error("the real loader holds the constant of the IDE pass-through request (0x4D028)")
	}
	if f, err := os.ReadFile(e1); err != nil {
		t.Fatal(err)
	} else if !bytes.Contains(f, []byte{0x28, 0xD0, 0x04, 0x00}) {
		t.Error("the check for that constant sees nothing in the dry loader: it proves nothing")
	}
	segs, sym, err := loadSegs(e1)
	if err != nil {
		t.Fatal(err)
	}
	// the block's start: the magic 'H7DR', version 1, state 0, count 8
	c := newCPU(segs)
	pa := sym["dry_result"] - loaderVA + loaderPhys
	if c.r32(pa) != 0x52443748 || c.r32(pa+4) != 2 || c.r32(pa+8) != 0 || c.r32(pa+12) != 8 {
		t.Errorf("result block starts % x", c.mem[pa:pa+16])
	}
}
