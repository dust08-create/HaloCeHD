package main

import (
	"cmp"
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"maps"
	"os"
	P "path/filepath"
	"regexp"
	"slices"
	S "strings"
	"time"

	"halo720/tools/ratchet"
)

func init() {
	register(&Cmd{
		Name:  "merge",
		Short: "merge a reviewed, gated ticket branch into main (replaces pm_merge.sh)",
		Usage: "h7 merge TICKET [BRANCH]",
		Help: `
The PM's merge (#875), run from anywhere under the project folder; it stops at the first failure and keeps the branch.
Needs an independent review on the ticket's PR (an APPROVED PR review, or a PR review or comment containing
REVIEW: OK, at or after the branch head's commit time; read via gh) and wt/TICKET at origin/BRANCH; gates the merge result (H7_TICKET set), opens the PR, merges, installs h7.exe and xbx.exe, removes worktree and branch, closes the ticket and its parent.
Exit 0 merged, 2 refused, 1 gate FAIL, 4 tool. Example: h7 merge 875          h7 merge 875 task/875-merge`,
		Run: func(c *Ctx, pos []string) int {
			if len(pos) < 1 || len(pos) > 2 {
				xfp(c.Out, "h7 merge: REFUSED  usage: h7 merge TICKET [BRANCH]\n")
				return ExitRefused
			}
			root, _ := os.Getwd()
			for ; !dirExists(P.Join(root, "HaloCeHD")) && P.Dir(root) != root; root = P.Dir(root) {
			}
			return (&merger{c: c, root: root, ticket: S.TrimPrefix(pos[0], "#"), branch: S.Join(pos[1:], ""), run: mergeRun, gate: realGate}).do(context.Background())
		},
	})
}

// merger is one merge. run and gate are the seams the test replaces; everything else is the real flow.
type merger struct {
	c                    *Ctx
	root, ticket, branch string                                                           // root: the project folder, HaloCeHD, wt/, toolchain/
	run                  func(context.Context, string, string, ...string) (string, error) // trimmed stdout
	gate                 func(context.Context, *Ctx, string, string) (int, error)
}

func mergeRun(ctx context.Context, dir, name string, args ...string) (string, error) {
	o, e, err := runCmd(ctx, dir, nil, name, args...)
	if err != nil {
		err = xef("%s %s: %v: %s", name, S.Join(args, " "), err, trimS(e))
	}
	return trimS(o), err
}

// realGate is `h7 gate --merge` in wt for the ticket: the same flow, in this process (the seat is held by main).
func realGate(ctx context.Context, c *Ctx, wt, ticket string) (int, error) {
	os.Setenv("H7_TICKET", ticket)
	code := runVerdict(c, ModeGate, opts{dir: wt, base: defaultBase, merge: true}, nil)
	if code == ExitPass && oxosKernelGate(ctx, c, wt, defaultBase, "HEAD") != ExitPass {
		return ExitFail, nil
	}
	return code, nil
}

type prReview struct {
	State, Body string
	SubmittedAt time.Time
}
type prComment struct {
	Body      string
	CreatedAt time.Time
}

func hasReviewOKLine(body string) bool {
	return slices.ContainsFunc(S.Split(normNL(body), "\n"), func(l string) bool { return S.EqualFold(S.TrimSpace(l), "REVIEW: OK") })
}

func prReviewOK(reviews []prReview, comments []prComment, since time.Time) bool {
	return slices.ContainsFunc(reviews, func(r prReview) bool {
		st := S.ToUpper(r.State)
		return !r.SubmittedAt.Before(since) && (st == "APPROVED" || (st != "CHANGES_REQUESTED" && st != "DISMISSED" && hasReviewOKLine(r.Body)))
	}) || slices.ContainsFunc(comments, func(c prComment) bool {
		return !c.CreatedAt.Before(since) && hasReviewOKLine(c.Body)
	})
}

// prReviewed reads the branch's PR reviews and comments through the run seam (gh in production, a table
// in tests, so no test hits the network). Returns (true, "") on a valid review, or (false, detail).
func (m *merger) prReviewed(ctx context.Context, since string) (bool, string) {
	sinceT, err := time.Parse(time.RFC3339, since)
	if err != nil {
		return false, xsp("invalid head commit time %q: %v", since, err)
	}
	out, err := m.run(ctx, m.root, "gh", "pr", "view", m.branch, "--json", "reviews,comments", "-R", repoSlug)
	if err != nil {
		return false, "gh pr view failed: " + err.Error()
	}
	var v struct {
		Reviews  []prReview
		Comments []prComment
	}
	if err := json.Unmarshal([]byte(out), &v); err != nil {
		return false, "invalid gh pr view JSON: " + err.Error()
	}
	return prReviewOK(v.Reviews, v.Comments, sinceT), ""
}

const (
	hwRAMBandKB                                            = 16
	hwRAMCapMB, hwRAMBandMB, hwMinNoiseMS, hwMaxGPUNoiseMS = 118.0, float64(hwRAMBandKB) / 1024, 0.5, 1.0
	hwRAMBankKey                                           = "hw/ram_kb/bank"
)

type hwScene struct {
	Scene      string
	MedianMS   float64 `json:"median_ms"`
	CPUMS      float64 `json:"cpu_ms"` // #993: median CPU active ms; 0 = not reported (older receipt)
	CPUNoiseMS float64 `json:"cpu_noise_ms"`
	GPUMS      float64 `json:"gpu_ms"` // #1103: median GPU ms; 0 = not reported
	GPUNoiseMS float64 `json:"gpu_noise_ms"`
	NoiseMS    float64 `json:"noise_ms"`
	PeakRAMMB  float64 `json:"peak_ram_mb"`
}

type hwBuild struct {
	NoiseMS   float64 `json:"noise_ms"`
	PeakRAMMB float64 `json:"peak_ram_mb"`
	Scenes    []hwScene
}

