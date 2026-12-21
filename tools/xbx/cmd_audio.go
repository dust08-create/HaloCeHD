package main

import (
	"flag"
	"math"
	"time"
)

// `xbx audio-check` (#1174): automated AC97 + PCM-out DMA + PCM sample energy
// health check for hardware drill receipts (0 B Xbox release/playtest/dev).
const (
	ac97PCMOutBDBAR = 0xFEC00110 // physical base address of 32-entry BDL
	ac97PCMOutCIV   = 0xFEC00114 // [7:0]=CIV, [15:8]=LVI, [31:16]=SR (bit 0 = DCH halted)
	ac97PCMOutPICB  = 0xFEC00118 // [15:0]=PICB (16-bit samples), [31:24]=CR (bit 0 = RPBM)
	ac97GlobCnt     = 0xFEC0012C // bit 1 (0x2) = AC-link out of cold reset
	ac97GlobSta     = 0xFEC00130 // bits 8..9 (0x300) = primary/secondary codec ready
	ac97MaxSampleB  = 2048
)

type AudioReport struct {
	OK           bool     `json:"ok"`
	BuildTag     string   `json:"build_tag,omitempty"`
	AC97Ready    bool     `json:"ac97_ready"`
	DMARunning   bool     `json:"dma_running"`
	DMAAdvancing bool     `json:"dma_advancing"`
	GlobCnt      uint32   `json:"glob_cnt"`
	GlobSta      uint32   `json:"glob_sta"`
	BDBAR        uint32   `json:"bdbar"`
	CIV0         uint8    `json:"civ0"`
	CIV1         uint8    `json:"civ1"`
	LVI          uint8    `json:"lvi"`
	PICB0        uint16   `json:"picb0"`
	PICB1        uint16   `json:"picb1"`
	PCMPeak      int      `json:"pcm_peak"`
	PCMRMS       float64  `json:"pcm_rms"`
	SampleCount  int      `json:"sample_count"`
	Errors       []string `json:"errors"`
}

func physToKVA(phys uint32) uint32 {
	if phys >= 0x80000000 {
		return phys
	}
	return 0x80000000 | (phys & 0x07FFFFFF)
}

