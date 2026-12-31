package ratchet

import (
	"strings"
	"testing"
)

func scene(name string, cpu, gpu, ram, frame int64) HWSceneSample {
	// base fixed; head = base - improvement (positive = better)
	return HWSceneSample{Scene: name,
		BaseCPUUs: 10000, HeadCPUUs: 10000 - cpu,
		BaseGPUUs: 10000, HeadGPUUs: 10000 - gpu,
		BaseRAMKB: 100000, HeadRAMKB: 100000 - ram,
		BaseFrameUs: 16667, HeadFrameUs: 16667 + frame}
}

func TestConstants(t *testing.T) {
	if MaxReleaseRAMKB != 120832 {
		t.Fatalf("cap %d", MaxReleaseRAMKB)
	}
	if MaxBankPts != 6*FeePts || PtsPerMs != 300 || PtsPerMB != 300 {
		t.Fatal("constants drifted")
	}
}

func TestHWBandClamp(t *testing.T) {
	// all deltas exactly at band -> 0 pts; fee makes it a shortfall
	r := JudgeHWBank(HWBankInput{Scenes: []HWSceneSample{scene("a", 100, 100, 64, 0)}})
	if r.NetPts != 0 {
		t.Fatalf("net %d", r.NetPts)
	}
	if r.Verdict != "FAIL" || r.ShortfallPts != 100 {
		t.Fatalf("%+v", r)
	}
	// regression within band also 0
	r = JudgeHWBank(HWBankInput{Scenes: []HWSceneSample{scene("a", -100, -100, -64, 0)}})
	if r.NetPts != 0 {
		t.Fatalf("net %d", r.NetPts)
	}
}

func TestHWPointsAndSettle(t *testing.T) {
	// 1ms CPU = 300; 1024KB = 300; 1ms GPU = 300 -> 900, fee 100 -> +800 clamped to 600
	r := JudgeHWBank(HWBankInput{Scenes: []HWSceneSample{scene("a", 1000, 1000, 1024, 0)}})
	if r.NetPts != 900 || r.Fee != 100 || r.Verdict != "PASS" || r.BankDelta != 600 || r.NewBank != 600 {
		t.Fatalf("%+v", r)
	}
	// partial: 1ms CPU only = 300 - 100 = 200 banked
	r = JudgeHWBank(HWBankInput{Scenes: []HWSceneSample{scene("a", 1000, 0, 0, 0)}})
	if r.NetPts != 300 || r.BankDelta != 200 {
		t.Fatalf("%+v", r)
	}
	// near cap: bank 500 -> only +100
	r = JudgeHWBank(HWBankInput{Scenes: []HWSceneSample{scene("a", 1000, 0, 0, 0)}, BankPts: 500})
	if r.BankDelta != 100 || r.NewBank != 600 {
		t.Fatalf("%+v", r)
	}
	// bank above cap never goes negative delta on surplus
	r = JudgeHWBank(HWBankInput{Scenes: []HWSceneSample{scene("a", 1000, 0, 0, 0)}, BankPts: 700})
	if r.BankDelta != 0 || r.NewBank != 700 {
		t.Fatalf("%+v", r)
	}
	// exact zero afterFee
	r = JudgeHWBank(HWBankInput{Scenes: []HWSceneSample{scene("a", 0, 0, 0, 0)}, BugIssue: true})
	if r.Verdict != "PASS" || r.BankDelta != 0 || r.Fee != 0 {
		t.Fatalf("%+v", r)
	}
}

