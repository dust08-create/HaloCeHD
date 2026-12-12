package main

import (
	"bytes"
	"strings"
	"testing"
)

// Tests of the dry loader's drive-mode look (#786): loader/probe1/ata.c, run as built on the interpreter, with the kernel's calls and the ports answered by
// the test. What the "drive" answers is synthetic; the serial number and model text in it are a marker pattern.

func buildDry(t *testing.T) p1 {
	t.Helper()
	tl := tools(t)
	dir := t.TempDir()
	elfPath, err := BuildProbe1Dry(tl, src1Dir, dir, synthKernel(synthImage, 40), testKeys)
	if err != nil {
		t.Fatal(err)
	}
	segs, sym, err := loadSegs(elfPath)
	if err != nil {
		t.Fatal(err)
	}
	return p1{dir, elfPath, segs, sym}
}

type ataCalls struct {
	names               []string
	access, disp, opts  []uint32
	writeAccess         bool
	codes               []uint32
	ptCmd, ptSends      []uint32
	ptSize, ptIn, ptOut []uint32
	reads               []uint32
	readOffsetPtr       []uint32
	closed              int
}

// ataHost answers NtCreateFile (open fails for the names in fail), NtDeviceIoControlFile (the pass-through: fill, status) and NtReadFile (len bytes each
// time, fail after failAfter reads when failAfter > 0, with the clock advanced by perRead ticks).
type ataHost struct {
	fail      map[string]uint32
	ioctl     uint32            // NTSTATUS of the pass-through
	fillIdent func(buf []byte) // what the drive "sends"
	retStatus byte             // the status register returned in the block
	retError  byte
	failAfter int
	perRead   uint32
}

func (p p1) installAta(t *testing.T, c *cpu, h *ataHost, calls *ataCalls, clock *uint32) {
	thunk := p.fn(t, "kthunk")
	slot := func(i int) uint32 { return thunk - loaderVA + loaderPhys + uint32(4*i) }
	const base = 0xFFF00000
	c.w32(slot(13), base+0x10)
	c.w32(slot(14), base+0x20)
	c.w32(slot(15), base+0x30)
	c.w32(slot(16), base+0x40)
	handles := map[uint32]string{}
	nreads := 0
	c.stopAt = func(c *cpu) bool {
		if c.eip < base || c.eip >= base+0x100 {
			return false
		}
		ret := c.ld(c.r[esp], 4)
		arg := func(i int) uint32 { return c.ld(c.r[esp]+4+uint32(4*i), 4) }
		switch c.eip {
		case base + 0x10:
			as := c.ld(arg(2)+4, 4)
			n := c.ld(as, 2)
			name := string(c.mem[c.phys(c.ld(as+4, 4)) : c.phys(c.ld(as+4, 4))+n])
			calls.names = append(calls.names, name)
			calls.access = append(calls.access, arg(1))
			calls.disp = append(calls.disp, arg(7))
			calls.opts = append(calls.opts, arg(8))
			if arg(1)&0x40000002 != 0 {
				calls.writeAccess = true
			}
			if st, bad := h.fail[strings.ToLower(name)]; bad {
				c.r[eax] = st
			} else {
				hd := 0x100 + uint32(len(handles))
				handles[hd] = name
				c.st(arg(0), 4, hd)
				c.r[eax] = 0
			}
			c.r[esp] += 4 + 4*9
		case base + 0x40: // h, ev, apc, ctx, iosb, code, in, inlen, out, outlen
			calls.codes = append(calls.codes, arg(5))
			in, out := arg(6), arg(8)
			calls.ptIn = append(calls.ptIn, arg(7))
			calls.ptOut = append(calls.ptOut, arg(9))
			if in != out {
				c.r[eax] = 0xC000000D
				c.r[esp] += 4 + 4*10
				break
			}
			pa := c.phys(in)
			calls.ptCmd = append(calls.ptCmd, uint32(c.mem[pa+6]))
			calls.ptSends = append(calls.ptSends, uint32(c.mem[pa+7]))
			size, buf := c.ld(in+8, 4), c.ld(in+12, 4)
			calls.ptSize = append(calls.ptSize, size)
			if h.ioctl != 0 {
				c.r[eax] = h.ioctl
			} else {
				if h.fillIdent != nil && size == 512 {
					h.fillIdent(c.mem[c.phys(buf) : c.phys(buf)+512])
				}
				c.mem[pa] = h.retError
				c.mem[pa+6] = h.retStatus
				c.r[eax] = 0
			}
			c.r[esp] += 4 + 4*10
		case base + 0x20: // h, ev, apc, ctx, iosb, buf, len, off*
			calls.reads = append(calls.reads, arg(6))
			calls.readOffsetPtr = append(calls.readOffsetPtr, arg(7))
			nreads++
			*clock += h.perRead
			if h.failAfter > 0 && nreads > h.failAfter {
				c.r[eax] = 0xC0000185
			} else {
				buf := c.phys(arg(5))
				for i := uint32(0); i < arg(6); i += 512 {
					c.mem[buf+i] = 0xCC
				}
				c.st(arg(4)+4, 4, arg(6))
				c.r[eax] = 0
			}
			c.r[esp] += 4 + 4*8
		case base + 0x30:
			calls.closed++
			c.r[eax] = 0
			c.r[esp] += 4 + 4
		}
		c.eip = ret
		return false
	}
}

