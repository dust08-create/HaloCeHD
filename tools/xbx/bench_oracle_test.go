package main

import (
	"encoding/binary"
	"image"
	"image/color"
	"image/png"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestPR1363ExactNumbersFail(t *testing.T) {
	base := &BenchBuild{
		Tag: "base",
		Scenes: []BenchScene{
			{Scene: "a30", benchMetrics: benchMetrics{MedianMS: 16.0, NoiseMS: 0.10, GPUMedianMS: 10.000, GPUNoiseMS: 0.08}},
			{Scene: "b30", benchMetrics: benchMetrics{MedianMS: 18.0, NoiseMS: 0.12, GPUMedianMS: 12.000, GPUNoiseMS: 0.10}},
			{Scene: "dropship", benchMetrics: benchMetrics{MedianMS: 20.0, NoiseMS: 0.15, GPUMedianMS: 14.000, GPUNoiseMS: 0.12}},
			{Scene: "c40_battle", benchMetrics: benchMetrics{MedianMS: 33.0, NoiseMS: 17.45, GPUMedianMS: 20.000, GPUNoiseMS: 17.45}},
		},
	}
	head := &BenchBuild{
		Tag: "pr1363",
		Scenes: []BenchScene{
			{Scene: "a30", benchMetrics: benchMetrics{MedianMS: 16.243, NoiseMS: 0.10, GPUMedianMS: 10.243, GPUNoiseMS: 0.08}},
			{Scene: "b30", benchMetrics: benchMetrics{MedianMS: 18.465, NoiseMS: 0.12, GPUMedianMS: 12.465, GPUNoiseMS: 0.10}},
			{Scene: "dropship", benchMetrics: benchMetrics{MedianMS: 20.799, NoiseMS: 0.15, GPUMedianMS: 14.799, GPUNoiseMS: 0.12}},
			{Scene: "c40_battle", benchMetrics: benchMetrics{MedianMS: 34.354, NoiseMS: 17.45, GPUMedianMS: 21.354, GPUNoiseMS: 17.45}},
		},
	}
	extra := M{}
	ok, note := applyBenchCompare(base, head, extra, false)
	if ok {
		t.Fatalf("expected PR #1363 exact numbers to FAIL per-scene + majority check, got PASS (note=%q)", note)
	}
	regs, _ := extra["perf_regressions"].(xss)
	if len(regs) < 4 {
		t.Fatalf("expected >=4 regression reasons (a30, b30, dropship + systematic 4/4), got %v", regs)
	}
}

func TestVisualDiffGroundboxAndFlicker(t *testing.T) {
	mk := func(bg color.RGBA, box bool) *image.RGBA {
		img := image.NewRGBA(image.Rect(0, 0, 64, 64))
		for y := 0; y < 64; y++ {
			for x := 0; x < 64; x++ {
				img.SetRGBA(x, y, bg)
			}
		}
		if box {
			for y := 40; y < 60; y++ {
				for x := 10; x < 54; x++ {
					img.SetRGBA(x, y, color.RGBA{0, 0, 0, 255}) // missing groundbox
				}
			}
		}
		return img
	}
	save := func(p string, img image.Image) {
		f, err := os.Create(p)
		if err != nil {
			t.Fatal(err)
		}
		defer f.Close()
		if err := png.Encode(f, img); err != nil {
			t.Fatal(err)
		}
	}
	dir := t.TempDir()
	sky := color.RGBA{120, 160, 220, 255}
	pBase := filepath.Join(dir, "base.png")
	pSame := filepath.Join(dir, "same.png")
	pMiss := filepath.Join(dir, "missing.png")
	save(pBase, mk(sky, false))
	save(pSame, mk(sky, false))
	save(pMiss, mk(sky, true))

	if r, err := ComparePNGs("a30", pBase, pSame); err != nil || !r.OK {
		t.Fatalf("identical PNGs failed: err=%v res=%+v", err, r)
	}
	if r, err := ComparePNGs("a30", pBase, pMiss); err != nil || r.OK || r.MaxBlockPx != 20*44 {
		t.Fatalf("expected missing groundbox (880px block) to fail, got err=%v res=%+v", err, r)
	}
	if r, err := CheckFlickerBurst("a30", []string{pBase, pSame, pBase}); err != nil || !r.OK {
		t.Fatalf("stable burst failed: err=%v res=%+v", err, r)
	}
	if r, err := CheckFlickerBurst("a30", []string{pBase, pMiss, pBase}); err != nil || r.OK {
		t.Fatalf("expected 1-frame flicker burst to fail, got err=%v res=%+v", err, r)
	}

	// Monotonic animation drift (12x16 box shifting x -> x+4 -> x+8 across f0,f1,f2):
	// inter-frame delta ~5.21 > 1.50, but d02 ~10.42 >= d01 -> must PASS (#1408).
	mkBox := func(bg, fg color.RGBA, x0, y0, w, h int) *image.RGBA {
		img := mk(bg, false)
		for y := y0; y < y0+h; y++ {
			for x := x0; x < x0+w; x++ {
				img.SetRGBA(x, y, fg)
			}
		}
		return img
	}
	black := color.RGBA{0, 0, 0, 255}
	pDrift0, pDrift1, pDrift2 := filepath.Join(dir, "d0.png"), filepath.Join(dir, "d1.png"), filepath.Join(dir, "d2.png")
	save(pDrift0, mkBox(sky, black, 10, 20, 12, 16))
	save(pDrift1, mkBox(sky, black, 14, 20, 12, 16))
	save(pDrift2, mkBox(sky, black, 18, 20, 12, 16))
	if r, err := CheckFlickerBurst("a50_marines", []string{pDrift0, pDrift1, pDrift2}); err != nil || !r.OK {
		t.Fatalf("monotonic drift must pass, got err=%v res=%+v", err, r)
	}

	// Non-catastrophic alternating A->B->A flicker (8x8 box = 1.56%, mean_delta ~2.60 < 12): must FAIL.
	pSmallPop := filepath.Join(dir, "small_pop.png")
	save(pSmallPop, mkBox(sky, black, 20, 20, 8, 8))
	if r, err := CheckFlickerBurst("a30_pop", []string{pBase, pSmallPop, pBase}); err != nil || r.OK {
		t.Fatalf("A-B-A flicker must fail, got err=%v res=%+v", err, r)
	}

	// Localized small A->B->A oscillating block (6x6 = 0.88%, mean_delta ~1.46 < 1.50): must FAIL via block check.
	pTinyPop := filepath.Join(dir, "tiny_pop.png")
	save(pTinyPop, mkBox(sky, black, 20, 20, 6, 6))
	if r, err := CheckFlickerBurst("a30_tiny", []string{pBase, pTinyPop, pBase}); err != nil || r.OK {
		t.Fatalf("localized A-B-A block flicker must fail, got err=%v res=%+v", err, r)
	}

	// Global subtle A->B->A flash (brightness +8 across whole frame, oscBlk == 0): must FAIL via global ratio.
	pBright := filepath.Join(dir, "bright.png")
	save(pBright, mk(color.RGBA{128, 168, 228, 255}, false))
	if r, err := CheckFlickerBurst("a30_flash", []string{pBase, pBright, pBase}); err != nil || r.OK {
		t.Fatalf("global A-B-A flash must fail, got err=%v res=%+v", err, r)
	}

	// Catastrophic single-step flash (non-returning A->B->B, 21.5% block / mean_delta ~35.8): must FAIL.
	if r, err := CheckFlickerBurst("a30_cat", []string{pBase, pMiss, pMiss}); err != nil || r.OK {
		t.Fatalf("catastrophic single-step flash must fail, got err=%v res=%+v", err, r)
	}
}

func TestBenchGownNotArmedDuringTimedPassAndFailClosed(t *testing.T) {
	oldSettle := benchGownSettle
	benchGownSettle = 0
	t.Cleanup(func() { benchGownSettle = oldSettle })

	const (
		aGownChk   = fakeBase + 0x224
		aGownFirst = fakeBase + 0x228
	)
	setup := func(t *testing.T, injectViolation bool) (*benchFake, *map[string][]uint32, *uint32) {
		t.Helper()
		bf := newBenchFake(t)
		pokes := map[string][]uint32{}
		var maxDuringTimed uint32
		origPoke := bf.env.f.onPoke
		bf.env.f.onPoke = func(addr uint32, d []byte) {
			origPoke(addr, d)
			if addr == aGownChk && len(d) >= 4 {
				v := binary.LittleEndian.Uint32(d)
				pokes[bf.env.f.tag] = append(pokes[bf.env.f.tag], v)
				if v == 2 && injectViolation {
					binary.LittleEndian.PutUint32(bf.env.f.mem[aGownFirst-fakeBase+28:], 3)
				}
			}
		}
		origFrame := bf.frameUS
		bf.frameUS = func(tag string, seq uint32) uint32 {
			if gc := binary.LittleEndian.Uint32(bf.env.f.mem[aGownChk-fakeBase:]); gc > maxDuringTimed {
				maxDuringTimed = gc
			}
			return origFrame(tag, seq)
		}
		return bf, &pokes, &maxDuringTimed
	}

	baseFile := locFile(t, "tbase.xbe", []byte("base-xbe-bytes"))
	headFile := locFile(t, "thead.xbe", []byte("head-xbe-bytes"))

	// 1. AB mode with visual-oracle=true: gown_chk=2 runs ONLY during head captureStill, never during timed runPass.
	bf, pokes, maxTimed := setup(t, false)
	code, out, errs := bf.env.run("bench", "--scenes", "a30_sun", "--samples", "1", "--frames", "8",
		"--base", baseFile, "--head", headFile, "--json")
	if code != ExitOK || *maxTimed != 0 {
		t.Fatalf("AB vis=true: exit=%d maxDuringTimed=%d\nout=%s\nerr=%s", code, *maxTimed, out, errs)
	}
	if len((*pokes)["tbase"]) != 0 || len((*pokes)["thead"]) != 2 || (*pokes)["thead"][0] != 2 || (*pokes)["thead"][1] != 0 {
		t.Fatalf("AB vis=true gown pokes = %v, want base=[] head=[2 0]", *pokes)
	}
	if !strings.Contains(out, `"gown_violations": 0`) {
		t.Fatalf("expected gown_violations=0 in receipt, got:\n%s", out)
	}

	// 2. AB mode with visual-oracle=false: gown_chk=0 during timed runPass, armed [2,0] in post-pass settle on head.
	bf, pokes, maxTimed = setup(t, false)
	code, out, errs = bf.env.run("bench", "--scenes", "a30_sun", "--samples", "1", "--frames", "8",
		"--base", baseFile, "--head", headFile, "--visual-oracle=false", "--json")
	if code != ExitOK || *maxTimed != 0 {
		t.Fatalf("AB vis=false: exit=%d maxDuringTimed=%d\nout=%s\nerr=%s", code, *maxTimed, out, errs)
	}
	if len((*pokes)["tbase"]) != 0 || len((*pokes)["thead"]) != 2 || (*pokes)["thead"][0] != 2 || (*pokes)["thead"][1] != 0 {
		t.Fatalf("AB vis=false gown pokes = %v, want base=[] head=[2 0]", *pokes)
	}

	// 3. Fail-closed on head violation in AB mode, and gown_chk restored to 0 via defer.
	bf, _, _ = setup(t, true)
	code, out, errs = bf.env.run("bench", "--scenes", "a30_sun", "--samples", "1", "--frames", "8",
		"--base", baseFile, "--head", headFile, "--json")
	if code == ExitOK || !strings.Contains(out+errs, "gown_chk=2 violation: total=3") {
		t.Fatalf("AB violation must fail closed: exit=%d\nout=%s\nerr=%s", code, out, errs)
	}
	if got := binary.LittleEndian.Uint32(bf.env.f.mem[aGownChk-fakeBase:]); got != 0 {
		t.Fatalf("gown_chk must be restored to 0 on violation, got %d", got)
	}

	// 4. Single mode: gown_chk=0 during timed runPass, armed [2,0] after timed pass, and fails closed on violation.
	bf, pokes, maxTimed = setup(t, false)
	code, out, errs = bf.env.run("bench", "--scenes", "a30_sun", "--samples", "1", "--frames", "8", "--json")
	if code != ExitOK || *maxTimed != 0 || len((*pokes)["tfake"]) != 2 || (*pokes)["tfake"][0] != 2 || (*pokes)["tfake"][1] != 0 {
		t.Fatalf("single clean: exit=%d maxDuringTimed=%d pokes=%v\nout=%s\nerr=%s", code, *maxTimed, *pokes, out, errs)
	}
	bf, _, _ = setup(t, true)
	code, out, errs = bf.env.run("bench", "--scenes", "a30_sun", "--samples", "1", "--frames", "8", "--json")
	if code == ExitOK || !strings.Contains(out+errs, "gown_chk=2 violation: total=3") {
		t.Fatalf("single violation must fail closed: exit=%d\nout=%s\nerr=%s", code, out, errs)
	}
	if got := binary.LittleEndian.Uint32(bf.env.f.mem[aGownChk-fakeBase:]); got != 0 {
		t.Fatalf("single gown_chk must be restored to 0 on violation, got %d", got)
	}
}

func TestSmoke1080iRestoresPrevResAndChecksVblMidNeq(t *testing.T) {
	const (
		aResCur     = fakeBase + 0x250
		aResPending = fakeBase + 0x254
		aCurPhysH   = fakeBase + 0x258
		aVblMidNeq  = fakeBase + 0x25C
		aGownChk    = fakeBase + 0x224
		aGownFirst  = fakeBase + 0x228
	)
	runCase := func(t *testing.T, vblAfterSwitch uint32) (resPokes []uint32, finalGown uint32, err error) {
		t.Helper()
		bf := newBenchFake(t)
		syms := rlSyms(map[string]uint32{
			"OCC_gown_chk": aGownChk, "OCC_gown_first": aGownFirst,
			"OCC_g_res_cur": aResCur, "g_res_pending": aResPending,
			"g_cur_physH": aCurPhysH, "OCC_vbl_mid_neq": aVblMidNeq,
		})
		bf.env.nm("tfake", syms)
		// Start console in mode 6 (DYN, not 720p=3) with stale vbl_mid_neq=99 to verify reset + non-720p restore.
		binary.LittleEndian.PutUint32(bf.env.f.mem[aResCur-fakeBase:], 6)
		binary.LittleEndian.PutUint32(bf.env.f.mem[aVblMidNeq-fakeBase:], 99)
		origPoke := bf.env.f.onPoke
		bf.env.f.onPoke = func(addr uint32, d []byte) {
			if origPoke != nil {
				origPoke(addr, d)
			}
			if addr == aResPending && len(d) >= 4 {
				v := binary.LittleEndian.Uint32(d)
				resPokes = append(resPokes, v)
				if v == 4 {
					binary.LittleEndian.PutUint32(bf.env.f.mem[aCurPhysH-fakeBase:], 1080)
					binary.LittleEndian.PutUint32(bf.env.f.mem[aVblMidNeq-fakeBase:], vblAfterSwitch)
				} else {
					binary.LittleEndian.PutUint32(bf.env.f.mem[aCurPhysH-fakeBase:], 720)
				}
			}
		}
		pm, err := loadPads()
		if err != nil {
			t.Fatal(err)
		}
		c := &Ctx{Ticket: "630", Out: &xsb{}, Err: &xsb{}}
		s, rc := c.Open()
		if rc != 0 {
			t.Fatalf("Open failed: rc=%d", rc)
		}
		defer s.Close()
		var gownTotal uint32
		err = s.runSmoke1080i(pm, "630", benchTarget{name: "a30_sun", level: "a30", diff: 1}, &gownTotal)
		finalGown = binary.LittleEndian.Uint32(bf.env.f.mem[aGownChk-fakeBase:])
		return resPokes, finalGown, err
	}

	pokes, gown, err := runCase(t, 0)
	if err != nil {
		t.Fatalf("expected smoke-1080i pass, got %v", err)
	}
	if len(pokes) != 2 || pokes[0] != 4 || pokes[1] != 6 {
		t.Fatalf("expected g_res_pending pokes [4 6] (switch 1080i then restore prevRes=6), got %v", pokes)
	}
	if gown != 0 {
		t.Fatalf("expected gown_chk restored to 0, got %d", gown)
	}

	pokes, gown, err = runCase(t, 3)
	if err == nil || !strings.Contains(err.Error(), "vbl_mid_neq=3") {
		t.Fatalf("expected vbl_mid_neq=3 failure, got %v", err)
	}
	if len(pokes) != 2 || pokes[0] != 4 || pokes[1] != 6 {
		t.Fatalf("expected prevRes=6 restored even on vbl_mid_neq failure, got %v", pokes)
	}
	if gown != 0 {
		t.Fatalf("expected gown_chk restored to 0 on failure, got %d", gown)
	}
}

func TestCaptureStillDisablesAndRestoresPStats(t *testing.T) {
	const aPStats, aStats = fakeBase + 0x260, fakeBase + 0x264
	bf := newBenchFake(t)
	syms := rlSyms(map[string]uint32{
		"telem_on": fakeBase + 0x200, "dv_avail_tot": fakeBase + 0x204, "dv_avail_min": fakeBase + 0x208,
		"dv_avail_now": fakeBase + 0x20C, "dv_mem": fakeBase + 0x210, "dv_img": fakeBase + 0x214,
		"telem_vp": fakeBase + 0x218, "xl_tick": fakeBase + 0x300,
		"OCC_gown_chk": fakeBase + 0x224, "OCC_gown_first": fakeBase + 0x228,
		"OCC_set_pstats": aPStats, "set_stats": aStats,
	})
	bf.env.nm("tbase", syms)
	bf.env.nm("thead", syms)
	bf.env.f.mem[aPStats-fakeBase] = 1
	bf.env.f.mem[aStats-fakeBase] = 3

	pokes := map[string][]byte{}
	statPokes := map[string][]byte{}
	origPoke := bf.env.f.onPoke
	bf.env.f.onPoke = func(addr uint32, d []byte) {
		origPoke(addr, d)
		if len(d) == 1 {
			if addr == aPStats {
				pokes[bf.env.f.tag] = append(pokes[bf.env.f.tag], d[0])
			} else if addr == aStats {
				statPokes[bf.env.f.tag] = append(statPokes[bf.env.f.tag], d[0])
			}
		}
	}
	var grabs int
	var maxDuringGrab, maxStatsDuringGrab byte
	origExtra := bf.env.f.extra
	bf.env.f.extra = func(f *fakeXL, op byte, session, seq uint32, q []byte, reply func(byte, []byte) []byte) ([][]byte, bool) {
		if op == fqGblk {
			grabs++
			if v := f.mem[aPStats-fakeBase]; v > maxDuringGrab {
				maxDuringGrab = v
			}
			if v := f.mem[aStats-fakeBase]; v > maxStatsDuringGrab {
				maxStatsDuringGrab = v
			}
		}
		return origExtra(f, op, session, seq, q, reply)
	}
	var minDuringTimed, minStatsDuringTimed byte = 0xff, 0xff
	origFrame := bf.frameUS
	bf.frameUS = func(tag string, seq uint32) uint32 {
		if v := bf.env.f.mem[aPStats-fakeBase]; v < minDuringTimed {
			minDuringTimed = v
		}
		if v := bf.env.f.mem[aStats-fakeBase]; v < minStatsDuringTimed {
			minStatsDuringTimed = v
		}
		return origFrame(tag, seq)
	}

	baseFile := locFile(t, "tbase.xbe", []byte("base-xbe-bytes"))
	headFile := locFile(t, "thead.xbe", []byte("head-xbe-bytes"))
	code, out, errs := bf.env.run("bench", "--scenes", "a30_sun", "--samples", "1", "--frames", "8",
		"--base", baseFile, "--head", headFile, "--json")
	if code != ExitOK {
		t.Fatalf("bench failed: exit=%d\nout=%s\nerr=%s", code, out, errs)
	}
	if grabs < 4 || maxDuringGrab != 0 || maxStatsDuringGrab != 0 {
		t.Fatalf("expected >=4 screenshot grab blocks with set_stats=0 & set_pstats=0, got grabs=%d maxPStats=%d maxStats=%d",
			grabs, maxDuringGrab, maxStatsDuringGrab)
	}
	if minDuringTimed != 1 || bf.env.f.mem[aPStats-fakeBase] != 1 || minStatsDuringTimed != 3 || bf.env.f.mem[aStats-fakeBase] != 3 {
		t.Fatalf("expected stats restored (1/3) for timed pass and exit, got pstats=%d/%d stats=%d/%d",
			minDuringTimed, bf.env.f.mem[aPStats-fakeBase], minStatsDuringTimed, bf.env.f.mem[aStats-fakeBase])
	}
	for _, tag := range []string{"tbase", "thead"} {
		if got := pokes[tag]; len(got) != 2 || got[0] != 0 || got[1] != 1 {
			t.Fatalf("pokes[%s] = %v, want [0 1]", tag, got)
		}
		if got := statPokes[tag]; len(got) != 2 || got[0] != 0 || got[1] != 3 {
			t.Fatalf("statPokes[%s] = %v, want [0 3]", tag, got)
		}
	}
}

func TestVisualOracleBurstDriftAndFailClosedBlock(t *testing.T) {
	mk := func(bg color.RGBA, box bool, boxCol color.RGBA) *image.RGBA {
		img := image.NewRGBA(image.Rect(0, 0, 64, 64))
		for y := range 64 {
			for x := range 64 {
				img.SetRGBA(x, y, bg)
			}
		}
		if box {
			for y := 40; y < 52; y++ {
				for x := 10; x < 20; x++ { // 12x10 = 120px = 2.93% >= 2%
					img.SetRGBA(x, y, boxCol)
				}
			}
		}
		return img
	}
	save := func(p string, img image.Image) {
		f, err := os.Create(p)
		if err != nil {
			t.Fatal(err)
		}
		defer f.Close()
		if err := png.Encode(f, img); err != nil {
			t.Fatal(err)
		}
	}
	dir := t.TempDir()
	sky := color.RGBA{120, 160, 220, 255}
	skyDrift := color.RGBA{125, 165, 225, 255} // mean_delta = 5.0, max_block_px = 0
	pBase := filepath.Join(dir, "base.png")
	pDrift := filepath.Join(dir, "drift.png")
	pBlock := filepath.Join(dir, "block.png")
	save(pBase, mk(sky, false, color.RGBA{}))
	save(pDrift, mk(skyDrift, false, color.RGBA{}))
	save(pBlock, mk(sky, true, color.RGBA{95, 135, 195, 255})) // delta=25 on 120px -> mean_delta=0.73, block=120px>=81px

	// Without burst drift (floor 3.5), mean_delta=5.0 fails.
	if r, err := ComparePNGs("a30", pBase, pDrift); err != nil || r.OK {
		t.Fatalf("expected mean_delta=5.0 without drift to fail, got err=%v res=%+v", err, r)
	}
	// With burstDrift=4.5 -> 1.15*4.5=5.175 >= 5.0 and max_block_px=0 < 2% -> PASS.
	if r, err := ComparePNGs("a30", pBase, pDrift, 4.5); err != nil || !r.OK {
		t.Fatalf("expected mean_delta=5.0 <= 1.15*4.5 with block=0 to pass, got err=%v res=%+v", err, r)
	}
	// With burstDrift=4.0 -> 1.15*4.0=4.60 < 5.0 -> FAIL.
	if r, err := ComparePNGs("a30", pBase, pDrift, 4.0); err != nil || r.OK {
		t.Fatalf("expected mean_delta=5.0 > 1.15*4.0 to fail, got err=%v res=%+v", err, r)
	}
	// Missing groundbox/sky block (>=2%) MUST STILL FAIL CLOSED even with huge burstDrift.
	if r, err := ComparePNGs("a30", pBase, pBlock, 10.0); err != nil || r.OK || r.MaxBlockPx != 120 || !strings.Contains(r.Reason, "contiguous changed block") {
		t.Fatalf("expected >=2%% block to fail closed despite high burstDrift, got err=%v res=%+v", err, r)
	}
}

func TestSystematicCheckNoiseAndAggregateGuard(t *testing.T) {
	// 1. Live #1380 numbers: a10 +0.27ms (noise 1.43), a30 +0.40ms (noise 0.58), a50 -0.97ms, aggregate -0.97ms -> PASS.
	base1380 := &BenchBuild{
		Tag:          "base",
		benchMetrics: benchMetrics{MedianMS: 20.0, GPUMedianMS: 15.0},
		Scenes: []BenchScene{
			{Scene: "a10", benchMetrics: benchMetrics{MedianMS: 16.0, NoiseMS: 1.43, GPUMedianMS: 10.0, GPUNoiseMS: 1.43}},
			{Scene: "a50", benchMetrics: benchMetrics{MedianMS: 20.0, NoiseMS: 0.30, GPUMedianMS: 15.0, GPUNoiseMS: 0.30}},
			{Scene: "a30", benchMetrics: benchMetrics{MedianMS: 25.0, NoiseMS: 0.58, GPUMedianMS: 20.0, GPUNoiseMS: 0.58}},
		},
	}
	head1380 := &BenchBuild{
		Tag:          "pr1380",
		benchMetrics: benchMetrics{MedianMS: 19.03, GPUMedianMS: 14.03},
		Scenes: []BenchScene{
			{Scene: "a10", benchMetrics: benchMetrics{MedianMS: 16.27, NoiseMS: 1.43, GPUMedianMS: 10.27, GPUNoiseMS: 1.43}},
			{Scene: "a50", benchMetrics: benchMetrics{MedianMS: 19.03, NoiseMS: 0.30, GPUMedianMS: 14.03, GPUNoiseMS: 0.30}},
			{Scene: "a30", benchMetrics: benchMetrics{MedianMS: 25.40, NoiseMS: 0.58, GPUMedianMS: 20.40, GPUNoiseMS: 0.58}},
		},
	}
	if ok, note := applyBenchCompare(base1380, head1380, M{}, false); !ok {
		t.Fatalf("expected #1380 noisy +0.27/+0.40 with -0.97 aggregate to PASS, got FAIL (note=%q)", note)
	}

	// 2. Even if 2/3 scenes exceed 0.5*noise (+0.40ms inside 0.58ms noise), negative aggregate (-0.97ms) must NOT trigger systematic regression.
	headAggWin := *head1380
	headAggWin.Scenes = append([]BenchScene(nil), head1380.Scenes...)
	headAggWin.Scenes[0].GPUMedianMS, headAggWin.Scenes[0].GPUNoiseMS = 10.40, 0.58
	headAggWin.Scenes[0].MedianMS, headAggWin.Scenes[0].NoiseMS = 16.40, 0.58
	baseAggWin := *base1380
	baseAggWin.Scenes = append([]BenchScene(nil), base1380.Scenes...)
	baseAggWin.Scenes[0].GPUNoiseMS, baseAggWin.Scenes[0].NoiseMS = 0.58, 0.58
	if ok, note := applyBenchCompare(&baseAggWin, &headAggWin, M{}, false); !ok {
		t.Fatalf("expected -0.97ms aggregate speedup to suppress systematic regression, got FAIL (note=%q)", note)
	}

	// 3. Genuine quiet systematic regression: 2/3 scenes +0.40ms with 0.10ms noise and aggregate +0.40ms -> FAIL CLOSED.
	baseQuiet := &BenchBuild{
		Tag:          "base",
		benchMetrics: benchMetrics{MedianMS: 15.0, GPUMedianMS: 15.0},
		Scenes: []BenchScene{
			{Scene: "s1", benchMetrics: benchMetrics{MedianMS: 10.0, NoiseMS: 0.10, GPUMedianMS: 10.0, GPUNoiseMS: 0.10}},
			{Scene: "s2", benchMetrics: benchMetrics{MedianMS: 15.0, NoiseMS: 0.10, GPUMedianMS: 15.0, GPUNoiseMS: 0.10}},
			{Scene: "s3", benchMetrics: benchMetrics{MedianMS: 20.0, NoiseMS: 0.10, GPUMedianMS: 20.0, GPUNoiseMS: 0.10}},
		},
	}
	headQuiet := &BenchBuild{
		Tag:          "reg",
		benchMetrics: benchMetrics{MedianMS: 15.40, GPUMedianMS: 15.40},
		Scenes: []BenchScene{
			{Scene: "s1", benchMetrics: benchMetrics{MedianMS: 10.40, NoiseMS: 0.10, GPUMedianMS: 10.40, GPUNoiseMS: 0.10}},
			{Scene: "s2", benchMetrics: benchMetrics{MedianMS: 15.40, NoiseMS: 0.10, GPUMedianMS: 15.40, GPUNoiseMS: 0.10}},
			{Scene: "s3", benchMetrics: benchMetrics{MedianMS: 20.00, NoiseMS: 0.10, GPUMedianMS: 20.00, GPUNoiseMS: 0.10}},
		},
	}
	extra := M{}
	ok, note := applyBenchCompare(baseQuiet, headQuiet, extra, false)
	if ok || !strings.Contains(note, "systematic gpu regression on 2/3 scenes") || !strings.Contains(note, "systematic frame regression on 2/3 scenes") {
		t.Fatalf("expected quiet 2/3 +0.40ms systematic GPU+frame regression to FAIL, got ok=%v note=%q", ok, note)
	}
}