type hwSceneDelta struct {
	Scene      string  `json:"scene"`
	NoiseMS    float64 `json:"noise_ms"`
	CPUNoiseMS float64 `json:"cpu_noise_ms"`
	GPUNoiseMS float64 `json:"gpu_noise_ms"`
}

type hwReceipt struct {
	OK          bool
	RAMOK       bool `json:"ram_ok"`
	MemPressure bool `json:"mem_pressure"`
	Mode        string
	HeadSHA     string  `json:"head_sha"`
	PeakRAMMB   float64 `json:"peak_ram_mb"`
	NoiseMS     float64 `json:"noise_ms"`
	DeltaMS     float64 `json:"delta_ms"`
	DeltaRAMMB  float64 `json:"delta_ram_mb"`
	Base, Head  *hwBuild
	Scenes      []hwScene
	SceneDeltas []hwSceneDelta `json:"scene_deltas"`
	HitFuncs    []string       `json:"hit_funcs"`
	MissedFuncs []string `json:"missed_funcs"`
	// #1099 slice 2a branch coverage (xbx bench --cov-branch-*): changed
	// lines the dev build executed / did not, and dropped coverage sites.
	HitBlocks    []string `json:"hit_blocks"`
	MissedBlocks []string `json:"missed_blocks"`
	CovOverflow  uint32   `json:"cov_overflow"`
	CovTableHits int      `json:"cov_table_hits"`
}

func toolWaived(approvals []byte, ticket, tool string) bool {
	want, wantT := S.ToLower(tool), "#"+S.ToLower(ticket)
	return slices.ContainsFunc(S.Split(normNL(string(approvals)), "\n"), func(l string) bool {
		f := S.Fields(S.ToLower(l))
		return len(f) > 0 && f[0] == "tool-waive" && (len(f) == 1 || f[1] == want || (ticket != "" && f[1] == wantT))
	})
}

func workloadTool(pkg string) string {
	if pkg == "ratchet" {
		return "h7"
	}
	if len(toolWorkloads[pkg]) > 0 {
		return pkg
	}
	return ""
}

func hwWaived(ctx context.Context, repo, ticket string, prefixes ...string) bool {
	g, a := ownerTexts(ctx, &Env{Root: repo}, ticket)
	return hwWaivedFrom(g, a, ticket, prefixes...)
}

func hwWaivedFrom(grants, approvals []byte, ticket string, prefixes ...string) bool {
	if slices.ContainsFunc(S.Split(normNL(string(approvals)), "\n"), func(l string) bool {
		s := S.ToLower(S.TrimSpace(l))
		return slices.ContainsFunc(prefixes, func(p string) bool { return S.HasPrefix(s, p) })
	}) {
		return true
	}
	return slices.Contains(prefixes, "hw-waive") && slices.ContainsFunc(S.Split(normNL(string(grants)), "\n"), func(l string) bool {
		f := S.Split(S.TrimSpace(l), "\t")
		return len(f) >= 3 && f[1] == ticket && (S.HasPrefix(f[2], "hw/") || S.HasPrefix(f[2], "xbe/bench"))
	})
}

func hwReg(label, what string, dMS, noise, dRAM float64) string {
	if band := max(2*noise, hwMinNoiseMS); dMS > band {
		return xsp("%s%s regressed %+.2f ms (band %.2f ms)", label, what, dMS, band)
	}
	if dRAM > hwRAMBandMB {
		return xsp("%speak RAM regressed %+.0f KB (band %d KB)", label, dRAM*1024, hwRAMBandKB)
	}
	return ""
}

func readReceiptJSON[T any](prefix, g string) (r T, path string, err error) {
	path = P.Join(stateDir(), "receipts", prefix+short(g)+".json")
	b, err := os.ReadFile(path)
	if err != nil && short(g) != g {
		if b2, err2 := os.ReadFile(P.Join(stateDir(), "receipts", prefix+g+".json")); err2 == nil {
			b, err = b2, nil
		}
	}
	return r, path, errors.Join(err, json.Unmarshal(b, &r))
}

func readHWReceipt(g string) (hwReceipt, string, error) { return readReceiptJSON[hwReceipt]("", g) }
func readHWMemPressReceipt(g string) (hwReceipt, string, error) {
	path := P.Join(stateDir(), "receipts", short(g)+"_mempress.json")
	b, err := os.ReadFile(path)
	if err != nil && short(g) != g {
		if b2, err2 := os.ReadFile(P.Join(stateDir(), "receipts", g+"_mempress.json")); err2 == nil {
			b, err = b2, nil
		}
	}
	var r hwReceipt
	return r, path, errors.Join(err, json.Unmarshal(b, &r))
}
func readToolReceipt(tool, g string) (toolReceipt, string, error) {
	return readReceiptJSON[toolReceipt]("tool_ab_"+tool+"_", g)
}
func shaMatch(got, want string) bool {
	return want != "" && got != "" && (got == want || got == short(want))
}
func hwMatchesHead(r *hwReceipt, g string) bool { return shaMatch(r.HeadSHA, g) }
func hwHeadScenes(r *hwReceipt) ([]hwScene, float64) {
	if r.Head != nil {
		return r.Head.Scenes, max(r.PeakRAMMB, r.Head.PeakRAMMB)
	}
	return r.Scenes, r.PeakRAMMB
}

