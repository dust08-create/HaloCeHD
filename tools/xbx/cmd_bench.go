package main

import (
	"bytes"
	"crypto/sha1"
	"debug/elf"
	"encoding/json"
	"errors"
	"maps"
	"os"
	"slices"
	"strings"
)

// xbx bench: noise-proof console benchmark runner for #936.

const (
	defaultBenchScenes = "a10_owner1,b30_warthog,dropship_shadow,c40_battle"
	defaultExpectRes   = "1280x720"
	benchPerfMinMS     = 0.50
	benchQuietMinMS    = 0.20
	benchSysMinMS      = 0.15
	benchMotionProfile = "walk_strafe_pan_v1"
)

var benchMemPressSettle = 200 * xms

var (
	benchMotionPhases = xfields("fwd back strafe_l strafe_r pan_slow pan_fast")
	benchMotionSticks = [6][3]float64{{0, 1}, {0, -1}, {-1}, {1}, {0, 0, 0.35}, {0, 0, -1}} // LS.X, LS.Y, RS.X
)

func benchMotionPhaseNames() xss { return slices.Clone(benchMotionPhases) }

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
	SlowPM *uint32 `json:"g_slow_pm,omitempty"`
	TscUS  *uint32 `json:"g_tsc_per_us,omitempty"`
}

// BenchSceneDelta records per-scene deltas against a baseline build or receipt.
type BenchSceneDelta struct {
	Scene         string  `json:"scene"`
	DeltaMedianMS float64 `json:"delta_median_ms"`
	DeltaCPUMS    float64 `json:"delta_cpu_ms,omitempty"`
	DeltaGPUMS    float64 `json:"delta_gpu_ms,omitempty"`
	NoiseMS       float64 `json:"noise_ms"`
	CPUNoiseMS    float64 `json:"cpu_noise_ms,omitempty"`
	GPUNoiseMS    float64 `json:"gpu_noise_ms,omitempty"`
	Regressed     bool    `json:"regressed,omitempty"`
}

type benchMetrics struct {
	MedianMS    float64 `json:"median_ms"`
	P95MS       float64 `json:"p95_ms"`
	CPUMedianMS float64 `json:"cpu_ms,omitempty"`
	CPUP95MS    float64 `json:"cpu_p95_ms,omitempty"`
	CPUNoiseMS  float64 `json:"cpu_noise_ms,omitempty"`
	GPUMedianMS float64 `json:"gpu_ms,omitempty"`
	GPUP95MS    float64 `json:"gpu_p95_ms,omitempty"`
	GPUNoiseMS  float64 `json:"gpu_noise_ms,omitempty"`
	NoiseMS     float64 `json:"noise_ms"`
	PeakRAMMB   float64 `json:"peak_ram_mb"`
	FreeRAMMB   float64 `json:"free_ram_mb,omitempty"`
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
	frames, meds, cpu, cpuMeds, gpu, gpuMeds xfl
	peakMB, freeMB                           float64
}

func lookupAny(lkp func(string) (uint32, error), a, b string) (uint32, error) {
	if v, err := lkp(a); err == nil {
		return v, nil
	}
	return lkp(b)
}

func (s *Session) armGown(lkp func(string) (uint32, error), pfx string) (gcA, gfA uint32, err error) {
	defer func() {
		if err != nil {
			err = xef("%s: gown_chk=2 arm: %w", pfx, err)
		}
	}()
	defer catch(&err)
	gcA = try(lookupAny(lkp, "OCC_gown_chk", "gown_chk"))
	gfA = try(lookupAny(lkp, "OCC_gown_first", "gown_first"))
	tryOK(s.pokeU32(gfA+28, 0, pfx+" gown_first[7] reset"))
	tryOK(s.pokeU32(gcA, 2, pfx+" gown_chk=2"))
	return gcA, gfA, nil
}

func (s *Session) checkGown(gfA uint32, pfx string, total *uint32) error {
	b, ok, err := s.peek1(gfA, 32)
	if err != nil || !ok || len(b) != 32 {
		return xef("%s: peek gown_first failed: ok=%v len=%d err=%v", pfx, ok, len(b), err)
	}
	if tot := le32(b, 28); tot > 0 {
		*total += tot
		return xef("%s: gown_chk=2 violation: total=%d kind=%d region=%d method=%#x val=%#x",
			pfx, tot, le32(b, 0), le32(b, 4), le32(b, 8), le32(b, 12))
	}
	return nil
}

func (s *Session) runSmoke1080i(pm PadMap, ticket string, tg benchTarget, gownTotal *uint32) (err error) {
	defer func() {
		if err != nil && !xpre(err.Error(), "smoke-1080i:") {
			err = xef("smoke-1080i: %w", err)
		}
	}()
	defer catch(&err)
	lkp := tableLookup(try(s.Symbols()))
	rpA, phA := try(lkp("g_res_pending")), try(lkp("g_cur_physH"))
	gcA, gfA := try2(s.armGown(lkp, "smoke-1080i"))
	defer func() { _ = s.pokeU32(gcA, 0, "1080i gown_chk=0") }()
	prevRes := uint32(3)
	if rcA, e := lookupAny(lkp, "OCC_g_res_cur", "g_res_cur"); e == nil {
		if cur, ok, e2 := s.peekU32(rcA); e2 == nil && ok {
			prevRes = cur
		}
	}
	vblA, vblErr := lookupAny(lkp, "OCC_vbl_mid_neq", "vbl_mid_neq")
	if vblErr == nil {
		tryOK(s.pokeU32(vblA, 0, "1080i vbl_mid_neq reset"))
	}
	tryOK(s.pokeU32(rpA, 4, "res_pending=1080i"))
	defer func() {
		_ = s.pokeU32(rpA, prevRes, "res_pending=restore")
		xslp(600 * xms)
	}()
	xslp(900 * xms)
	if gotH, ok, perr := s.peekU32(phA); perr != nil || !ok || gotH != 1080 {
		bail("expected g_cur_physH=1080, got %d (ok=%v err=%v)", gotH, ok, perr)
	}
	try(s.EnsureMenu(pm, ticket))
	try(s.SceneLoad(tg.name, mapPathOf(tg.level), tg.diff))
	xslp(600 * xms)
	tryOK(s.checkGown(gfA, "smoke-1080i", gownTotal))
	if vblErr == nil {
		if neq, ok, perr := s.peekU32(vblA); perr != nil || !ok {
			bail("peek vbl_mid_neq failed: ok=%v err=%v", ok, perr)
		} else if neq > 0 {
			bail("vbl_mid_neq=%d (>0)", neq)
		}
	}
	return nil
}

