package main

import (
	"bytes"
	"crypto/sha1"
	"encoding/binary"
	"encoding/json"
	"flag"
	"fmt"
	"maps"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"time"
)

// xbx bench: noise-proof console benchmark runner for #936. Measures per-scene frame time (median,
// p95, cross-sample noise band) and CPU active time (cpu_ms median/p95, #993, so CPU regressions
// cannot hide behind GPU-bound scenes) via the frame telemetry ring, and Release peak RAM via dv_avail_*
// and dv_mem / dv_img (dv_mem.c), enforcing the hard Release RAM ceiling (default 118 MB).

const defaultBenchScenes = "a30_sun,b30_battle"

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
  --scenes a,b     saved scene names (default: a30_sun,b30_battle)
  --samples N      passes over the scene list (default 3)
  --frames N       frames per scene per pass (default 60)
  --ram-cap-mb F   hard Release peak RAM cap in MiB (default 118)
  --base/--head    optional baseline/candidate dev .xbe files for A/B mode
  --cover-funcs    A/B only: arm one-shot entry probes (#964) for these functions in a copy of
                   --head (never --base), and report hit_funcs / missed_funcs / unarmed_funcs
  --cover-file F   the same, from a file (JSON list, changed_funcs, or lines)
  --head-sha SHA   recorded as head_sha (default: git rev-parse --short HEAD, else omitted)
  --save-receipt   also write the JSON receipt to $H7_STATE/receipts/<head_sha>.json
                   (else %LOCALAPPDATA%/h7/state/receipts/); needs a head_sha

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
			headSHA := fs.String("head-sha", "", "git commit SHA recorded as head_sha in JSON (default: git rev-parse --short HEAD)")
			saveReceipt := fs.Bool("save-receipt", false, "also write the JSON receipt under $H7_STATE/receipts/ (else %LOCALAPPDATA%/h7/state/receipts/)")
			coverFuncs := fs.String("cover-funcs", "", "A/B: functions to arm in --head and report as hit or missed")
			coverFile := fs.String("cover-file", "", "A/B: file listing functions to arm (JSON list, changed_funcs, or lines)")
			return func(c *Ctx, pos []string) int {
				if len(pos) > 0 {
					return c.Refuse("usage", "bench takes flags only (see: xbx bench --help)")
				}
				if *samples < 1 || *frames < 1 || *ramCap <= 0 {
					return c.Refuse("usage", "--samples and --frames must be >= 1, --ram-cap-mb > 0")
				}
				if (*baseXBE == "") != (*headXBE == "") {
					return c.Refuse("usage", "give both --base and --head for A/B mode, or neither")
				}
				funcs, err := hitCoverList(*coverFuncs, *coverFile)
				if err != nil {
					return c.RefuseErr("bad-file", err)
				}
				if len(funcs) > 0 && *headXBE == "" {
					return c.Refuse("usage", "--cover-funcs/--cover-file need A/B mode: only an uploaded --head can be armed")
				}
				rows, err := loadScenes()
				if err != nil {
					return c.FailErr(err)
				}
				var targets []benchTarget
				for _, raw := range strings.Split(*scenesFlag, ",") {
					if name := strings.TrimSpace(raw); name != "" {
						lvl, d, code, msg := resolveScene(rows, name, "", "")
						if code != "" {
							return c.Refuse(code, msg)
						}
						targets = append(targets, benchTarget{name, lvl, d})
					}
				}
				if len(targets) == 0 {
					return c.Refuse("usage", "give at least one scene in --scenes")
				}
				pm, err := loadPads()
				if err != nil {
					return c.FailErr(err)
				}
				const remBase, remHead = devRoot + "/xbx/bench_base.xbe", devRoot + "/xbx/bench_head.xbe"
				ab := *baseXBE != ""
				var putFiles []PutFile
				var ftags [2]string
				var arm *hitArm
				if ab {
					for i, pair := range [][2]string{{*baseXBE, remBase}, {*headXBE, remHead}} {
						ftag := xbeTag(pair[0])
						if ftag == "" {
							return c.Refuse("bad-file", fmt.Sprintf("%s: want a .xbe file", pair[0]))
						}
						if has, known := buildHasLink(ftag); !has {
							return c.Refuse("no-link", noLinkMsg(ftag, known))
						}
						ftags[i] = ftag
						local := pair[0]
						if i == 1 && len(funcs) > 0 {
							// The .nm that h7 build writes beside the .xbe names the armed sites.
							if arm, err = armHits(local, strings.TrimSuffix(local, ".xbe")+".nm", funcs); err != nil {
								return c.RefuseErr("bad-file", err)
							}
							defer os.RemoveAll(filepath.Dir(arm.Path))
							local = arm.Path
						}
						fl, err := localFiles(local, pair[1], false)
						if err != nil {
							return c.RefuseErr("bad-file", err)
						}
						putFiles = append(putFiles, fl...)
					}
				}
				*headSHA = benchSHA(*headSHA)
				return c.withSession(func(s *Session) int {
					if ab {
						var rot []string
						if rc := c.makeRoomFor(s, putFiles, &rot); rc != ExitOK {
							return rc
						}
						if _, err := s.PutFiles(putFiles, true); err != nil {
							return c.TransferFail(s, err, "put")
						}
						for i, f := range []string{*baseXBE, *headXBE} {
							keepDeploySyms(filepath.Dir(f), ftags[i]) // the originals' dir: the armed copy has no symbols beside it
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
						for i, name := range []string{"dv_avail_tot", "dv_avail_min", "dv_avail_now", "dv_mem", "dv_img"} {
							if ramAddrs[i], err = tableLookup(t)(name); err != nil {
								return err
							}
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
					var cover string
					ran := map[string]bool{}
					emit := func(detail string, base *BenchBuild, head BenchBuild, extra M) int {
						c.Detail = detail
						m := M{"ok": head.RAMOK, "ram_cap_mb": *ramCap, "samples": *samples, "frames": *frames, "ram_ok": head.RAMOK}
						if *headSHA != "" {
							m["head_sha"] = *headSHA
						}
						maps.Copy(m, extra)
						note, rerr := "", error(nil)
						if *saveReceipt && *headSHA != "" {
							var p string
							if p, rerr = saveBenchReceipt(*headSHA, m); rerr == nil {
								m["receipt_path"], note = p, "receipt saved: "+p+"\n"
							}
						}
						c.Emit(m, formatBench(base, head, *samples, *frames, *ramCap)+cover+note)
						if rerr != nil {
							c.Errorf("receipt: %v", rerr)
						}
						if !head.RAMOK || rerr != nil {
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
						extra := M{
							"mode": "single", "build_tag": r.Tag, "median_ms": r.MedianMS, "p95_ms": r.P95MS,
							"noise_ms": r.NoiseMS, "peak_ram_mb": r.PeakRAMMB, "scenes": r.Scenes,
						}
						if r.CPUMedianMS > 0 {
							extra["cpu_ms"], extra["cpu_p95_ms"], extra["cpu_noise_ms"] = r.CPUMedianMS, r.CPUP95MS, r.CPUNoiseMS
						}
						return emit(fmt.Sprintf("med=%.2fms cpu=%.2fms p95=%.2fms ram=%.1fMB", r.MedianMS, r.CPUMedianMS, r.P95MS, r.PeakRAMMB), nil, r, extra)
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
							if arm != nil && st.rem == remHead {
								if err := s.readHits(arm, ran); err != nil {
									return c.Fatal(s, err)
								}
							}
						}
					}
					baseRes := summarizeBench(baseTag, targets, baseAcc, *ramCap)
					headRes := summarizeBench(headTag, targets, headAcc, *ramCap)
					dMS, dRAM := headRes.MedianMS-baseRes.MedianMS, headRes.PeakRAMMB-baseRes.PeakRAMMB
					extra := M{"mode": "ab", "base": baseRes, "head": headRes, "delta_ms": dMS, "delta_ram_mb": dRAM}
					if baseRes.CPUMedianMS > 0 && headRes.CPUMedianMS > 0 {
						extra["delta_cpu_ms"] = headRes.CPUMedianMS - baseRes.CPUMedianMS
					}
					if arm != nil {
						hit, missed := arm.split(ran)
						extra["hit_funcs"] = hit
						cover = fmt.Sprintf("coverage: %d hit, %d missed, %d unarmed\n", len(hit), len(missed), len(arm.Unarmed))
						for _, kl := range []struct {
							k string
							l []string
						}{{"missed_funcs", missed}, {"unarmed_funcs", arm.Unarmed}} {
							if len(kl.l) > 0 {
								extra[kl.k] = kl.l
								cover += fmt.Sprintf("%s: %s\n", kl.k, strings.Join(kl.l, ","))
							}
						}
					}
					return emit(fmt.Sprintf("delta=%+.2fms cpu_delta=%+.2fms ram=%.1fMB", dMS, headRes.CPUMedianMS-baseRes.CPUMedianMS, headRes.PeakRAMMB), &baseRes, headRes, extra)
				})
			}
		},
	})
}

