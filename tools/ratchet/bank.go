package ratchet

import (
	"fmt"
	"strings"
)

// Unified exchange-rate efficiency banks (#1222).
//
// Console release XBE: one bank (HWBankKey). CPU ms, GPU ms and RAM MB trade at
// one rate (300 pts each); wall frame_us is a stall guardrail, never points.
// PC tools: one bank per executable (ToolBankPrefix+tool); code, CPU and RSS
// trade at 1% = 100 pts. No borrowing between tools or between tool and console.
// All math is integer; display helpers alone use floats.
const (
	HWBankKey      = "hw/bank"
	ToolBankPrefix = "tools/bank/"

	PtsPerMs   = 300
	PtsPerMB   = 300
	FeePts     = 100 // 1% issue-close fee
	MaxBankPts = 600 // two full 1 ms / 1 MB steps = six fees

	MaxReleaseRAMKB = 118 * 1024 // 120832 KB hard cap

	DefaultHWCPUBandUs   = 100 // 0.10 ms
	DefaultHWGPUBandUs   = 100 // 0.10 ms
	DefaultHWRAMBandKB   = 64
	DefaultHWFrameBandUs = 500 // 0.50 ms stall guardrail

	DefaultToolPctBandBps = 200 // 2.00%
)

func bankAbs(x int64) int64 {
	if x < 0 {
		return -x
	}
	return x
}

func bankMin(a, b int64) int64 {
	if a < b {
		return a
	}
	return b
}

func bankOr(v, def int64) int64 {
	if v == 0 {
		return def
	}
	return v
}

// bandClamp returns 0 when |delta| <= band, else delta (jitter never mints points).
func bandClamp(delta, band int64) int64 {
	if bankAbs(delta) <= band {
		return 0
	}
	return delta
}

// settle applies fee, cap and drawdown. blocked means a non-bankable failure
// (hard cap / stall) that is already decided by the caller.
func settle(net, bank int64, bug, waived, blocked bool) (verdict string, fee, delta, shortfall int64) {
	if !bug && !waived {
		fee = FeePts
	}
	if blocked {
		return "FAIL", fee, 0, 0
	}
	after := net - fee
	if after >= 0 {
		d := bankMin(after, MaxBankPts-bank)
		if d < 0 {
			d = 0
		}
		return "PASS", fee, d, 0
	}
	short := -after
	if bank >= short {
		return "PASS", fee, -short, 0
	}
	if waived {
		return "PASS", fee, 0, 0
	}
	return "FAIL", fee, 0, short
}

// ---------------------------------------------------------------- console

// HWSceneSample is one measured scene, base (main) vs head (branch).
type HWSceneSample struct {
	Scene                    string
	BaseCPUUs, HeadCPUUs     int64
	BaseGPUUs, HeadGPUUs     int64
	BaseRAMKB, HeadRAMKB     int64
	BaseFrameUs, HeadFrameUs int64
	NoiseUs                  int64
	CPUNoiseUs               int64
	GPUNoiseUs               int64
}

// HWBankInput is the console release XBE judgement input.
type HWBankInput struct {
	Scenes      []HWSceneSample
	BankPts     int64 // current hw/bank balance
	BugIssue    bool  // fee = 0
	Waived      bool  // owner hw-waive
	CPUBandUs   int64 // 0 = default
	GPUBandUs   int64
	RAMBandKB   int64
	FrameBandUs int64
}

// HWBankResult is the console judgement.
type HWBankResult struct {
	Verdict        string // PASS or FAIL
	NetPts         int64  // integer mean over scenes
	Fee            int64
	BankDelta      int64
	NewBank        int64
	ShortfallPts   int64
	ScenePts       []int64
	RAMCapExceeded bool
	RAMCapScenes   []string
	StallScenes    []string
	Reason         string
}

// JudgeHWBank settles the console release XBE exchange-rate bank.
func JudgeHWBank(in HWBankInput) HWBankResult {
	r := HWBankResult{NewBank: in.BankPts}
	if len(in.Scenes) == 0 {
		r.Verdict = "FAIL"
		r.Fee = settleFee(in.BugIssue, in.Waived)
		r.Reason = "no scenes measured"
		return r
	}
	cpuBand := bankOr(in.CPUBandUs, DefaultHWCPUBandUs)
	gpuBand := bankOr(in.GPUBandUs, DefaultHWGPUBandUs)
	ramBand := bankOr(in.RAMBandKB, DefaultHWRAMBandKB)
	frameBand := bankOr(in.FrameBandUs, DefaultHWFrameBandUs)

	var sum int64
	for _, s := range in.Scenes {
		if s.HeadRAMKB > MaxReleaseRAMKB {
			r.RAMCapExceeded = true
			r.RAMCapScenes = append(r.RAMCapScenes, s.Scene)
		}
		if s.BaseFrameUs > 0 && s.HeadFrameUs > s.BaseFrameUs+max(s.NoiseUs, 0)+frameBand {
			r.StallScenes = append(r.StallScenes, s.Scene)
		}
		cpu := bandClamp(s.BaseCPUUs-s.HeadCPUUs, max(cpuBand, s.CPUNoiseUs)) * 3 / 10
		gpu := bandClamp(s.BaseGPUUs-s.HeadGPUUs, max(gpuBand, s.GPUNoiseUs)) * 3 / 10
		ram := bandClamp(s.BaseRAMKB-s.HeadRAMKB, ramBand) * PtsPerMB / 1024
		p := cpu + gpu + ram
		r.ScenePts = append(r.ScenePts, p)
		sum += p
	}
	r.NetPts = sum / int64(len(in.Scenes))

	blocked := r.RAMCapExceeded || (len(r.StallScenes) > 0 && !in.Waived)
	r.Verdict, r.Fee, r.BankDelta, r.ShortfallPts = settle(r.NetPts, in.BankPts, in.BugIssue, in.Waived, blocked)
	r.NewBank = in.BankPts + r.BankDelta
	return r
}