// hwInspect checks r against hard RAM caps and A/B regressions, and returns any Pareto win reason (#965).
func hwInspect(r *hwReceipt, vals map[string]int64) (capErr, regErr, win string) {
	scenes, peak := hwHeadScenes(r)
	if peak > hwRAMCapMB {
		return xsp("hardware receipt peak_ram_mb=%.2f exceeds hard Release cap %.1f MB", peak, hwRAMCapMB), "", ""
	}
	for _, sc := range scenes {
		if sc.PeakRAMMB > hwRAMCapMB {
			return xsp("hardware receipt scene %s peak_ram_mb=%.2f exceeds hard Release cap %.1f MB", sc.Scene, sc.PeakRAMMB, hwRAMCapMB), "", ""
		}
	}
	// wins holds the best frame, peak RAM, CPU and GPU deltas past their bars; any regression returns before a win counts.
	// Runtime RAM growth past hwRAMBandMB is allowed (within the 118 MB hard cap) when a perf win spends banked RAM.
	noise, wins, ramGrow, ramWhy := r.NoiseMS, [4]float64{}, 0.0, ""
	noteRAM := func(d float64, why string) {
		if d > ramGrow {
			ramGrow, ramWhy = d, why
		}
	}
	winCheck := func(dMS, dRAM, n float64) {
		if dMS <= -max(2*n, hwMinNoiseMS) {
			wins[0] = min(wins[0], dMS)
		}
		if dRAM <= -hwRAMBandMB {
			wins[1] = min(wins[1], dRAM)
		}
	}
	if r.Base != nil && r.Head != nil {
		noise = max(noise, r.Base.NoiseMS, r.Head.NoiseMS)
		byName := map[string]hwScene{}
		for _, bs := range r.Base.Scenes {
			byName[bs.Scene] = bs
		}
		for _, hs := range r.Head.Scenes {
			bs, ok := byName[hs.Scene]
			n := max(bs.NoiseMS, hs.NoiseMS)
			if ok {
				dMS, dRAM := hs.MedianMS-bs.MedianMS, hs.PeakRAMMB-bs.PeakRAMMB
				regErr = cmp.Or(regErr, hwReg("scene "+hs.Scene+" ", "frame time", dMS, n, 0))
				noteRAM(dRAM, hwReg("scene "+hs.Scene+" ", "", 0, 0, dRAM))
				// #993: CPU active time gates too, so a CPU regression cannot hide
				// behind a GPU-bound scene; only when both sides report cpu_ms.
				if bs.CPUMS > 0 && hs.CPUMS > 0 {
					cn, d := max(n, bs.CPUNoiseMS, hs.CPUNoiseMS), hs.CPUMS-bs.CPUMS
					regErr = cmp.Or(regErr, hwReg("scene "+hs.Scene+" ", "cpu time", d, cn, 0))
					if d <= -max(2*cn, hwMinNoiseMS) { // a CPU win on a GPU-bound scene pays too
						wins[2] = min(wins[2], d)
					}
				}
				if bs.GPUMS > 0 && hs.GPUMS > 0 {
					gn, d := max(n, bs.GPUNoiseMS, hs.GPUNoiseMS), hs.GPUMS-bs.GPUMS
					regErr = cmp.Or(regErr, hwReg("scene "+hs.Scene+" ", "gpu time", d, min(gn, hwMaxGPUNoiseMS), 0))
					if d <= -max(2*gn, hwMinNoiseMS) {
						wins[3] = min(wins[3], d)
					}
				} else if bs.GPUMS > 0 || hs.GPUMS > 0 {
					regErr = cmp.Or(regErr, xsp("scene %s gpu_ms missing on one side", hs.Scene))
				}
				winCheck(dMS, dRAM, n)
			}
			bestD := func(k string, v, div float64) float64 {
				if cur := vals[ratchet.Best+k+hs.Scene]; cur > 0 && v > 0 {
					return v - float64(cur)/div
				}
				return 0
			}
			if hwReg("", "frame time", bestD("hw/frame_us/", hs.MedianMS, 1000), n, 0) != "" {
				return "", "low-water regression", ""
			}
			noteRAM(bestD("hw/ram_kb/", hs.PeakRAMMB, 1024), "low-water regression")
		}
	}
	if regErr = cmp.Or(regErr, hwReg("", "frame time", r.DeltaMS, noise, 0)); regErr != "" {
		return "", regErr, ""
	}
	noteRAM(r.DeltaRAMMB, hwReg("", "", 0, 0, r.DeltaRAMMB))
	winCheck(r.DeltaMS, r.DeltaRAMMB, noise)
	if ramGrow > hwRAMBandMB && !(vals[hwRAMBankKey] >= int64(ramGrow*1024+0.5) && (wins[0] < 0 || wins[2] < 0 || wins[3] < 0)) {
		return "", cmp.Or(ramWhy, hwReg("", "", 0, 0, ramGrow)), ""
	}
	for i, f := range []string{"hw-frame(%.2fms)", "hw-ram(%.2fMB)", "hw-cpu(%.2fms)", "hw-gpu(%.2fms)"} {
		if wins[i] < 0 {
			return "", "", xsp(f, wins[i])
		}
	}
	return "", "", ""
}

// hwParetoWin returns a non-empty reason when r proves an A/B Xbox runtime win
// (frame time, peak RAM or CPU time) without any regression or hard-cap violation (#965).
func hwParetoWin(r *hwReceipt, g string, vals map[string]int64) string {
	if r != nil && r.OK && hwMatchesHead(r, g) && (r.Mode == "" || S.EqualFold(r.Mode, "ab")) {
		_, _, win := hwInspect(r, vals)
		return win
	}
	return ""
}

// toolWorkloads pins the canonical A/B workload and argv per PC-side tool executable (#1103).
var toolWorkloads = map[string]sxStrs{
	"h7":        {"h7_gate", "gate", "--merge"},
	"xbx":       {"xbx_help_play", "help", "play"},
	"oxosbuild": {"oxosbuild_clib", "clib", "-src", "."},
	"xbepack":   {"xbepack_help", "--help"},
	"re":        {"re_find", "find", "D3DDevice"},
	"scratch":   {"scratch_help", "--help"},
}