func TestHWShortfallDrawdown(t *testing.T) {
	// regression 1ms CPU: -300 - 100 = -400
	sc := []HWSceneSample{scene("a", -1000, 0, 0, 0)}
	r := JudgeHWBank(HWBankInput{Scenes: sc, BankPts: 400})
	if r.Verdict != "PASS" || r.BankDelta != -400 || r.NewBank != 0 {
		t.Fatalf("%+v", r)
	}
	r = JudgeHWBank(HWBankInput{Scenes: sc, BankPts: 399})
	if r.Verdict != "FAIL" || r.ShortfallPts != 400 || r.BankDelta != 0 || r.NewBank != 399 {
		t.Fatalf("%+v", r)
	}
	if l := r.Line(); !strings.Contains(l, "shortfall=400pts") || !strings.Contains(l, "1.33ms") {
		t.Fatal(l)
	}
	// waived with insufficient bank passes, no delta, fee 0
	r = JudgeHWBank(HWBankInput{Scenes: sc, BankPts: 0, Waived: true})
	if r.Verdict != "PASS" || r.BankDelta != 0 || r.Fee != 0 {
		t.Fatalf("%+v", r)
	}
	// waived with enough bank still draws down shortfall (-300, no fee)
	r = JudgeHWBank(HWBankInput{Scenes: sc, BankPts: 500, Waived: true})
	if r.Verdict != "PASS" || r.BankDelta != -300 {
		t.Fatalf("%+v", r)
	}
	// bug issue: no fee
	r = JudgeHWBank(HWBankInput{Scenes: []HWSceneSample{scene("a", 1000, 0, 0, 0)}, BugIssue: true})
	if r.BankDelta != 300 {
		t.Fatalf("%+v", r)
	}
}

func TestHWMultiSceneMean(t *testing.T) {
	// +600 and -300 -> mean 150 (integer)
	r := JudgeHWBank(HWBankInput{Scenes: []HWSceneSample{
		scene("a", 2000, 0, 0, 0), scene("b", -1000, 0, 0, 0)}})
	if r.NetPts != 150 || len(r.ScenePts) != 2 || r.BankDelta != 50 {
		t.Fatalf("%+v", r)
	}
}

func TestHWEmptyFailClosed(t *testing.T) {
	r := JudgeHWBank(HWBankInput{BankPts: 600})
	if r.Verdict != "FAIL" || r.BankDelta != 0 || r.NewBank != 600 {
		t.Fatalf("%+v", r)
	}
	if !strings.Contains(r.Line(), "no scenes") {
		t.Fatal(r.Line())
	}
}

func TestHWRAMCap(t *testing.T) {
	s := scene("big", 5000, 5000, 0, 0)
	s.HeadRAMKB = MaxReleaseRAMKB + 1
	r := JudgeHWBank(HWBankInput{Scenes: []HWSceneSample{s}, BankPts: 600})
	if !r.RAMCapExceeded || r.Verdict != "FAIL" || r.BankDelta != 0 {
		t.Fatalf("%+v", r)
	}
	if !strings.Contains(r.Line(), "ram-cap") {
		t.Fatal(r.Line())
	}
	// exactly at cap is fine
	s.HeadRAMKB = MaxReleaseRAMKB
	s.BaseRAMKB = MaxReleaseRAMKB
	r = JudgeHWBank(HWBankInput{Scenes: []HWSceneSample{s}})
	if r.RAMCapExceeded || r.Verdict != "PASS" {
		t.Fatalf("%+v", r)
	}
	// 118 MB physical RAM cap is strictly non-waivable
	s.HeadRAMKB = MaxReleaseRAMKB + 1
	r = JudgeHWBank(HWBankInput{Scenes: []HWSceneSample{s}, Waived: true})
	if r.Verdict != "FAIL" || !r.RAMCapExceeded {
		t.Fatalf("%+v", r)
	}
}

func TestHWStallGuardrail(t *testing.T) {
	// +500 us is exactly at band -> ok; +501 stalls even with huge points
	r := JudgeHWBank(HWBankInput{Scenes: []HWSceneSample{scene("a", 3000, 0, 0, 500)}})
	if len(r.StallScenes) != 0 || r.Verdict != "PASS" {
		t.Fatalf("%+v", r)
	}
	r = JudgeHWBank(HWBankInput{Scenes: []HWSceneSample{scene("a", 3000, 0, 0, 501), scene("b", 0, 0, 0, 0)}, BankPts: 300})
	if r.Verdict != "FAIL" || len(r.StallScenes) != 1 || r.StallScenes[0] != "a" || r.BankDelta != 0 {
		t.Fatalf("%+v", r)
	}
	if !strings.Contains(r.Line(), "stall=a") {
		t.Fatal(r.Line())
	}
	// base frame 0 disables guard
	s := scene("z", 0, 0, 0, 9999)
	s.BaseFrameUs = 0
	r = JudgeHWBank(HWBankInput{Scenes: []HWSceneSample{s}, BugIssue: true})
	if len(r.StallScenes) != 0 {
		t.Fatalf("%+v", r)
	}
	// custom frame band
	r = JudgeHWBank(HWBankInput{Scenes: []HWSceneSample{scene("a", 3000, 0, 0, 1000)}, FrameBandUs: 1000})
	if len(r.StallScenes) != 0 {
		t.Fatalf("%+v", r)
	}
	// waived stall passes
	r = JudgeHWBank(HWBankInput{Scenes: []HWSceneSample{scene("a", 3000, 0, 0, 5000)}, Waived: true})
	if r.Verdict != "PASS" {
		t.Fatalf("%+v", r)
	}
}

