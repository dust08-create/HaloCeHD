package main

import (
	"image"
	_ "image/png"
)

// VisualDiffResult records a base-vs-head PNG diff or flicker burst (#1383).
type VisualDiffResult struct {
	Scene      string  `json:"scene"`
	MeanDelta  float64 `json:"mean_delta"`
	ChangedPct float64 `json:"changed_pct"`
	MaxBlockPx int     `json:"max_block_px"`
	OK         bool    `json:"ok"`
	Reason     string  `json:"reason,omitempty"`
}

func loadImages(paths ...string) (out []image.Image, err error) {
	for _, p := range paths {
		f, e := xopen(p)
		if e != nil {
			return nil, e
		}
		img, _, e := image.Decode(f)
		f.Close()
		if e != nil {
			return nil, e
		}
		out = append(out, img)
	}
	return
}

func compareImages(scene string, a, b image.Image, meanThresh, blockPct float64) VisualDiffResult {
	ba, bb := a.Bounds(), b.Bounds()
	w, h := ba.Dx(), ba.Dy()
	if w != bb.Dx() || h != bb.Dy() || w == 0 || h == 0 {
		return VisualDiffResult{Scene: scene, Reason: xsp("dimension mismatch %v vs %v", ba.Size(), bb.Size())}
	}
	tot, changed, sum := w*h, 0, 0.0
	mask := make([]bool, tot)
	for y := range h {
		for x := range w {
			r1, g1, b1, _ := a.At(ba.Min.X+x, ba.Min.Y+y).RGBA()
			r2, g2, b2, _ := b.At(bb.Min.X+x, bb.Min.Y+y).RGBA()
			dr, dg, db := int(r1>>8)-int(r2>>8), int(g1>>8)-int(g2>>8), int(b1>>8)-int(b2>>8)
			d := float64(max(dr, -dr)+max(dg, -dg)+max(db, -db)) / 3
			sum += d
			if d > 12 {
				mask[y*w+x], changed = true, changed+1
			}
		}
	}
	maxBlk, mean, blkLim := largestConnectedComponent(mask, w, h), sum/float64(tot), max(int(float64(tot)*blockPct), 16)
	res := VisualDiffResult{scene, mean, 100 * float64(changed) / float64(tot), maxBlk, true, ""}
	if mean > meanThresh {
		res.OK, res.Reason = false, xsp("mean_delta %.2f > %.2f", mean, meanThresh)
	} else if maxBlk >= blkLim {
		res.OK, res.Reason = false, xsp("contiguous changed block %dpx >= %dpx", maxBlk, blkLim)
	}
	return res
}

func ComparePNGs(scene, basePath, headPath string) (r VisualDiffResult, err error) {
	imgs, err := loadImages(basePath, headPath)
	if err == nil {
		r = compareImages(scene, imgs[0], imgs[1], 3, 0.02)
	}
	return
}

func CheckFlickerBurst(scene string, paths xss) (worst VisualDiffResult, err error) {
	if len(paths) < 2 {
		return VisualDiffResult{Scene: scene, Reason: "need >= 2 burst frames"}, nil
	}
	imgs, err := loadImages(paths...)
	if err != nil {
		return
	}
	worst = VisualDiffResult{Scene: scene, OK: true}
	for i := 1; i < len(imgs); i++ {
		r := compareImages(scene, imgs[i-1], imgs[i], 1.5, 0.005)
		if !r.OK {
			r.Reason = xsp("flicker frame %d->%d: %s", i-1, i, r.Reason)
			return r, nil
		}
		if r.MeanDelta > worst.MeanDelta {
			worst = r
		}
	}
	return
}

func largestConnectedComponent(mask []bool, w, h int) (best int) {
	vis, q := make([]bool, len(mask)), make([]int, 0, 256)
	for i, on := range mask {
		if !on || vis[i] {
			continue
		}
		cnt := 0
		for vis[i], q = true, append(q[:0], i); len(q) > 0; cnt++ {
			cur := q[len(q)-1]
			q = q[:len(q)-1]
			for _, ni := range [4]int{cur - 1, cur + 1, cur - w, cur + w} {
				if ni >= 0 && ni < len(mask) && (ni/w == cur/w || ni%w == cur%w) && mask[ni] && !vis[ni] {
					vis[ni], q = true, append(q, ni)
				}
			}
		}
		best = max(best, cnt)
	}
	return
}