// toolReceipt is a like-for-like interleaved A/B receipt isolated to one PC tool executable (#1103).
type toolReceipt struct {
	OK         bool    `json:"ok"`
	Mode       string  `json:"mode"`
	Tool       string  `json:"tool"`
	BaseSHA    string  `json:"base_sha"`
	HeadSHA    string  `json:"head_sha"`
	Workload   string  `json:"workload"`
	ArgvHash   string  `json:"argv_hash"`
	ExitMatch  bool    `json:"exit_match"`
	Samples    int     `json:"samples"`
	BaseCPUMS  float64 `json:"base_cpu_ms,omitempty"`
	HeadCPUMS  float64 `json:"head_cpu_ms,omitempty"`
	DeltaCPUMS float64 `json:"delta_cpu_ms"`
	NoiseCPUMS float64 `json:"noise_cpu_ms"`
	BaseRSSKB  float64 `json:"base_rss_kb,omitempty"`
	HeadRSSKB  float64 `json:"head_rss_kb,omitempty"`
	DeltaRSSKB float64 `json:"delta_rss_kb"`
	NoiseRSSKB float64 `json:"noise_rss_kb"`
}

func toolArgvHash(w string, args ...string) string {
	s := sha256.Sum256([]byte(w + "\x00" + S.Join(args, "\x00")))
	return xsp("%x", s[:8])
}

func toolReceiptOK(r *toolReceipt, tool, base, head, wantWork, wantArgv string) bool {
	return r != nil && r.OK && r.ExitMatch && r.Samples >= 3 && S.EqualFold(r.Mode, "ab") &&
		tool != "" && r.Tool == tool &&
		wantWork != "" && r.Workload == wantWork && wantArgv != "" && r.ArgvHash == wantArgv &&
		base != "" && r.BaseSHA != "" && (r.BaseSHA == base || r.BaseSHA == short(base)) &&
		head != "" && r.HeadSHA != "" && (r.HeadSHA == head || r.HeadSHA == short(head)) &&
		r.BaseCPUMS > 0 && r.HeadCPUMS > 0 && r.BaseRSSKB > 0 && r.HeadRSSKB > 0
}

// toolParetoWin returns a non-empty reason when r proves a tooling A/B win (CPU or peak RSS)
// with pinned tool, base/head SHAs, expected workload & argv_hash, exit-code parity, and strict Pareto (no regression). Isolated per tool executable (#1103).
func toolParetoWin(r *toolReceipt, tool, base, head, wantWork, wantArgv string) string {
	if !toolReceiptOK(r, tool, base, head, wantWork, wantArgv) || r.DeltaCPUMS > 0 || r.DeltaRSSKB > 0 {
		return ""
	}
	cb, rb := max(2*r.NoiseCPUMS, 5.0), max(2*r.NoiseRSSKB, 512.0)
	if r.DeltaCPUMS <= -cb {
		return xsp("tool-cpu(%.1fms)", r.DeltaCPUMS)
	}
	if r.DeltaRSSKB <= -rb {
		return xsp("tool-mem(%.0fKB)", r.DeltaRSSKB)
	}
	return ""
}

var (
	cFuncRe = regexp.MustCompile(`([A-Za-z_]\w*)\s*\(`)
	cAttrRe = regexp.MustCompile(`__attribute__\s*\(\([^)]*\)\)`)
)

// parseDiffCFuncs extracts sorted, deduplicated C function names touched in a `git diff -U0` under src/*.c (#964).
func parseDiffCFuncs(diff string) (out []string) {
	inC := false
	for l := range S.SplitSeq(normNL(diff), "\n") {
		if S.HasPrefix(l, "+++ ") {
			inC = S.HasSuffix(l, ".c")
		} else if inC {
			cand := ""
			if after, ok := S.CutPrefix(l, "@@ "); ok {
				_, cand, _ = S.Cut(after, "@@")
			} else if len(l) > 1 && l[0] == '+' && S.IndexByte("+ \t#/", l[1]) < 0 && !S.HasSuffix(S.TrimSpace(l), ";") {
				cand = l[1:]
			}
			for _, m := range cFuncRe.FindAllStringSubmatch(cAttrRe.ReplaceAllString(cand, ""), -1) {
				if !S.Contains(" if for while switch return sizeof typeof defined else ", " "+m[1]+" ") {
					out = append(out, m[1])
					break
				}
			}
		}
	}
	slices.Sort(out)
	return slices.Compact(out)
}

func gitDiff(ctx context.Context, repo, base, head, flag, path string) string {
	if base != "" && head != "" {
		if o, err := mergeRun(ctx, repo, "git", "diff", flag, base+".."+head, "--", path); err == nil {
			return o
		}
	}
	return ""
}

// changedCFuncs and kernelTSVChanged are seams tests replace.
var (
	changedCFuncs = func(ctx context.Context, repo, base, head string) []string {
		if o := gitDiff(ctx, repo, base, head, "-U0", "src/"); o != "" {
			return parseDiffCFuncs(o)
		}
		return nil
	}
	kernelTSVChanged = func(ctx context.Context, repo, base, head string) bool {
		return S.TrimSpace(gitDiff(ctx, repo, base, head, "--name-only", "src/recipe/kernel.tsv")) != ""
	}
	changedTools = func(ctx context.Context, repo, base, head string) []string {
		var out []string
		for l := range S.SplitSeq(normNL(gitDiff(ctx, repo, base, head, "--name-only", "tools/")), "\n") {
			if p := S.TrimSpace(l); isToolCode(p) && S.HasSuffix(p, ".go") {
				if d := S.Split(p, "/"); len(d) >= 3 {
					if wt := workloadTool(d[1]); wt != "" {
						out = append(out, wt)
					}
				}
			}
		}
		slices.Sort(out)
		return slices.Compact(out)
	}
	runOxosBuild = func(ctx context.Context, repo string) (string, error) {
		tmp, err := os.MkdirTemp("", "h7-oxos-*")
		if err != nil {
			return "", err
		}
		defer os.RemoveAll(tmp)
		t := P.Join(repo, "tools")
		prog, env := goTool(t)
		b, err := runGo(ctx, t, prog, env, "run", "./oxosbuild", "kernel", "-src", P.Join(repo, "oxos"), "-out", tmp, "-probe1", "1", "-level2", "1", "-version", "0.6.9", "-stamp", "Dec 13 2026 12:00:00")
		return string(b), err
	}
)

