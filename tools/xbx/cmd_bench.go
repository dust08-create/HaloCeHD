package main

import (
	"bufio"
	"bytes"
	"crypto/sha1"
	"encoding/binary"
	"encoding/json"
	"flag"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strconv"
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
		Usage: "xbx --ticket N bench [--scenes a,b] [--samples N] [--frames N] [--ram-cap-mb 118] [--base FILE --head FILE [--cover-funcs a,b | --cover-file F]]",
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
  --cover-funcs    A/B only: arm one-shot entry probes (#964) for these functions in a copy of
                   --head (never --base), and report hit_funcs / missed_funcs / unarmed_funcs
  --cover-file F   the same, from a JSON list, {"changed_funcs": [...]}, or one name per line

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
			coverFuncs := fs.String("cover-funcs", "", "A/B: functions to arm in --head and report as hit or missed")
			coverFile := fs.String("cover-file", "", "A/B: file listing functions to arm (JSON list, changed_funcs, or lines)")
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
				funcs, err := hitCoverList(*coverFuncs, *coverFile)
				if err != nil {
					return c.Refuse("bad-file", err.Error(), nil)
				}
				if len(funcs) > 0 && *headXBE == "" {
					return c.Refuse("usage", "--cover-funcs/--cover-file need A/B mode: only an uploaded --head can be armed", nil)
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
				var arm *hitArm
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
						local := pair[0]
						if i == 1 && len(funcs) > 0 {
							// The .nm that h7 build writes beside the .xbe names the armed sites.
							if arm, err = armHits(local, strings.TrimSuffix(local, ".xbe")+".nm", funcs); err != nil {
								return c.Refuse("bad-file", err.Error(), nil)
							}
							defer os.RemoveAll(filepath.Dir(arm.Path))
							local = arm.Path
						}
						fl, err := localFiles(local, pair[1], false)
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
					var cover string
					ran := map[string]bool{}
					emit := func(detail string, base *BenchBuild, head BenchBuild, extra map[string]any) int {
						c.Detail = detail
						m := map[string]any{"ok": head.RAMOK, "ram_cap_mb": *ramCap, "samples": *samples, "frames": *frames, "ram_ok": head.RAMOK}
						if *headSHA != "" {
							m["head_sha"] = *headSHA
						}
						for k, v := range extra {
							m[k] = v
						}
						c.Emit(m, formatBench(base, head, *samples, *frames, *ramCap)+cover)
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
					extra := map[string]any{"mode": "ab", "base": baseRes, "head": headRes, "delta_ms": dMS, "delta_ram_mb": dRAM}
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
					return emit(fmt.Sprintf("delta=%+.2fms ram=%.1fMB", dMS, headRes.PeakRAMMB), &baseRes, headRes, extra)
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
	poll, maxb, err := s.telemCfg()
	if err != nil {
		return nil, 0, err
	}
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
	v, bad, err := s.X.peekU32s(ramAddrs[:], s.Soon())
	if err != nil {
		return nil, 0, err
	}
	if bad >= 0 {
		return nil, 0, fmt.Errorf("peak RAM peek failed at %#x", ramAddrs[bad])
	}
	mb, err := calcReleasePeakRAMMB(v[0], v[1], v[2], v[3], v[4])
	return us, mb, err
}

// readHits peeks dv_hit after a head pass, in hitChunk pieces, and adds the armed names that
// ran to ran (the union over passes: every relaunch reloads the armed file).
func (s *Session) readHits(a *hitArm, ran map[string]bool) error {
	var tbl []byte
	for len(tbl) < 4+len(a.VAs)*hitEnt {
		at := a.TableVA + uint32(len(tbl))
		reps, err := s.X.Peek([]PeekReq{{at, hitChunk}}, s.Soon())
		if err != nil {
			return err
		}
		if len(reps) != 1 || reps[0].Status != 0 || len(reps[0].Data) < hitChunk {
			return fmt.Errorf("dv_hit peek failed at %#x", at)
		}
		tbl = append(tbl, reps[0].Data[:hitChunk]...)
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

// #964 slice 2: arm one-shot entry probes (src/dev/hit.c) in a copy of a dev .xbe, and read
// dv_hit back after the run. The layout below is pinned by the _Static_asserts in hit.c.

const (
	hitN      = 160 // DV_HIT_N
	hitEnt    = 12  // sizeof(struct dv_hit_ent): va u32, o4 u32, o1 u8, hit u8, pad u16
	hitTblLen = 4 + hitN*hitEnt
	hitChunk  = 481 // peek size: divides hitTblLen, so a chunked read never runs past the table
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
	seen, res := map[string]bool{}, []string(nil)
	for _, n := range out {
		if n = strings.TrimSpace(n); n != "" && !seen[n] {
			seen[n] = true
			res = append(res, n)
		}
	}
	return res, nil
}

// hitStrip drops GCC clone suffixes: foo.constprop.0, foo.isra.1, foo.part.2 all match foo.
func hitStrip(sym string) string {
	for _, s := range []string{".constprop.", ".isra.", ".part."} {
		if i := strings.Index(sym, s); i >= 0 {
			sym = sym[:i]
		}
	}
	return sym
}

// hitReadNM parses `nm` output ("ADDR [SIZE] TYPE NAME") into name -> VA.
func hitReadNM(path string) (map[string]uint32, error) {
	b, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	m := map[string]uint32{}
	sc := bufio.NewScanner(bytes.NewReader(b))
	for sc.Scan() {
		f := strings.Fields(sc.Text())
		if len(f) < 3 {
			continue
		}
		if v, err := strconv.ParseUint(f[0], 16, 32); err == nil {
			m[f[len(f)-1]] = uint32(v)
		}
	}
	return m, sc.Err()
}

// hitCave finds the .cave section header in an XBE image and returns its file offset.
func hitCave(img []byte) (int, error) {
	le := binary.LittleEndian
	if len(img) < 0x124 || string(img[:4]) != "XBEH" {
		return 0, fmt.Errorf("not an XBE image")
	}
	base, n, hdrs := le.Uint32(img[0x104:]), int(le.Uint32(img[0x11C:])), le.Uint32(img[0x120:])-le.Uint32(img[0x104:])
	for i := 0; i < n; i++ {
		h := int(hdrs) + i*56
		if h+56 > len(img) {
			break
		}
		no := int(le.Uint32(img[h+0x14:]) - base)
		if no >= 0 && no+6 <= len(img) && string(img[no:no+6]) == ".cave\x00" {
			return h, nil
		}
	}
	return 0, fmt.Errorf("no .cave section")
}

// hitDigest is the XBE section digest: SHA-1 over the raw size (u32 LE), then the raw bytes.
func hitDigest(raw []byte) [20]byte {
	h := sha1.New()
	binary.Write(h, binary.LittleEndian, uint32(len(raw)))
	h.Write(raw)
	var d [20]byte
	copy(d[:], h.Sum(nil))
	return d
}

// armHits writes an armed copy of xbe: each function in funcs starts with `call dv_hit_stub`
// (E8 rel32) and dv_hit holds its va and original 5 bytes. The input file is never written.
// If the .cave header holds the valid digest of its section, the copy's digest is recomputed.
func armHits(xbe, nm string, funcs []string) (*hitArm, error) {
	img, err := os.ReadFile(xbe)
	if err != nil {
		return nil, err
	}
	syms, err := hitReadNM(nm)
	if err != nil {
		return nil, err
	}
	h, err := hitCave(img)
	if err != nil {
		return nil, fmt.Errorf("%s: %v", xbe, err)
	}
	le := binary.LittleEndian
	cva, raw, rs := le.Uint32(img[h+4:]), le.Uint32(img[h+0xC:]), le.Uint32(img[h+0x10:])
	if uint64(raw)+uint64(rs) > uint64(len(img)) {
		return nil, fmt.Errorf("%s: .cave runs past the end of the file", xbe)
	}
	sec := img[raw : raw+rs]
	off := func(va, n uint32) (uint32, bool) { // offset in sec of [va, va+n), if all of it is in the file
		return va - cva, va >= cva && uint64(va-cva)+uint64(n) <= uint64(rs)
	}
	tva, stub := syms["dv_hit"], syms["dv_hit_stub"]
	to, ok := off(tva, hitTblLen)
	if tva == 0 || stub == 0 || !ok {
		return nil, fmt.Errorf("%s: dv_hit/dv_hit_stub missing, or dv_hit not in the file's .cave bytes (dev build?)", xbe)
	}
	d0 := hitDigest(sec)
	digOK := bytes.Equal(img[h+0x24:h+0x38], d0[:])

	// Every symbol address, sorted, to find how far the next one is.
	var addrs []uint32
	want := map[string]bool{}
	for _, f := range funcs {
		want[f] = true
	}
	byName := map[string][]uint32{}
	for s, va := range syms {
		addrs = append(addrs, va)
		if b := hitStrip(s); want[b] {
			byName[b] = append(byName[b], va)
		}
	}
	sort.Slice(addrs, func(i, j int) bool { return addrs[i] < addrs[j] })
	room := func(va uint32) bool {
		i := sort.Search(len(addrs), func(i int) bool { return addrs[i] > va })
		return i == len(addrs) || addrs[i]-va >= 5
	}

	a := &hitArm{TableVA: tva}
	done, seen := map[uint32]bool{}, map[string]bool{}
	for _, f := range funcs {
		if seen[f] {
			continue
		}
		seen[f] = true
		vas := byName[f]
		if strings.HasPrefix(f, "dv_hit") { // the probe itself cannot be probed
			vas = nil
		}
		sort.Slice(vas, func(i, j int) bool { return vas[i] < vas[j] })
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
