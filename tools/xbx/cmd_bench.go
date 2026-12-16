package main

import (
	"flag"
	"fmt"
	"path/filepath"
	"sort"
	"strings"
	"time"
)

// xbx bench: noise-proof console benchmark runner for #936. Measures per-scene frame time (median,
// p95, cross-sample noise band) via the frame telemetry ring and Release peak RAM via dv_avail_*
// and dv_mem / dv_img (dv_mem.c), enforcing the hard Release RAM ceiling (default 118 MB).

const defaultBenchScenes = "a30_sun,b30_battle"

// BenchScene is the aggregated result for one scene.
type BenchScene struct {
	Scene     string  `json:"scene"`
	Level     string  `json:"level"`
	Frames    int     `json:"frames"`
	MedianMS  float64 `json:"median_ms"`
	P95MS     float64 `json:"p95_ms"`
	NoiseMS   float64 `json:"noise_ms"`
	PeakRAMMB float64 `json:"peak_ram_mb"`
}

// BenchBuild is the aggregated result for one build across all benchmarked scenes.
type BenchBuild struct {
	Tag       string       `json:"build_tag"`
	MedianMS  float64      `json:"median_ms"`
	P95MS     float64      `json:"p95_ms"`
	NoiseMS   float64      `json:"noise_ms"`
	PeakRAMMB float64      `json:"peak_ram_mb"`
	RAMOK     bool         `json:"ram_ok"`
	Scenes    []BenchScene `json:"scenes"`
}

type benchTarget struct {
	name, level string
	diff        uint32
}

type sceneAcc struct {
	frames, meds []float64
	peakMB       float64
}

