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
	defer catch(&err)
	for _, p := range paths {
		f := try(xopen(p))
		img, _, e := image.Decode(f)
		f.Close()
		tryOK(e)
		out = append(out, img)
	}
	return
}

func pxD(a, b image.Image, x, y int) float64 {
	ba, bb := a.Bounds(), b.Bounds()
	r1, g1, b1, _ := a.At(ba.Min.X+x, ba.Min.Y+y).RGBA()
	r2, g2, b2, _ := b.At(bb.Min.X+x, bb.Min.Y+y).RGBA()
	dr, dg, db := int(r1>>8)-int(r2>>8), int(g1>>8)-int(g2>>8), int(b1>>8)-int(b2>>8)
	return float64(max(dr, -dr)+max(dg, -dg)+max(db, -db)) / 3
}

func compareImages(scene string, a, b, c image.Image, mThr, bPct float64) VisualDiffResult {
	ba, bb := a.Bounds(), b.Bounds()
	w, h := ba.Dx(), ba.Dy()
	if w != bb.Dx() || h != bb.Dy() || w == 0 || h == 0 {
		return VisualDiffResult{Scene: scene, Reason: xsp("dimension mismatch %v vs %v", ba.Size(), bb.Size())}
	}
	tot, cnt := w*h, 0
	var s01, s12, s02 float64
	mask := make([]bool, tot)
	for y := range h {
		for x := range w {
			d01 := pxD(a, b, x, y)
			s01 += d01
			hit := d01 > 12
			if c != nil {
				d12, d02 := pxD(b, c, x, y), pxD(a, c, x, y)
				s12, s02 = s12+d12, s02+d02
				dm := min(d01, d12)
				hit = dm > 12 && d02 < 0.5*dm
			}
			if hit {
				mask[y*w+x], cnt = true, cnt+1
			}
		}
	}
	ft := float64(tot)
	blk, mean, m12, m02, lim := largestConnectedComponent(mask, w), s01/ft, s12/ft, s02/ft, max(int(ft*bPct), 16)
	res := VisualDiffResult{scene, mean, 100 * float64(cnt) / ft, blk, true, ""}
	if c != nil {
		res.MeanDelta = min(mean, m12)
	}
	switch {
	case c != nil && res.MeanDelta > mThr && m02 < 0.65*res.MeanDelta:
		res.OK, res.Reason = false, xsp("A-B-A flicker d01=%.2f d12=%.2f d02=%.2f", mean, m12, m02)
	case c == nil && mean > mThr:
		res.OK, res.Reason = false, xsp("mean_delta %.2f > %.2f", mean, mThr)
	case blk >= lim:
		res.OK, res.Reason = false, xsp("contiguous changed block %dpx >= %dpx", blk, lim)
	}
	return res
}

func ComparePNGs(scene, basePath, headPath string, burstDrift ...float64) (r VisualDiffResult, err error) {
	r.Scene = scene
	imgs, err := loadImages(basePath, headPath)
	if err == nil {
		mThr := 3.5
		if len(burstDrift) > 0 {
			mThr = max(mThr, 1.15*burstDrift[0])
		}
		r = compareImages(scene, imgs[0], imgs[1], nil, mThr, 0.02)
	}
	return
}

func CheckFlickerBurst(scene string, paths xss) (worst VisualDiffResult, err error) {
	worst.Scene = scene
	if len(paths) < 2 {
		worst.Reason = "need >= 2 burst frames"
		return
	}
	imgs, err := loadImages(paths...)
	if err != nil {
		return
	}
	worst.OK = true
	for i := 1; i < len(imgs); i++ {
		r := compareImages(scene, imgs[i-1], imgs[i], nil, 12, 0.10)
		if !r.OK {
			r.Reason = xsp("flicker frame %d->%d: %s", i-1, i, r.Reason)
			return r, nil
		}
		if i >= 2 {
			if tr := compareImages(scene, imgs[i-2], imgs[i-1], imgs[i], 1.5, 0.005); !tr.OK {
				return tr, nil
			}
		}
		if r.MeanDelta > worst.MeanDelta {
			worst = r
		}
	}
	return
}

func largestConnectedComponent(mask []bool, w int) (best int) {
	var q []int
	for i := range mask {
		if !mask[i] {
			continue
		}
		cnt := 0
		for mask[i], q = false, append(q[:0], i); len(q) > 0; cnt++ {
			cur := q[len(q)-1]
			q = q[:len(q)-1]
			for _, ni := range [4]int{cur - 1, cur + 1, cur - w, cur + w} {
				if ni >= 0 && ni < len(mask) && (ni/w == cur/w || ni%w == cur%w) && mask[ni] {
					mask[ni], q = false, append(q, ni)
				}
			}
		}
		best = max(best, cnt)
	}
	return
}