func identFill(w63, w80, w83, w88, w93 uint16) func([]byte) {
	return func(b []byte) {
		for i := range b {
			b[i] = 0xAB // serial number, model text and every other word: a marker
		}
		put := func(n int, v uint16) { b[2*n], b[2*n+1] = byte(v), byte(v>>8) }
		put(63, w63)
		put(80, w80)
		put(83, w83)
		put(88, w88)
		put(93, w93)
	}
}

func resWords(c *cpu, base uint32, n int) []uint32 {
	w := make([]uint32, n)
	for i := range w {
		w[i] = c.r32(base + uint32(4*i))
	}
	return w
}

func TestAtaIdentify(t *testing.T) {
	p := buildDry(t)
	const res = 0x00F50000
	run := func(h *ataHost) (*cpu, []uint32, ataCalls) {
		c := p.machine(t)
		var calls ataCalls
		var clk uint32
		p.installAta(t, c, h, &calls, &clk)
		for i := uint32(0); i < 96; i++ {
			c.mem[res+i] = 0x77
		}
		if _, err := c.call(p.fn(t, "ata_identify"), res); err != nil {
			t.Fatal(err)
		}
		return c, resWords(c, res, 8), calls
	}
	// a drive at UDMA 5 on an 80-wire cable, LBA48
	c, w, calls := run(&ataHost{fillIdent: identFill(0x0407, 0x007E, 0x7C68, 0x203F, 0x6001), retStatus: 0x50})
	if w[0] != 0 || w[1] != 1 || w[2] != 0x5000 || w[3] != 0x0407 || w[4] != 0x7E || w[5] != 0x7C68 || w[6] != 0x203F || w[7] != 0x6001 {
		t.Errorf("result words % x", w)
	}
	if len(calls.names) != 1 || calls.names[0] != `\Device\Harddisk0\Partition0` || calls.access[0] != 0x80100000 || calls.disp[0] != 1 || calls.opts[0] != 0x20 {
		t.Errorf("open: %v access %v disposition %v options %v", calls.names, calls.access, calls.disp, calls.opts)
	}
	if calls.writeAccess || len(calls.codes) != 1 || calls.codes[0] != 0x4D028 || calls.ptCmd[0] != 0xEC || calls.ptSends[0] != 0 || calls.ptSize[0] != 512 ||
		calls.ptIn[0] != 16 || calls.ptOut[0] != 16 || calls.closed != 1 {
		t.Errorf("calls: write %v codes %#x cmd %#x sends %v size %v in %v out %v closed %d", calls.writeAccess, calls.codes, calls.ptCmd, calls.ptSends,
			calls.ptSize, calls.ptIn, calls.ptOut, calls.closed)
	}
	// the buffer is zero afterwards and the marker is nowhere in the result block (the 24 words after the five copied ones included)
	id := p.fn(t, "ident") - loaderVA + loaderPhys
	if !bytes.Equal(c.mem[id:id+512], make([]byte, 512)) {
		t.Error("the IDENTIFY buffer is not wiped")
	}
	for i := uint32(0); i < 96; i++ {
		if (i >= 32 && i < 96 && c.mem[res+i] != 0x77) || c.mem[res+i] == 0xAB {
			t.Errorf("result byte %d is %#x", i, c.mem[res+i])
			break
		}
	}
	// the drive answers ERR: nothing is shown as a result
	_, w, _ = run(&ataHost{fillIdent: identFill(1, 2, 3, 4, 5), retStatus: 0x51, retError: 0x04})
	if w[0] != 0xC0000185 || w[1] != 0 || w[2] != 0x5104 || w[3] != 0 || w[6] != 0 {
		t.Errorf("an ERR answer: % x", w)
	}
	// the request fails, the open fails, the drive sends nothing
	_, w, _ = run(&ataHost{ioctl: 0xC0000010})
	if w[0] != 0xC0000010 || w[1] != 0 {
		t.Errorf("a failed request: % x", w)
	}
	_, w, calls = run(&ataHost{fail: map[string]uint32{`\device\harddisk0\partition0`: 0xC0000022}})
	if w[0] != 0xC0000022 || w[1] != 0 || len(calls.codes) != 0 {
		t.Errorf("a failed open: % x, %d requests", w, len(calls.codes))
	}
	_, w, _ = run(&ataHost{})
	if w[0] != 0xC0000185 || w[1] != 0 {
		t.Errorf("an empty answer: % x", w)
	}
}

