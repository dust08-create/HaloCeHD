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