func TestJudgeHWBankNoiseBandStallGuard(t *testing.T) {
	mk := func(scene string, headFrameUs, noiseUs int64) HWBankResult {
		return JudgeHWBank(HWBankInput{
			BugIssue: true,
			Scenes: []HWSceneSample{{
				Scene: scene, BaseCPUUs: 10000, HeadCPUUs: 10000,
				BaseGPUUs: 6000, HeadGPUUs: 6000, BaseRAMKB: 102400, HeadRAMKB: 102400,
				BaseFrameUs: 16000, HeadFrameUs: headFrameUs, NoiseUs: noiseUs,
			}},
		})
	}
	if r := mk("dropship_shadow", 16600, 1110); r.Verdict != "PASS" || len(r.StallScenes) != 0 {
		t.Fatalf("inside noise band must not stall: %+v", r)
	}
	if r := mk("dropship_shadow", 17700, 1110); r.Verdict != "FAIL" || len(r.StallScenes) != 1 || r.StallScenes[0] != "dropship_shadow" {
		t.Fatalf("outside noise+guard must stall: %+v", r)
	}
	if r := mk("a30_sun", 16500, 0); r.Verdict != "PASS" || len(r.StallScenes) != 0 {
		t.Fatalf("+0.50 ms at NoiseUs=0 must not stall: %+v", r)
	}
	if r := mk("a30_sun", 16510, 0); r.Verdict != "FAIL" || len(r.StallScenes) != 1 {
		t.Fatalf("+0.51 ms at NoiseUs=0 must stall: %+v", r)
	}
}

func TestHWBandOverrides(t *testing.T) {
	// default band would clamp 150us CPU; override band 50 counts it: 150*3/10 = 45
	r := JudgeHWBank(HWBankInput{Scenes: []HWSceneSample{scene("a", 150, 0, 0, 0)}, CPUBandUs: 50, BugIssue: true})
	if r.NetPts != 45 {
		t.Fatalf("%+v", r)
	}
	r = JudgeHWBank(HWBankInput{Scenes: []HWSceneSample{scene("a", 0, 150, 0, 0)}, GPUBandUs: 50, BugIssue: true})
	if r.NetPts != 45 {
		t.Fatalf("%+v", r)
	}
	r = JudgeHWBank(HWBankInput{Scenes: []HWSceneSample{scene("a", 0, 0, 128, 0)}, RAMBandKB: 10, BugIssue: true})
	if r.NetPts != 37 { // 128*300/1024 = 37
		t.Fatalf("%+v", r)
	}
}

func TestHWLinePass(t *testing.T) {
	l := JudgeHWBank(HWBankInput{Scenes: []HWSceneSample{scene("a", 1000, 0, 0, 0)}}).Line()
	if !strings.HasPrefix(l, "PASS net=300pts fee=100 bank+200->200") {
		t.Fatal(l)
	}
}

// ------------------------------------------------------------------ tools

func TestToolFailClosed(t *testing.T) {
	r := JudgeToolBank(ToolBankInput{BaseCode: 100, HeadCode: 1, BankPts: 600})
	if r.Verdict != "FAIL" || r.BankDelta != 0 || r.NewBank != 600 || r.Key != "" {
		t.Fatalf("%+v", r)
	}
	if !strings.Contains(r.Line(), "empty tool name") {
		t.Fatal(r.Line())
	}
}