func oxosSummary(out string) string {
	var r []string
	for l := range S.SplitSeq(normNL(out), "\n") {
		if l = S.TrimSpace(l); S.HasPrefix(l, "oxoskrnl.flat.exe ") || S.Contains(l, "kept") || S.Contains(l, "page") {
			r = append(r, l)
		}
	}
	return S.Join(r, "; ")
}

func oxosKernelGate(ctx context.Context, c *Ctx, repo, base, head string) int {
	if S.TrimSpace(gitDiff(ctx, repo, base, head, "--name-only", "oxos/kernel/")) == "" {
		return ExitPass
	}
	out, err := runOxosBuild(ctx, repo)
	if err != nil {
		xfp(c.Out, "h7 gate: FAIL oxos-kernel: %v\n%s\n", err, S.TrimSpace(out))
		return ExitFail
	}
	if sum := oxosSummary(out); sum != "" {
		xfp(c.Out, "h7 gate: oxos-kernel: %s\n", sum)
	}
	return ExitPass
}

// filterCaveFuncs keeps only names that are defined text symbols (T/t) in dev .cave (#964).
func filterCaveFuncs(funcs []string, a *artifacts) []string {
	cave := map[string]bool{}
	for _, s := range mapParseNm(string(a.Nm)) {
		if s.isText() && int64(s.addr) >= a.VA && int64(s.addr) < a.VA+a.CaveRS {
			cave[S.Split(s.name, ".")[0]] = true
		}
	}
	return slices.DeleteFunc(slices.Clone(funcs), func(f string) bool {
		return !cave[f] || S.HasPrefix(f, "dv_hit")
	})
}

// covBlocksWhy is the #1099 slice 2a merge refusal for a receipt whose branch
// coverage left changed lines unexecuted, or "" when there is nothing to
// refuse. cov_overflow alone does not refuse: a dropped site can only hide a
// hit, which would already surface as a missed block, so overflow with no
// missed blocks is still complete evidence for the changed lines.
func covBlocksWhy(r *hwReceipt) string {
	if len(r.MissedBlocks) == 0 {
		return ""
	}
	miss := slices.Clone(r.MissedBlocks)
	slices.Sort(miss)
	return xsp("hardware receipt missing branch coverage for [%s] (cov_overflow=%d); rerun xbx bench with --cov-branch-diff/--cov-branch-elf on a --cov-branch dev build (or owner 'hw-waive'/'cover-waive')",
		S.Join(miss, ", "), r.CovOverflow)
}

func checkHWReceipt(ctx context.Context, repo, ticket, g string, rep *Report) string {
	relChanged := rep.ReleaseChanged || kernelTSVChanged(ctx, repo, rep.MergeBase, g) || slices.ContainsFunc(rep.Checks, func(c CheckResult) bool {
		return c.ID == "release" && c.Verdict == VPass && slices.ContainsFunc(c.Info, func(l string) bool {
			return S.HasPrefix(l, "release: ") && !S.HasPrefix(l, "release: identical to main")
		})
	})
	if !relChanged {
		return ""
	}
	r, path, err := readHWReceipt(g)
	switch {
	case err != nil:
		return xsp("release XBE changed: missing/unreadable hardware receipt (%v); run xbx --ticket %s bench --json and save receipt (head_sha=%s) to %s", err, ticket, g, path)
	case !r.OK:
		return xsp("hardware receipt %s has ok=false; fix the console bench failure and rerun xbx --ticket %s bench --json", path, ticket)
	case !hwMatchesHead(&r, g):
		return xsp("stale hardware receipt %s (head_sha=%q, want %s); rerun xbx --ticket %s bench --json on this commit", path, r.HeadSHA, g, ticket)
	}
	waived := func(p ...string) bool { return hwWaived(ctx, repo, ticket, p...) }
	if capErr, reg, _ := hwInspect(&r, readValues()); capErr != "" {
		return capErr
	} else if hb := rep.HWBank; reg != "" && !(hb != nil && hb.Result.Verdict == "PASS") && !waived("hw-waive") {
		return xsp("hardware receipt rejected: %s (add owner 'hw-waive' comment on #%s to waive)", reg, ticket)
	}
	var changed []string
	if rep.ChangedFuncs != nil {
		changed = *rep.ChangedFuncs
	} else {
		changed = changedCFuncs(ctx, repo, rep.MergeBase, g)
	}
	miss := slices.Concat(r.MissedFuncs, changed)
	slices.Sort(miss)
	miss = slices.DeleteFunc(slices.Compact(miss), func(f string) bool { return slices.Contains(r.HitFuncs, f) })
	if len(miss) > 0 && !waived("hw-waive", "cover-waive") {
		return xsp("hardware receipt missing C execution coverage for [%s]; run xbx --ticket %s bench --base <base.xbe> --head <head.xbe> --cover-funcs %s --json (or owner 'hw-waive'/'cover-waive' on #%s)", S.Join(miss, ", "), ticket, S.Join(miss, ","), ticket)
	}
	if why := covBlocksWhy(&r); why != "" && !waived("hw-waive", "cover-waive") {
		return why + xsp(" on #%s", ticket)
	}
	rep.NoRAMBank = waived("no-ram-bank")
	return ""
}

