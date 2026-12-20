package main

import (
	"bytes"
	"crypto/sha1"
	"encoding/json"
	"errors"
	"flag"
	"maps"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
)

// xbx bench: noise-proof console benchmark runner for #936. Measures per-scene frame time (median,
// p95, cross-sample noise band) and CPU active time (cpu_ms median/p95, #993, so CPU regressions
// cannot hide behind GPU-bound scenes) via the frame telemetry ring, and Release peak RAM via dv_avail_*
// and dv_mem / dv_img (dv_mem.c), enforcing the hard Release RAM ceiling (default 118 MB).

const (
	defaultBenchScenes = "a10_owner1,b30_warthog,dropship_shadow,c40_battle"
	defaultExpectRes   = "1280x720"
	benchPerfMinMS     = 0.50
)

// BenchEnv records resolution and active mod settings for like-for-like comparison (#1099).
type BenchEnv struct {
	ResCur *uint32 `json:"res_cur,omitempty"`
	ResW   *uint32 `json:"g_res_W,omitempty"`
	ResH   *uint32 `json:"g_res_H,omitempty"`
	PhysW  *uint32 `json:"g_res_physW,omitempty"`
	PhysH  *uint32 `json:"g_res_physH,omitempty"`
	MS     *uint32 `json:"g_res_ms,omitempty"`
	FPS    *uint32 `json:"set_fps,omitempty"`
	AA     *uint32 `json:"set_aa,omitempty"`
	GovEn  *uint32 `json:"g_gov_en,omitempty"`
	PStats *uint32 `json:"set_pstats,omitempty"`
}

// BenchSceneDelta records per-scene deltas against a baseline build or receipt.
type BenchSceneDelta struct {
	Scene         string  `json:"scene"`
	DeltaMedianMS float64 `json:"delta_median_ms"`
	DeltaCPUMS    float64 `json:"delta_cpu_ms,omitempty"`
	NoiseMS       float64 `json:"noise_ms"`
	Regressed     bool    `json:"regressed,omitempty"`
}

type benchMetrics struct {
	MedianMS    float64 `json:"median_ms"`
	P95MS       float64 `json:"p95_ms"`
	CPUMedianMS float64 `json:"cpu_ms,omitempty"`
	CPUP95MS    float64 `json:"cpu_p95_ms,omitempty"`
	CPUNoiseMS  float64 `json:"cpu_noise_ms,omitempty"`
	NoiseMS     float64 `json:"noise_ms"`
	PeakRAMMB   float64 `json:"peak_ram_mb"`
}

// BenchScene is the aggregated result for one scene.
type BenchScene struct {
	Scene  string `json:"scene"`
	Level  string `json:"level"`
	Frames int    `json:"frames"`
	benchMetrics
}

// BenchBuild is the aggregated result for one build across all benchmarked scenes.
type BenchBuild struct {
	Tag string `json:"build_tag"`
	benchMetrics
	RAMOK  bool         `json:"ram_ok"`
	Env    *BenchEnv    `json:"env,omitempty"`
	Scenes []BenchScene `json:"scenes"`
}

type benchTarget struct {
	name, level string
	diff        uint32
}

type sceneAcc struct {
	frames, meds, cpu, cpuMeds []float64
	peakMB                     float64
}

