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

func loadImageFile(path string) (image.Image, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	img, _, err := image.Decode(f)
	return img, err
}

func compareImages(scene string, a, b image.Image, meanThresh, blockPct float64) VisualDiffResult {
	ba, bb := a.Bounds(), b.Bounds()
	if ba.Dx() != bb.Dx() || ba.Dy() != bb.Dy() || ba.Dx() == 0 || ba.Dy() == 0 {
		return VisualDiffResult{Scene: scene, OK: false, Reason: fmt.Sprintf("dimension mismatch %v vs %v", ba.Size(), bb.Size())}
	}
	w, h := ba.Dx(), ba.Dy()
	tot := w * h
	mask := make([]bool, tot)
	var sumDelta float64
	changed := 0
	for y := 0; y < h; y++ {
		for x := 0; x < w; x++ {
			r1, g1, b1, _ := a.At(ba.Min.X+x, ba.Min.Y+y).RGBA()
			r2, g2, b2, _ := b.At(bb.Min.X+x, bb.Min.Y+y).RGBA()
			dr := absDiff(int(r1>>8), int(r2>>8))
			dg := absDiff(int(g1>>8), int(g2>>8))
			db := absDiff(int(b1>>8), int(b2>>8))
			d := float64(dr+dg+db) / 3.0
			sumDelta += d
			if d > defaultVisualPxThresh {
				mask[y*w+x] = true
				changed++
			}
		}
	}
	maxBlk := largestConnectedComponent(mask, w, h)
	mean := sumDelta / float64(tot)
	res := VisualDiffResult{
		Scene: scene, MeanDelta: mean,
		ChangedPct: 100.0 * float64(changed) / float64(tot),
		MaxBlockPx: maxBlk, OK: true,
	}
	blkLim := max(int(float64(tot)*blockPct), 16)
	if mean > meanThresh {
		res.OK = false
		res.Reason = fmt.Sprintf("mean_delta %.2f > %.2f", mean, meanThresh)
	} else if maxBlk >= blkLim {
		res.OK = false
		res.Reason = fmt.Sprintf("contiguous changed block %dpx >= %dpx", maxBlk, blkLim)
	}
	return res
}

func ComparePNGs(scene, basePath, headPath string) (VisualDiffResult, error) {
	a, err := loadImageFile(basePath)
	if err != nil {
		return VisualDiffResult{}, err
	}
	b, err := loadImageFile(headPath)
	if err != nil {
		return VisualDiffResult{}, err
	}
	return compareImages(scene, a, b, defaultVisualMeanThresh, defaultVisualBlockPct), nil
}

func CheckFlickerBurst(scene string, paths []string) (VisualDiffResult, error) {
	if len(paths) < 2 {
		return VisualDiffResult{Scene: scene, OK: false, Reason: "need >= 2 burst frames"}, nil
	}
	prev, err := loadImageFile(paths[0])
	if err != nil {
		return VisualDiffResult{}, err
	}
	worst := VisualDiffResult{Scene: scene, OK: true}
	for i := 1; i < len(paths); i++ {
		cur, err := loadImageFile(paths[i])
		if err != nil {
			return VisualDiffResult{}, err
		}
		r := compareImages(scene, prev, cur, defaultFlickerMeanThresh, defaultFlickerBlockPct)
		if !r.OK {
			r.Reason = fmt.Sprintf("flicker frame %d->%d: %s", i-1, i, r.Reason)
			return r, nil
		}
		if r.MeanDelta > worst.MeanDelta {
			worst = r
		}
		prev = cur
	}
	return worst, nil
}

func absDiff(a, b int) int {
	if a > b {
		return a - b
	}
	return b - a
}

func largestConnectedComponent(mask []bool, w, h int) int {
	vis := make([]bool, len(mask))
	best := 0
	q := make([]int, 0, 256)
	for i, on := range mask {
		if !on || vis[i] {
			continue
		}
		vis[i] = true
		q = append(q[:0], i)
		cnt := 0
		for len(q) > 0 {
			cur := q[len(q)-1]
			q = q[:len(q)-1]
			cnt++
			x, y := cur%w, cur/w
			for _, nb := range [4][2]int{{x - 1, y}, {x + 1, y}, {x, y - 1}, {x, y + 1}} {
				nx, ny := nb[0], nb[1]
				if nx >= 0 && nx < w && ny >= 0 && ny < h {
					ni := ny*w + nx
					if mask[ni] && !vis[ni] {
						vis[ni] = true
						q = append(q, ni)
					}
				}
			}
		}
		if cnt > best {
			best = cnt
		}
	}
	return best
}