func checkToolReceipts(ctx context.Context, repo, ticket, g string, rep *Report) string {
	var appr []byte
	loaded := false
	for _, tool := range changedTools(ctx, repo, rep.MergeBase, g) {
		wl, why := toolWorkloads[tool], ""
		r, path, err := readToolReceipt(tool, g)
		switch {
		case err != nil:
			why = xsp("tool %s changed: missing/unreadable ab-tool receipt (%v); run h7 ab-tool --tool %s --workload %s ... -> %s", tool, err, tool, wl[0], path)
		case !shaMatch(r.BaseSHA, rep.MergeBase) || !shaMatch(r.HeadSHA, g):
			why = xsp("stale tool receipt %s (base_sha=%q want %s, head_sha=%q want %s); rerun h7 ab-tool --tool %s", path, r.BaseSHA, short(rep.MergeBase), r.HeadSHA, short(g), tool)
		case !toolReceiptOK(&r, tool, rep.MergeBase, g, wl[0], toolArgvHash(wl[0], wl[1:]...)):
			why = xsp("invalid tool receipt %s (ok=%t exit_match=%t samples=%d tool=%q workload=%q); rerun h7 ab-tool --tool %s", path, r.OK, r.ExitMatch, r.Samples, r.Tool, r.Workload, tool)
		default:
			dCPU, dRSS := max(r.DeltaCPUMS, r.HeadCPUMS-r.BaseCPUMS), max(r.DeltaRSSKB, r.HeadRSSKB-r.BaseRSSKB)
			if cb := max(2*r.NoiseCPUMS, 5.0, 0.04*r.BaseCPUMS); dCPU > cb {
				why = xsp("tool %s CPU regressed %+.1fms (band %.1fms)", tool, dCPU, cb)
			} else if rb := max(2*r.NoiseRSSKB, 512.0, 0.04*r.BaseRSSKB); dRSS > rb {
				why = xsp("tool %s RSS regressed %+.0fKB (band %.0fKB)", tool, dRSS, rb)
			}
		}
		if why != "" {
			if !loaded {
				_, appr = ownerTexts(ctx, &Env{Root: repo}, ticket)
				loaded = true
			}
			if !toolWaived(appr, ticket, tool) {
				return why + xsp(" (or owner 'tool-waive %s' on #%s)", tool, ticket)
			}
		}
	}
	return ""
}

// stampWhy is "" when the stamp allows a merge of head g onto main (whose merge base with g is mb), else the reason.
func stampWhy(r *Report, g, main, mb string) string {
	if r.Verdict == VPass && r.Base == defaultBase && r.Merge && r.Head == g && r.BaseSHA == main && r.MergeBase == mb {
		return ""
	}
	return xsp("verdict %s base %s merge %t head %s base_sha %s merge_base %s", r.Verdict, r.Base, r.Merge, r.Head, r.BaseSHA, r.MergeBase)
}

// install builds ./name from tools/ of the checkout into toolchain/bin, by build then rename (the running file may be locked).
func (m *merger) install(ctx context.Context, name string) error {
	p := func(sfx string) string { return P.Join(m.root, "toolchain", "bin", name+sfx) }
	tools := P.Join(m.root, "HaloCeHD", "tools")
	prog, env := goTool(tools)
	if out, err := runGo(ctx, tools, prog, env, "build", "-o", p(".new.exe"), "./"+name); err != nil {
		return xef("go build %s: %v\n%s", name, err, out)
	}
	old, exe := p(".old.exe"), p(".exe")
	os.Remove(old)
	if err := os.Rename(exe, old); err != nil && !os.IsNotExist(err) {
		return err
	}
	err := os.Rename(p(".new.exe"), exe)
	if err != nil {
		os.Rename(old, exe) // never leave the tool missing
	}
	return err
}

// writeValues records what lives outside the repository (main's coverage, adaptive step overrides, and noise-band low-water marks)
// in H7_STATE/values.tsv, the base the budget and cover stages use.
func writeValues(rep *Report) {
	dir := stateDir()
	if dir == "" {
		return
	}
	v, steps := readValues(), readSteps()
	delete(v, "pm/code") // the retired PM-code row (#931): a stale value must not linger as a base
	maps.Copy(v, coverValues(rep))
	setMin := func(k string, n int64) {
		if cur, ok := v[k]; !ok || n < cur {
			v[k] = n
		}
	}
	if rep != nil {
		if rep.Ratchet != nil {
			for _, x := range rep.Ratchet.Rows {
				if x.Backoff {
					steps[x.Key] = ratchet.HalveStep(x.Step)
				}
				if x.Grant > 0 && x.DefaultStep > 0 {
					steps[x.Key] = x.DefaultStep
				}
				if x.Bank != 0 { // banked shrinkage: earn/spend lands only on merge; a spent-to-zero balance stays as 0
					v[x.Key+"/bank"] += x.Bank
				}
				if p := rep.Ratchet.ParentIssue; p != "" {
					ik := ratchet.IssuePrefix + p + "/" + x.Key
					if !rep.Ratchet.IssueSettle && x.IssueDelta != 0 {
						v[ik] += x.IssueDelta
					}
				}
				if x.HasBand && x.Measured && x.Head > 0 {
					bk := ratchet.Best + x.Key
					if _, ok := v[bk]; !ok && x.Base > 0 {
						setMin(bk, x.Base)
					}
					setMin(bk, x.Head)
				}
			}
			if p := rep.Ratchet.ParentIssue; p != "" {
				pfx := ratchet.IssuePrefix + p + "/"
				if rep.Ratchet.IssueSettle {
					for k := range v {
						if S.HasPrefix(k, pfx) {
							delete(v, k)
						}
					}
				} else {
					v[pfx+"_slice"] = 0
				}
			}
		}
		applyBanks(v, rep, setMin)
		if r, _, err := readHWReceipt(rep.Head); err == nil && r.OK && hwMatchesHead(&r, rep.Head) {
			scenes, _ := hwHeadScenes(&r)
			baseBy := map[string]hwScene{}
			if r.Base != nil {
				for _, bs := range r.Base.Scenes {
					baseBy[bs.Scene] = bs
				}
			}
			var maxGrow, minSave, matched int64
			for _, sc := range scenes {
				if sc.Scene == "" {
					continue
				}
				if sc.MedianMS > 0 {
					setMin(ratchet.Best+"hw/frame_us/"+sc.Scene, int64(sc.MedianMS*1000+0.5))
				}
				if headKB := int64(sc.PeakRAMMB*1024 + 0.5); headKB > 0 {
					bk := ratchet.Best + "hw/ram_kb/" + sc.Scene
					if bs, ok := baseBy[sc.Scene]; ok && bs.PeakRAMMB > 0 {
						ref := int64(bs.PeakRAMMB*1024 + 0.5)
						if cur := v[bk]; cur > 0 && cur < ref {
							ref = cur
						}
						maxGrow = max(maxGrow, headKB-ref)
						if matched == 0 || ref-headKB < minSave {
							minSave = ref - headKB
						}
						matched++
					}
					setMin(bk, headKB)
				}
			}
			if rep.HWBank == nil && maxGrow > hwRAMBandKB {
				v[hwRAMBankKey] = max(0, v[hwRAMBankKey]-maxGrow)
				for _, sc := range scenes {
					if sc.Scene != "" && sc.PeakRAMMB > 0 {
						v[ratchet.Best+"hw/ram_kb/"+sc.Scene] = int64(sc.PeakRAMMB*1024 + 0.5)
					}
				}
			} else if rep.HWBank == nil && !rep.NoRAMBank && matched > 0 && minSave >= hwRAMBandKB {
				v[hwRAMBankKey] += minSave
			}
		}
	}
	var lines []string
	for k, n := range v {
		lines = append(lines, xsp("%s\t%d\n", k, n))
	}
	for k, f := range steps {
		lines = append(lines, xsp("%s\t%v\n", ratchet.StepPrefix+k, f))
	}
	slices.Sort(lines)
	os.MkdirAll(dir, 0o755)
	os.WriteFile(P.Join(dir, "values.tsv"), []byte(S.Join(lines, "")), 0o644)
}

