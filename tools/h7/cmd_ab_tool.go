package main

import (
	"context"
	"encoding/json"
	"flag"
	"io"
	"math"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"time"
)

type abSample struct {
	exit  int
	cpuMS float64
	rssKB float64
}

type abRunner func(ctx context.Context, bin string, args []string) (abSample, error)

func init() {
	measurers = append(measurers, measureToolAB)
	register(&Cmd{
		Name:  "ab-tool",
		Short: "per-executable interleaved A/B CPU & peak-RSS benchmark (#1103)",
		Usage: "h7 ab-tool --tool <name> --base-bin <A> --head-bin <B> --workload <name> [--samples 3] [--base-sha <sha>] [--head-sha <sha>] [--out <file>] -- [args...]",
		Help: `
Runs interleaved A/B pairs (A/B, B/A, ...) of two builds of one PC-side tool executable
with identical argv, verifying exit-code parity and measuring process-tree CPU ms and peak RSS KB.
Writes H7_STATE/receipts/tool_ab_<tool>_<short(head_sha)>.json (or --out) for that tool's
isolated ratchet rows (tools/cpu/<tool>, tools/mem/<tool>) and tools/code/<tool> Pareto credit.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			tool := fs.String("tool", "", "tool executable name (e.g. h7, xbx, oxosbuild, xbepack)")
			baseBin := fs.String("base-bin", "", "path to base (A) binary")
			headBin := fs.String("head-bin", "", "path to head (B) binary")
			workload := fs.String("workload", "", "workload identifier")
			baseSHA := fs.String("base-sha", "", "base commit SHA (default: git merge-base origin/main HEAD)")
			headSHA := fs.String("head-sha", "", "head commit SHA (default: git rev-parse HEAD)")
			samples := fs.Int("samples", 3, "number of interleaved A/B pairs (>= 3)")
			outPath := fs.String("out", "", "receipt output path (default: H7_STATE/receipts/tool_ab_<tool>_<short(head)>.json)")
			return func(c *Ctx, pos []string) int {
				return runABToolCmd(c, *tool, *baseBin, *headBin, *workload, *baseSHA, *headSHA, *outPath, *samples, pos, execABSample)
			}
		},
	})
}

func medianVal(xs []float64) float64 {
	if len(xs) == 0 {
		return 0
	}
	cp := slices.Clone(xs)
	slices.Sort(cp)
	m := len(cp) / 2
	if len(cp)%2 == 1 {
		return cp[m]
	}
	return (cp[m-1] + cp[m]) / 2
}

func madVal(xs []float64) float64 {
	if len(xs) < 2 {
		return 0
	}
	med := medianVal(xs)
	dev := make([]float64, len(xs))
	for i, x := range xs {
		dev[i] = math.Abs(x - med)
	}
	return medianVal(dev)
}

func execABSample(ctx context.Context, bin string, args []string) (abSample, error) {
	var m cpuMeter
	ctx = withMeter(ctx, &m)
	cmd := exec.CommandContext(ctx, bin, args...)
	cmd.Stdout, cmd.Stderr = io.Discard, io.Discard
	err := runTracked(ctx, cmd)
	code := 0
	if err != nil {
		if ee, ok := err.(*exec.ExitError); ok {
			code, err = ee.ExitCode(), nil
		}
	}
	return abSample{exit: code, cpuMS: m.seconds() * 1000, rssKB: float64(m.rssKB.Load())}, err
}

func runToolAB(ctx context.Context, tool, baseBin, headBin, workload, baseSHA, headSHA string, samples int, args []string, run abRunner) (toolReceipt, error) {
	r := toolReceipt{
		Mode: "ab", Tool: tool, BaseSHA: baseSHA, HeadSHA: headSHA,
		Workload: workload, ArgvHash: toolArgvHash(workload, args...), ExitMatch: true, Samples: samples,
	}
	bCPU, hCPU := make([]float64, 0, samples), make([]float64, 0, samples)
	bRSS, hRSS := make([]float64, 0, samples), make([]float64, 0, samples)
	for i := range samples {
		var bs, hs abSample
		var err error
		if i%2 == 0 {
			if bs, err = run(ctx, baseBin, args); err != nil {
				return r, err
			}
			if hs, err = run(ctx, headBin, args); err != nil {
				return r, err
			}
		} else {
			if hs, err = run(ctx, headBin, args); err != nil {
				return r, err
			}
			if bs, err = run(ctx, baseBin, args); err != nil {
				return r, err
			}
		}
		if bs.exit != hs.exit {
			r.ExitMatch = false
		}
		bCPU, hCPU = append(bCPU, bs.cpuMS), append(hCPU, hs.cpuMS)
		bRSS, hRSS = append(bRSS, bs.rssKB), append(hRSS, hs.rssKB)
	}
	r.BaseCPUMS, r.HeadCPUMS = medianVal(bCPU), medianVal(hCPU)
	r.DeltaCPUMS, r.NoiseCPUMS = r.HeadCPUMS-r.BaseCPUMS, max(madVal(bCPU), madVal(hCPU))
	r.BaseRSSKB, r.HeadRSSKB = medianVal(bRSS), medianVal(hRSS)
	r.DeltaRSSKB, r.NoiseRSSKB = r.HeadRSSKB-r.BaseRSSKB, max(madVal(bRSS), madVal(hRSS))
	r.OK = r.ExitMatch && samples >= 3 && r.BaseCPUMS > 0 && r.HeadCPUMS > 0 && r.BaseRSSKB > 0 && r.HeadRSSKB > 0
	return r, nil
}

func runABToolCmd(c *Ctx, tool, baseBin, headBin, workload, baseSHA, headSHA, outPath string, samples int, args []string, run abRunner) int {
	if tool == "" || strings.ContainsAny(tool, "/\\.") || baseBin == "" || headBin == "" || workload == "" || samples < 3 {
		xfp(c.Err, "h7 ab-tool: --tool, --base-bin, --head-bin, --workload required and --samples >= 3\n")
		return ExitRefused
	}
	if outPath == "" {
		if wl, ok := toolWorkloads[tool]; !ok || workload != wl[0] || toolArgvHash(workload, args...) != toolArgvHash(wl[0], wl[1:]...) {
			xfp(c.Err, "h7 ab-tool: non-canonical workload/argv for tool %q (use --out for exploratory runs)\n", tool)
			return ExitRefused
		}
	}
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Minute)
	defer cancel()
	if headSHA == "" || baseSHA == "" {
		if wd, err := os.Getwd(); err == nil {
			if headSHA == "" {
				if out, err := gitIn(ctx, wd, "rev-parse", "HEAD"); err == nil {
					headSHA = trimS(out)
				}
			}
			if baseSHA == "" {
				if out, err := gitIn(ctx, wd, "merge-base", "origin/main", "HEAD"); err == nil {
					baseSHA = trimS(out)
				}
			}
		}
	}
	if baseSHA == "" || headSHA == "" {
		xfp(c.Err, "h7 ab-tool: could not resolve --base-sha / --head-sha\n")
		return ExitRefused
	}
	r, err := runToolAB(ctx, tool, baseBin, headBin, workload, baseSHA, headSHA, samples, args, run)
	if err != nil {
		xfp(c.Err, "h7 ab-tool: %v\n", err)
		return ExitTool
	}
	if outPath == "" {
		outPath = filepath.Join(stateDir(), "receipts", "tool_ab_"+tool+"_"+short(headSHA)+".json")
	}
	if err := os.MkdirAll(filepath.Dir(outPath), 0o755); err != nil {
		xfp(c.Err, "h7 ab-tool: %v\n", err)
		return ExitTool
	}
	b, _ := json.MarshalIndent(r, "", "  ")
	if err := os.WriteFile(outPath, append(b, '\n'), 0o644); err != nil {
		xfp(c.Err, "h7 ab-tool: %v\n", err)
		return ExitTool
	}
	cpuInfo := xsp("%+.1fms(noise %.1f)", r.DeltaCPUMS, r.NoiseCPUMS)
	if r.BaseCPUMS <= 0 || r.HeadCPUMS <= 0 {
		cpuInfo = "UNMEASURED"
	}
	rssInfo := xsp("%+.0fKB(noise %.0f)", r.DeltaRSSKB, r.NoiseRSSKB)
	if r.BaseRSSKB <= 0 || r.HeadRSSKB <= 0 {
		rssInfo = "UNMEASURED"
	}
	xfp(c.Out, "tool-ab %s/%s (%s): ok=%v exit_match=%v cpu=%s rss=%s -> %s\n",
		tool, workload, short(headSHA), r.OK, r.ExitMatch, cpuInfo, rssInfo, outPath)
	if !r.OK {
		return ExitFail
	}
	return ExitPass
}

// measureToolAB fills per-executable tools/cpu/<tool> (ms) and tools/mem/<tool> (KB) from matching receipts (#1103).
func measureToolAB(_ context.Context, e *Env, m *vals) error {
	seen := sxSet{}
	for _, mp := range []map[string]int64{m.head, m.base} {
		for k := range mp {
			if strings.HasPrefix(k, "tools/code/") && strings.Count(k, "/") == 2 {
				seen[strings.TrimPrefix(k, "tools/code/")] = true
			}
		}
	}
	for tool := range seen {
		wl, ok := toolWorkloads[tool]
		if !ok {
			continue
		}
		r, _, err := readToolReceipt(tool, e.Head)
		if err != nil || !r.OK || !r.ExitMatch || !strings.EqualFold(r.Mode, "ab") ||
			r.Tool != tool || r.Samples < 3 || r.Workload != wl[0] ||
			r.ArgvHash != toolArgvHash(wl[0], wl[1:]...) ||
			r.BaseCPUMS <= 0 || r.HeadCPUMS <= 0 || r.BaseRSSKB <= 0 || r.HeadRSSKB <= 0 ||
			(r.BaseSHA != e.MergeBase && r.BaseSHA != short(e.MergeBase)) ||
			(r.HeadSHA != e.Head && r.HeadSHA != short(e.Head)) {
			continue
		}
		m.base["tools/cpu/"+tool] = int64(math.Round(r.BaseCPUMS))
		m.head["tools/cpu/"+tool] = int64(math.Round(r.HeadCPUMS))
		m.base["tools/mem/"+tool] = int64(math.Round(r.BaseRSSKB))
		m.head["tools/mem/"+tool] = int64(math.Round(r.HeadRSSKB))
	}
	return nil
}