func TestAtaDecode(t *testing.T) {
	p := buildDry(t)
	c := p.machine(t)
	call := func(name string, a uint32) int32 {
		r, err := c.call(p.fn(t, name), a)
		if err != nil {
			t.Fatal(err)
		}
		return int32(r)
	}
	// word 88: low byte supported (highest bit), high byte selected (the set bit)
	for _, tc := range []struct {
		w88      uint32
		max, sel int32
	}{{0x203F, 5, 5}, {0x0407, 2, 2}, {0x0007, 2, -1}, {0x0000, -1, -1}, {0x103F, 5, 4}, {0x4040, 6, 6}} {
		if m, s := call("ata_udma_max", tc.w88), call("ata_udma_selected", tc.w88); m != tc.max || s != tc.sel {
			t.Errorf("word 88 %#x: max %d selected %d, want %d %d", tc.w88, m, s, tc.max, tc.sel)
		}
	}
	for _, tc := range []struct {
		w93 uint32
		out int32
	}{{0x6001, 1}, {0x4001, 0}, {0x2000, -1}, {0xE000, -1}, {0x0000, -1}} {
		if got := call("ata_cable80", tc.w93); got != tc.out {
			t.Errorf("word 93 %#x: %d, want %d", tc.w93, got, tc.out)
		}
	}
	if got := call("ata_udma_byte", 0xC5112233); got != 0xC5 {
		t.Errorf("udma byte %#x", got)
	}
}

func TestAtaTimingReadsOnly(t *testing.T) {
	p := buildDry(t)
	c := p.machine(t)
	var addr uint32
	var outs []uint32
	var ins []uint32
	c.io = func(write bool, port uint16, size int, val uint32) uint32 {
		switch {
		case write && port == 0xCF8 && size == 4:
			addr = val
			outs = append(outs, val)
		case !write && port == 0xCFC && size == 4:
			ins = append(ins, addr)
			return 0x11000000 + (addr & 0xFF)
		default:
			t.Errorf("port %#x write %v size %d", port, write, size)
		}
		return 0
	}
	const res = 0x00F50000
	if _, err := c.call(p.fn(t, "ata_timing"), res); err != nil {
		t.Fatal(err)
	}
	w := resWords(c, res, 14)
	if w[8] != 0x11000050 || w[9] != 0x11000058 || w[10] != 0x11000060 {
		t.Errorf("config dwords % x", w[8:11])
	}
	want := []uint32{0x80004850, 0x80004858, 0x80004860} // bus 0, device 9, function 0
	if len(outs) != 3 || outs[0] != want[0] || outs[1] != want[1] || outs[2] != want[2] {
		t.Errorf("address port writes %#x, want %#x", outs, want)
	}
}