func init() {
	regS("bench", "benchmark frame/CPU time and peak RAM on saved scenes", "xbx --ticket N bench [--scenes a,b] [--samples N] [--frames N] [--ram-cap-mb 118] [--base FILE --head FILE [--cover-funcs a,b | --cover-file F]]", `
Benchmarks frame/CPU/GPU time (ms) and Release peak/free RAM (MiB) on saved scenes; with --base/--head runs ABBA A/B.
Example: xbx --ticket 941 bench --scenes a30_sun,b30_battle --samples 3 --frames 60 --json
Exit codes: 0 passed; 1 RAM cap or perf failed; 2 refused; 3 console down; 4 CRASHED.`, func(fs xfs) xrun {
		scenesFlag := fs.String("scenes", defaultBenchScenes, "scenes")
		samples := fs.Int("samples", 3, "passes")
		frames := fs.Int("frames", 60, "frames")
		ramCap := fs.Float64("ram-cap-mb", 118, "RAM cap MiB")
		baseXBE := fs.String("base", "", "base .xbe")
		headXBE := fs.String("head", "", "head .xbe")
		headSHA := fs.String("head-sha", "", "head SHA")
		saveReceipt := fs.Bool("save-receipt", false, "save receipt")
		coverFuncs := fs.String("cover-funcs", "", "funcs to arm")
		coverFile := fs.String("cover-file", "", "funcs file")
		covElf := fs.String("cov-branch-elf", "", "occ.elf")
		covDiff := fs.String("cov-branch-diff", "", "diff for missed_blocks")
		expectRes := fs.String("expect-res", defaultExpectRes, "expected WxH")
		allowRes := fs.Bool("allow-res", false, "skip res check")
		stockCPU := fs.Bool("stock-cpu", true, "simulate 733 MHz CPU")
		motion := fs.Bool("motion", true, "scripted motion")
		baselineReceipt := fs.String("baseline-receipt", "", "baseline receipt")
		noPerfFail := fs.Bool("no-perf-fail", false, "ignore perf regression")
		memPressure := fs.Bool("mem-pressure", false, "force max memory pressure")
		gownChk := fs.Bool("gown-chk", true, "enable gown_chk=2 fail-closed")
		visualOracle := fs.Bool("visual-oracle", true, "A/B PNG diff + flicker burst")
		smoke1080i := fs.Bool("smoke-1080i", false, "1080i smoke pass")
		return func(c *Ctx, pos xss) int {
			badFile := func(err error) int { return c.RefuseErr("bad-file", err) }
			wantW, wantH, resErr := parseExpectRes(*expectRes)
			switch {
			case len(pos) > 0:
				return c.use("bench takes flags only (see: xbx bench --help)")
			case *samples < 1 || *frames < 1 || *ramCap <= 0:
				return c.use("--samples and --frames must be >= 1, --ram-cap-mb > 0")
			case *motion && *frames < len(benchMotionSticks):
				return c.use(xsp("--frames must be >= %d when --motion is enabled (or pass --motion=false)", len(benchMotionSticks)))
			case (*baseXBE == "") != (*headXBE == ""):
				return c.use("give both --base and --head for A/B mode, or neither")
			case *covDiff != "" && *covElf == "":
				return c.use("--cov-branch-diff needs --cov-branch-elf (the dev occ.elf that maps PCs to lines)")
			case resErr != nil && !*allowRes:
				return c.use(resErr.Error())
			}
			funcs, err := hitCoverList(*coverFuncs, *coverFile)
			if err != nil {
				return badFile(err)
			}
			if len(funcs) > 0 && *headXBE == "" {
				return c.use("--cover-funcs/--cover-file need A/B mode: only an uploaded --head can be armed")
			}
			var covChanged xmb
			if *covDiff != "" {
				b, err := xrf(*covDiff)
				if err == nil {
					covChanged = parseCovDiff(string(b))
				}
				if err == nil && len(covChanged) > 0 {
					var inst xmb
					if inst, err = covInstrLines(*covElf); err == nil {
						err = covFilterInstr(covChanged, inst, *covElf)
					}
				}
				if err != nil {
					return badFile(err)
				}
			}
			if *headSHA = benchSHA(*headSHA); *saveReceipt && *headSHA == "" {
				return c.use("--save-receipt requires a head_sha (give --head-sha)")
			}
			rows := must(loadScenes())
			var targets []benchTarget
			for _, raw := range xsplit(*scenesFlag, ",") {
				if name := xtrim(raw); name != "" {
					lvl, d, code, msg := resolveScene(rows, name, "", "")
					if code != "" {
						return c.Refuse(code, msg)
					}
					targets = append(targets, benchTarget{name, lvl, d})
				}
			}
			if len(targets) == 0 {
				return c.use("give at least one scene in --scenes")
			}
			pm := must(loadPads())
			rems, srcs, ab := [2]string{devRoot + "/xbx/bench_base.xbe", devRoot + "/xbx/bench_head.xbe"}, [2]string{*baseXBE, *headXBE}, *baseXBE != ""
			var putFiles []PutFile
			var ftags [2]string
			var arm *hitArm
			for i, src := range srcs {
				if !ab {
					break
				}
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
					if arm, err = armHits(local, xtsuf(local, ".xbe")+".nm", funcs); err != nil {
						return badFile(err)
					}
					defer os.RemoveAll(xpdir(arm.Path))
					local = arm.Path
				}
				fl, err := localFiles(local, rems[i], false)
				if err != nil {
					return badFile(err)
				}
				putFiles = append(putFiles, fl...)
			}
			return c.withSession(func(s *Session) int {
				if ab {
					if _, _, rc := c.putWithRoom(s, putFiles, true); rc != ExitOK {
						return rc
					}
					for i, f := range srcs {
						keepDeploySyms(xpdir(f), ftags[i])
					}
				}
				covPCs := map[uint32]bool{}
				var covOverflow, gownTotal uint32
				peekCov := func() {
					if *covElf == "" {
						return
					}
					addr, err := tableLookup(mustS(s.Symbols()))("dv_cov_tbl")
					if err != nil {
						mustSOK(xef("dv_cov_tbl missing: running build is not a --cov-branch dev build (%v)", err))
					}
					msg := xsp("dv_cov_tbl peek failed at %#x", addr)
					n := le32(mustS(s.X.peekMust(addr, 8, s.Soon(), msg)), 0)
					if n > covN {
						mustSOK(xef("dv_cov_tbl n=%d exceeds DV_COV_N=%d (running build not the coverage build?)", n, covN))
					}
					pcs, overflow, err := parseCovTable(mustS(s.X.peekMust(addr, 8+4*int(n), s.Soon(), msg)))
					mustSOK(err)
					for _, pc := range pcs {
						covPCs[pc] = true
					}
					covOverflow = max(covOverflow, overflow)
				}
				runPass := func(acc []sceneAcc, envOut **BenchEnv, checkGown bool) {
					infos := mustS(s.X.Streams(s.Soon()))
					fr, ok := findStream(infos, "frame")
					if !ok {
						mustSOK(xef("no frame stream on console (has: %s)", streamNames(infos)))
					}
					lookup := tableLookup(mustS(s.Symbols()))
					var addrs [6]uint32
					for i, name := range xsplit("dv_avail_tot,dv_avail_min,dv_avail_now,dv_mem,dv_img,telem_vp", ",") {
						addrs[i] = mustS(lookup(name))
					}
					ramAddrs, vpAddr := [5]uint32(addrs[:5]), addrs[5]
					mustSOK(s.poke1(vpAddr, xbs{15, 15}, "vpad on"))
					defer func() { _ = s.poke1(vpAddr, xbs{0, 0}, "vpad off") }()
					if tscA, e1 := lookup("g_tsc_per_us"); *stockCPU && e1 == nil {
						if pmA, e2 := lookup("g_slow_pm"); e2 == nil {
							if tsc, ok, e3 := s.peekU32(tscA); e3 == nil && ok && tsc > 900 && tsc <= 4000 {
								mustSOK(s.pokeU32(pmA, min(max((tsc*1000+366)/733, 1000), 4000), "g_slow_pm"))
							}
						}
					}
					var mpAddr, gownChkA, gownFirstA uint32
					if *memPressure {
						mpAddr, err = lookup("mem_press_force")
						if err != nil {
							mustSOK(xef("mem_press_force: %v", err))
						}
						defer func() { _ = s.pokeU32(mpAddr, 0, "mp off") }()
					}
					if *gownChk && checkGown {
						gownChkA, gownFirstA = mustS2(s.armGown(lookup, "gown-chk"))
						defer func() { _ = s.pokeU32(gownChkA, 0, "gown_chk=0") }()
					}
					med := func(d *xfl, v xfl) {
						if len(v) > 0 {
							xsort(v)
							*d = append(*d, pct(v, 50))
						}
					}
					for i, tg := range targets {
						if *memPressure {
							mustSOK(s.pokeU32(mpAddr, 1, "mp on"))
							xslp(benchMemPressSettle)
						}
						fms, cms, gms, peakMB, freeMB, err := s.benchScene(pm, c.Ticket, infos, fr, tg, *frames, ramAddrs, *motion)
						mustSOK(err)
						if envOut != nil && *envOut == nil {
							*envOut = s.readBenchEnv(lookup)
						}
						a := &acc[i]
						a.frames, a.cpu, a.gpu, a.peakMB = append(a.frames, fms...), append(a.cpu, cms...), append(a.gpu, gms...), max(a.peakMB, peakMB)
						if freeMB > 0 {
							a.freeMB = min(xor(a.freeMB, freeMB), freeMB)
						}
						med(&a.meds, fms)
						med(&a.cpuMeds, cms)
						med(&a.gpuMeds, gms)
					}
					if *gownChk && checkGown {
						mustSOK(s.checkGown(gownFirstA, "gown-chk", &gownTotal))
					}
				}
				var cover, baseTag, headTag string
				var visualDiffs []VisualDiffResult
				var smoke1080iOK bool
				ran := xmb{}
				captureStill := func(tag string, tg benchTarget, burst int) xss {
					mustS(s.EnsureMenu(pm, c.Ticket))
					mustS(s.SceneLoad(tg.name, mapPathOf(tg.level), tg.diff))
					mustSOK(s.godOn())
					xslp(400 * xms)
					dir := mustS(os.MkdirTemp("", "xbx-vis-*"))
					paths := make(xss, 0, burst)
					for bi := range burst {
						outp := xsp("%s/%s_%s_%d.png", dir, tag, tg.name, bi)
						mustS(s.Step(pm, c.Ticket, StepOpts{Size: "half", Out: outp}))
						paths = append(paths, outp)
						if bi+1 < burst {
							xslp(150 * xms)
						}
					}
					return paths
				}
				emit := func(detail string, base *BenchBuild, head BenchBuild, extra M, cmpBase *BenchBuild, baseErr error) int {
					c.Detail = detail
					gateOK, gateNote := true, ""
					failG := func(k string, e error) { gateOK, extra[k], gateNote = false, e.Error(), gateNote+e.Error()+"\n" }
					if err := checkBenchRes(head.Env, wantW, wantH); !*allowRes && err != nil {
						failG("res_error", err)
					}
					if *gownChk {
						extra["gown_violations"] = gownTotal
						if gownTotal > 0 {
							failG("gown_error", xef("gown_chk=2 reported %d violation(s)", gownTotal))
						}
					}
					if *smoke1080i {
						extra["smoke_1080i"] = smoke1080iOK
						if !smoke1080iOK {
							failG("smoke_1080i_error", xef("1080i smoke pass did not complete cleanly"))
						}
					}
					if len(visualDiffs) > 0 {
						extra["visual_diffs"] = visualDiffs
						for _, vd := range visualDiffs {
							if !vd.OK {
								failG("visual_error", xef("visual oracle failed on %s: %s", vd.Scene, vd.Reason))
								break
							}
						}
					}
					if baseErr != nil {
						failG("baseline_error", baseErr)
					} else if cmpBase != nil {
						okCmp, noteCmp := applyBenchCompare(cmpBase, &head, extra, *noPerfFail)
						gateOK, gateNote = gateOK && okCmp, gateNote+noteCmp
					}
					ok := head.RAMOK && gateOK
					m := M{"ok": ok, "ram_cap_mb": *ramCap, "samples": *samples, "frames": *frames, "ram_ok": head.RAMOK, "vpad_exclusive": true, "god_mode": true}
					if *headSHA != "" {
						m["head_sha"] = *headSHA
					}
					if *memPressure {
						m["mem_pressure"] = true
					}
					if *motion {
						m["motion_profile"], m["motion_phases"] = benchMotionProfile, benchMotionPhaseNames()
					}
					maps.Copy(m, extra)
					note, rerr := "", error(nil)
					if *saveReceipt {
						if p, e := saveBenchReceipt(*headSHA, m); e == nil {
							m["receipt_path"], note = p, "receipt saved: "+p+"\n"
						} else {
							rerr = e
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
				addCov := func(extra M) {
					if *covElf == "" {
						return
					}
					pcs := slices.Sorted(maps.Keys(covPCs))
					hit, missed := covBlocks(covChanged, mustS(covAddr2line(*covElf, pcs)))
					extra["hit_blocks"], extra["missed_blocks"], extra["cov_overflow"], extra["cov_table_hits"] = hit, missed, covOverflow, len(pcs)
					cover += xsp("branch coverage: %d hit blocks, %d missed, overflow %d, %d table hits\n", len(hit), len(missed), covOverflow, len(pcs))
					if len(missed) > 0 {
						cover += "missed_blocks: " + xjoin(missed, ",") + "\n"
					}
				}
				headAcc := make([]sceneAcc, len(targets))
				var baseEnv, headEnv *BenchEnv
				if !ab {
					for range *samples {
						runPass(headAcc, &headEnv, true)
						peekCov()
					}
					r := summarizeBench(s.Hello.Tag, targets, headAcc, *ramCap)
					r.Env = headEnv
					extra := M{"mode": "single", "build_tag": r.Tag, "median_ms": r.MedianMS, "p95_ms": r.P95MS, "noise_ms": r.NoiseMS, "peak_ram_mb": r.PeakRAMMB, "scenes": r.Scenes}
					if headEnv != nil {
						extra["env"] = headEnv
					}
					tri := func(p string, a, b, n float64) {
						if a > 0 {
							extra[p+"_ms"], extra[p+"_p95_ms"], extra[p+"_noise_ms"] = a, b, n
						}
					}
					tri("cpu", r.CPUMedianMS, r.CPUP95MS, r.CPUNoiseMS)
					tri("gpu", r.GPUMedianMS, r.GPUP95MS, r.GPUNoiseMS)
					if r.FreeRAMMB > 0 {
						extra["free_ram_mb"] = r.FreeRAMMB
					}
					addCov(extra)
					br, bpath, berr := loadBaselineReceipt(*baselineReceipt)
					if berr == nil && br != nil {
						extra["baseline_receipt"] = bpath
					}
					return emit(xsp("med=%.2fms cpu=%.2fms p95=%.2fms ram=%.1fMB", r.MedianMS, r.CPUMedianMS, r.P95MS, r.PeakRAMMB), nil, r, extra, br, berr)
				}
				baseAcc := make([]sceneAcc, len(targets))
				baseShots, headBursts := make(xss, len(targets)), make([]xss, len(targets))
				accs, tags := [2][]sceneAcc{baseAcc, headAcc}, [2]*string{&baseTag, &headTag}
				for i := range *samples {
					for j := range rems {
						k := j ^ i&1
						r := mustS(s.Relaunch(rems[k], "", 0, 0))
						mustSOK(s.waitMenuUp())
						if ftags[k] != "" && r.Hello.Tag != "" {
							keepDeploySyms("", ftags[k], r.Hello.Tag)
						}
						*tags[k] = r.Hello.Tag
						if *visualOracle && i == 0 {
							for ti, tg := range targets {
								ps := captureStill(*tags[k], tg, 1+2*k)
								if k == 0 {
									baseShots[ti] = ps[0]
								} else {
									headBursts[ti] = ps
								}
							}
						}
						runPass(accs[k], [2]**BenchEnv{&baseEnv, &headEnv}[k], k == 1)
						if k == 1 && *smoke1080i && i == *samples-1 {
							mustSOK(s.runSmoke1080i(pm, c.Ticket, targets[0], &gownTotal))
							smoke1080iOK = true
						}
						if k == 1 {
							if arm != nil {
								tbl := mustS(s.X.peekMust(arm.TableVA, 4+len(arm.VAs)*hitEnt, s.Soon(), xsp("dv_hit peek failed at %#x", arm.TableVA)))
								mustSOK(arm.mark(tbl, ran))
							}
							peekCov()
						}
					}
				}
				if *visualOracle {
					addVD := func(sc string, vd VisualDiffResult, verr error) {
						if verr != nil {
							vd = VisualDiffResult{Scene: sc, Reason: verr.Error()}
						}
						visualDiffs = append(visualDiffs, vd)
					}
					for ti, tg := range targets {
						if baseShots[ti] != "" && len(headBursts[ti]) > 0 {
							vd, verr := ComparePNGs(tg.name, baseShots[ti], headBursts[ti][0])
							addVD(tg.name, vd, verr)
							if len(headBursts[ti]) >= 2 {
								fb, ferr := CheckFlickerBurst(tg.name+"_flicker", headBursts[ti])
								addVD(tg.name+"_flicker", fb, ferr)
							}
						}
					}
				}
				baseRes, headRes := summarizeBench(baseTag, targets, baseAcc, *ramCap), summarizeBench(headTag, targets, headAcc, *ramCap)
				baseRes.Env, headRes.Env = baseEnv, headEnv
				dMS := headRes.MedianMS - baseRes.MedianMS
				extra := M{"mode": "ab", "base": baseRes, "head": headRes, "delta_ms": dMS, "delta_ram_mb": headRes.PeakRAMMB - baseRes.PeakRAMMB}
				addD := func(k string, b, h float64) {
					if b > 0 && h > 0 {
						extra[k] = h - b
					}
				}
				addD("delta_cpu_ms", baseRes.CPUMedianMS, headRes.CPUMedianMS)
				addD("delta_gpu_ms", baseRes.GPUMedianMS, headRes.GPUMedianMS)
				addD("delta_free_ram_mb", baseRes.FreeRAMMB, headRes.FreeRAMMB)
				if (baseRes.Env == nil) != (headRes.Env == nil) {
					return emit("env lock failed", &baseRes, headRes, extra, nil, xef("A/B environment lock failed: env missing on one build"))
				}
				if arm != nil {
					hit, missed := arm.split(ran)
					extra["hit_funcs"], cover = hit, xsp("coverage: %d hit, %d missed, %d unarmed\n", len(hit), len(missed), len(arm.Unarmed))
					addL := func(k string, v xss) {
						if len(v) > 0 {
							extra[k], cover = v, cover+k+": "+xjoin(v, ",")+"\n"
						}
					}
					addL("missed_funcs", missed)
					addL("unarmed_funcs", arm.Unarmed)
				}
				addCov(extra)
				return emit(xsp("delta=%+.2fms cpu_delta=%+.2fms ram=%.1fMB", dMS, headRes.CPUMedianMS-baseRes.CPUMedianMS, headRes.PeakRAMMB), &baseRes, headRes, extra, &baseRes, nil)
			})
		}
	})
}

func (s *Session) benchScene(pm PadMap, ticket string, infos []StreamInfo, fr StreamInfo, tg benchTarget, wantFrames int, ramAddrs [5]uint32, motion bool) (us, cpu, gpu xfl, mb, freeMB float64, err error) {
	defer catch(&err)
	tryOK(s.poke1(ramAddrs[1], xbs("\xff\xff\xff\xff"), "dv_avail_min reset"))
	try(s.EnsureMenu(pm, ticket))
	try(s.SceneLoad(tg.name, mapPathOf(tg.level), tg.diff))
	tryOK(s.godOn())
	poll, maxb := try2(s.telemCfg())
	_, stopCap, cleanCap, err := s.beginCapture(infos, true)
	tryOK(err)
	defer cleanCap()
	cur := try(s.ringCursor(fr, true))
	if motion {
		seg := max(wantFrames/len(benchMotionSticks), 1)
		es := make([]qEntry, len(benchMotionSticks)+1)
		for i, st := range benchMotionSticks {
			es[i] = qEntry{Frame: uint32(1 + i*seg), ID: nextQID(), Kind: qkPad, Fl: qfRel | qfMask, B: uint32(seg), D: try(pm.encode(PadState{LS: Stick{st[0], st[1]}, RS: Stick{st[2], 0}}))}
		}
		es[len(benchMotionSticks)] = qEntry{Frame: uint32(1 + len(benchMotionSticks)*seg), ID: nextQID(), Kind: qkPad, Fl: qfRel | qfRelease}
		try(s.queue(es))
		defer func() {
			for _, e := range []qEntry{{Kind: qkFlush, Fl: qfRel}, {Kind: qkPad, Fl: qfRel | qfRelease}} {
				e.ID = nextQID()
				if _, qerr := s.queue([]qEntry{e}); qerr == nil {
					_, _, _ = s.X.WaitResult(e.ID, qWait{Poll: 10 * xms}, s.Soon())
				}
			}
		}()
	} else if d, perr := pm.encode(PadState{}); perr == nil {
		_, _ = s.queue([]qEntry{{Frame: 1, ID: nextQID(), Kind: qkPad, Fl: qfRel, B: 1, D: d}})
	}
	var recs []xbs
	for end := xnow().Add(max(s.Timeout, xdur(wantFrames)*100*xms)); len(recs) < wantFrames && xnow().Before(end); {
		rp := try(s.X.PullRing(fr, cur, maxb, s.Soon()))
		cur, recs = rp.Next, append(recs, rp.Recs...)
		if len(recs) < wantFrames {
			xslp(poll)
		}
	}
	if motion && len(recs) < wantFrames {
		bail("scene %s: collected %d/%d frames before timeout (incomplete motion sequence)", tg.name, len(recs), wantFrames)
	}
	tryOK(stopCap())
	if us = column(fr, recs, "frame_us"); len(us) == 0 {
		bail("scene %s: collected 0 frame_us records", tg.name)
	}
	if cpu = column(fr, recs, "cpu_us"); len(cpu) != len(us) {
		cpu = nil
	}
	if gpu = column(fr, recs, "gpu_us"); len(gpu) != len(us) {
		gpu = nil
	}
	for _, p := range [3]*xfl{&us, &cpu, &gpu} {
		v := (*p)[max(0, len(*p)-wantFrames):]
		for i := range v {
			v[i] /= 1000
		}
		*p = v
	}
	v, bad := try2(s.X.peekU32s(ramAddrs[:], s.Soon()))
	if bad >= 0 {
		bail("peak RAM peek failed at %#x", ramAddrs[bad])
	}
	mb = try(calcReleasePeakRAMMB(v[0], v[1], v[2], v[3], v[4]))
	freeMB = float64(xor(v[1]+1, v[2]+1)-1) / 256
	return
}

// calcReleasePeakRAMMB computes Release peak RAM in MiB: total - avail_min*4K - (dv_mem + dv_img).
func calcReleasePeakRAMMB(tot, availMin, availNow, dvMem, dvImg uint32) (float64, error) {
	avail := xor(availMin+1, availNow+1) - 1
	used, dev := int64(tot-avail)*4096, int64(dvMem)+int64(dvImg)
	if tot == 0 || avail > tot || used <= dev {
		return 0, xef("impossible RAM reading: dv_avail_tot=%d avail=%d dv_mem+dv_img=%d", tot, avail, dev)
	}
	return float64(used-dev) / (1 << 20), nil
}

func summarizeBench(tag string, targets []benchTarget, acc []sceneAcc, ramCap float64) BenchBuild {
	out := BenchBuild{Tag: tag, Scenes: make([]BenchScene, len(targets))}
	var allMeds, cpuMeds, gpuMeds xfl
	stat := func(v, m xfl) (p50, p95, n float64) {
		if len(v) == 0 {
			return
		}
		xsort(v)
		if len(m) > 1 {
			n = slices.Max(m) - slices.Min(m)
		}
		return pct(v, 50), pct(v, 95), n
	}
	add := func(dst *xfl, v float64) {
		if v > 0 {
			*dst = append(*dst, v)
		}
	}
	for i, tg := range targets {
		a := acc[i]
		sc := BenchScene{Scene: tg.name, Level: tg.level, Frames: len(a.frames), benchMetrics: benchMetrics{PeakRAMMB: a.peakMB, FreeRAMMB: a.freeMB}}
		sc.MedianMS, sc.P95MS, sc.NoiseMS = stat(a.frames, a.meds)
		sc.CPUMedianMS, sc.CPUP95MS, sc.CPUNoiseMS = stat(a.cpu, a.cpuMeds)
		sc.GPUMedianMS, sc.GPUP95MS, sc.GPUNoiseMS = stat(a.gpu, a.gpuMeds)
		out.Scenes[i], allMeds = sc, append(allMeds, sc.MedianMS)
		add(&cpuMeds, sc.CPUMedianMS)
		add(&gpuMeds, sc.GPUMedianMS)
		if sc.FreeRAMMB > 0 {
			out.FreeRAMMB = min(xor(out.FreeRAMMB, sc.FreeRAMMB), sc.FreeRAMMB)
		}
		out.P95MS, out.CPUP95MS, out.GPUP95MS = max(out.P95MS, sc.P95MS), max(out.CPUP95MS, sc.CPUP95MS), max(out.GPUP95MS, sc.GPUP95MS)
		out.NoiseMS, out.CPUNoiseMS, out.GPUNoiseMS, out.PeakRAMMB = max(out.NoiseMS, sc.NoiseMS), max(out.CPUNoiseMS, sc.CPUNoiseMS), max(out.GPUNoiseMS, sc.GPUNoiseMS), max(out.PeakRAMMB, sc.PeakRAMMB)
	}
	out.MedianMS, _, _ = stat(allMeds, nil)
	out.CPUMedianMS, _, _ = stat(cpuMeds, nil)
	out.GPUMedianMS, _, _ = stat(gpuMeds, nil)
	out.RAMOK = out.PeakRAMMB <= ramCap
	return out
}

// benchGitSHA is git's full HEAD, or "" outside a checkout (tests stub it).
var benchGitSHA = func() string {
	if b, err := xex("git", "rev-parse", "HEAD").Output(); err == nil {
		return xtrim(string(b))
	}
	return ""
}

// benchSHA is the explicit --head-sha, else the auto-detected one.
func benchSHA(flag string) string { return xor(flag, benchGitSHA()) }

// saveBenchReceipt atomically writes m as indented JSON to receipts/<sha[:8]>.json under
// $H7_STATE, else %LOCALAPPDATA%/h7/state, and returns the path.
func saveBenchReceipt(sha string, m M) (p string, err error) {
	defer catch(&err)
	if sha == "" || sha == "." || sha == ".." || xany(sha, "/\\:\x00 \t\r\n\v\f") {
		bail("head_sha %q is not a file name", sha)
	}
	dir, la := xenv("H7_STATE"), xenv("LOCALAPPDATA")
	if dir == "" && la == "" {
		bail("no H7_STATE or LOCALAPPDATA")
	}
	if dir == "" {
		dir = pjoin(la, "h7", "state")
	}
	dir = pjoin(dir, "receipts")
	b := try(json.MarshalIndent(m, "", "  "))
	tryOK(xmk(dir, 0o755))
	f := try(os.CreateTemp(dir, ".receipt-*.tmp"))
	defer xrm(f.Name())
	f.Chmod(0o644)
	_, err = f.Write(append(b, '\n'))
	tryOK(errors.Join(err, f.Close()))
	suf := ".json"
	if mp, _ := m["mem_pressure"].(bool); mp {
		suf = "_mempress.json"
	}
	p = pjoin(dir, sha[:min(8, len(sha))]+suf)
	return p, xrn(f.Name(), p)
}

func formatBench(base *BenchBuild, head BenchBuild, samples, frames int, capMB float64) string {
	var b xsb
	verdict := xsp("RAM %s %.1f MB)", map[bool]string{true: "OK (<=", false: "EXCEEDED (>"}[head.RAMOK], capMB)
	if base == nil {
		xfp(&b, "bench single (tag=%s, %d samples x %d frames, RAM cap %.1f MB):\nscene                  frames median_ms  p95_ms   cpu_ms cpu_p95_ms noise_ms peak_ram_mb\n", head.Tag, samples, frames, capMB)
	} else {
		xfp(&b, "bench A/B (base=%s head=%s, %d samples x %d frames, RAM cap %.1f MB):\nscene                   base_ms  head_ms delta_ms   cpu_ms delta_cpu_ms noise_ms head_ram_mb\n", base.Tag, head.Tag, samples, frames, capMB)
	}
	row := func(name string, n int, bm, hm benchMetrics, tail string) {
		if base == nil {
			xfp(&b, "%-22s %6d %9.2f %7.2f %8.2f %10.2f %8.2f %11.2f%s\n", name, n, hm.MedianMS, hm.P95MS, hm.CPUMedianMS, hm.CPUP95MS, hm.NoiseMS, hm.PeakRAMMB, tail)
		} else {
			xfp(&b, "%-22s %8.2f %8.2f %+8.2f %8.2f %+10.2f %8.2f %11.2f%s\n", name, bm.MedianMS, hm.MedianMS, hm.MedianMS-bm.MedianMS, hm.CPUMedianMS, hm.CPUMedianMS-bm.CPUMedianMS, max(bm.NoiseMS, hm.NoiseMS), hm.PeakRAMMB, tail)
		}
	}
	tot, bm := 0, head.benchMetrics
	for i, hs := range head.Scenes {
		tot += hs.Frames
		sbm := hs.benchMetrics
		if base != nil {
			sbm = base.Scenes[i].benchMetrics
		}
		row(hs.Scene, hs.Frames, sbm, hs.benchMetrics, "")
	}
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
	Path           string // armed copy (same base name as the input, in a temp dir)
	TableVA        uint32 // dv_hit
	VAs            xus    // dv_hit.e[i].va
	Names, Unarmed xss    // requested name behind each slot; requested but not armed (unknown, too short, outside .cave, or over DV_HIT_N)
}

// hitCoverList reads --cover-funcs (a,b,c) and --cover-file: a JSON list, a JSON object with
// "changed_funcs", or plain text with one name per line ('#' starts a comment).
func hitCoverList(funcs, file string) (xss, error) {
	var l, res xss
	if file != "" {
		b, err := xrf(file)
		if err != nil {
			return nil, err
		}
		var o struct {
			ChangedFuncs xss `json:"changed_funcs"`
		}
		switch {
		case xju(b, &l) == nil:
		case xju(b, &o) == nil:
			l = o.ChangedFuncs
		default:
			for _, ln := range xsplit(string(b), "\n") {
				l = append(l, strings.SplitN(ln, "#", 2)[0])
			}
		}
	}
	for _, n := range append(xsplit(funcs, ","), l...) {
		if n = xtrim(n); n != "" && !xhas(res, n) {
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
func armHits(xbe, nm string, funcs xss) (a *hitArm, err error) {
	defer catch(&err)
	img, symsList := try(xrf(xbe)), try(readNM(nm))
	if len(img) < 0x124 || string(img[:4]) != "XBEH" {
		bail("%s: not an XBE image", xbe)
	}
	secs := parseXBESections(img)
	ci := slices.IndexFunc(secs, func(sec XSection) bool { return sec.Name == ".cave" })
	if ci < 0 {
		bail("%s: no .cave section", xbe)
	}
	cave := secs[ci]
	h, cva, raw, rs := cave.hdrOff, cave.VA, cave.Raw, cave.RawSize
	if uint64(raw)+uint64(rs) > uint64(len(img)) {
		bail("%s: .cave runs past the end of the file", xbe)
	}
	sec := img[raw : raw+rs]
	off := func(va, n uint32) (uint32, bool) {
		return va - cva, va >= cva && uint64(va-cva)+uint64(n) <= uint64(rs)
	}
	var tva, stub uint32
	var addrs xus
	byName := map[string]xus{}
	for _, s := range symsList {
		switch s.Name {
		case "dv_hit":
			tva = s.Addr
		case "dv_hit_stub":
			stub = s.Addr
		}
		addrs = append(addrs, s.Addr)
		if b := hitStrip(s.Name); isCodeSym(s) && !xpre(b, "dv_hit") && xhas(funcs, b) {
			byName[b] = append(byName[b], s.Addr)
		}
	}
	to, ok := off(tva, hitTblLen)
	_, stubOK := off(stub, 1)
	if tva == 0 || stub == 0 || !ok || !stubOK {
		bail("%s: dv_hit/dv_hit_stub missing or outside the file's .cave bytes (dev build?)", xbe)
	}
	d0 := hitDigest(sec)
	digOK := h+0x38 <= len(img) && xbeq(img[h+0x24:h+0x38], d0[:])
	xsort(addrs)
	a = &hitArm{TableVA: tva}
	for i, f := range funcs {
		if xhas(funcs[:i], f) {
			continue
		}
		vas := byName[f]
		xsort(vas)
		armed := false
		for _, va := range vas {
			o, in := off(va, 5)
			next, _ := slices.BinarySearch(addrs, va+1)
			if xhas(a.VAs, va) || !in || (next < len(addrs) && addrs[next]-va < 5) || len(a.VAs) == hitN {
				continue
			}
			e := sec[to+4+uint32(len(a.VAs))*hitEnt:]
			le.PutUint32(e, va)
			copy(e[4:8], sec[o:o+4])
			e[8], e[9], sec[o] = sec[o+4], 0, 0xE8
			le.PutUint32(sec[o+1:], stub-(va+5))
			armed, a.VAs, a.Names = true, append(a.VAs, va), append(a.Names, f)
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
	dir := try(os.MkdirTemp("", "xbx-hit-"))
	a.Path = pjoin(dir, xfb(xbe))
	if err = xwf(a.Path, img, 0o644); err != nil {
		os.RemoveAll(dir)
		return nil, err
	}
	return a, nil
}

// mark records, from a dv_hit read-back (at least 4+n*12 bytes), which armed names ran.
// A name armed at several VAs (clones) counts as run if any of them ran.
func (a *hitArm) mark(tbl xbs, ran xmb) error {
	if n := len(a.VAs); len(tbl) < 4+n*hitEnt || le32(tbl, 0) != uint32(n) {
		return xef("dv_hit does not hold the armed table (running build not the armed copy?)")
	}
	for i, va := range a.VAs {
		e := tbl[4+i*hitEnt:]
		if le32(e, 0) != va {
			return xef("dv_hit.e[%d].va = %#x, armed %#x", i, le32(e, 0), va)
		}
		if e[9] != 0 {
			ran[a.Names[i]] = true
		}
	}
	return nil
}

// split lists the armed names that ran and those that did not, in arming order.
func (a *hitArm) split(ran xmb) (hit, missed xss) {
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
func parseCovTable(tbl xbs) (pcs xus, overflow uint32, err error) {
	defer catch(&err)
	if len(tbl) < 8 {
		bail("dv_cov_tbl read-back is %d bytes, want at least 8", len(tbl))
	}
	n, ov := le32(tbl, 0), le32(tbl, 4)
	switch {
	case n > covN:
		bail("dv_cov_tbl n=%d exceeds DV_COV_N=%d", n, covN)
	case len(tbl) < 8+4*int(n):
		bail("dv_cov_tbl read-back is %d bytes, want %d for n=%d", len(tbl), 8+4*n, n)
	}
	for i := range int(n) {
		pcs = append(pcs, le32(tbl, 8+4*i))
	}
	return pcs, ov, nil
}

var (
	covHunkRe = xre(`^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@`)
	covDevRe  = xre(`^#\s*(ifdef|if\s+defined)\W*(TELEM|DETCTR)\b`)
	covIfRe   = xre(`^#\s*(if|endif|else|elif)`)
)

// covDev tracks the #if depth of a dev-only (TELEM/DETCTR) block seen in a diff.
func covDev(d int, s string) int {
	t := xtrim(s)
	switch m := covIfRe.FindStringSubmatch(t); {
	case d == 0 && covDevRe.MatchString(t):
		return 1
	case m == nil || d == 0:
	case m[1] == "if":
		d++
	case m[1] == "endif":
		d--
	case d == 1:
		d = 0
	}
	return d
}

// parseCovDiff returns the added, executable-looking lines of a git diff -U0
// as "path:line" keys, for non-dev src/*.c only and outside dev-only #ifdef
// TELEM/DETCTR blocks. Blank, comment, preprocessor and brace-only lines are
// dropped: no basic block maps to them, so counting them would manufacture
// missed_blocks. A changed line inside a macro or a multi-line expression
// can still be a false miss; cover-waive is the escape hatch, as for funcs.
func parseCovDiff(diff string) xmb {
	changed := xmb{}
	path, line, dev := "", 0, 0
	for _, l := range xsplit(xrall(diff, "\r\n", "\n"), "\n") {
		switch {
		case xpre(l, "+++ "):
			path = xtpre(xtrim(xtpre(l, "+++ ")), "b/")
			if !xpre(path, "src/") || !xsuf(path, ".c") || xpre(path, "src/dev/") || xpre(path, "src/playtest/") {
				path = ""
			}
		case xpre(l, "@@ "):
			if m := covHunkRe.FindStringSubmatch(l); m != nil {
				line, _ = xatoi(m[1])
			}
			dev = 0
		case path == "" || line == 0:
		case xpre(l, "-"), xpre(l, "\\"):
		default: // added or context line
			if dev = covDev(dev, l[min(1, len(l)):]); xpre(l, "+") && dev == 0 && covExecutableLine(l[1:]) {
				changed[xsp("%s:%d", path, line)] = true
			}
			line++
		}
	}
	return changed
}

// covExecutableLine reports whether a source line can own a basic block.
func covExecutableLine(s string) bool {
	t := xtrim(xtrr(s, " \t\r\n{};"))
	return t != "" && t != "else" && t != "do" && !xpre(t, "//") && !xpre(t, "/*") && !xpre(t, "*") && !xpre(t, "#")
}

// covInstrLines maps every `call __sanitizer_cov_trace_pc` site in the ELF to its
// source line: the only lines that own a basic block. Fails closed if the ELF has
// no coverage call sites or resolves to zero DWARF lines.
func covInstrLines(path string) (inst xmb, err error) {
	defer catch(&err)
	f := try(elf.Open(path))
	defer f.Close()
	var pcs xus
	for _, s := range try(f.Symbols()) {
		if s.Name != "__sanitizer_cov_trace_pc" {
			continue
		}
		for _, sec := range f.Sections {
			if sec.Flags&elf.SHF_EXECINSTR == 0 || sec.Type == elf.SHT_NOBITS {
				continue
			}
			d, _ := sec.Data()
			for i := 0; i+5 <= len(d); i++ {
				if pc := uint32(sec.Addr) + uint32(i); d[i] == 0xE8 && pc+5+le32(d, i+1) == uint32(s.Value) {
					pcs = append(pcs, pc)
				}
			}
		}
		break
	}
	if len(pcs) == 0 {
		bail("%s has no __sanitizer_cov_trace_pc call sites (not a --cov-branch ELF?)", path)
	}
	if inst = try(covAddr2line(path, pcs)); len(inst) == 0 {
		bail("%s has no DWARF line info for %d coverage call sites", path, len(pcs))
	}
	return
}

// covFilterInstr prunes non-instrumented lines from changed, failing closed if any
// changed file has zero instrumented lines in inst (e.g. mismatched --cov-files ELF).
func covFilterInstr(changed, inst xmb, elfPath string) error {
	files := xmb{}
	for k := range inst {
		if f, _, ok := xcut(k, ":"); ok {
			files[f] = true
		}
	}
	for k := range changed {
		if f, _, ok := xcut(k, ":"); ok && !files[f] {
			return xef("%s has no coverage instrumentation for %s", elfPath, f)
		}
	}
	maps.DeleteFunc(changed, func(l string, _ bool) bool { return !inst[l] })
	return nil
}

func normalizeCovPath(p string) string {
	p = xrall(p, "\\", "/")
	for _, root := range xsplit("src/,tools/,oxos/,loader/,re/", ",") {
		if i := strings.LastIndex(p, "/"+root); i >= 0 {
			return p[i+1:]
		}
	}
	return xtpre(p, "./")
}

var covLineRe = xre(`^(.+):(\d+)(?: \(discriminator \d+\))?$`)

func parseAddr2line(out string) xmb {
	lines := xmb{}
	for _, l := range xsplit(xrall(out, "\r\n", "\n"), "\n") {
		if m := covLineRe.FindStringSubmatch(xtrim(l)); m != nil && m[1] != "??" {
			lines[xsp("%s:%s", normalizeCovPath(m[1]), m[2])] = true
		}
	}
	return lines
}

func covAddr2line(elf string, pcs xus) (xmb, error) {
	if len(pcs) == 0 {
		return xmb{}, nil
	}
	var in xsb
	for _, pc := range pcs {
		xfp(&in, "%#x\n", pc)
	}
	var progs xss
	add := func(d string) {
		progs = append(progs, pjoin(d, "i686-elf-addr2line.exe"), pjoin(d, "i686-elf-addr2line"))
	}
	if tc := xenv("H720_TOOLCHAIN"); tc != "" {
		add(tc)
		add(pjoin(tc, "bin"))
	}
	if exe, err := os.Executable(); err == nil {
		add(xpdir(exe))
	}
	for _, d := range xfields("toolchain ../toolchain ../../toolchain") {
		add(pjoin(d, "bin"))
	}
	var lastErr error
	for _, prog := range append(progs, "i686-elf-addr2line", "i686-w64-mingw32-addr2line", "addr2line") {
		cmd := xex(prog, "-a", "-f", "-i", "-e", elf)
		cmd.Stdin = strings.NewReader(in.String())
		if out, err := cmd.Output(); err == nil {
			return parseAddr2line(string(out)), nil
		} else {
			lastErr = err
		}
	}
	return nil, xef("addr2line -e %s failed: %v", elf, lastErr)
}

func isCodeSym(s Sym) bool {
	return (s.Src == "nm" && xany(s.Kind, "TtWw")) || (s.Src == "map" && s.Kind == "label") || (s.Src == "names" && s.Kind == "func")
}

type XSection struct {
	Name         string
	VA, Size     uint32
	Raw, RawSize uint32
	hdrOff       int
}

func parseXBESections(d xbs) (out []XSection) {
	if len(d) < 0x124 || string(d[:4]) != "XBEH" {
		return nil
	}
	base, n := int(le32(d, 0x104)), int(le32(d, 0x11C))
	tab := int(le32(d, 0x120)) - base
	for i := range n {
		o := tab + 56*i
		if o < 0 || o+0x38 > len(d) {
			return out
		}
		no := int(le32(d, o+20)) - base
		if no < 0 || no >= len(d) {
			continue
		}
		name, _, _ := bytes.Cut(d[no:], xbs{0})
		out = append(out, XSection{string(name), le32(d, o+4), le32(d, o+8), le32(d, o+12), le32(d, o+16), o})
	}
	return out
}

// covBlocks splits changed lines into hit and missed against the executed
// line set. With no diff (changed nil) every executed line is a hit block
// and nothing is missed. Both lists are non-nil and sorted.
func covBlocks(changed, hitLines xmb) (hit, missed xss) {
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
	xsort(hit)
	xsort(missed)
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
		{"g_slow_pm", 4, &e.SlowPM}, {"g_tsc_per_us", 4, &e.TscUS},
	}
}

func parseExpectRes(s string) (_r0 uint32, _r1 uint32, err error) {
	defer catch(&err)
	ws, hs, ok := xcut(xlow(xtrim(s)), "x")
	if !ok {
		bail("bad --expect-res %q: want WxH (e.g. 1280x720)", s)
	}
	wv, e1 := xpu(ws, 10, 32)
	hv, e2 := xpu(hs, 10, 32)
	if e1 != nil || e2 != nil || wv == 0 || hv == 0 {
		bail("bad --expect-res %q: want positive WxH", s)
	}
	return uint32(wv), uint32(hv), nil
}

func (s *Session) readBenchEnv(lookup func(string) (uint32, error)) *BenchEnv {
	env, any := &BenchEnv{}, false
	for _, sl := range env.slots() {
		if addr, err := lookup(sl.sym); err == nil {
			if b, ok, err := s.peek1(addr, sl.n); err == nil && ok && len(b) >= sl.n {
				v := uint32(b[0])
				if sl.n == 4 {
					v = le32(b, 0)
				}
				*sl.p, any = &v, true
			}
		}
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

func diffBenchEnv(base, head *BenchEnv) (diffs xss) {
	if base == nil || head == nil {
		return nil
	}
	hs := head.slots()
	for i, bs := range base.slots() {
		bp, hp := *bs.p, *hs[i].p
		if (bp == nil) != (hp == nil) {
			diffs = append(diffs, bs.sym+" missing on one side")
		} else if bp != nil && *bp != *hp {
			diffs = append(diffs, xsp("%s=%d vs %d", bs.sym, *bp, *hp))
		}
	}
	return diffs
}

func loadBaselineReceipt(path string) (*BenchBuild, string, error) {
	if path == "" {
		if st := xenv("H7_STATE"); st != "" && exists(pjoin(st, "receipts", "main.json")) {
			path = pjoin(st, "receipts", "main.json")
		} else {
			return nil, "", nil
		}
	}
	b, err := xrf(path)
	var bb BenchBuild
	if err == nil {
		err = xju(b, &bb)
	}
	if err != nil {
		return nil, path, xef("baseline receipt %s: %v", path, err)
	}
	if len(bb.Scenes) == 0 {
		var ab struct{ Head *BenchBuild }
		if xju(b, &ab) == nil && ab.Head != nil && len(ab.Head.Scenes) > 0 {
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
		msg := "settings mismatch: " + xjoin(diffs, ", ")
		extra["env_mismatch"], extra["env_error"] = diffs, msg
		return false, msg + "\n"
	}
	byName := map[string]BenchScene{}
	for _, sc := range base.Scenes {
		byName[sc.Scene] = sc
	}
	var deltas []BenchSceneDelta
	var regressed xss
	var bestWinMS float64
	var sys [3]int // gpu, cpu, frame
	for _, hs := range head.Scenes {
		bs, ok := byName[hs.Scene]
		if !ok {
			continue
		}
		dMed, noise, cNoise, gNoise := hs.MedianMS-bs.MedianMS, max(bs.NoiseMS, hs.NoiseMS), max(bs.CPUNoiseMS, hs.CPUNoiseMS), max(bs.GPUNoiseMS, hs.GPUNoiseMS)
		thresh := max(noise, benchPerfMinMS)
		d := BenchSceneDelta{Scene: hs.Scene, DeltaMedianMS: dMed, NoiseMS: noise, CPUNoiseMS: cNoise, GPUNoiseMS: gNoise, Regressed: dMed > thresh}
		addR := func(f string, a ...any) { d.Regressed, regressed = true, append(regressed, xsp(f, a...)) }
		if dMed > thresh {
			regressed = append(regressed, xsp("%s %+.2fms (>%.2fms)", hs.Scene, dMed, thresh))
		}
		if dMed > benchSysMinMS {
			sys[2]++
		}
		chk := func(lbl string, bv, hv, ns float64, idx int, dst *float64) {
			*dst = hv - bv
			if th := max(ns, benchQuietMinMS); *dst > th {
				addR("%s %s %+.2fms (>%.2fms)", hs.Scene, lbl, *dst, th)
			}
			if *dst > benchSysMinMS {
				sys[idx]++
			}
		}
		if bs.CPUMedianMS > 0 && hs.CPUMedianMS > 0 {
			chk("cpu", bs.CPUMedianMS, hs.CPUMedianMS, cNoise, 1, &d.DeltaCPUMS)
		}
		if bs.GPUMedianMS > 0 && hs.GPUMedianMS > 0 {
			chk("gpu", bs.GPUMedianMS, hs.GPUMedianMS, gNoise, 0, &d.DeltaGPUMS)
		} else if (bs.GPUMedianMS > 0) != (hs.GPUMedianMS > 0) {
			addR("%s gpu_ms missing on one side", hs.Scene)
		}
		if !d.Regressed && -dMed >= benchPerfMinMS && -dMed > noise {
			bestWinMS = max(bestWinMS, -dMed)
		}
		deltas = append(deltas, d)
	}
	if n := len(deltas); n >= 2 {
		for i, k := range xfields("gpu cpu frame") {
			if sys[i] >= n/2+1 {
				regressed = append(regressed, xsp("systematic %s regression on %d/%d scenes (>%.2fms)", k, sys[i], n, benchSysMinMS))
			}
		}
	}
	if len(deltas) > 0 {
		extra["scene_deltas"] = deltas
	}
	var note xsb
	if bestWinMS >= benchPerfMinMS && len(regressed) == 0 {
		extra["perf_credit_ms"], extra["perf_credit_steps"] = bestWinMS, 1
		xfp(&note, "perf credit: %.2f ms (1 step)\n", bestWinMS)
	}
	if len(regressed) > 0 {
		extra["perf_regressions"] = regressed
		note.WriteString("perf regression: " + xjoin(regressed, ", ") + "\n")
		return noPerfFail, note.String()
	}
	return true, note.String()
}