func init() {
	register(&Cmd{
		Name:  "bench",
		Short: "benchmark frame time and peak RAM on saved scenes",
		Usage: "xbx --ticket N bench [--scenes a,b] [--samples N] [--frames N] [--ram-cap-mb 118] [--base FILE --head FILE]",
		Help: `
Measures frame time (median, p95, noise band in ms) and Release peak RAM (MB) on saved scenes
(xbx scene ls), enforcing the hard Release RAM cap (default 118 MB). Without --base/--head it
benchmarks the running build for --samples passes; with both, it uploads them to h720dev/xbx/ and
alternates base -> head via relaunch on each pass to cancel thermal/load drift.

Arguments:
  --scenes a,b     saved scene names (default: a30_sun,b30_battle)
  --samples N      passes over the scene list (default 3)
  --frames N       frames per scene per pass (default 60)
  --ram-cap-mb F   hard Release peak RAM cap in MiB (default 118)
  --base/--head    optional baseline/candidate dev .xbe files for A/B mode

Example:
  xbx --ticket 941 bench --scenes a30_sun,b30_battle --samples 3 --frames 60 --json

Exit codes: 0 passed; 1 RAM cap exceeded or failed; 2 refused; 3 console down; 4 CRASHED.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			scenesFlag := fs.String("scenes", defaultBenchScenes, "comma-separated saved scene names")
			samples := fs.Int("samples", 3, "passes over the scene list")
			frames := fs.Int("frames", 60, "frames sampled per scene per pass")
			ramCap := fs.Float64("ram-cap-mb", 118, "hard Release peak RAM cap in MiB")
			baseXBE := fs.String("base", "", "baseline dev .xbe for A/B mode")
			headXBE := fs.String("head", "", "candidate dev .xbe for A/B mode")
			headSHA := fs.String("head-sha", "", "git commit SHA recorded as head_sha in JSON")
			return func(c *Ctx, pos []string) int {
				if len(pos) > 0 {
					return c.Refuse("usage", "bench takes flags only (see: xbx bench --help)", nil)
				}
				if *samples < 1 || *frames < 1 || *ramCap <= 0 {
					return c.Refuse("usage", "--samples and --frames must be >= 1, --ram-cap-mb > 0", nil)
				}
				if (*baseXBE == "") != (*headXBE == "") {
					return c.Refuse("usage", "give both --base and --head for A/B mode, or neither", nil)
				}
				rows, err := loadScenes()
				if err != nil {
					return c.Fail(err.Error())
				}
				var targets []benchTarget
				for _, raw := range strings.Split(*scenesFlag, ",") {
					if name := strings.TrimSpace(raw); name != "" {
						lvl, d, code, msg := resolveScene(rows, name, "", "")
						if code != "" {
							return c.Refuse(code, msg, nil)
						}
						targets = append(targets, benchTarget{name, lvl, d})
					}
				}
				if len(targets) == 0 {
					return c.Refuse("usage", "give at least one scene in --scenes", nil)
				}
				pm, err := loadPads()
				if err != nil {
					return c.Fail(err.Error())
				}
				const remBase, remHead = devRoot + "/xbx/bench_base.xbe", devRoot + "/xbx/bench_head.xbe"
				ab := *baseXBE != ""
				var putFiles []PutFile
				var ftags [2]string
				if ab {
					for i, pair := range [][2]string{{*baseXBE, remBase}, {*headXBE, remHead}} {
						ftag := xbeTag(pair[0])
						if ftag == "" {
							return c.Refuse("bad-file", fmt.Sprintf("%s: want a .xbe file", pair[0]), nil)
						}
						if has, known := buildHasLink(ftag); !has {
							why := fmt.Sprintf("%s has no xbx link (no %s in its symbols; release/playtest builds have none)", ftag, linkSymbol)
							if !known {
								why = fmt.Sprintf("cannot tell whether %s has the xbx link: no .nm or .map in builds/ or agent/syms", ftag)
							}
							return c.Refuse("no-link", why, nil)
						}
						ftags[i] = ftag
						fl, err := localFiles(pair[0], pair[1], false)
						if err != nil {
							return c.Refuse("bad-file", err.Error(), nil)
						}
						putFiles = append(putFiles, fl...)
					}
				}
				return c.withSession(func(s *Session) int {
					if ab {
						var rot []string
						if rc := c.makeRoomFor(s, putFiles, &rot); rc != ExitOK {
							return rc
						}
						if _, err := s.PutFiles(putFiles, true); err != nil {
							return c.TransferFail(s, err, "put")
						}
						for _, f := range putFiles {
							if t := xbeTag(f.Local); t != "" {
								keepDeploySyms(filepath.Dir(f.Local), t)
							}
						}
					}
					runPass := func(acc []sceneAcc) error {
						infos, err := s.X.Streams(s.Soon())
						if err != nil {
							return err
						}
						fr, ok := findStream(infos, "frame")
						if !ok {
							return fmt.Errorf("no frame stream on console (has: %s)", streamNames(infos))
						}
						t, err := s.Symbols()
						if err != nil {
							return err
						}
						var ramAddrs [5]uint32
						sym := tableLookup(t)
						for i, name := range []string{"dv_avail_tot", "dv_avail_min", "dv_avail_now", "dv_mem", "dv_img"} {
							if ramAddrs[i], err = sym(name); err != nil {
								return err
							}
						}
						for i, tg := range targets {
							fms, peakMB, err := s.benchScene(pm, c.Ticket, infos, fr, tg, *frames, ramAddrs)
							if err != nil {
								return err
							}
							acc[i].frames = append(acc[i].frames, fms...)
							sort.Float64s(fms)
							acc[i].meds = append(acc[i].meds, pct(fms, 50))
							acc[i].peakMB = max(acc[i].peakMB, peakMB)
						}
						return nil
					}
					emit := func(detail string, base *BenchBuild, head BenchBuild, extra map[string]any) int {
						c.Detail = detail
						m := map[string]any{"ok": head.RAMOK, "ram_cap_mb": *ramCap, "samples": *samples, "frames": *frames, "ram_ok": head.RAMOK}
						if *headSHA != "" {
							m["head_sha"] = *headSHA
						}
						for k, v := range extra {
							m[k] = v
						}
						c.Emit(m, formatBench(base, head, *samples, *frames, *ramCap))
						if !head.RAMOK {
							return ExitFailed
						}
						return ExitOK
					}
					headAcc := make([]sceneAcc, len(targets))
					if !ab {
						for i := 0; i < *samples; i++ {
							if err := runPass(headAcc); err != nil {
								return c.Fatal(s, err)
							}
						}
						r := summarizeBench(s.Hello.Tag, targets, headAcc, *ramCap)
						return emit(fmt.Sprintf("med=%.2fms p95=%.2fms ram=%.1fMB", r.MedianMS, r.P95MS, r.PeakRAMMB), nil, r, map[string]any{
							"mode": "single", "build_tag": r.Tag, "median_ms": r.MedianMS, "p95_ms": r.P95MS,
							"noise_ms": r.NoiseMS, "peak_ram_mb": r.PeakRAMMB, "scenes": r.Scenes,
						})
					}
					baseAcc := make([]sceneAcc, len(targets))
					var baseTag, headTag string
					for i := 0; i < *samples; i++ {
						sts := [2]struct {
							rem, ftag string
							acc       []sceneAcc
							tag       *string
						}{{remBase, ftags[0], baseAcc, &baseTag}, {remHead, ftags[1], headAcc, &headTag}}
						for j := range sts {
							st := sts[j^i&1] // ABBA: odd passes run head first to cancel linear drift
							r, err := s.Relaunch(st.rem, "", 0, 0)
							if err != nil {
								return c.Fatal(s, err)
							}
							// Relaunch returns at the first hello, before the main menu widget
							// spawns (#963): wait for it before the first scene load.
							if err := s.waitMenuUp(); err != nil {
								return c.Fatal(s, err)
							}
							if st.ftag != "" && r.Hello.Tag != "" {
								keepDeploySyms("", st.ftag, r.Hello.Tag)
							}
							*st.tag = r.Hello.Tag
							if err := runPass(st.acc); err != nil {
								return c.Fatal(s, err)
							}
						}
					}
					baseRes := summarizeBench(baseTag, targets, baseAcc, *ramCap)
					headRes := summarizeBench(headTag, targets, headAcc, *ramCap)
					dMS, dRAM := headRes.MedianMS-baseRes.MedianMS, headRes.PeakRAMMB-baseRes.PeakRAMMB
					return emit(fmt.Sprintf("delta=%+.2fms ram=%.1fMB", dMS, headRes.PeakRAMMB), &baseRes, headRes, map[string]any{
						"mode": "ab", "base": baseRes, "head": headRes, "delta_ms": dMS, "delta_ram_mb": dRAM,
					})
				})
			}
		},
	})
}

func (s *Session) benchScene(pm PadMap, ticket string, infos []StreamInfo, fr StreamInfo, tg benchTarget, wantFrames int, ramAddrs [5]uint32) ([]float64, float64, error) {
	// Reset dv_avail_min before loading so peak RAM captures both load and steady-state.
	sts, err := s.X.Poke([]PokeReq{{ramAddrs[1], []byte{0xFF, 0xFF, 0xFF, 0xFF}}}, s.Soon())
	if err != nil {
		return nil, 0, err
	}
	if sts[0] != 0 {
		return nil, 0, fmt.Errorf("dv_avail_min reset: %s", pokeStatusText(sts[0]))
	}
	if _, err := s.EnsureMenu(pm, ticket); err != nil {
		return nil, 0, err
	}
	if _, err := s.SceneLoad(tg.name, mapPathOf(tg.level), tg.diff); err != nil {
		return nil, 0, err
	}
	in, err := s.Timings.Ints("telem_poll_ms", "telem_maxb")
	if err != nil {
		return nil, 0, err
	}
	poll, maxb := time.Duration(in[0])*time.Millisecond, in[1]
	ctr0, _, err := s.counters(infos)
	if err != nil {
		return nil, 0, err
	}
	turnedOn := false
	if ctr0["telem.on"] == 0 {
		if err := s.setCapture(infos, true); err != nil {
			return nil, 0, err
		}
		turnedOn = true
		defer func() {
			if turnedOn {
				s.setCapture(infos, false)
			}
		}()
	}
	r0, err := s.X.Pull(fr, 1, 0x7FFFFFFF, s.Soon())
	if err != nil {
		return nil, 0, err
	}
	cur := r0.Head
	var recs [][]byte
	end := time.Now().Add(max(s.Timeout, time.Duration(wantFrames)*100*time.Millisecond))
	for len(recs) < wantFrames && time.Now().Before(end) {
		rp, err := s.X.PullRing(fr, cur, maxb, s.Soon())
		if err != nil {
			return nil, 0, err
		}
		cur = rp.Next
		recs = append(recs, rp.Recs...)
		if len(recs) < wantFrames {
			time.Sleep(poll)
		}
	}
	if turnedOn {
		if err := s.setCapture(infos, false); err != nil {
			return nil, 0, err
		}
		turnedOn = false
	}
	us := column(fr, recs, "frame_us")
	if len(us) == 0 {
		return nil, 0, fmt.Errorf("scene %s: collected 0 frame_us records", tg.name)
	}
	if len(us) > wantFrames {
		us = us[len(us)-wantFrames:] // keep the latest frames: skip streaming warm-up
	}
	for i := range us {
		us[i] /= 1000.0
	}
	reqs := make([]PeekReq, 5)
	for i, a := range ramAddrs {
		reqs[i] = PeekReq{a, 4}
	}
	reps, err := s.X.Peek(reqs, s.Soon())
	if err != nil {
		return nil, 0, err
	}
	if len(reps) != len(reqs) {
		return nil, 0, fmt.Errorf("peak RAM peek: got %d replies, want %d", len(reps), len(reqs))
	}
	var v [5]uint32
	for i, r := range reps {
		if r.Status != 0 || len(r.Data) < 4 {
			return nil, 0, fmt.Errorf("peak RAM peek failed at %#x (status %d)", ramAddrs[i], r.Status)
		}
		v[i] = le32(r.Data, 0)
	}
	mb, err := calcReleasePeakRAMMB(v[0], v[1], v[2], v[3], v[4])
	return us, mb, err
}

// calcReleasePeakRAMMB computes Release peak RAM in MiB: total - avail_min*4K - (dv_mem + dv_img).
func calcReleasePeakRAMMB(tot, availMin, availNow, dvMem, dvImg uint32) (float64, error) {
	if tot == 0 {
		tot = 32768 // 128 MiB in 4 KiB pages
	}
	avail := availMin
	if avail == 0xFFFFFFFF {
		avail = availNow
	}
	used, dev := int64(tot-avail)*4096, int64(dvMem)+int64(dvImg)
	if avail > tot || used <= dev {
		return 0, fmt.Errorf("impossible RAM reading: tot=%d avail=%d dv_mem+dv_img=%d", tot, avail, dev)
	}
	return float64(used-dev) / (1024 * 1024), nil
}

func summarizeBench(tag string, targets []benchTarget, acc []sceneAcc, ramCap float64) BenchBuild {
	out := BenchBuild{Tag: tag, Scenes: make([]BenchScene, len(targets))}
	var allMeds []float64
	for i, tg := range targets {
		sort.Float64s(acc[i].frames)
		sort.Float64s(acc[i].meds)
		noise := 0.0
		if m := acc[i].meds; len(m) > 1 {
			noise = m[len(m)-1] - m[0]
		}
		sc := BenchScene{
			tg.name, tg.level, len(acc[i].frames),
			pct(acc[i].frames, 50), pct(acc[i].frames, 95), noise, acc[i].peakMB,
		}
		out.Scenes[i] = sc
		allMeds = append(allMeds, sc.MedianMS)
		out.P95MS = max(out.P95MS, sc.P95MS)
		out.NoiseMS = max(out.NoiseMS, sc.NoiseMS)
		out.PeakRAMMB = max(out.PeakRAMMB, sc.PeakRAMMB)
	}
	sort.Float64s(allMeds)
	out.MedianMS = pct(allMeds, 50)
	out.RAMOK = out.PeakRAMMB <= ramCap
	return out
}

func formatBench(base *BenchBuild, head BenchBuild, samples, frames int, capMB float64) string {
	var b strings.Builder
	verdict := fmt.Sprintf("RAM EXCEEDED (> %.1f MB)", capMB)
	if head.RAMOK {
		verdict = fmt.Sprintf("RAM OK (<= %.1f MB)", capMB)
	}
	if base == nil {
		fmt.Fprintf(&b, "bench single (tag=%s, %d samples x %d frames, RAM cap %.1f MB):\n", head.Tag, samples, frames, capMB)
		fmt.Fprintf(&b, "%-22s %6s %9s %7s %8s %11s\n", "scene", "frames", "median_ms", "p95_ms", "noise_ms", "peak_ram_mb")
		tot := 0
		for _, s := range head.Scenes {
			tot += s.Frames
			fmt.Fprintf(&b, "%-22s %6d %9.2f %7.2f %8.2f %11.2f\n", s.Scene, s.Frames, s.MedianMS, s.P95MS, s.NoiseMS, s.PeakRAMMB)
		}
		fmt.Fprintf(&b, "%-22s %6d %9.2f %7.2f %8.2f %11.2f  %s\n", "TOTAL", tot, head.MedianMS, head.P95MS, head.NoiseMS, head.PeakRAMMB, verdict)
		return b.String()
	}
	fmt.Fprintf(&b, "bench A/B (base=%s head=%s, %d samples x %d frames, RAM cap %.1f MB):\n", base.Tag, head.Tag, samples, frames, capMB)
	fmt.Fprintf(&b, "%-22s %8s %8s %8s %8s %11s\n", "scene", "base_ms", "head_ms", "delta_ms", "noise_ms", "head_ram_mb")
	for i, hs := range head.Scenes {
		bs := base.Scenes[i]
		fmt.Fprintf(&b, "%-22s %8.2f %8.2f %+8.2f %8.2f %11.2f\n", hs.Scene, bs.MedianMS, hs.MedianMS, hs.MedianMS-bs.MedianMS, max(bs.NoiseMS, hs.NoiseMS), hs.PeakRAMMB)
	}
	fmt.Fprintf(&b, "%-22s %8.2f %8.2f %+8.2f %8.2f %11.2f  %s\n", "TOTAL", base.MedianMS, head.MedianMS, head.MedianMS-base.MedianMS, max(base.NoiseMS, head.NoiseMS), head.PeakRAMMB, verdict)
	return b.String()
}