func TestAtaSpeed(t *testing.T) {
	p := buildDry(t)
	const res = 0x00F50000
	run := func(h *ataHost) (*cpu, []uint32, ataCalls) {
		c := p.machine(t)
		var calls ataCalls
		var clk uint32 = 0xFFFF00 // near the 24-bit wrap on purpose
		p.installAta(t, c, h, &calls, &clk)
		c.io = func(write bool, port uint16, size int, val uint32) uint32 {
			if write || port != 0x8008 || size != 4 {
				t.Errorf("port %#x write %v size %d: only the PM timer may be touched", port, write, size)
			}
			return clk
		}
		if _, err := c.call(p.fn(t, "ata_speed"), res); err != nil {
			t.Fatal(err)
		}
		return c, resWords(c, res, 24), calls
	}
	// partitions 1 and 2 do not open, 3 does; 25000 ticks a request: 256 requests, 6.4M ticks, 32 MB
	c, w, calls := run(&ataHost{fail: map[string]uint32{`\device\harddisk0\partition1`: 0xC0000034, `\device\harddisk0\partition2`: 0xC0000034}, perRead: 25000})
	// words: 11 status, 12 part, 13 bytes, 14 ticks, 15 request, 16 tenth MB/s, 17 requests
	if w[11] != 0 || w[12] != 3 || w[13] != 0x2000000 || w[14] != 6400000 || w[15] != 0x20000 || w[17] != 256 {
		t.Errorf("result % x", w[11:18])
	}
	if want := uint32(32768 * 3375 / (6400000 / 1000) * 10 / 1024); w[16] != want || want != 168 {
		t.Errorf("speed %d tenths, want %d", w[16], want)
	}
	if len(calls.names) != 3 || calls.names[2] != `\Device\Harddisk0\Partition3` || calls.writeAccess || len(calls.reads) != 256 || calls.closed != 1 {
		t.Errorf("opens %v, write %v, %d reads, closed %d", calls.names, calls.writeAccess, len(calls.reads), calls.closed)
	}
	for i, l := range calls.reads {
		if l != 0x20000 || calls.readOffsetPtr[i] != 0 {
			t.Errorf("read %d: %d bytes, offset pointer %#x", i, l, calls.readOffsetPtr[i])
			break
		}
	}
	for _, a := range calls.access {
		if a != 0x80100000 {
			t.Errorf("open access %#x", a)
		}
	}
	big := p.fn(t, "big") - loaderVA + loaderPhys
	if !bytes.Equal(c.mem[big:big+0x20000], make([]byte, 0x20000)) {
		t.Error("the disk's bytes are still in the loader's memory")
	}
	// a slow disk: stopped after 4 s of timer (13.5M ticks), 100000 ticks a request
	_, w, calls = run(&ataHost{perRead: 100000})
	if w[17] != 136 || w[14] != 13600000 || w[13] != 136*0x20000 || len(calls.reads) != 136 {
		t.Errorf("a slow disk: %d requests, %d ticks, %d bytes", w[17], w[14], w[13])
	}
	// a read fails midway: the status is shown, what was read is kept
	_, w, _ = run(&ataHost{perRead: 25000, failAfter: 10})
	if w[11] != 0xC0000185 || w[17] != 10 || w[13] != 10*0x20000 {
		t.Errorf("a failing read: status %#x, %d requests, %d bytes", w[11], w[17], w[13])
	}
	// nothing opens
	fail := map[string]uint32{}
	for n := 1; n <= 7; n++ {
		fail[`\device\harddisk0\partition`+string(rune('0'+n))] = 0xC0000034
	}
	_, w, calls = run(&ataHost{fail: fail})
	if w[11] != 0xC0000034 || w[12] != 0 || w[13] != 0 || w[16] != 0 || len(calls.reads) != 0 {
		t.Errorf("no partition: % x", w[11:18])
	}
}
