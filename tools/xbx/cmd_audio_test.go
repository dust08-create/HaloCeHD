package main

import (
	"encoding/binary"
	"testing"
	"time"
)

type fakeAC97Mem struct {
	regs    map[uint32]uint32
	ram     map[uint32][]byte
	samples int
	advance bool
}

func newHealthyAC97(pcmPeak int16, advance bool) *fakeAC97Mem {
	bdbar := uint32(0x00200000)
	bufPhys := uint32(0x00210000)
	bdl := make([]byte, 8)
	binary.LittleEndian.PutUint32(bdl[0:4], bufPhys)
	binary.LittleEndian.PutUint16(bdl[4:6], 256)
	pcm := make([]byte, 512)
	for i := 0; i < 256; i++ {
		v := int16(0)
		if i%2 == 0 {
			v = pcmPeak
		} else {
			v = -pcmPeak / 2
		}
		binary.LittleEndian.PutUint16(pcm[2*i:2*i+2], uint16(v))
	}
	return &fakeAC97Mem{
		advance: advance,
		regs: map[uint32]uint32{
			ac97GlobCnt:     0x00000002,              // cold-reset deasserted
			ac97GlobSta:     0x00000100,              // primary codec ready
			ac97PCMOutBDBAR: bdbar,                   // BDL phys
			ac97PCMOutCIV:   0x00001F03,              // SR=0, LVI=31, CIV=3
			ac97PCMOutPICB:  (0x01 << 24) | 0x000200, // CR=RPBM(1), PICB=512
		},
		ram: map[uint32][]byte{
			physToKVA(bdbar + 3*8): bdl,
			physToKVA(bdbar + 4*8): bdl,
			physToKVA(bufPhys):     pcm,
		},
	}
}

func (m *fakeAC97Mem) peek(addr uint32, n int) (xbs, bool, error) {
	if n == 4 {
		if v, ok := m.regs[addr]; ok {
			b := make([]byte, 4)
			binary.LittleEndian.PutUint32(b, v)
			return b, true, nil
		}
	}
	if d, ok := m.ram[addr]; ok && len(d) >= n {
		return d[:n], true, nil
	}
	return nil, false, nil
}

func (m *fakeAC97Mem) step(_ time.Duration) {
	m.samples++
	if m.advance {
		cur := m.regs[ac97PCMOutPICB] & 0xFFFF
		m.regs[ac97PCMOutPICB] = (0x01 << 24) | ((cur - 0x40) & 0xFFFF)
	}
}

func TestEvalAudioHealthCases(t *testing.T) {
	// 1. Healthy AC97 + advancing DMA + non-zero PCM energy
	okMem := newHealthyAC97(2400, true)
	rep, err := evalAudioHealth(okMem.peek, okMem.step, 50*time.Millisecond, false)
	if err != nil || !rep.OK || !rep.AC97Ready || !rep.DMARunning || !rep.DMAAdvancing || rep.PCMPeak != 2400 || rep.PCMRMS <= 0 {
		t.Fatalf("expected healthy audio PASS, got rep=%+v err=%v", rep, err)
	}

	// 2. AC97 in cold reset / codec not ready
	coldMem := newHealthyAC97(2400, true)
	coldMem.regs[ac97GlobCnt] = 0
	coldMem.regs[ac97GlobSta] = 0
	rep, _ = evalAudioHealth(coldMem.peek, coldMem.step, 50*time.Millisecond, false)
	if rep.OK || rep.AC97Ready {
		t.Fatalf("expected cold-reset AC97 to FAIL, got %+v", rep)
	}

	// 2b. Secondary-codec-only ready (bit 9, 0x200) must FAIL primary codec check
	secMem := newHealthyAC97(2400, true)
	secMem.regs[ac97GlobSta] = 0x00000200
	rep, _ = evalAudioHealth(secMem.peek, secMem.step, 50*time.Millisecond, false)
	if rep.OK || rep.AC97Ready {
		t.Fatalf("expected secondary-only AC97 (0x200) to FAIL, got %+v", rep)
	}

	// 3. DMA stalled (CIV and PICB unchanged)
	stallMem := newHealthyAC97(2400, false)
	rep, _ = evalAudioHealth(stallMem.peek, stallMem.step, 50*time.Millisecond, false)
	if rep.OK || rep.DMAAdvancing {
		t.Fatalf("expected stalled DMA to FAIL, got %+v", rep)
	}

	// 4. Silent all-zero PCM buffer fails by default, passes with allowSilent=true
	silentMem := newHealthyAC97(0, true)
	rep, _ = evalAudioHealth(silentMem.peek, silentMem.step, 50*time.Millisecond, false)
	if rep.OK || rep.PCMPeak != 0 {
		t.Fatalf("expected silent PCM buffer to FAIL without --allow-silent, got %+v", rep)
	}
	repAllow, _ := evalAudioHealth(silentMem.peek, silentMem.step, 50*time.Millisecond, true)
	if !repAllow.OK {
		t.Fatalf("expected silent PCM buffer to PASS with --allow-silent, got %+v", repAllow)
	}
}

func TestCmdAudioCheckCLI(t *testing.T) {
	e := newCmdEnv(t)
	e.warns(ExitRefused, "bad-args", "audio-check", "extra")
	e.warns(ExitRefused, "window-ms", "audio-check", "--window-ms", "2")
	// Unreadable AC97 registers on fakeXL return ExitFailed cleanly with JSON report.
	e.prints(ExitFailed, "AC97 MMIO registers unreadable", "--json", "audio-check", "--window-ms", "10")
}