func (s *Session) benchScene(pm PadMap, ticket string, infos []StreamInfo, fr StreamInfo, tg benchTarget, wantFrames int, ramAddrs [5]uint32) (us, cpu []float64, mb float64, err error) {
	// Reset dv_avail_min before loading so peak RAM captures both load and steady-state.
	if err = s.X.poke1(ramAddrs[1], []byte{0xFF, 0xFF, 0xFF, 0xFF}, "dv_avail_min reset", s.Soon()); err != nil {
		return
	}
	if _, err = s.EnsureMenu(pm, ticket); err != nil {
		return
	}
	if _, err = s.SceneLoad(tg.name, mapPathOf(tg.level), tg.diff); err != nil {
		return
	}
	// God mode before sampling: combat scenes must not die and revert to a checkpoint
	// mid-sample, and a map load may have reset the cheat bytes. A failed write fails
	// the scene rather than sampling without it.
	if err = s.godOn(); err != nil {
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
	var recs [][]byte
	end := time.Now().Add(max(s.Timeout, time.Duration(wantFrames)*100*time.Millisecond))
	for len(recs) < wantFrames && time.Now().Before(end) {
		rp, err := s.X.PullRing(fr, cur, maxb, s.Soon())
		if err != nil {
			return nil, nil, 0, err
		}
		cur = rp.Next
		recs = append(recs, rp.Recs...)
		if len(recs) < wantFrames {
			time.Sleep(poll)
		}
	}
	if err = stopCap(); err != nil {
		return
	}
	us = column(fr, recs, "frame_us")
	if len(us) == 0 {
		return nil, nil, 0, fmt.Errorf("scene %s: collected 0 frame_us records", tg.name)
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
		return nil, nil, 0, fmt.Errorf("peak RAM peek failed at %#x", ramAddrs[bad])
	}
	mb, err = calcReleasePeakRAMMB(v[0], v[1], v[2], v[3], v[4])
	return us, cpu, mb, err
}

// readHits peeks dv_hit after a head pass and adds the armed names that ran to ran
// (the union over passes: every relaunch reloads the armed file).
func (s *Session) readHits(a *hitArm, ran map[string]bool) error {
	tbl, ok, err := s.X.peek1(a.TableVA, 4+len(a.VAs)*hitEnt, s.Soon())
	if err != nil {
		return err
	}
	if !ok {
		return fmt.Errorf("dv_hit peek failed at %#x", a.TableVA)
	}
	return a.mark(tbl, ran)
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
	var allMeds, cpuMeds []float64
	stat := func(v, m []float64) (p50, p95, n float64) {
		if len(v) == 0 {
			return
		}
		slices.Sort(v)
		slices.Sort(m)
		if len(m) > 1 {
			n = m[len(m)-1] - m[0]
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
		out.P95MS, out.CPUP95MS = max(out.P95MS, sc.P95MS), max(out.CPUP95MS, sc.CPUP95MS)
		out.NoiseMS, out.CPUNoiseMS = max(out.NoiseMS, sc.NoiseMS), max(out.CPUNoiseMS, sc.CPUNoiseMS)
		out.PeakRAMMB = max(out.PeakRAMMB, sc.PeakRAMMB)
	}
	out.MedianMS, _, _ = stat(allMeds, nil)
	out.CPUMedianMS, _, _ = stat(cpuMeds, nil)
	out.RAMOK = out.PeakRAMMB <= ramCap
	return out
}

// benchGitSHA is git's short HEAD, or "" outside a checkout (tests stub it).
var benchGitSHA = func() string {
	b, err := exec.Command("git", "rev-parse", "--short", "HEAD").Output()
	if err != nil {
		return ""
	}
	return strings.TrimSpace(string(b))
}

// benchSHA is the explicit --head-sha, else the auto-detected one.
func benchSHA(flag string) string {
	if flag != "" {
		return flag
	}
	return benchGitSHA()
}

// saveBenchReceipt writes m as indented JSON to receipts/<sha>.json under $H7_STATE,
// else %LOCALAPPDATA%/h7/state, and returns the path.
func saveBenchReceipt(sha string, m M) (string, error) {
	if strings.ContainsAny(sha, `/\`) || sha == "." || sha == ".." {
		return "", fmt.Errorf("head_sha %q is not a file name", sha)
	}
	dir := os.Getenv("H7_STATE")
	if dir != "" {
		dir = filepath.Join(dir, "receipts")
	} else if la := os.Getenv("LOCALAPPDATA"); la != "" {
		dir = filepath.Join(la, "h7", "state", "receipts")
	} else {
		return "", fmt.Errorf("no $H7_STATE or %%LOCALAPPDATA%% to save the receipt under")
	}
	b, err := json.MarshalIndent(m, "", "  ")
	if err != nil {
		return "", err
	}
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return "", err
	}
	p := filepath.Join(dir, sha+".json")
	return p, os.WriteFile(p, append(b, '\n'), 0o644)
}

func formatBench(base *BenchBuild, head BenchBuild, samples, frames int, capMB float64) string {
	var b strings.Builder
	verdict := fmt.Sprintf("RAM %s %.1f MB)", map[bool]string{true: "OK (<=", false: "EXCEEDED (>"}[head.RAMOK], capMB)
	if base == nil {
		fmt.Fprintf(&b, "bench single (tag=%s, %d samples x %d frames, RAM cap %.1f MB):\n%-22s %6s %9s %7s %8s %10s %8s %11s\n",
			head.Tag, samples, frames, capMB, "scene", "frames", "median_ms", "p95_ms", "cpu_ms", "cpu_p95_ms", "noise_ms", "peak_ram_mb")
		row := func(name string, n int, m benchMetrics, tail string) {
			fmt.Fprintf(&b, "%-22s %6d %9.2f %7.2f %8.2f %10.2f %8.2f %11.2f%s\n", name, n, m.MedianMS, m.P95MS, m.CPUMedianMS, m.CPUP95MS, m.NoiseMS, m.PeakRAMMB, tail)
		}
		tot := 0
		for _, s := range head.Scenes {
			tot += s.Frames
			row(s.Scene, s.Frames, s.benchMetrics, "")
		}
		row("TOTAL", tot, head.benchMetrics, "  "+verdict)
		return b.String()
	}
	fmt.Fprintf(&b, "bench A/B (base=%s head=%s, %d samples x %d frames, RAM cap %.1f MB):\n%-22s %8s %8s %8s %8s %10s %8s %11s\n",
		base.Tag, head.Tag, samples, frames, capMB, "scene", "base_ms", "head_ms", "delta_ms", "cpu_ms", "delta_cpu_ms", "noise_ms", "head_ram_mb")
	row := func(name string, bm, hm benchMetrics, tail string) {
		fmt.Fprintf(&b, "%-22s %8.2f %8.2f %+8.2f %8.2f %+10.2f %8.2f %11.2f%s\n",
			name, bm.MedianMS, hm.MedianMS, hm.MedianMS-bm.MedianMS, hm.CPUMedianMS, hm.CPUMedianMS-bm.CPUMedianMS, max(bm.NoiseMS, hm.NoiseMS), hm.PeakRAMMB, tail)
	}
	for i, hs := range head.Scenes {
		row(hs.Scene, base.Scenes[i].benchMetrics, hs.benchMetrics, "")
	}
	row("TOTAL", base.benchMetrics, head.benchMetrics, "  "+verdict)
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
	Path    string   // armed copy (same base name as the input, in a temp dir)
	TableVA uint32   // dv_hit
	VAs     []uint32 // dv_hit.e[i].va
	Names   []string // requested name behind each slot
	Unarmed []string // requested but not armed: unknown, too short, outside .cave, or over DV_HIT_N
}

// hitCoverList reads --cover-funcs (a,b,c) and --cover-file: a JSON list, a JSON object with
// "changed_funcs", or plain text with one name per line ('#' starts a comment).
func hitCoverList(funcs, file string) ([]string, error) {
	out := strings.Split(funcs, ",")
	if file != "" {
		b, err := os.ReadFile(file)
		if err != nil {
			return nil, err
		}
		var l []string
		var o struct {
			ChangedFuncs []string `json:"changed_funcs"`
		}
		switch {
		case json.Unmarshal(b, &l) == nil:
		case json.Unmarshal(b, &o) == nil:
			l = o.ChangedFuncs
		default:
			for _, ln := range strings.Split(string(b), "\n") {
				l = append(l, strings.SplitN(ln, "#", 2)[0])
			}
		}
		out = append(out, l...)
	}
	var res []string
	for _, n := range out {
		if n = strings.TrimSpace(n); n != "" && !slices.Contains(res, n) {
			res = append(res, n)
		}
	}
	return res, nil
}

// hitStrip drops GCC clone suffixes: foo.constprop.0, foo.isra.1, foo.part.2 all match foo.
func hitStrip(sym string) string {
	for _, s := range []string{".constprop.", ".isra.", ".part."} {
		sym, _, _ = strings.Cut(sym, s)
	}
	return sym
}

// hitDigest is the XBE section digest: SHA-1 over the raw size (u32 LE), then the raw bytes.
func hitDigest(raw []byte) [20]byte {
	h := sha1.New()
	binary.Write(h, binary.LittleEndian, uint32(len(raw)))
	h.Write(raw)
	return [20]byte(h.Sum(nil))
}

// armHits writes an armed copy of xbe: each function in funcs starts with `call dv_hit_stub`
// (E8 rel32) and dv_hit holds its va and original 5 bytes. The input file is never written.
// If the .cave header holds the valid digest of its section, the copy's digest is recomputed.
func armHits(xbe, nm string, funcs []string) (*hitArm, error) {
	img, err := os.ReadFile(xbe)
	if err != nil {
		return nil, err
	}
	symsList, err := readNM(nm)
	if err != nil {
		return nil, err
	}
	if len(img) < 0x124 || string(img[:4]) != "XBEH" {
		return nil, fmt.Errorf("%s: not an XBE image", xbe)
	}
	secs := parseXBESections(img)
	ci := slices.IndexFunc(secs, func(s XSection) bool { return s.Name == ".cave" })
	if ci < 0 {
		return nil, fmt.Errorf("%s: no .cave section", xbe)
	}
	cave := secs[ci]
	le := binary.LittleEndian
	h, cva, raw, rs := cave.hdrOff, cave.VA, cave.Raw, cave.RawSize
	if uint64(raw)+uint64(rs) > uint64(len(img)) {
		return nil, fmt.Errorf("%s: .cave runs past the end of the file", xbe)
	}
	sec := img[raw : raw+rs]
	off := func(va, n uint32) (uint32, bool) { // offset in sec of [va, va+n), if all of it is in the file
		return va - cva, va >= cva && uint64(va-cva)+uint64(n) <= uint64(rs)
	}
	var tva, stub uint32
	var addrs []uint32
	want := map[string]bool{}
	for _, f := range funcs {
		if !strings.HasPrefix(f, "dv_hit") { // the probe itself cannot be probed
			want[f] = true
		}
	}
	byName := map[string][]uint32{}
	for _, s := range symsList {
		switch s.Name {
		case "dv_hit":
			tva = s.Addr
		case "dv_hit_stub":
			stub = s.Addr
		}
		addrs = append(addrs, s.Addr)
		if b := hitStrip(s.Name); want[b] && isCodeSym(s) {
			byName[b] = append(byName[b], s.Addr)
		}
	}
	to, ok := off(tva, hitTblLen)
	_, stubOK := off(stub, 1)
	if tva == 0 || stub == 0 || !ok || !stubOK {
		return nil, fmt.Errorf("%s: dv_hit/dv_hit_stub missing or outside the file's .cave bytes (dev build?)", xbe)
	}
	d0 := hitDigest(sec)
	digOK := h+0x38 <= len(img) && bytes.Equal(img[h+0x24:h+0x38], d0[:])
	slices.Sort(addrs)
	room := func(va uint32) bool {
		i, _ := slices.BinarySearch(addrs, va+1) // first symbol past va
		return i == len(addrs) || addrs[i]-va >= 5
	}

	a := &hitArm{TableVA: tva}
	done := map[uint32]bool{}
	for i, f := range funcs {
		if slices.Contains(funcs[:i], f) {
			continue
		}
		vas := byName[f]
		slices.Sort(vas)
		armed := false
		for _, va := range vas {
			o, in := off(va, 5)
			if done[va] || !in || !room(va) || len(a.VAs) == hitN {
				continue
			}
			e := sec[to+4+uint32(len(a.VAs))*hitEnt:]
			le.PutUint32(e, va)
			copy(e[4:8], sec[o:o+4])
			e[8], e[9] = sec[o+4], 0
			sec[o] = 0xE8
			le.PutUint32(sec[o+1:], stub-(va+5))
			done[va], armed = true, true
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
	a.Path = filepath.Join(dir, filepath.Base(xbe))
	if err := os.WriteFile(a.Path, img, 0o644); err != nil {
		os.RemoveAll(dir)
		return nil, err
	}
	return a, nil
}

// mark records, from a dv_hit read-back (at least 4+n*12 bytes), which armed names ran.
// A name armed at several VAs (clones) counts as run if any of them ran.
func (a *hitArm) mark(tbl []byte, ran map[string]bool) error {
	le := binary.LittleEndian
	if n := len(a.VAs); len(tbl) < 4+n*hitEnt || le.Uint32(tbl) != uint32(n) {
		return fmt.Errorf("dv_hit does not hold the armed table (running build not the armed copy?)")
	}
	for i, va := range a.VAs {
		e := tbl[4+i*hitEnt:]
		if le.Uint32(e) != va {
			return fmt.Errorf("dv_hit.e[%d].va = %#x, armed %#x", i, le.Uint32(e), va)
		}
		ran[a.Names[i]] = ran[a.Names[i]] || e[9] != 0
	}
	return nil
}

// split lists the armed names that ran and those that did not, in arming order.
func (a *hitArm) split(ran map[string]bool) (hit, missed []string) {
	hit = []string{}
	for i, n := range a.Names {
		if i > 0 && a.Names[i-1] == n {
			continue
		} else if ran[n] {
			hit = append(hit, n)
		} else {
			missed = append(missed, n)
		}
	}
	return hit, missed
}
