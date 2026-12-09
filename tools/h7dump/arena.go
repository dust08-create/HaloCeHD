// Package h7dump reads the dw arena (#659 design, S1 #670): the control block and the trace rings of the fixed 4 MB RAM arena that
// survives resets. The layout constants are the macros of src/dw/dw.h; layout_test.go parses that header and fails when they differ.
// The bytes come from `xbx ram --out FILE 0x84C00000 0x2A000` (the control block through the end of the rings) or, later, from a crash dump.
package h7dump

import (
	"encoding/binary"
	"fmt"
	"math/bits"
	"strings"
)

// The layout (src/dw/dw.h).
const (
	ArenaPhys = 0x04C00000
	ArenaSize = 0x00400000
	Magic     = 0x31575744
	Version   = 1
	CtlSize   = 0x1000
	OffRings  = 0x020000
	ClearSize = 0x02A000 // what a capture needs: the control block through the end of the rings

	CMagic     = 0x00
	CVersion   = 0x04
	CSize      = 0x08
	CPhys      = 0x0C
	CBootSeq   = 0x10
	CSurvived  = 0x14
	CFlags     = 0x18
	CHdrCRC    = 0x1C
	CStage     = 0x20
	CState     = 0x24
	CHBISR     = 0x28
	CHBPresent = 0x2C
	CWaitCur   = 0x30
	CWaitT0    = 0x34
	CBootTSC   = 0x38
	CBootTick  = 0x3C
	CCost      = 0x40
	CCostN     = 0x58
	CCostBase  = 0x5C
	CArenaVA   = 0x60
	CBootHeads = 0x68
	CCostRaw   = 0x80
	CRingTab   = 0x100
	RingDesc   = 16
	NRing      = 6
	NRingMax   = 16
)

// Ring ids and record sizes.
const (
	RScope = iota
	RGPU
	RWait
	RCrumb
	RFrame
	RFop
)

// RingN, RingE and RingOff are the header's DW_*_N (records), DW_*_E (record bytes) and DW_*_OFF (arena offset) per ring, in ring-id order
// (the reader takes the real values from the ring table; layout_test.go holds these equal to the header).
var (
	RingN   = [NRing]uint32{1024, 256, 256, 256, 256, 64}
	RingE   = [NRing]uint32{8, 32, 16, 32, 32, 32}
	RingOff = [NRing]uint32{OffRings + 0x0000, OffRings + 0x2000, OffRings + 0x4000, OffRings + 0x5000, OffRings + 0x7000, OffRings + 0x9000}
)

// RingNames in ring-id order.
var RingNames = [NRing]string{"scope", "gpu", "wait", "crumb", "frame", "fop"}

// Control is the decoded control block.
type Control struct {
	BootSeq, Survived, Flags, HdrCRC                uint32
	Stage, State, HBISR, HBPresent, WaitCur, WaitT0 uint32
	BootTSC, BootTick, ArenaVA                      uint32
	Cost, CostRaw, BootHeads                        [NRing]uint32
	CostN, CostBase                                 uint32
}

// Ring is one ring descriptor of the control block.
type Ring struct{ Off, Nent, Esize, Head uint32 }

// Arena is a parsed capture.
type Arena struct {
	Raw   []byte
	Ctl   Control
	Rings [NRing]Ring
}

func u32(b []byte, off int) uint32 { return binary.LittleEndian.Uint32(b[off:]) }

func crcWords(b []byte, off, n int) uint32 {
	h := uint32(0x5A17C0DE)
	for i := 0; i < n; i++ {
		h = bits.RotateLeft32(h, 7) ^ (u32(b, off+4*i) + uint32(i))
	}
	return h
}

// HdrCRC is the control block's static crc (dw_arena.c dw_hdrcrc): version .. phys and the ring table without the heads.
func HdrCRC(b []byte) uint32 {
	h := crcWords(b, CVersion, 3)
	for i := 0; i < NRingMax; i++ {
		h = bits.RotateLeft32(h, 3) ^ crcWords(b, CRingTab+i*RingDesc, 3)
	}
	return h
}

// Parse checks the magic, version, size, phys and header crc of a capture that starts at the arena base and decodes the control block.
func Parse(b []byte) (*Arena, error) {
	if len(b) < OffRings {
		return nil, fmt.Errorf("capture is %d bytes, need at least %#x (the control block and the rings)", len(b), OffRings)
	}
	if u32(b, CMagic) != Magic {
		return nil, fmt.Errorf("no arena magic (found %#x, want %#x)", u32(b, CMagic), uint32(Magic))
	}
	if u32(b, CVersion) != Version || u32(b, CSize) != ArenaSize || u32(b, CPhys) != ArenaPhys {
		return nil, fmt.Errorf("arena header differs: version %d size %#x phys %#x", u32(b, CVersion), u32(b, CSize), u32(b, CPhys))
	}
	if want := HdrCRC(b); u32(b, CHdrCRC) != want {
		return nil, fmt.Errorf("header crc %#x, computed %#x", u32(b, CHdrCRC), want)
	}
	a := &Arena{Raw: b}
	c := &a.Ctl
	c.BootSeq, c.Survived, c.Flags, c.HdrCRC = u32(b, CBootSeq), u32(b, CSurvived), u32(b, CFlags), u32(b, CHdrCRC)
	c.Stage, c.State, c.HBISR, c.HBPresent = u32(b, CStage), u32(b, CState), u32(b, CHBISR), u32(b, CHBPresent)
	c.WaitCur, c.WaitT0, c.BootTSC, c.BootTick, c.ArenaVA = u32(b, CWaitCur), u32(b, CWaitT0), u32(b, CBootTSC), u32(b, CBootTick), u32(b, CArenaVA)
	c.CostN, c.CostBase = u32(b, CCostN), u32(b, CCostBase)
	for i := 0; i < NRing; i++ {
		c.Cost[i], c.CostRaw[i], c.BootHeads[i] = u32(b, CCost+4*i), u32(b, CCostRaw+4*i), u32(b, CBootHeads+4*i)
		d := CRingTab + i*RingDesc
		a.Rings[i] = Ring{u32(b, d), u32(b, d+4), u32(b, d+8), u32(b, d+12)}
		r := a.Rings[i]
		if r.Nent == 0 || r.Nent&(r.Nent-1) != 0 || r.Esize == 0 || r.Esize%4 != 0 || int(r.Off)+int(r.Nent*r.Esize) > len(b) {
			return nil, fmt.Errorf("ring %s: bad descriptor %+v for a %d-byte capture", RingNames[i], r, len(b))
		}
	}
	return a, nil
}