func settleFee(bug, waived bool) int64 {
	if bug || waived {
		return 0
	}
	return FeePts
}

// Line is a one-line human summary.
func (r HWBankResult) Line() string {
	var b strings.Builder
	fmt.Fprintf(&b, "%s net=%dpts fee=%d bank%+d->%d", r.Verdict, r.NetPts, r.Fee, r.BankDelta, r.NewBank)
	if r.ShortfallPts > 0 {
		fmt.Fprintf(&b, " shortfall=%dpts (~%.2fms or ~%.2fMB)", r.ShortfallPts,
			float64(r.ShortfallPts)/PtsPerMs, float64(r.ShortfallPts)/PtsPerMB)
	}
	if len(r.StallScenes) > 0 {
		fmt.Fprintf(&b, " stall=%s", strings.Join(r.StallScenes, ","))
	}
	if r.RAMCapExceeded {
		fmt.Fprintf(&b, " ram-cap>%dKB=%s", MaxReleaseRAMKB, strings.Join(r.RAMCapScenes, ","))
	}
	if r.Reason != "" {
		fmt.Fprintf(&b, " (%s)", r.Reason)
	}
	return b.String()
}

// ------------------------------------------------------------------ tools

// ToolBankInput is one PC tool executable judgement input.
type ToolBankInput struct {
	Tool                   string
	BaseCode, HeadCode     int64
	BaseCPUMs, HeadCPUMs   int64
	BaseRSSKB, HeadRSSKB   int64
	NoiseCPUMs, NoiseRSSKB int64
	BankPts                int64
	BugIssue, Waived       bool
	PctBandBps             int64 // 0 = default 200
}

// ToolBankResult is the per-tool judgement.
type ToolBankResult struct {
	Tool         string
	Key          string // tools/bank/<tool>
	Verdict      string
	CodePts      int64
	CPUPts       int64
	RSSPts       int64
	NetPts       int64
	Fee          int64
	BankDelta    int64
	NewBank      int64
	ShortfallPts int64
	Reason       string
}

func pctPts(base, head int64) int64 {
	if base <= 0 {
		return 0
	}
	return (base - head) * 10000 / base
}

// JudgeToolBank settles one PC tool's isolated bank.
func JudgeToolBank(in ToolBankInput) ToolBankResult {
	r := ToolBankResult{Tool: in.Tool, NewBank: in.BankPts}
	if in.Tool == "" {
		r.Verdict = "FAIL"
		r.Fee = settleFee(in.BugIssue, in.Waived)
		r.Reason = "empty tool name"
		return r
	}
	r.Key = ToolBankPrefix + in.Tool
	band := bankOr(in.PctBandBps, DefaultToolPctBandBps)
	cpuBand, rssBand := band, band
	if in.BaseCPUMs > 0 && in.NoiseCPUMs > 0 {
		if nb := (2 * in.NoiseCPUMs * 10000) / in.BaseCPUMs; nb > cpuBand {
			cpuBand = nb
		}
	}
	if in.BaseRSSKB > 0 && in.NoiseRSSKB > 0 {
		if nb := (2 * in.NoiseRSSKB * 10000) / in.BaseRSSKB; nb > rssBand {
			rssBand = nb
		}
	}
	r.CodePts = pctPts(in.BaseCode, in.HeadCode)
	r.CPUPts = bandClamp(pctPts(in.BaseCPUMs, in.HeadCPUMs), cpuBand)
	r.RSSPts = bandClamp(pctPts(in.BaseRSSKB, in.HeadRSSKB), rssBand)
	r.NetPts = r.CodePts + r.CPUPts + r.RSSPts
	r.Verdict, r.Fee, r.BankDelta, r.ShortfallPts = settle(r.NetPts, in.BankPts, in.BugIssue, in.Waived, false)
	r.NewBank = in.BankPts + r.BankDelta
	return r
}

// Line is a one-line human summary.
func (r ToolBankResult) Line() string {
	key := r.Key
	if key == "" {
		key = ToolBankPrefix + "?"
	}
	s := fmt.Sprintf("%s %s code=%d cpu=%d rss=%d net=%dpts fee=%d bank%+d->%d", r.Verdict, key,
		r.CodePts, r.CPUPts, r.RSSPts, r.NetPts, r.Fee, r.BankDelta, r.NewBank)
	if r.ShortfallPts > 0 {
		s += fmt.Sprintf(" shortfall=%dpts (~%.2f%%)", r.ShortfallPts, float64(r.ShortfallPts)/100)
	}
	if r.Reason != "" {
		s += " (" + r.Reason + ")"
	}
	return s
}