func (m *merger) do(ctx context.Context) int {
	T, repo := m.ticket, P.Join(m.root, "HaloCeHD")
	W := P.Join(m.root, "wt", T)
	say := func(f string, a ...any) { xfp(m.c.Out, "h7 merge: "+f+"\n", a...) }
	refuse := func(f string, a ...any) int { say("REFUSED  "+f, a...); return ExitRefused }
	gh := func(args ...string) (string, error) {
		return m.run(ctx, m.root, "gh", append(args, "-R", repoSlug)...)
	}
	issueField := func(id, f string) string { s, _ := gh("issue", "view", id, "--json", f, "-q", "."+f); return s }
	git := func(dir string, args ...string) (string, error) { return m.run(ctx, dir, "git", args...) }
	fail := func(err error) int { say("TOOL  %v", err); return ExitTool }
	if !dirExists(W) {
		return refuse("%s is missing; the gate needs the worktree", W)
	}
	if m.branch == "" {
		b, err := git(W, "rev-parse", "--abbrev-ref", "HEAD")
		if err != nil {
			return fail(err)
		}
		m.branch = b
	}
	B := m.branch
	if _, err := git(repo, "fetch", "-q", "origin"); err != nil {
		return fail(err)
	}
	G, err := git(repo, "rev-parse", "origin/"+B)
	if h, err2 := git(W, "rev-parse", "HEAD"); err != nil || err2 != nil || h != G {
		return refuse("%s is not at origin/%s (%s); push or pull first", W, B, G)
	}
	msgs, _ := git(repo, "log", "--format=%B", "origin/main.."+G)
	if why := parentSliceWhy(msgs); why != "" { // #1222: only settled Closes #N PRs merge into main
		return refuse("%s", why)
	}
	since, _ := git(repo, "log", "-1", "--format=%cI", G)
	if ok, detail := m.prReviewed(ctx, since); !ok {
		if detail != "" {
			detail = " (" + detail + ")"
		}
		return refuse("no independent review on the PR for #%s at or after the head's commit time (%s)%s: an APPROVED PR review, or a PR review or comment with a standalone REVIEW: OK line, comes first", T, since, detail)
	}
	if why := checkPlaytestGate(ctx, git, repo, T, G, since); why != "" {
		return refuse("%s", why)
	}
	if os.Getenv("H7_PR_BODY") == "" {
		if prBody, err := gh("pr", "view", B, "--json", "body", "-q", ".body"); err == nil && S.TrimSpace(prBody) != "" {
			os.Setenv("H7_PR_BODY", prBody)
			defer os.Unsetenv("H7_PR_BODY")
		}
	}
	if code, err := m.gate(ctx, m.c, W, T); err != nil || code != ExitPass {
		say("the gate did not PASS (exit %d %v); not merged, branch kept (conflicts: h7 merge-check --apply in %s)", code, err, W)
		return max(code, 1)
	}
	var rep Report
	sb, err := os.ReadFile(stampPath(W, G))
	if err = errors.Join(err, json.Unmarshal(sb, &rep)); err != nil {
		return refuse("no readable stamp for %s: %v; gate again", short(G), err)
	}
	main, _ := git(repo, "rev-parse", "origin/main")
	mb, _ := git(repo, "merge-base", "origin/main", G)
	if why := stampWhy(&rep, G, main, mb); why != "" {
		return refuse("stamp rejected (%s); gate again", why)
	}
	if why := checkHWReceipt(ctx, repo, T, G, &rep); why != "" {
		return refuse("%s", why)
	}
	banks := bankLines(&rep)
	for _, l := range banks {
		say("%s", l)
	}
	if why := checkToolReceipts(ctx, repo, T, G, &rep); why != "" {
		return refuse("%s", why)
	}
	if st, _ := gh("pr", "view", B, "--json", "state", "-q", ".state"); st != "OPEN" {
		url, err := gh("pr", "create", "--head", B, "--base", "main", "--title", issueField(T, "title"), "--body", "Closes #"+T)
		if err != nil {
			return fail(err)
		}
		say("%s", url)
	}
	if ls, _ := git(repo, "ls-remote", "origin", "refs/heads/main"); !S.HasPrefix(ls, main) {
		return refuse("main moved after the gate; gate again")
	}
	if _, err := gh("pr", "merge", B, "--merge", "--match-head-commit", G); err != nil {
		return fail(err)
	}
	if _, err := git(repo, "pull", "--ff-only", "-q"); err != nil {
		return fail(err)
	}
	for _, n := range []string{"h7", "xbx"} {
		if err := m.install(ctx, n); err != nil {
			say("INSTALL FAILED (%v); rebuild %s by hand", err, n)
		}
	}
	writeValues(&rep)
	if wtRemove(ctx, m.c.Out, W, true) != ExitPass {
		git(repo, "worktree", "remove", "--force", W)
	}
	git(repo, "worktree", "prune")
	git(repo, "branch", "-D", B)
	git(repo, "push", "-q", "origin", "--delete", B)
	head, _ := git(repo, "rev-parse", "--short", "HEAD")
	if issueField(T, "state") == "OPEN" {
		line := ""
		if rep.Ratchet != nil {
			line = " " + rep.Ratchet.Line()
		}
		if len(banks) > 0 {
			line += " " + S.Join(banks, "; ")
		}
		gh("issue", "close", T, "-c", "Merged by h7 merge (main "+head+")."+line)
	}
	say("#%s merged; main %s", T, head)
	if p := parentRe.FindStringSubmatch(issueField(T, "body")); p != nil && issueField(p[1], "state") == "OPEN" {
		var debt []string
		for k, n := range readValues() {
			if S.HasPrefix(k, ratchet.IssuePrefix+p[1]+"/") && n != 0 {
				debt = append(debt, xsp("%s=%+d", k, n))
			}
		}
		slices.Sort(debt)
		if len(debt) > 0 {
			say("parent #%s NOT auto-closed: unsettled ledger %s; close via a settling PR with Closes #%s so IssueSettle runs", p[1], S.Join(debt, ", "), p[1])
		} else {
			left, _ := gh("issue", "list", "--state", "open", "--search", `"Parent: #`+p[1]+`" in:body`, "--limit", "100", "--json", "number", "-q", `[.[].number|tostring]|join(" ")`)
			todo := S.Count(issueField(p[1], "body"), "- [ ]")
			if left == "" && todo == 0 {
				gh("issue", "close", p[1], "-c", "Closed by h7 merge: its last child #"+T+" merged (D-proc-247).")
				say("parent #%s CLOSED (no open child left)", p[1])
			} else {
				say("parent #%s stays open; open children: %s; unchecked slices in its body: %d", p[1], left, todo)
			}
		}
	}
	return ExitPass
}

