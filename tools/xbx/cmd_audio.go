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
	readU32 := func(a uint32) (uint32, bool, error) {
		b, ok, err := peek(a, 4)
		if err != nil || !ok || len(b) < 4 {
			return 0, false, err
		}
		return le32(b, 0), true, nil
	}

	gcnt, ok1, err := readU32(ac97GlobCnt)
	if err != nil {
		return rep, err
	}
	gsta, ok2, err := readU32(ac97GlobSta)
	if err != nil {
		return rep, err
	}
	bdbar, ok3, err := readU32(ac97PCMOutBDBAR)
	if err != nil {
		return rep, err
	}
	civ0w, ok4, err := readU32(ac97PCMOutCIV)
	if err != nil {
		return rep, err
	}
	picb0w, ok5, err := readU32(ac97PCMOutPICB)
	if err != nil {
		return rep, err
	}
	if !ok1 || !ok2 || !ok3 || !ok4 || !ok5 {
		rep.Errors = append(rep.Errors, "AC97 MMIO registers unreadable (0xFEC00110..0xFEC00130)")
		return rep, nil
	}

	rep.GlobCnt, rep.GlobSta, rep.BDBAR = gcnt, gsta, bdbar
	rep.CIV0, rep.LVI = uint8(civ0w&0x1F), uint8((civ0w>>8)&0x1F)
	sr0 := uint16(civ0w >> 16)
	rep.PICB0 = uint16(picb0w & 0xFFFF)
	cr0 := uint8(picb0w >> 24)

	rep.AC97Ready = (gcnt&0x2) != 0 && (gsta&0x300) != 0
	if !rep.AC97Ready {
		rep.Errors = append(rep.Errors, xsp("AC97 link/codec not ready (glob_cnt=%#x glob_sta=%#x)", gcnt, gsta))
	}

	sleep(window)
	civ1w, ok6, err := readU32(ac97PCMOutCIV)
	if err != nil {
		return rep, err
	}
	picb1w, ok7, err := readU32(ac97PCMOutPICB)
	if err != nil {
		return rep, err
	}
	if !ok6 || !ok7 {
		rep.Errors = append(rep.Errors, "AC97 second DMA sample unreadable")
		return rep, nil
	}
	rep.CIV1 = uint8(civ1w & 0x1F)
	sr1 := uint16(civ1w >> 16)
	rep.PICB1 = uint16(picb1w & 0xFFFF)
	cr1 := uint8(picb1w >> 24)

	rep.DMARunning = (cr0&0x1) != 0 && (cr1&0x1) != 0 && (sr1&0x1) == 0 && bdbar != 0
	if !rep.DMARunning {
		rep.Errors = append(rep.Errors, xsp("PCM-out DMA not running (cr0=%#x cr1=%#x sr0=%#x sr1=%#x bdbar=%#x)", cr0, cr1, sr0, sr1, bdbar))
	}
	rep.DMAAdvancing = rep.DMARunning && (rep.CIV0 != rep.CIV1 || rep.PICB0 != rep.PICB1)
	if !rep.DMAAdvancing {
		rep.Errors = append(rep.Errors, xsp("PCM-out DMA stalled (civ=%d picb=%d unchanged over %s)", rep.CIV1, rep.PICB1, window))
	}

	if bdbar != 0 && bdbar < 0x08000000 {
		bdAddr := physToKVA((bdbar &^ 7) + uint32(rep.CIV1)*8)
		bd, ok, err := peek(bdAddr, 8)
		if err != nil {
			return rep, err
		}
		if !ok || len(bd) < 8 {
			rep.Errors = append(rep.Errors, xsp("BDL entry unreadable at %#x", bdAddr))
		} else {
			bufPhys := le32(bd, 0)
			sampCnt := int(le16(bd, 4))
			nBytes := min(sampCnt*2, ac97MaxSampleB)
			if bufPhys == 0 || bufPhys >= 0x08000000 || nBytes < 2 {
				rep.Errors = append(rep.Errors, xsp("invalid BDL buffer (phys=%#x samples=%d)", bufPhys, sampCnt))
			} else {
				pcm, ok, err := peek(physToKVA(bufPhys), nBytes)
				if err != nil {
					return rep, err
				}
				if !ok || len(pcm) < 2 {
					rep.Errors = append(rep.Errors, xsp("PCM buffer unreadable at %#x", physToKVA(bufPhys)))
				} else {
					peak := 0
					var sumSq float64
					ns := len(pcm) / 2
					for i := 0; i < ns; i++ {
						v := int(int16(le16(pcm, 2*i)))
						av := v
						if av < 0 {
							av = -av
						}
						if av > peak {
							peak = av
						}
						sumSq += float64(v) * float64(v)
					}
					rep.PCMPeak = peak
					rep.PCMRMS = math.Round(math.Sqrt(sumSq/float64(ns))*100) / 100
					rep.SampleCount = ns
					if peak == 0 && !allowSilent {
						rep.Errors = append(rep.Errors, "PCM buffer has zero energy (all-zero silent samples)")
					}
				}
			}
		}
	} else if bdbar >= 0x08000000 {
		rep.Errors = append(rep.Errors, xsp("BDBAR out of physical RAM range: %#x", bdbar))
	}

	rep.OK = len(rep.Errors) == 0
	return rep, nil
}