func TestToolKeyIsolation(t *testing.T) {
	a := JudgeToolBank(ToolBankInput{Tool: "h7", BaseCode: 1000, HeadCode: 900})
	b := JudgeToolBank(ToolBankInput{Tool: "xbx", BaseCode: 1000, HeadCode: 1000})
	if a.Key != "tools/bank/h7" || b.Key != "tools/bank/xbx" {
		t.Fatal(a.Key, b.Key)
	}
	if a.Verdict != "PASS" || a.BankDelta != 600 {
		t.Fatalf("%+v", a)
	}
	// b's balance is untouched by a's win: it fails on its own
	if b.Verdict != "FAIL" || b.ShortfallPts != 100 {
		t.Fatalf("%+v", b)
	}
}

func TestToolCodeExact(t *testing.T) {
	// 1% code shrink = 100 pts, fee 100 -> 0, PASS
	r := JudgeToolBank(ToolBankInput{Tool: "h7", BaseCode: 10000, HeadCode: 9900})
	if r.CodePts != 100 || r.NetPts != 100 || r.Verdict != "PASS" || r.BankDelta != 0 {
		t.Fatalf("%+v", r)
	}
	// 1 token growth of 10000 = -1 pt, exact (no band) -> shortfall 101
	r = JudgeToolBank(ToolBankInput{Tool: "h7", BaseCode: 10000, HeadCode: 10001})
	if r.CodePts != -1 || r.ShortfallPts != 101 || r.Verdict != "FAIL" {
		t.Fatalf("%+v", r)
	}
	// base 0 dims inactive
	r = JudgeToolBank(ToolBankInput{Tool: "h7", HeadCode: 50, HeadCPUMs: 5, HeadRSSKB: 5})
	if r.NetPts != 0 {
		t.Fatalf("%+v", r)
	}
}

func TestToolBands(t *testing.T) {
	// cpu 2% improvement = 200 bps = at band -> clamped
	r := JudgeToolBank(ToolBankInput{Tool: "h7", BaseCPUMs: 1000, HeadCPUMs: 980})
	if r.CPUPts != 0 {
		t.Fatalf("%+v", r)
	}
	// 3% -> 300
	r = JudgeToolBank(ToolBankInput{Tool: "h7", BaseCPUMs: 1000, HeadCPUMs: 970})
	if r.CPUPts != 300 || r.BankDelta != 200 {
		t.Fatalf("%+v", r)
	}
	// rss regression 2% clamped, 3% counts
	r = JudgeToolBank(ToolBankInput{Tool: "h7", BaseRSSKB: 1000, HeadRSSKB: 1020})
	if r.RSSPts != 0 {
		t.Fatalf("%+v", r)
	}
	r = JudgeToolBank(ToolBankInput{Tool: "h7", BaseRSSKB: 1000, HeadRSSKB: 1030, BankPts: 400})
	if r.RSSPts != -300 || r.Verdict != "PASS" || r.BankDelta != -400 {
		t.Fatalf("%+v", r)
	}
	// custom band
	r = JudgeToolBank(ToolBankInput{Tool: "h7", BaseCPUMs: 1000, HeadCPUMs: 970, PctBandBps: 500})
	if r.CPUPts != 0 {
		t.Fatalf("%+v", r)
	}
}

func TestToolSettlement(t *testing.T) {
	win := ToolBankInput{Tool: "re", BaseCode: 1000, HeadCode: 900} // +1000
	r := JudgeToolBank(win)
	if r.BankDelta != 600 || r.NewBank != 600 {
		t.Fatalf("%+v", r)
	}
	win.BankPts = 550
	if r = JudgeToolBank(win); r.BankDelta != 50 {
		t.Fatalf("%+v", r)
	}
	loss := ToolBankInput{Tool: "re", BaseCode: 1000, HeadCode: 1030, BankPts: 100} // -300-100
	if r = JudgeToolBank(loss); r.Verdict != "FAIL" || r.ShortfallPts != 400 {
		t.Fatalf("%+v", r)
	}
	if l := r.Line(); !strings.Contains(l, "tools/bank/re") || !strings.Contains(l, "4.00%") {
		t.Fatal(l)
	}
	loss.Waived = true
	if r = JudgeToolBank(loss); r.Verdict != "PASS" || r.BankDelta != 0 || r.Fee != 0 {
		t.Fatalf("%+v", r)
	}
	loss.Waived, loss.BugIssue, loss.BankPts = false, true, 300
	if r = JudgeToolBank(loss); r.Verdict != "PASS" || r.BankDelta != -300 || r.Fee != 0 {
		t.Fatalf("%+v", r)
	}
}