var (
	rePlaytestOK    = regexp.MustCompile(`(?mi)^[ \t]*playtest-ok(?:\s+\S+)?[ \t]*$`)
	rePlaytestOKSHA = regexp.MustCompile(`(?mi)^[ \t]*playtest-ok\s+([0-9a-f]{7,40})\b`)
)

func touchesConsoleCode(files []string) bool {
	for _, f := range files {
		f = S.TrimSpace(S.ReplaceAll(f, "\\", "/"))
		if S.HasPrefix(f, "src/") || S.HasPrefix(f, "oxos/") {
			return true
		}
	}
	return false
}

func checkPlaytestGate(ctx context.Context, runGit func(string, ...string) (string, error), repo, ticket, headSHA, since string) string {
	changed, err := runGit(repo, "diff", "--name-only", "origin/main..."+headSHA)
	if err != nil {
		return xsp("playtest-ok gate failed closed: git diff error (%v)", err)
	}
	if !touchesConsoleCode(S.Split(S.TrimSpace(changed), "\n")) {
		return ""
	}
	sinceT, err := time.Parse(time.RFC3339, S.TrimSpace(since))
	if err != nil || sinceT.IsZero() {
		return xsp("playtest-ok gate failed closed: unparseable HEAD commit time %q (%v)", since, err)
	}
	cs, err := ghOwnerComments(ctx, repo, ticket)
	if err != nil {
		return xsp("playtest-ok gate failed closed: cannot fetch owner comments for #%s (%v)", ticket, err)
	}
	headTree, _ := runGit(repo, "rev-parse", headSHA+"^{tree}")
	headTree = S.TrimSpace(headTree)
	treeOf := func(sha string) string {
		t, err := runGit(repo, "rev-parse", sha+"^{tree}")
		if err != nil {
			return ""
		}
		return S.TrimSpace(t)
	}
	if !prPlaytestOK(cs, sinceT, headSHA, headTree, treeOf) {
		return xsp("console PR #%s touches src/ or oxos/ without owner playtest-ok matching HEAD or HEAD^{tree} (%s)", ticket, since)
	}
	return ""
}

func prPlaytestOK(cs []ghComment, since time.Time, headSHA, headTree string, treeOf func(string) string) bool {
	for _, c := range cs {
		if !S.EqualFold(c.Login, repoOwner) {
			continue
		}
		body := normNL(c.Body)
		if !since.IsZero() && !c.CreatedAt.Before(since) && rePlaytestOK.MatchString(body) {
			return true
		}
		if m := rePlaytestOKSHA.FindStringSubmatch(body); len(m) > 1 {
			sha := S.ToLower(m[1])
			if headSHA != "" && S.HasPrefix(S.ToLower(headSHA), sha) {
				return true
			}
			if headTree != "" && treeOf != nil && treeOf(sha) == headTree {
				return true
			}
		}
	}
	return false
}