func init() {
	register(&Cmd{
		Name:  "bench",
		Short: "benchmark frame/CPU time and peak RAM on saved scenes",
		Usage: "xbx --ticket N bench [--scenes a,b] [--samples N] [--frames N] [--ram-cap-mb 118] [--base FILE --head FILE [--cover-funcs a,b | --cover-file F]]",
		Help: `
Measures frame time (median, p95, noise band in ms), CPU active time (cpu_ms median/p95) and Release peak RAM (MB) on saved scenes
(xbx scene ls), enforcing the hard Release RAM cap (default 118 MB). Without --base/--head it
benchmarks the running build for --samples passes; with both, it uploads them to h720dev/xbx/ and
alternates base -> head via relaunch on each pass to cancel thermal/load drift.
God mode is enabled after each scene load, before sampling.

Arguments:
  --scenes a,b     saved scene names (default: a10_owner1,b30_warthog,dropship_shadow,c40_battle)
  --expect-res WxH expected logical resolution g_res_W x g_res_H (default: 1280x720)
  --allow-res      skip the expected resolution check
  --baseline-receipt F  compare single-mode run against a saved baseline JSON receipt
  --no-perf-fail   do not exit 1 on perf regression beyond max(noise_ms, 0.50 ms)
  --samples N      passes over the scene list (default 3)
  --frames N       frames per scene per pass (default 60)
  --ram-cap-mb F   hard Release peak RAM cap in MiB (default 118)
  --base/--head    optional baseline/candidate dev .xbe files for A/B mode
  --cover-funcs    A/B only: arm one-shot entry probes (#964) for these functions in a copy of
                   --head (never --base), and report hit_funcs / missed_funcs / unarmed_funcs
  --cover-file F   the same, from a file (JSON list, changed_funcs, or lines)
  --cov-branch-elf F  dev occ.elf (-g1) from a --cov-branch build: peek dv_cov_tbl after
                   head pass(es) and report hit_blocks / cov_overflow / cov_table_hits
  --cov-branch-diff F  git diff -U0 file: also report missed_blocks (changed lines not hit);
                   needs --cov-branch-elf
  --head-sha SHA   recorded as head_sha (default: git rev-parse --short HEAD, else omitted)
  --save-receipt   also write the JSON receipt to $H7_STATE/receipts/<head_sha>.json
                   (else %LOCALAPPDATA%/h7/state/receipts/); needs a head_sha

Example:
  xbx --ticket 941 bench --scenes a30_sun,b30_battle --samples 3 --frames 60 --json

Exit codes: 0 passed; 1 RAM cap exceeded or failed; 2 refused; 3 console down; 4 CRASHED.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, xss) int {
			scenesFlag := fs.String("scenes", defaultBenchScenes, "comma-separated saved scene names")
			samples := fs.Int("samples", 3, "passes over the scene list")
			frames := fs.Int("frames", 60, "frames sampled per scene per pass")
			ramCap := fs.Float64("ram-cap-mb", 118, "hard Release peak RAM cap in MiB")
			baseXBE := fs.String("base", "", "baseline dev .xbe for A/B mode")
			headXBE := fs.String("head", "", "candidate dev .xbe for A/B mode")
			headSHA := fs.String("head-sha", "", "git commit SHA recorded as head_sha in JSON (default: git rev-parse --short HEAD)")
			saveReceipt := fs.Bool("save-receipt", false, "also write the JSON receipt under $H7_STATE/receipts/ (else %LOCALAPPDATA%/h7/state/receipts/)")
			coverFuncs := fs.String("cover-funcs", "", "A/B: functions to arm in --head and report as hit or missed")
			coverFile := fs.String("cover-file", "", "A/B: file listing functions to arm (JSON list, changed_funcs, or lines)")
			covElf := fs.String("cov-branch-elf", "", "dev occ.elf from a --cov-branch build: report branch coverage blocks")
			covDiff := fs.String("cov-branch-diff", "", "git diff -U0 file: changed lines for missed_blocks (needs --cov-branch-elf)")
			expectRes := fs.String("expect-res", defaultExpectRes, "expected logical resolution WxH (g_res_W x g_res_H)")
			allowRes := fs.Bool("allow-res", false, "skip expected resolution enforcement")
			baselineReceipt := fs.String("baseline-receipt", "", "baseline JSON receipt path for single-mode comparison")
			noPerfFail := fs.Bool("no-perf-fail", false, "do not exit 1 on perf regression beyond noise band")
			return func(c *Ctx, pos xss) int {
				usage := func(msg string) int { return c.Refuse("usage", msg) }
				switch {
				case len(pos) > 0:
					return usage("bench takes flags only (see: xbx bench --help)")
				case *samples < 1 || *frames < 1 || *ramCap <= 0:
					return usage("--samples and --frames must be >= 1, --ram-cap-mb > 0")
				case (*baseXBE == "") != (*headXBE == ""):
					return usage("give both --base and --head for A/B mode, or neither")
				}
				wantW, wantH, err := parseExpectRes(*expectRes)
				if err != nil && !*allowRes {
					return usage(err.Error())
				}
				funcs, err := hitCoverList(*coverFuncs, *coverFile)
				if err != nil {
					return c.RefuseErr("bad-file", err)
				}
				if len(funcs) > 0 && *headXBE == "" {
					return usage("--cover-funcs/--cover-file need A/B mode: only an uploaded --head can be armed")
				}
				if *covDiff != "" && *covElf == "" {
					return usage("--cov-branch-diff needs --cov-branch-elf (the dev occ.elf that maps PCs to lines)")
				}
				var covChanged map[string]bool
				if *covDiff != "" {
					b, err := os.ReadFile(*covDiff)
					if err != nil {
						return c.RefuseErr("bad-file", err)
					}
					covChanged = parseCovDiff(string(b))
				}
				*headSHA = benchSHA(*headSHA)
				if *saveReceipt && *headSHA == "" {
					return usage("--save-receipt requires a head_sha (give --head-sha)")
				}
				rows, err := loadScenes()
				if err != nil {
					return c.FailErr(err)
				}
				var targets []benchTarget
				for _, raw := range xsplit(*scenesFlag, ",") {
					name := strings.TrimSpace(raw)
					if name == "" {
						continue
					}
					lvl, d, code, msg := resolveScene(rows, name, "", "")
					if code != "" {
						return c.Refuse(code, msg)
					}
					targets = append(targets, benchTarget{name, lvl, d})
				}
				if len(targets) == 0 {
					return usage("give at least one scene in --scenes")
				}
				pm, err := loadPads()
				if err != nil {
					return c.FailErr(err)
				}
				rems := [2]string{devRoot + "/xbx/bench_base.xbe", devRoot + "/xbx/bench_head.xbe"}
				srcs := [2]string{*baseXBE, *headXBE}
				ab := *baseXBE != ""
				var (
					putFiles []PutFile
					ftags    [2]string
					arm      *hitArm
				)
				if ab {
					for i, src := range srcs {
						ftag := xbeTag(src)
						if ftag == "" {
							return c.Refuse("bad-file", src+": want a .xbe file")
						}
						if has, known := buildHasLink(ftag); !has {
							return c.Refuse("no-link", noLinkMsg(ftag, known))
						}
						ftags[i] = ftag
						local := src
						if i == 1 && len(funcs) > 0 {
							// The .nm that h7 build writes beside the .xbe names the armed sites.
							if arm, err = armHits(local, strings.TrimSuffix(local, ".xbe")+".nm", funcs); err != nil {
								return c.RefuseErr("bad-file", err)
							}
							defer os.RemoveAll(xpdir(arm.Path))
							local = arm.Path
						}
						fl, err := localFiles(local, rems[i], false)
						if err != nil {
							return c.RefuseErr("bad-file", err)
						}
						putFiles = append(putFiles, fl...)
					}
				}
				return c.withSession(func(s *Session) int {
					if ab {
						if _, _, rc := c.putWithRoom(s, putFiles, true); rc != ExitOK {
							return rc
						}
						for i, f := range srcs {
							keepDeploySyms(xpdir(f), ftags[i]) // the originals' dir: the armed copy has no symbols beside it
						}
					}
					// #1099 slice 2a branch coverage: union of dv_cov_tbl PCs over
					// head passes (each relaunch reloads the table), overflow is
					// the worst single pass.
					covPCs := map[uint32]bool{}
					var covOverflow uint32
					peekCov := func() error {
						if *covElf == "" {
							return nil
						}
						t, err := s.Symbols()
						if err != nil {
							return err
						}
						addr, err := tableLookup(t)("dv_cov_tbl")
						if err != nil {
							return xef("dv_cov_tbl missing: running build is not a --cov-branch dev build (%v)", err)
						}
						msg := xsp("dv_cov_tbl peek failed at %#x", addr)
						hdr, err := s.X.peekMust(addr, 8, s.Soon(), msg)
						if err != nil {
							return err
						}
						n := le32(hdr, 0)
						if n > covN {
							return xef("dv_cov_tbl n=%d exceeds DV_COV_N=%d (running build not the coverage build?)", n, covN)
						}
						tbl, err := s.X.peekMust(addr, 8+4*int(n), s.Soon(), msg)
						if err != nil {
							return err
						}
						pcs, overflow, err := parseCovTable(tbl)
						if err != nil {
							return err
						}
						for _, pc := range pcs {
							covPCs[pc] = true
						}
						covOverflow = max(covOverflow, overflow)
						return nil
					}
					runPass := func(acc []sceneAcc, envOut **BenchEnv) error {
						infos, err := s.X.Streams(s.Soon())
						if err != nil {
							return err
						}
						fr, ok := findStream(infos, "frame")
						if !ok {
							return xef("no frame stream on console (has: %s)", streamNames(infos))
						}
						t, err := s.Symbols()
						if err != nil {
							return err
						}
						var ramAddrs [5]uint32
						for i, name := range xsplit("dv_avail_tot,dv_avail_min,dv_avail_now,dv_mem,dv_img", ",") {
							if ramAddrs[i], err = tableLookup(t)(name); err != nil {
								return err
							}
						}
						if envOut != nil && *envOut == nil {
							*envOut = s.readBenchEnv(tableLookup(t))
						}
						for i, tg := range targets {
							fms, cms, peakMB, err := s.benchScene(pm, c.Ticket, infos, fr, tg, *frames, ramAddrs)
							if err != nil {
								return err
							}
							a := &acc[i]
							a.frames, a.cpu, a.peakMB = append(a.frames, fms...), append(a.cpu, cms...), max(a.peakMB, peakMB)
							slices.Sort(fms)
							a.meds = append(a.meds, pct(fms, 50))
							if len(cms) > 0 {
								slices.Sort(cms)
								a.cpuMeds = append(a.cpuMeds, pct(cms, 50))
							}
						}
						return nil
					}
					var cover, baseTag, headTag string
					ran := map[string]bool{}
					emit := func(detail string, base *BenchBuild, head BenchBuild, extra M, cmpBase *BenchBuild, baseErr error) int {
						c.Detail = detail
						gateOK, gateNote := true, ""
						if !*allowRes {
							if err := checkBenchRes(head.Env, wantW, wantH); err != nil {
								gateOK, extra["res_error"], gateNote = false, err.Error(), gateNote+err.Error()+"\n"
							}
						}
						if baseErr != nil {
							gateOK, extra["baseline_error"], gateNote = false, baseErr.Error(), gateNote+baseErr.Error()+"\n"
						} else if cmpBase != nil {
							okCmp, noteCmp := applyBenchCompare(cmpBase, &head, extra, *noPerfFail)
							gateOK, gateNote = gateOK && okCmp, gateNote+noteCmp
						}
						ok := head.RAMOK && gateOK
						m := M{"ok": ok, "ram_cap_mb": *ramCap, "samples": *samples, "frames": *frames, "ram_ok": head.RAMOK}
						if *headSHA != "" {
							m["head_sha"] = *headSHA
						}
						maps.Copy(m, extra)
						note, rerr := "", error(nil)
						if *saveReceipt {
							var p string
							if p, rerr = saveBenchReceipt(*headSHA, m); rerr == nil {
								m["receipt_path"], note = p, "receipt saved: "+p+"\n"
							}
						}
						c.Emit(m, formatBench(base, head, *samples, *frames, *ramCap)+gateNote+cover+note)
						if rerr != nil {
							c.Errorf("receipt: %v", rerr)
						}
						if !ok || rerr != nil {
							return ExitFailed
						}
						return ExitOK
					}
					// addCov folds the branch-coverage receipt fields into extra
					// (no-op without --cov-branch-elf).
					addCov := func(extra M) error {
						if *covElf == "" {
							return nil
						}
						pcs := slices.Sorted(maps.Keys(covPCs))
						hitLines, err := covAddr2line(*covElf, pcs)
						if err != nil {
							return err
						}
						hit, missed := covBlocks(covChanged, hitLines)
						extra["hit_blocks"], extra["missed_blocks"] = hit, missed
						extra["cov_overflow"], extra["cov_table_hits"] = covOverflow, len(pcs)
						cover += xsp("branch coverage: %d hit blocks, %d missed, overflow %d, %d table hits\n", len(hit), len(missed), covOverflow, len(pcs))
						if len(missed) > 0 {
							cover += "missed_blocks: " + strings.Join(missed, ",") + "\n"
						}
						return nil
					}
					headAcc := make([]sceneAcc, len(targets))
					var baseEnv, headEnv *BenchEnv
					if !ab {
						for range *samples {
							if err := runPass(headAcc, &headEnv); err != nil {
								return c.Fatal(s, err)
							}
							if err := peekCov(); err != nil {
								return c.Fatal(s, err)
							}
						}
						r := summarizeBench(s.Hello.Tag, targets, headAcc, *ramCap)
						r.Env = headEnv
						extra := M{
							"mode": "single", "build_tag": r.Tag, "median_ms": r.MedianMS, "p95_ms": r.P95MS,
							"noise_ms": r.NoiseMS, "peak_ram_mb": r.PeakRAMMB, "scenes": r.Scenes,
						}
						if headEnv != nil {
							extra["env"] = headEnv
						}
						if r.CPUMedianMS > 0 {
							extra["cpu_ms"], extra["cpu_p95_ms"], extra["cpu_noise_ms"] = r.CPUMedianMS, r.CPUP95MS, r.CPUNoiseMS
						}
						if err := addCov(extra); err != nil {
							return c.Fatal(s, err)
						}
						br, bpath, berr := loadBaselineReceipt(*baselineReceipt)
						if berr == nil && br != nil {
							extra["baseline_receipt"] = bpath
						}
						return emit(xsp("med=%.2fms cpu=%.2fms p95=%.2fms ram=%.1fMB", r.MedianMS, r.CPUMedianMS, r.P95MS, r.PeakRAMMB), nil, r, extra, br, berr)
					}
					baseAcc := make([]sceneAcc, len(targets))
					accs := [2][]sceneAcc{baseAcc, headAcc}
					tags := [2]*string{&baseTag, &headTag}
					for i := range *samples {
						for j := range rems {
							k := j ^ i&1 // ABBA: odd passes run head first to cancel linear drift
							r, err := s.Relaunch(rems[k], "", 0, 0)
							// Relaunch returns at the first hello, before the main menu widget
							// spawns (#963): wait for it before the first scene load.
							if err == nil {
								err = s.waitMenuUp()
							}
							if err == nil {
								if ftags[k] != "" && r.Hello.Tag != "" {
									keepDeploySyms("", ftags[k], r.Hello.Tag)
								}
								*tags[k] = r.Hello.Tag
								err = runPass(accs[k], [2]**BenchEnv{&baseEnv, &headEnv}[k])
							}
							if err == nil && arm != nil && k == 1 {
								// Read dv_hit back after a head pass: armed names that ran join
								// ran (the union over passes: every relaunch reloads the armed file).
								if tbl, e := s.X.peekMust(arm.TableVA, 4+len(arm.VAs)*hitEnt, s.Soon(), xsp("dv_hit peek failed at %#x", arm.TableVA)); e != nil {
									err = e
								} else {
									err = arm.mark(tbl, ran)
								}
							}
							if err == nil && k == 1 {
								err = peekCov()
							}
							if err != nil {
								return c.Fatal(s, err)
							}
						}
					}
					baseRes := summarizeBench(baseTag, targets, baseAcc, *ramCap)
					headRes := summarizeBench(headTag, targets, headAcc, *ramCap)
					baseRes.Env, headRes.Env = baseEnv, headEnv
					dMS := headRes.MedianMS - baseRes.MedianMS
					extra := M{"mode": "ab", "base": baseRes, "head": headRes, "delta_ms": dMS, "delta_ram_mb": headRes.PeakRAMMB - baseRes.PeakRAMMB}
					if baseRes.CPUMedianMS > 0 && headRes.CPUMedianMS > 0 {
						extra["delta_cpu_ms"] = headRes.CPUMedianMS - baseRes.CPUMedianMS
					}
					if arm != nil {
						hit, missed := arm.split(ran)
						extra["hit_funcs"] = hit
						cover = xsp("coverage: %d hit, %d missed, %d unarmed\n", len(hit), len(missed), len(arm.Unarmed))
						addList := func(k string, l xss) {
							if len(l) > 0 {
								extra[k] = l
								cover += k + ": " + strings.Join(l, ",") + "\n"
							}
						}
						addList("missed_funcs", missed)
						addList("unarmed_funcs", arm.Unarmed)
					}
					if err := addCov(extra); err != nil {
						return c.Fatal(s, err)
					}
					return emit(xsp("delta=%+.2fms cpu_delta=%+.2fms ram=%.1fMB", dMS, headRes.CPUMedianMS-baseRes.CPUMedianMS, headRes.PeakRAMMB), &baseRes, headRes, extra, &baseRes, nil)
				})
			}
		},
	})
}

func (s *Session) benchScene(pm PadMap, ticket string, infos []StreamInfo, fr StreamInfo, tg benchTarget, wantFrames int, ramAddrs [5]uint32) (us, cpu []float64, mb float64, err error) {
	// Reset dv_avail_min before loading so peak RAM captures both load and steady-state.
	err = s.X.poke1(ramAddrs[1], xbs("\xff\xff\xff\xff"), "dv_avail_min reset", s.Soon())
	if err == nil {
		_, err = s.EnsureMenu(pm, ticket)
	}
	if err == nil {
		_, err = s.SceneLoad(tg.name, mapPathOf(tg.level), tg.diff)
	}
	// God mode before sampling: combat scenes must not die and revert to a checkpoint
	// mid-sample, and a map load may have reset the cheat bytes. A failed write fails
	// the scene rather than sampling without it.
	if err == nil {
		err = s.godOn()
	}
	if err != nil {
		return
	}
	poll, maxb, err := s.telemCfg()
	if err != nil {
		return
	}
	_, stopCap, cleanCap, err := s.beginCapture(infos, true)
	if err != nil {
		return
	}
	defer cleanCap()
	cur, err := s.ringCursor(fr, true)
	if err != nil {
		return
	}
	var recs []xbs
	end := xnow().Add(max(s.Timeout, xdur(wantFrames)*100*xms))
	for len(recs) < wantFrames && xnow().Before(end) {
		rp, err := s.X.PullRing(fr, cur, maxb, s.Soon())
		if err != nil {
			return nil, nil, 0, err
		}
		cur = rp.Next
		recs = append(recs, rp.Recs...)
		if len(recs) < wantFrames {
			xslp(poll)
		}
	}
	if err = stopCap(); err != nil {
		return
	}
	us = column(fr, recs, "frame_us")
	if len(us) == 0 {
		return nil, nil, 0, xef("scene %s: collected 0 frame_us records", tg.name)
	}
	// cpu_us rides the same frame records (src/dev/telem.c tl_frame); absent/misaligned
	// on an older build means no cpu_ms is reported, never a fabricated zero median.
	if cpu = column(fr, recs, "cpu_us"); len(cpu) != len(us) {
		cpu = nil
	}
	for _, s := range []*[]float64{&us, &cpu} {
		if len(*s) > wantFrames {
			*s = (*s)[len(*s)-wantFrames:] // keep the latest frames: skip streaming warm-up
		}
		for i := range *s {
			(*s)[i] /= 1000
		}
	}
	v, bad, err := s.X.peekU32s(ramAddrs[:], s.Soon())
	if err != nil {
		return
	}
	if bad >= 0 {
		return nil, nil, 0, xef("peak RAM peek failed at %#x", ramAddrs[bad])
	}
	mb, err = calcReleasePeakRAMMB(v[0], v[1], v[2], v[3], v[4])
	return us, cpu, mb, err
}

// calcReleasePeakRAMMB computes Release peak RAM in MiB: total - avail_min*4K - (dv_mem + dv_img).
func calcReleasePeakRAMMB(tot, availMin, availNow, dvMem, dvImg uint32) (float64, error) {
	avail := availMin
	if avail == 0xFFFFFFFF {
		avail = availNow
	}
	used, dev := int64(tot-avail)*4096, int64(dvMem)+int64(dvImg)
	if tot == 0 || avail > tot || used <= dev {
		return 0, xef("impossible RAM reading: dv_avail_tot=%d avail=%d dv_mem+dv_img=%d", tot, avail, dev)
	}
	return float64(used-dev) / (1 << 20), nil
}

func summarizeBench(tag string, targets []benchTarget, acc []sceneAcc, ramCap float64) BenchBuild {
	out := BenchBuild{Tag: tag, Scenes: make([]BenchScene, len(targets))}
	var allMeds, cpuMeds []float64
	stat := func(v, m []float64) (p50, p95, n float64) {
		if len(v) == 0 {
			return
		}
		slices.Sort(v)
		if len(m) > 1 {
			n = slices.Max(m) - slices.Min(m)
		}
		return pct(v, 50), pct(v, 95), n
	}
	for i, tg := range targets {
		a := acc[i]
		sc := BenchScene{Scene: tg.name, Level: tg.level, Frames: len(a.frames)}
		sc.MedianMS, sc.P95MS, sc.NoiseMS = stat(a.frames, a.meds)
		sc.CPUMedianMS, sc.CPUP95MS, sc.CPUNoiseMS = stat(a.cpu, a.cpuMeds)
		sc.PeakRAMMB = a.peakMB
		out.Scenes[i] = sc
		allMeds = append(allMeds, sc.MedianMS)
		if sc.CPUMedianMS > 0 {
			cpuMeds = append(cpuMeds, sc.CPUMedianMS)
		}
		out.P95MS, out.CPUP95MS, out.NoiseMS, out.CPUNoiseMS, out.PeakRAMMB = max(out.P95MS, sc.P95MS), max(out.CPUP95MS, sc.CPUP95MS), max(out.NoiseMS, sc.NoiseMS), max(out.CPUNoiseMS, sc.CPUNoiseMS), max(out.PeakRAMMB, sc.PeakRAMMB)
	}
	out.MedianMS, _, _ = stat(allMeds, nil)
	out.CPUMedianMS, _, _ = stat(cpuMeds, nil)
	out.RAMOK = out.PeakRAMMB <= ramCap
	return out
}

// benchGitSHA is git's short HEAD, or "" outside a checkout (tests stub it).
var benchGitSHA = func() string {
	if b, err := exec.Command("git", "rev-parse", "--short", "HEAD").Output(); err == nil {
		return strings.TrimSpace(string(b))
	}
	return ""
}

// benchSHA is the explicit --head-sha, else the auto-detected one.
func benchSHA(flag string) string {
	if flag != "" {
		return flag
	}
	return benchGitSHA()
}

// saveBenchReceipt atomically writes m as indented JSON to receipts/<sha>.json under
// $H7_STATE, else %LOCALAPPDATA%/h7/state, and returns the path.
func saveBenchReceipt(sha string, m M) (string, error) {
	if sha == "" || sha == "." || sha == ".." || strings.ContainsAny(sha, "/\\:\x00 \t\r\n\v\f") {
		return "", xef("head_sha %q is not a file name", sha)
	}
	dir, la := xenv("H7_STATE"), xenv("LOCALAPPDATA")
	switch {
	case dir != "":
		dir = pjoin(dir, "receipts")
	case la != "":
		dir = pjoin(la, "h7", "state", "receipts")
	default:
		return "", xef("no $H7_STATE or %%LOCALAPPDATA%% to save the receipt under")
	}
	b, err := json.MarshalIndent(m, "", "  ")
	if err == nil {
		err = os.MkdirAll(dir, 0o755)
	}
	if err != nil {
		return "", err
	}
	f, err := os.CreateTemp(dir, ".receipt-*.tmp")
	if err != nil {
		return "", err
	}
	defer os.Remove(f.Name())
	f.Chmod(0o644)
	_, err = f.Write(append(b, '\n'))
	if err = errors.Join(err, f.Close()); err != nil {
		return "", err
	}
	p := pjoin(dir, sha+".json")
	return p, os.Rename(f.Name(), p)
}

func formatBench(base *BenchBuild, head BenchBuild, samples, frames int, capMB float64) string {
	var b strings.Builder
	verdict := xsp("RAM %s %.1f MB)", map[bool]string{true: "OK (<=", false: "EXCEEDED (>"}[head.RAMOK], capMB)
	if base == nil {
		xfp(&b, "bench single (tag=%s, %d samples x %d frames, RAM cap %.1f MB):\nscene                  frames median_ms  p95_ms   cpu_ms cpu_p95_ms noise_ms peak_ram_mb\n",
			head.Tag, samples, frames, capMB)
	} else {
		xfp(&b, "bench A/B (base=%s head=%s, %d samples x %d frames, RAM cap %.1f MB):\nscene                   base_ms  head_ms delta_ms   cpu_ms delta_cpu_ms noise_ms head_ram_mb\n",
			base.Tag, head.Tag, samples, frames, capMB)
	}
	row := func(name string, n int, bm, hm benchMetrics, tail string) {
		if base == nil {
			xfp(&b, "%-22s %6d %9.2f %7.2f %8.2f %10.2f %8.2f %11.2f%s\n", name, n, hm.MedianMS, hm.P95MS, hm.CPUMedianMS, hm.CPUP95MS, hm.NoiseMS, hm.PeakRAMMB, tail)
		} else {
			xfp(&b, "%-22s %8.2f %8.2f %+8.2f %8.2f %+10.2f %8.2f %11.2f%s\n",
				name, bm.MedianMS, hm.MedianMS, hm.MedianMS-bm.MedianMS, hm.CPUMedianMS, hm.CPUMedianMS-bm.CPUMedianMS, max(bm.NoiseMS, hm.NoiseMS), hm.PeakRAMMB, tail)
		}
	}
	tot := 0
	for i, hs := range head.Scenes {
		tot += hs.Frames
		bm := hs.benchMetrics
		if base != nil {
			bm = base.Scenes[i].benchMetrics
		}
		row(hs.Scene, hs.Frames, bm, hs.benchMetrics, "")
	}
	bm := head.benchMetrics
	if base != nil {
		bm = base.benchMetrics
	}
	row("TOTAL", tot, bm, head.benchMetrics, "  "+verdict)
	return b.String()
}

// #964 slice 2: arm one-shot entry probes (src/dev/hit.c) in a copy of a dev .xbe, and read
// dv_hit back after the run. The layout below is pinned by the _Static_asserts in hit.c.

const (
	hitN      = 160 // DV_HIT_N
	hitEnt    = 12  // sizeof(struct dv_hit_ent): va u32, o4 u32, o1 u8, hit u8, pad u16
	hitTblLen = 4 + hitN*hitEnt
)

// hitArm is what arming produced: the armed copy and the table it holds, in slot order.
type hitArm struct {
	Path           string   // armed copy (same base name as the input, in a temp dir)
	TableVA        uint32   // dv_hit
	VAs            []uint32 // dv_hit.e[i].va
	Names, Unarmed xss      // requested name behind each slot; requested but not armed (unknown, too short, outside .cave, or over DV_HIT_N)
}

// hitCoverList reads --cover-funcs (a,b,c) and --cover-file: a JSON list, a JSON object with
// "changed_funcs", or plain text with one name per line ('#' starts a comment).
func hitCoverList(funcs, file string) (xss, error) {
	var l, res xss
	if file != "" {
		b, err := os.ReadFile(file)
		if err != nil {
			return nil, err
		}
		var o struct {
			ChangedFuncs xss `json:"changed_funcs"`
		}
		switch {
		case json.Unmarshal(b, &l) == nil:
		case json.Unmarshal(b, &o) == nil:
			l = o.ChangedFuncs
		default:
			for _, ln := range xsplit(string(b), "\n") {
				l = append(l, strings.SplitN(ln, "#", 2)[0])
			}
		}
	}
	for _, n := range append(xsplit(funcs, ","), l...) {
		if n = strings.TrimSpace(n); n != "" && !slices.Contains(res, n) {
			res = append(res, n)
		}
	}
	return res, nil
}

// hitStrip drops GCC clone suffixes: foo.constprop.0, foo.isra.1, foo.part.2 all match foo.
func hitStrip(sym string) string {
	for _, s := range xsplit(".constprop.,.isra.,.part.", ",") {
		sym, _, _ = xcut(sym, s)
	}
	return sym
}

// hitDigest is the XBE section digest: SHA-1 over the raw size (u32 LE), then the raw bytes.
func hitDigest(raw xbs) [20]byte {
	return sha1.Sum(append(appendU32(nil, uint32(len(raw))), raw...))
}

// armHits writes an armed copy of xbe: each function in funcs starts with `call dv_hit_stub`
// (E8 rel32) and dv_hit holds its va and original 5 bytes. The input file is never written.
// If the .cave header holds the valid digest of its section, the copy's digest is recomputed.
func armHits(xbe, nm string, funcs xss) (*hitArm, error) {
	img, err := os.ReadFile(xbe)
	if err != nil {
		return nil, err
	}
	symsList, err := readNM(nm)
	if err != nil {
		return nil, err
	}
	if len(img) < 0x124 || string(img[:4]) != "XBEH" {
		return nil, xef("%s: not an XBE image", xbe)
	}
	secs := parseXBESections(img)
	ci := slices.IndexFunc(secs, func(sec XSection) bool { return sec.Name == ".cave" })
	if ci < 0 {
		return nil, xef("%s: no .cave section", xbe)
	}
	cave := secs[ci]
	h, cva, raw, rs := cave.hdrOff, cave.VA, cave.Raw, cave.RawSize
	if uint64(raw)+uint64(rs) > uint64(len(img)) {
		return nil, xef("%s: .cave runs past the end of the file", xbe)
	}
	sec := img[raw : raw+rs]
	off := func(va, n uint32) (uint32, bool) { // offset in sec of [va, va+n), if all of it is in the file
		return va - cva, va >= cva && uint64(va-cva)+uint64(n) <= uint64(rs)
	}
	var tva, stub uint32
	var addrs []uint32
	byName := map[string][]uint32{}
	for _, s := range symsList {
		switch s.Name {
		case "dv_hit":
			tva = s.Addr
		case "dv_hit_stub":
			stub = s.Addr
		}
		addrs = append(addrs, s.Addr)
		// The probe itself cannot be probed: dv_hit* names are never armed.
		if b := hitStrip(s.Name); isCodeSym(s) && !strings.HasPrefix(b, "dv_hit") && slices.Contains(funcs, b) {
			byName[b] = append(byName[b], s.Addr)
		}
	}
	to, ok := off(tva, hitTblLen)
	_, stubOK := off(stub, 1)
	if tva == 0 || stub == 0 || !ok || !stubOK {
		return nil, xef("%s: dv_hit/dv_hit_stub missing or outside the file's .cave bytes (dev build?)", xbe)
	}
	d0 := hitDigest(sec)
	digOK := h+0x38 <= len(img) && bytes.Equal(img[h+0x24:h+0x38], d0[:])
	slices.Sort(addrs)

	a := &hitArm{TableVA: tva}
	for i, f := range funcs {
		if slices.Contains(funcs[:i], f) {
			continue
		}
		vas := byName[f]
		slices.Sort(vas)
		armed := false
		for _, va := range vas {
			o, in := off(va, 5)
			next, _ := slices.BinarySearch(addrs, va+1) // first symbol past va: arming needs 5 bytes of room
			if slices.Contains(a.VAs, va) || !in || (next < len(addrs) && addrs[next]-va < 5) || len(a.VAs) == hitN {
				continue
			}
			e := sec[to+4+uint32(len(a.VAs))*hitEnt:]
			le.PutUint32(e, va)
			copy(e[4:8], sec[o:o+4])
			e[8], e[9] = sec[o+4], 0
			sec[o] = 0xE8
			le.PutUint32(sec[o+1:], stub-(va+5))
			armed = true
			a.VAs, a.Names = append(a.VAs, va), append(a.Names, f)
		}
		if !armed {
			a.Unarmed = append(a.Unarmed, f)
		}
	}
	le.PutUint32(sec[to:], uint32(len(a.VAs)))
	if digOK {
		d := hitDigest(sec)
		copy(img[h+0x24:], d[:])
	}
	dir, err := os.MkdirTemp("", "xbx-hit-")
	if err != nil {
		return nil, err
	}
	a.Path = pjoin(dir, filepath.Base(xbe))
	if err := os.WriteFile(a.Path, img, 0o644); err != nil {
		os.RemoveAll(dir)
		return nil, err
	}
	return a, nil
}

// mark records, from a dv_hit read-back (at least 4+n*12 bytes), which armed names ran.
// A name armed at several VAs (clones) counts as run if any of them ran.
func (a *hitArm) mark(tbl xbs, ran map[string]bool) error {
	if n := len(a.VAs); len(tbl) < 4+n*hitEnt || le.Uint32(tbl) != uint32(n) {
		return xef("dv_hit does not hold the armed table (running build not the armed copy?)")
	}
	for i, va := range a.VAs {
		e := tbl[4+i*hitEnt:]
		if le.Uint32(e) != va {
			return xef("dv_hit.e[%d].va = %#x, armed %#x", i, le.Uint32(e), va)
		}
		if e[9] != 0 {
			ran[a.Names[i]] = true
		}
	}
	return nil
}

// split lists the armed names that ran and those that did not, in arming order.
func (a *hitArm) split(ran map[string]bool) (hit, missed xss) {
	hit = xss{}
	for _, n := range slices.Compact(slices.Clone(a.Names)) {
		if ran[n] {
			hit = append(hit, n)
		} else {
			missed = append(missed, n)
		}
	}
	return hit, missed
}

// #1099 slice 2a: dev-only branch coverage read-back (src/dev/cov_pc.c).
// dv_cov_tbl layout is pinned by the _Static_asserts in cov_pc.c.
const covN = 4096 // DV_COV_N

// parseCovTable decodes a dv_cov_tbl read-back: n, overflow, then n PCs.
func parseCovTable(tbl xbs) (pcs []uint32, overflow uint32, err error) {
	if len(tbl) < 8 {
		return nil, 0, xef("dv_cov_tbl read-back is %d bytes, want at least 8", len(tbl))
	}
	n, overflow := le.Uint32(tbl), le.Uint32(tbl[4:])
	if n > covN {
		return nil, 0, xef("dv_cov_tbl n=%d exceeds DV_COV_N=%d", n, covN)
	}
	if len(tbl) < 8+4*int(n) {
		return nil, 0, xef("dv_cov_tbl read-back is %d bytes, want %d for n=%d", len(tbl), 8+4*n, n)
	}
	for i := range n {
		pcs = append(pcs, le.Uint32(tbl[8+4*i:]))
	}
	return pcs, overflow, nil
}

var covHunkRe = regexp.MustCompile(`^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@`)

// parseCovDiff returns the added, executable-looking lines of a git diff -U0
// as "path:line" keys. Blank, comment, preprocessor and brace-only lines are
// dropped: no basic block maps to them, so counting them would manufacture
// missed_blocks. A changed line inside a macro or a multi-line expression
// can still be a false miss; cover-waive is the escape hatch, as for funcs.
func parseCovDiff(diff string) map[string]bool {
	changed := map[string]bool{}
	path, line := "", 0
	for _, l := range xsplit(strings.ReplaceAll(diff, "\r\n", "\n"), "\n") {
		switch {
		case strings.HasPrefix(l, "+++ "):
			path = strings.TrimSpace(strings.TrimPrefix(l, "+++ "))
			path = strings.TrimPrefix(path, "b/")
			if path == "/dev/null" {
				path = ""
			}
		case strings.HasPrefix(l, "@@ "):
			if m := covHunkRe.FindStringSubmatch(l); m != nil {
				line, _ = strconv.Atoi(m[1])
			}
		case path == "" || line == 0:
		case strings.HasPrefix(l, "+"):
			if covExecutableLine(l[1:]) {
				changed[xsp("%s:%d", path, line)] = true
			}
			line++
		case strings.HasPrefix(l, "-"), strings.HasPrefix(l, "\\"):
		default: // context line
			line++
		}
	}
	return changed
}

// covExecutableLine reports whether a source line can own a basic block.
func covExecutableLine(s string) bool {
	t := strings.TrimSpace(s)
	for {
		u := strings.TrimSpace(strings.TrimSuffix(strings.TrimSuffix(t, "{"), "}"))
		u = strings.TrimSpace(strings.TrimSuffix(u, ";"))
		if u == t {
			break
		}
		t = u
	}
	switch {
	case t == "", t == "else", t == "do":
		return false
	case strings.HasPrefix(t, "//"), strings.HasPrefix(t, "/*"), strings.HasPrefix(t, "*"), strings.HasPrefix(t, "#"):
		return false
	}
	return true
}

// normalizeCovPath makes an addr2line path repo-relative so it can meet the
// diff's paths: the build compiles root+"/src/..." (root may be absolute or
// Windows), the diff says "src/...".
func normalizeCovPath(p string) string {
	p = strings.ReplaceAll(p, "\\", "/")
	for _, root := range []string{"src/", "tools/", "oxos/", "loader/", "re/"} {
		if i := strings.LastIndex(p, "/"+root); i >= 0 {
			return p[i+1:]
		}
	}
	return strings.TrimPrefix(p, "./")
}

var covLineRe = regexp.MustCompile(`^(.+):(\d+)(?: \(discriminator \d+\))?$`)

// parseAddr2line returns the "path:line" set from `addr2line -a -f -i`
// output: an address line, then function / file:line pairs (extra pairs for
// inlined frames, which is how a changed line in an inlined helper counts).
func parseAddr2line(out string) map[string]bool {
	lines := map[string]bool{}
	for _, l := range xsplit(strings.ReplaceAll(out, "\r\n", "\n"), "\n") {
		l = strings.TrimSpace(l)
		m := covLineRe.FindStringSubmatch(l)
		if m == nil || m[1] == "??" {
			continue
		}
		lines[xsp("%s:%s", normalizeCovPath(m[1]), m[2])] = true
	}
	return lines
}

// covAddr2line resolves hit PCs to source lines against the dev occ.elf.
// The mingw-prefixed name is tried second: the PM toolchain is Windows.
func covAddr2line(elf string, pcs []uint32) (map[string]bool, error) {
	if len(pcs) == 0 {
		return map[string]bool{}, nil
	}
	var in strings.Builder
	for _, pc := range pcs {
		xfp(&in, "%#x\n", pc)
	}
	var lastErr error
	for _, prog := range []string{"i686-w64-mingw32-addr2line", "addr2line"} {
		cmd := exec.Command(prog, "-a", "-f", "-i", "-e", elf)
		cmd.Stdin = strings.NewReader(in.String())
		out, err := cmd.Output()
		if err == nil {
			return parseAddr2line(string(out)), nil
		}
		lastErr = err
	}
	return nil, xef("addr2line -e %s failed: %v", elf, lastErr)
}

func isCodeSym(s Sym) bool {
	switch s.Src {
	case "nm":
		return strings.ContainsAny(s.Kind, "TtWw")
	case "map":
		return s.Kind == "label"
	case "names":
		return s.Kind == "func"
	}
	return false
}

type XSection struct {
	Name         string
	VA, Size     uint32
	Raw, RawSize uint32
	hdrOff       int
}

func parseXBESections(d xbs) []XSection {
	if len(d) < 0x124 || string(d[:4]) != "XBEH" {
		return nil
	}
	base := int64(le.Uint32(d[0x104:]))
	n := int64(le.Uint32(d[0x11C:]))
	tab := int64(le.Uint32(d[0x120:])) - base
	var out []XSection
	for i := int64(0); i < n; i++ {
		o := tab + 56*i
		if o < 0 || o+0x38 > int64(len(d)) {
			return out
		}
		no := int64(le.Uint32(d[o+20:])) - base
		if no < 0 || no >= int64(len(d)) {
			continue
		}
		end := no
		for end < int64(len(d)) && d[end] != 0 {
			end++
		}
		out = append(out, XSection{string(d[no:end]), le.Uint32(d[o+4:]), le.Uint32(d[o+8:]), le.Uint32(d[o+12:]), le.Uint32(d[o+16:]), int(o)})
	}
	return out
}

// covBlocks splits changed lines into hit and missed against the executed
// line set. With no diff (changed nil) every executed line is a hit block
// and nothing is missed. Both lists are non-nil and sorted.
func covBlocks(changed, hitLines map[string]bool) (hit, missed xss) {
	hit, missed = xss{}, xss{}
	if changed == nil {
		hit = slices.AppendSeq(hit, maps.Keys(hitLines))
	} else {
		for l := range changed {
			if hitLines[l] {
				hit = append(hit, l)
			} else {
				missed = append(missed, l)
			}
		}
	}
	slices.Sort(hit)
	slices.Sort(missed)
	return hit, missed
}

type benchEnvSlot struct {
	sym string
	n   int
	p   **uint32
}

func (e *BenchEnv) slots() []benchEnvSlot {
	return []benchEnvSlot{
		{"OCC_g_res_cur", 4, &e.ResCur}, {"g_res_W", 4, &e.ResW}, {"g_res_H", 4, &e.ResH},
		{"g_res_physW", 4, &e.PhysW}, {"g_res_physH", 4, &e.PhysH}, {"g_res_ms", 4, &e.MS},
		{"OCC_set_fps", 1, &e.FPS}, {"OCC_set_msaa_sp", 1, &e.AA},
		{"OCC_g_gov_en", 1, &e.GovEn}, {"OCC_set_pstats", 1, &e.PStats},
	}
}

func parseExpectRes(s string) (uint32, uint32, error) {
	ws, hs, ok := strings.Cut(strings.ToLower(strings.TrimSpace(s)), "x")
	if !ok {
		return 0, 0, xef("bad --expect-res %q: want WxH (e.g. 1280x720)", s)
	}
	wv, e1 := strconv.ParseUint(ws, 10, 32)
	hv, e2 := strconv.ParseUint(hs, 10, 32)
	if e1 != nil || e2 != nil || wv == 0 || hv == 0 {
		return 0, 0, xef("bad --expect-res %q: want positive WxH", s)
	}
	return uint32(wv), uint32(hv), nil
}

func (s *Session) readBenchEnv(lookup func(string) (uint32, error)) *BenchEnv {
	env, any := &BenchEnv{}, false
	for _, sl := range env.slots() {
		addr, err := lookup(sl.sym)
		if err != nil {
			continue
		}
		b, ok, err := s.X.peek1(addr, sl.n, s.Soon())
		if err != nil || !ok || len(b) < sl.n {
			continue
		}
		v := uint32(b[0])
		if sl.n == 4 {
			v = le.Uint32(b[:4])
		}
		*sl.p, any = &v, true
	}
	if !any {
		return nil
	}
	return env
}

func checkBenchRes(env *BenchEnv, wantW, wantH uint32) error {
	if env != nil && env.ResW != nil && env.ResH != nil && (*env.ResW != wantW || *env.ResH != wantH) {
		return xef("resolution mismatch: got %dx%d, expected %dx%d", *env.ResW, *env.ResH, wantW, wantH)
	}
	return nil
}

func diffBenchEnv(base, head *BenchEnv) []string {
	if base == nil || head == nil {
		return nil
	}
	var diffs []string
	bs, hs := base.slots(), head.slots()
	for i := range bs {
		if *bs[i].p != nil && *hs[i].p != nil && **bs[i].p != **hs[i].p {
			diffs = append(diffs, xsp("%s=%d vs %d", bs[i].sym, **bs[i].p, **hs[i].p))
		}
	}
	return diffs
}

func loadBaselineReceipt(path string) (*BenchBuild, string, error) {
	if path == "" {
		if st := os.Getenv("H7_STATE"); st != "" {
			if cand := filepath.Join(st, "receipts", "main.json"); func() bool { _, e := os.Stat(cand); return e == nil }() {
				path = cand
			}
		}
	}
	if path == "" {
		return nil, "", nil
	}
	b, err := os.ReadFile(path)
	if err != nil {
		return nil, path, xef("baseline receipt %s: %v", path, err)
	}
	var bb BenchBuild
	if err := json.Unmarshal(b, &bb); err != nil {
		return nil, path, xef("baseline receipt %s: %v", path, err)
	}
	if len(bb.Scenes) == 0 {
		var ab struct{ Head *BenchBuild `json:"head"` }
		if json.Unmarshal(b, &ab) == nil && ab.Head != nil && len(ab.Head.Scenes) > 0 {
			return ab.Head, path, nil
		}
	}
	return &bb, path, nil
}

func applyBenchCompare(base, head *BenchBuild, extra M, noPerfFail bool) (bool, string) {
	if base == nil || head == nil {
		return true, ""
	}
	if diffs := diffBenchEnv(base.Env, head.Env); len(diffs) > 0 {
		msg := "settings mismatch: " + strings.Join(diffs, ", ")
		extra["env_mismatch"], extra["env_error"] = diffs, msg
		return false, msg + "\n"
	}
	byName := make(map[string]BenchScene, len(base.Scenes))
	for _, sc := range base.Scenes {
		byName[sc.Scene] = sc
	}
	var deltas []BenchSceneDelta
	var regressed []string
	var bestWinMS float64
	for _, hs := range head.Scenes {
		bs, ok := byName[hs.Scene]
		if !ok {
			continue
		}
		dMed, noise := hs.MedianMS-bs.MedianMS, max(bs.NoiseMS, hs.NoiseMS)
		thresh := max(noise, benchPerfMinMS)
		d := BenchSceneDelta{Scene: hs.Scene, DeltaMedianMS: dMed, NoiseMS: noise, Regressed: dMed > thresh}
		if bs.CPUMedianMS > 0 && hs.CPUMedianMS > 0 {
			d.DeltaCPUMS = hs.CPUMedianMS - bs.CPUMedianMS
		}
		if d.Regressed {
			regressed = append(regressed, xsp("%s %+.2fms (>%.2fms)", hs.Scene, dMed, thresh))
		} else if -dMed >= benchPerfMinMS && -dMed > noise {
			bestWinMS = max(bestWinMS, -dMed)
		}
		deltas = append(deltas, d)
	}
	if len(deltas) > 0 {
		extra["scene_deltas"] = deltas
	}
	var note strings.Builder
	if bestWinMS >= benchPerfMinMS && len(regressed) == 0 {
		extra["perf_credit_ms"], extra["perf_credit_steps"] = bestWinMS, 1
		xfp(&note, "perf credit: %.2f ms (1 step)\n", bestWinMS)
	}
	if len(regressed) > 0 {
		extra["perf_regressions"] = regressed
		note.WriteString("perf regression: " + strings.Join(regressed, ", ") + "\n")
		return noPerfFail, note.String()
	}
	return true, note.String()
}