func evalAudioHealth(peek func(addr uint32, n int) (xbs, bool, error), sleep func(time.Duration), window time.Duration, allowSilent bool) (AudioReport, error) {
	rep := AudioReport{Errors: []string{}}
	rd := func(addrs ...uint32) ([]uint32, bool, error) {
		out := make([]uint32, len(addrs))
		for i, a := range addrs {
			b, ok, err := peek(a, 4)
			if err != nil || !ok || len(b) < 4 {
				return nil, false, err
			}
			out[i] = le32(b, 0)
		}
		return out, true, nil
	}
	addErr := func(f string, a ...any) { rep.Errors = append(rep.Errors, xsp(f, a...)) }

	r, ok, err := rd(ac97GlobCnt, ac97GlobSta, ac97PCMOutBDBAR, ac97PCMOutCIV, ac97PCMOutPICB)
	if err != nil || !ok {
		if err == nil {
			addErr("AC97 MMIO registers unreadable (0xFEC00110..0xFEC00130)")
		}
		return rep, err
	}
	gcnt, gsta, bdbar, civ0w, picb0w := r[0], r[1], r[2], r[3], r[4]
	rep.GlobCnt, rep.GlobSta, rep.BDBAR = gcnt, gsta, bdbar
	rep.CIV0, rep.LVI, rep.PICB0 = uint8(civ0w&0x1F), uint8((civ0w>>8)&0x1F), uint16(picb0w)
	sr0, cr0 := uint16(civ0w>>16), uint8(picb0w>>24)
	// Primary codec (bit 8, 0x100) drives PCM-out; secondary-only (0x200) is not ready.
	rep.AC97Ready = (gcnt&0x2) != 0 && (gsta&0x100) != 0
	if !rep.AC97Ready {
		addErr("AC97 link/codec not ready (glob_cnt=%#x glob_sta=%#x)", gcnt, gsta)
	}
	sleep(window)
	r2, ok, err := rd(ac97PCMOutCIV, ac97PCMOutPICB)
	if err != nil || !ok {
		if err == nil {
			addErr("AC97 second DMA sample unreadable")
		}
		return rep, err
	}
	civ1w, picb1w := r2[0], r2[1]
	rep.CIV1, rep.PICB1 = uint8(civ1w&0x1F), uint16(picb1w)
	sr1, cr1 := uint16(civ1w>>16), uint8(picb1w>>24)
	rep.DMARunning = (cr0&1) != 0 && (cr1&1) != 0 && (sr1&1) == 0 && bdbar > 0 && bdbar < 0x08000000
	rep.DMAAdvancing = rep.DMARunning && (rep.CIV0 != rep.CIV1 || rep.PICB0 != rep.PICB1)
	if !rep.DMARunning {
		addErr("PCM-out DMA not running (cr=%#x/%#x sr=%#x/%#x bdbar=%#x)", cr0, cr1, sr0, sr1, bdbar)
	} else if !rep.DMAAdvancing {
		addErr("PCM-out DMA stalled (civ=%d picb=%d unchanged over %s)", rep.CIV1, rep.PICB1, window)
	}
	// Live unpaused peek: BDL/PCM may advance between CIV1 read and sample peek.
	if bdbar > 0 && bdbar < 0x08000000 {
		bdAddr := physToKVA((bdbar &^ 7) + uint32(rep.CIV1)*8)
		bd, ok, err := peek(bdAddr, 8)
		if err != nil {
			return rep, err
		}
		if !ok || len(bd) < 8 {
			addErr("BDL entry unreadable at %#x", bdAddr)
		} else {
			bufPhys, sampCnt := le32(bd, 0), int(le16(bd, 4))
			nBytes := min(sampCnt*2, ac97MaxSampleB)
			if bufPhys == 0 || bufPhys >= 0x08000000 || nBytes < 2 {
				addErr("invalid BDL buffer (phys=%#x samples=%d)", bufPhys, sampCnt)
			} else {
				pcm, ok, err := peek(physToKVA(bufPhys), nBytes)
				if err != nil {
					return rep, err
				}
				if !ok || len(pcm) < 2 {
					addErr("PCM buffer unreadable at %#x", physToKVA(bufPhys))
				} else {
					var sumSq float64
					rep.SampleCount = len(pcm) / 2
					for i := 0; i < rep.SampleCount; i++ {
						v := int(int16(le16(pcm, 2*i)))
						if v < 0 && -v > rep.PCMPeak {
							rep.PCMPeak = -v
						} else if v > rep.PCMPeak {
							rep.PCMPeak = v
						}
						sumSq += float64(v) * float64(v)
					}
					rep.PCMRMS = math.Round(math.Sqrt(sumSq/float64(rep.SampleCount))*100) / 100
					if rep.PCMPeak == 0 && !allowSilent {
						addErr("PCM buffer has zero energy")
					}
				}
			}
		}
	}
	rep.OK = len(rep.Errors) == 0
	return rep, nil
}

func init() {
	register(&Cmd{
		Name:  "audio-check",
		Short: "verify AC97 link, PCM-out DMA progress and non-zero PCM energy",
		Usage: "xbx --ticket N audio-check [--window-ms 150] [--allow-silent]",
		Help:  "Checks AC97 primary codec (0xFEC0012C/130), PCM-out DMA progress, and active BDL PCM energy (#1174) without pausing.",
		Setup: func(fs *flag.FlagSet) func(*Ctx, xss) int {
			winMS := fs.Int("window-ms", 150, "DMA sample window ms (10..5000)")
			allowSilent := fs.Bool("allow-silent", false, "allow zero PCM energy")
			return func(c *Ctx, pos xss) int {
				if len(pos) > 0 || *winMS < 10 || *winMS > 5000 {
					return c.Refuse("bad-args", "--window-ms must be in 10..5000")
				}
				if code, ok := c.RequireSeat(); !ok {
					return code
				}
				return c.withSession(func(s *Session) int {
					rep, err := evalAudioHealth(func(a uint32, n int) (xbs, bool, error) { return s.X.peek1(a, n, s.Deadline) }, time.Sleep, time.Duration(*winMS)*time.Millisecond, *allowSilent)
					if err != nil {
						return c.Fatal(s, err)
					}
					rep.BuildTag = s.Hello.Tag
					code, status := ExitOK, "OK"
					if !rep.OK {
						code, status = ExitFailed, "FAIL"
					}
					txt := xsp("audio-check %s tag=%s ac97=%v dma_run=%v dma_adv=%v civ=%d->%d picb=%d->%d peak=%d rms=%.2f\n", status, rep.BuildTag, rep.AC97Ready, rep.DMARunning, rep.DMAAdvancing, rep.CIV0, rep.CIV1, rep.PICB0, rep.PICB1, rep.PCMPeak, rep.PCMRMS)
					for _, e := range rep.Errors {
						txt += "  error: " + e + "\n"
					}
					c.Detail = xsp("%s peak=%d", status, rep.PCMPeak)
					c.Emit(rep, txt)
					return code
				})
			}
		},
	})
}