func init() {
	register(&Cmd{
		Name:  "audio-check",
		Short: "verify AC97 link, PCM-out DMA progress and non-zero PCM energy",
		Usage: "xbx --ticket N audio-check [--window-ms 150] [--allow-silent]",
		Help: `
Checks live console audio health (#1174) over xl peek without pausing the game:
  1. AC97 Global Control / Status (0xFEC0012C / 0xFEC00130): AC-link out of cold reset and codec ready.
  2. PCM-out bus-master DMA (0xFEC00110..0xFEC00118): RPBM running, DCH clear, and CIV/PICB advancing across --window-ms.
  3. Active BDL PCM buffer energy: non-zero 16-bit PCM peak/RMS (unless --allow-silent).

Exit codes: 0 healthy; 1 audio unhealthy or unreadable; 2 refused (bad args, no seat); 3 console down.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, xss) int {
			winMS := fs.Int("window-ms", 150, "DMA progress sample window in milliseconds (10..5000)")
			allowSilent := fs.Bool("allow-silent", false, "allow zero PCM sample energy when DMA is advancing")
			return func(c *Ctx, pos xss) int {
				if len(pos) > 0 {
					return c.Refuse("bad-args", "audio-check takes no positional arguments")
				}
				if *winMS < 10 || *winMS > 5000 {
					return c.Refuse("bad-args", "--window-ms must be in 10..5000")
				}
				if code, ok := c.RequireSeat(); !ok {
					return code
				}
				return c.withSession(func(s *Session) int {
					win := time.Duration(*winMS) * time.Millisecond
					peekFn := func(addr uint32, n int) (xbs, bool, error) {
						return s.X.peek1(addr, n, s.Deadline)
					}
					rep, err := evalAudioHealth(peekFn, time.Sleep, win, *allowSilent)
					if err != nil {
						return c.Fatal(s, err)
					}
					rep.BuildTag = s.Hello.Tag
					code := ExitOK
					status := "OK"
					if !rep.OK {
						code = ExitFailed
						status = "FAIL"
					}
					txt := xsp("audio-check %s tag=%s ac97=%v dma_run=%v dma_adv=%v civ=%d->%d picb=%d->%d peak=%d rms=%.2f\n",
						status, rep.BuildTag, rep.AC97Ready, rep.DMARunning, rep.DMAAdvancing,
						rep.CIV0, rep.CIV1, rep.PICB0, rep.PICB1, rep.PCMPeak, rep.PCMRMS)
					for _, e := range rep.Errors {
						txt += "  error: " + e + "\n"
					}
					c.Detail = xsp("%s peak=%d", status, rep.PCMPeak)
					c.Emit(M{
						"ok":            rep.OK,
						"build_tag":     rep.BuildTag,
						"ac97_ready":    rep.AC97Ready,
						"dma_running":   rep.DMARunning,
						"dma_advancing": rep.DMAAdvancing,
						"glob_cnt":      rep.GlobCnt,
						"glob_sta":      rep.GlobSta,
						"bdbar":         rep.BDBAR,
						"civ0":          rep.CIV0,
						"civ1":          rep.CIV1,
						"lvi":           rep.LVI,
						"picb0":         rep.PICB0,
						"picb1":         rep.PICB1,
						"pcm_peak":      rep.PCMPeak,
						"pcm_rms":       rep.PCMRMS,
						"sample_count":  rep.SampleCount,
						"errors":        rep.Errors,
					}, txt)
					return code
				})
			}
		},
	})
}