func TestToolLineAndCombined(t *testing.T) {
	r := JudgeToolBank(ToolBankInput{Tool: "h7", BaseCode: 1000, HeadCode: 950,
		BaseCPUMs: 1000, HeadCPUMs: 900, BaseRSSKB: 1000, HeadRSSKB: 900}) // 500+1000+1000
	if r.NetPts != 2500 {
		t.Fatalf("%+v", r)
	}
	if !strings.HasPrefix(r.Line(), "PASS tools/bank/h7 code=500 cpu=1000 rss=1000 net=2500pts") {
		t.Fatal(r.Line())
	}
}

func TestHelpers(t *testing.T) {
	if bankAbs(-3) != 3 || bankAbs(3) != 3 || bankMin(1, 2) != 1 || bankMin(2, 1) != 1 {
		t.Fatal("helpers")
	}
	if bankOr(0, 5) != 5 || bankOr(7, 5) != 7 {
		t.Fatal("or")
	}
	if pctPts(0, 5) != 0 {
		t.Fatal("pctPts")
	}
}

func TestHWBankNoiseDeadzone(t *testing.T) {
	// #1502: deltas inside measured per-scene CPU/GPU noise bands must clamp to 0 pts (no noise credit).
	r := JudgeHWBank(HWBankInput{
		BankPts: 85, BugIssue: true,
		Scenes: []HWSceneSample{
			{Scene: "a10", BaseCPUUs: 46000, HeadCPUUs: 45310, CPUNoiseUs: 2800, BaseGPUUs: 59000, HeadGPUUs: 58490, GPUNoiseUs: 3500},
		},
	})
	if r.NetPts != 0 || r.BankDelta != 0 || r.NewBank != 85 {
		t.Fatalf("noise-band delta must yield 0 pts, got %+v", r)
	}
	// Real win outside measured noise band still credits normally.
	r2 := JudgeHWBank(HWBankInput{
		BankPts: 85,
		Scenes: []HWSceneSample{
			{Scene: "a10", BaseCPUUs: 46000, HeadCPUUs: 43500, CPUNoiseUs: 1000, BaseGPUUs: 59000, HeadGPUUs: 59000, GPUNoiseUs: 1000},
		},
	})
	if r2.NetPts != 750 || r2.Verdict != "PASS" || r2.NewBank != 600 {
		t.Fatalf("real win outside noise band should credit, got %+v", r2)
	}
}

func TestToolBankNoiseDeadzone(t *testing.T) {
	// #1502: ab-tool CPU/RSS deltas inside 2*MAD noise band must clamp to 0 pts.
	r := JudgeToolBank(ToolBankInput{
		Tool: "h7", BankPts: 173, BugIssue: true,
		BaseCode: 100000, HeadCode: 100000,
		BaseCPUMs: 200000, HeadCPUMs: 230000, NoiseCPUMs: 20000,
		BaseRSSKB: 350000, HeadRSSKB: 450000, NoiseRSSKB: 60000,
	})
	if r.CPUPts != 0 || r.RSSPts != 0 || r.NetPts != 0 || r.Verdict != "PASS" {
		t.Fatalf("sub-noise tool jitter must clamp to 0, got %+v", r)
	}
	// Real regression outside 2*MAD noise still penalizes.
	r2 := JudgeToolBank(ToolBankInput{
		Tool: "h7", BankPts: 173, BugIssue: true,
		BaseCode: 100000, HeadCode: 100000,
		BaseCPUMs: 200000, HeadCPUMs: 260000, NoiseCPUMs: 5000,
		BaseRSSKB: 350000, HeadRSSKB: 350000, NoiseRSSKB: 5000,
	})
	if r2.CPUPts >= 0 || r2.Verdict != "FAIL" {
		t.Fatalf("real regression outside noise band must fail, got %+v", r2)
	}
}
