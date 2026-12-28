package main

import (
	"fmt"
	"image"
	_ "image/png"
	"os"
)

// VisualDiffResult records the outcome of a still-camera base-vs-head PNG diff or flicker burst (#1383).
type VisualDiffResult struct {
	Scene      string  `json:"scene"`
	MeanDelta  float64 `json:"mean_delta"`
	ChangedPct float64 `json:"changed_pct"`
	MaxBlockPx int     `json:"max_block_px"`
	OK         bool    `json:"ok"`
	Reason     string  `json:"reason,omitempty"`
}

const (
	defaultVisualPxThresh    = 12.0 // per-pixel L1 RGB delta (absorbs 16-bit/dither noise)
	defaultVisualMeanThresh  = 3.0  // mean L1 RGB delta across full image
	defaultVisualBlockPct    = 0.02 // 2% contiguous changed block catches missing groundbox/sky
	defaultFlickerMeanThresh = 1.5  // still-camera frame-to-frame flicker ceiling
	defaultFlickerBlockPct   = 0.005
)

func loadImages(paths ...string) ([]image.Image, error) {
	out := make([]image.Image, len(paths))
	for i, p := range paths {
		f, err := os.Open(p)
		if err != nil {
			return nil, err
		}
		img, _, decErr := image.Decode(f)
		f.Close()
		if decErr != nil {
			return nil, decErr
		}
		out[i] = img
	}
	return out, nil
}

func compareImages(scene string, a, b image.Image, meanThresh, blockPct float64) VisualDiffResult {
	ba, bb := a.Bounds(), b.Bounds()
	if ba.Dx() != bb.Dx() || ba.Dy() != bb.Dy() || ba.Dx() == 0 || ba.Dy() == 0 {
		return VisualDiffResult{Scene: scene, OK: false, Reason: fmt.Sprintf("dimension mismatch %v vs %v", ba.Size(), bb.Size())}
	}
	w, h, changed := ba.Dx(), ba.Dy(), 0
	tot, sum := w*h, 0.0
	mask := make([]bool, tot)
	ad := func(u, v uint32) int {
		if d := int(u>>8) - int(v>>8); d < 0 {
			return -d
		}
		return int(u>>8) - int(v>>8)
	}
	for y := range h {
		for x := range w {
			r1, g1, b1, _ := a.At(ba.Min.X+x, ba.Min.Y+y).RGBA()
			r2, g2, b2, _ := b.At(bb.Min.X+x, bb.Min.Y+y).RGBA()
			d := float64(ad(r1, r2)+ad(g1, g2)+ad(b1, b2)) / 3.0
			sum += d
			if d > defaultVisualPxThresh {
				mask[y*w+x] = true
				changed++
			}
		}
	}
	maxBlk, mean, blkLim := largestConnectedComponent(mask, w, h), sum/float64(tot), max(int(float64(tot)*blockPct), 16)
	res := VisualDiffResult{Scene: scene, MeanDelta: mean, ChangedPct: 100.0 * float64(changed) / float64(tot), MaxBlockPx: maxBlk, OK: true}
	if mean > meanThresh {
		res.OK, res.Reason = false, fmt.Sprintf("mean_delta %.2f > %.2f", mean, meanThresh)
	} else if maxBlk >= blkLim {
		res.OK, res.Reason = false, fmt.Sprintf("contiguous changed block %dpx >= %dpx", maxBlk, blkLim)
	}
	return res
}

func ComparePNGs(scene, basePath, headPath string) (VisualDiffResult, error) {
	imgs, err := loadImages(basePath, headPath)
	if err != nil {
		return VisualDiffResult{}, err
	}
	return compareImages(scene, imgs[0], imgs[1], defaultVisualMeanThresh, defaultVisualBlockPct), nil
}

func CheckFlickerBurst(scene string, paths []string) (VisualDiffResult, error) {
	if len(paths) < 2 {
		return VisualDiffResult{Scene: scene, OK: false, Reason: "need >= 2 burst frames"}, nil
	}
	imgs, err := loadImages(paths...)
	if err != nil {
		return VisualDiffResult{}, err
	}
	worst := VisualDiffResult{Scene: scene, OK: true}
	for i := 1; i < len(imgs); i++ {
		r := compareImages(scene, imgs[i-1], imgs[i], defaultFlickerMeanThresh, defaultFlickerBlockPct)
		if !r.OK {
			r.Reason = fmt.Sprintf("flicker frame %d->%d: %s", i-1, i, r.Reason)
			return r, nil
		}
		if r.MeanDelta > worst.MeanDelta {
			worst = r
		}
	}
	return worst, nil
}

func largestConnectedComponent(mask []bool, w, h int) int {
	vis, best, q := make([]bool, len(mask)), 0, make([]int, 0, 256)
	for i, on := range mask {
		if !on || vis[i] {
			continue
		}
		cnt := 0
		vis[i], q = true, append(q[:0], i)
		for len(q) > 0 {
			cur := q[len(q)-1]
			q = q[:len(q)-1]
			cnt++
			x, y := cur%w, cur/w
			for _, ni := range [4]int{cur - 1, cur + 1, cur - w, cur + w} {
				if ni >= 0 && ni < len(mask) && (ni/w == y || ni%w == x) && mask[ni] && !vis[ni] {
					vis[ni], q = true, append(q, ni)
				}
			}
		}
		best = max(best, cnt)
	}
	return best
}
