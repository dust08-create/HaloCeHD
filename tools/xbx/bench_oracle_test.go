package main

import (
	"image"
	"image/color"
	"image/png"
	"os"
	"path/filepath"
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