// Records returns the newest min(head, nent) records of ring r, oldest first; each record is its u32 words.
func (a *Arena) Records(r int) [][]uint32 {
	rg := a.Rings[r]
	n := rg.Head
	if n > rg.Nent {
		n = rg.Nent
	}
	out := make([][]uint32, 0, n)
	for k := uint32(0); k < n; k++ {
		idx := (rg.Head - n + k) & (rg.Nent - 1)
		off := int(rg.Off + idx*rg.Esize)
		w := make([]uint32, rg.Esize/4)
		for j := range w {
			w[j] = u32(a.Raw, off+4*j)
		}
		out = append(out, w)
	}
	return out
}

// ThisBoot is the number of records written since this boot (the heads minus the heads saved at dw_boot).
func (a *Arena) ThisBoot(r int) uint32 { return a.Rings[r].Head - a.Ctl.BootHeads[r] }

// FrameCost is the metered ring cost per governed frame of this boot, in TSC cycles: records per frame times the metered full-call cost,
// summed over the rings. It is 0 when no frame has been recorded.
func (a *Arena) FrameCost() (cycles float64, frames uint32) {
	frames = a.ThisBoot(RFrame)
	if frames == 0 {
		return 0, 0
	}
	var tot float64
	for r := 0; r < NRing; r++ {
		tot += float64(a.ThisBoot(r)) * float64(a.Ctl.Cost[r])
	}
	return tot / float64(frames), frames
}

// Summary is the one-screen text of a capture: the control block, the rings' fill and the metered cost.
func (a *Arena) Summary(tscPerUS float64) string {
	var s strings.Builder
	c := a.Ctl
	fmt.Fprintf(&s, "arena %#x phys, VA %#x: boot %d, survived %d, flags %#x (bit0 kept, bit1 created), heartbeat presents %d, wait site %d\n",
		ArenaPhys, c.ArenaVA, c.BootSeq, c.Survived, c.Flags, c.HBPresent, c.WaitCur)
	fmt.Fprintf(&s, "%-6s %8s %6s %10s %10s %9s %9s\n", "ring", "entries", "esize", "head", "this boot", "cost", "raw")
	for r := 0; r < NRing; r++ {
		rg := a.Rings[r]
		fmt.Fprintf(&s, "%-6s %8d %6d %10d %10d %7dcy %7dcy\n", RingNames[r], rg.Nent, rg.Esize, rg.Head, a.ThisBoot(r), c.Cost[r], c.CostRaw[r])
	}
	fmt.Fprintf(&s, "meter: %d iterations per ring, empty loop %d cycles\n", c.CostN, c.CostBase)
	if cy, fr := a.FrameCost(); fr > 0 {
		fmt.Fprintf(&s, "ring cost per frame: %.0f cycles over %d frames", cy, fr)
		if tscPerUS > 0 {
			fmt.Fprintf(&s, " = %.1f us (%.3f %% of a 16.7 ms frame)", cy/tscPerUS, cy/tscPerUS/16667*100)
		}
		s.WriteString("\n")
	}
	return s.String()
}

// Format renders one record of ring r as text.
func Format(r int, w []uint32) string {
	switch r {
	case RScope:
		if w[1]&0x80000000 != 0 {
			return fmt.Sprintf("tsc %10d  exit  %#x", w[0], w[1]&0x7FFFFFFF)
		}
		return fmt.Sprintf("tsc %10d  enter %#x", w[0], w[1])
	case RGPU:
		k := map[uint32]string{1: "kick", 2: "present", 3: "fence"}[w[1]]
		return fmt.Sprintf("tsc %10d  %-7s presents %d flips %d cursor %#x a %#x b %#x c %#x", w[0], k, w[2], w[3], w[4], w[5], w[6], w[7])
	case RWait:
		d := map[uint32]string{1: "enter", 2: "exit"}[w[2]]
		return fmt.Sprintf("tsc %10d  site %d %-5s waited %d", w[0], w[1], d, w[3])
	case RCrumb:
		return fmt.Sprintf("tsc %10d  frame %d code %#x v1 %#x v2 %#x eflags %#x irql %d", w[0], w[1], w[2], w[3], w[4], w[5], w[6])
	case RFrame:
		return fmt.Sprintf("tsc %10d  present %d frame %d us cpu %d us gpu %d us", w[0], w[1], w[2], w[3], w[4])
	case RFop:
		d := map[uint32]string{1: "enter", 2: "exit"}[w[2]]
		return fmt.Sprintf("tsc %10d  op %d %-5s arg %#x status %#x fx_busy %d frame %d", w[0], w[1], d, w[3], w[4], w[5], w[6])
	}
	return ""
}
