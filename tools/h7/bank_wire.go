package main

import (
	"context"
	"encoding/json"
	"os"
	"path"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	S "strings"

	"halo720/tools/ratchet"
)

// #1222 wiring: the unified exchange-rate banks (tools/ratchet/bank.go) inside the gate and the merge.
//
//   - Console release XBE: one bank, hw/bank. The A/B `xbx bench --json` receipt(s) of the PR head (the state receipt plus every
//     `HW-Receipt:` trailer that parses as a bench receipt) give per-scene CPU, GPU, RAM and frame time; ratchet.JudgeHWBank
//     settles them. The result rides in the stamp (Report.HWBank) and lands in values.tsv only when h7 merge runs writeValues.
//   - PC tools: one bank per executable, tools/bank/<tool> (code tokens + ab-tool CPU/RSS), never borrowed across tools.
//   - Intermediate `Parent: #N` slices never merge into main: they target the issue's integration branch (task/N-*); only the
//     settling `Closes #N` PR merges into main. Legacy issue/<N>/* ledgers still settle (ratchet IssueSettle).

// HWBankStamp is the console judgement and the scenes it judged (the stamp keeps both: writeValues needs the scenes' low-water marks).
type HWBankStamp struct {
	Result ratchet.HWBankResult    `json:"result"`
	Scenes []ratchet.HWSceneSample `json:"scenes,omitempty"`
	Source string                  `json:"source,omitempty"`
}

// toolExes are the PC tool executables with a bank. ratchet is compiled into h7, so its code is h7's (workloadTool).
var toolExes = []string{"h7", "xbx", "oxosbuild", "xbepack", "re", "scratch"}

// isMainBase is true when a gate base names main (the default merge target): an issue integration branch is not main.
func isMainBase(base string) bool {
	return base == defaultBase || base == "main" || base == "refs/heads/main"
}

// parentSliceWhy is the refusal for a message that declares `Parent: #N` / `Part of: #N` without a matching
// `Closes|Fixes|Resolves #N`, else "". Such an intermediate slice does not belong on main (#1222 option 1).
func parentSliceWhy(msg string) string {
	closed := map[string]bool{}
	for _, m := range closesRe.FindAllStringSubmatch(msg, -1) {
		closed[m[1]] = true
	}
	for _, m := range parentRe.FindAllStringSubmatch(msg, -1) {
		if !closed[m[1]] {
			return "intermediate Parent: #" + m[1] + " slices must target the issue integration branch (task/" + m[1] + "-*), not main; only settled Closes #N PRs merge into main"
		}
	}
	return ""
}

// toolWaivedStrict is true only for an owner line `tool-waive <tool>` naming this very executable: a bare
// `tool-waive` or one naming another tool or the ticket never waives a bank (no cross-tool relief).
func toolWaivedStrict(approvals []byte, tool string) bool {
	for l := range S.SplitSeq(normNL(string(approvals)), "\n") {
		if f := S.Fields(S.ToLower(l)); len(f) == 2 && f[0] == "tool-waive" && f[1] == S.ToLower(tool) {
			return true
		}
	}
	return false
}

func microsOf(ms float64) int64 { return int64(ms*1000 + 0.5) }

// hwBankReceipts are the xbx bench A/B receipts that count for head: the state receipt for head and every `HW-Receipt:`
// trailer of msg that reads as a bench receipt. A receipt that is not ok, is stale or is not an A/B run counts for nothing.
// A committed receipt cannot name the commit that contains it, so a trailer receipt may name an ancestor of head when
// nothing but the trailer receipts themselves changed since (hwReceiptOnlyAfter).
func hwBankReceipts(ctx context.Context, e *Env, head, msg string) []hwReceipt {
	var rs []hwReceipt
	if r, _, err := readHWReceipt(head); err == nil && r.OK && hwMatchesHead(&r, head) {
		rs = append(rs, r)
	}
	var paths []string
	for _, m := range hwReceiptRe.FindAllStringSubmatch(msg, -1) {
		if p := path.Clean(S.TrimPrefix(m[1], "./")); p != "." && !S.HasPrefix(p, "/") && !S.HasPrefix(p, "..") && !slices.Contains(paths, p) {
			paths = append(paths, p)
		}
	}
	for _, p := range paths {
		var r hwReceipt
		if b, err := e.Read(ctx, p); err == nil && json.Unmarshal(b, &r) == nil && r.OK &&
			(hwMatchesHead(&r, head) || hwReceiptOnlyAfter(ctx, e, r.HeadSHA, head, paths)) {
			rs = append(rs, r)
		}
	}
	return slices.DeleteFunc(rs, func(r hwReceipt) bool {
		return r.MemPressure || !(r.Mode == "" || S.EqualFold(r.Mode, "ab")) || r.Base == nil || r.Head == nil
	})
}

// hwMemPressReceipts returns valid forced-max-pressure A/B receipts (#1250) matching head (state receipt
// `<sha8>_mempress.json` plus any `HW-Receipt:` trailer flagged `mem_pressure: true`).
func hwMemPressReceipts(ctx context.Context, e *Env, head, msg string) []hwReceipt {
	var rs []hwReceipt
	if r, _, err := readHWMemPressReceipt(head); err == nil && r.OK && r.RAMOK && r.MemPressure && hwMatchesHead(&r, head) {
		rs = append(rs, r)
	}
	var paths []string
	for _, m := range hwReceiptRe.FindAllStringSubmatch(msg, -1) {
		if p := path.Clean(S.TrimPrefix(m[1], "./")); p != "." && !S.HasPrefix(p, "/") && !S.HasPrefix(p, "..") && !slices.Contains(paths, p) {
			paths = append(paths, p)
		}
	}
	for _, p := range paths {
		var r hwReceipt
		if b, err := e.Read(ctx, p); err == nil && json.Unmarshal(b, &r) == nil && r.OK && r.RAMOK && r.MemPressure &&
			(hwMatchesHead(&r, head) || hwReceiptOnlyAfter(ctx, e, r.HeadSHA, head, paths)) {
			rs = append(rs, r)
		}
	}
	return slices.DeleteFunc(rs, func(r hwReceipt) bool {
		return !(r.Mode == "" || S.EqualFold(r.Mode, "ab")) || r.Base == nil || r.Head == nil
	})
}

// hwReceiptOnlyAfter is true when sha is a proper ancestor of head and the only files that differ between them are the receipt files.
func hwReceiptOnlyAfter(ctx context.Context, e *Env, sha, head string, receiptPaths []string) bool {
	if sha == "" || head == "" || !regexp.MustCompile(`^[0-9a-f]{7,40}$`).MatchString(sha) {
		return false
	}
	if _, err := e.Git(ctx, "merge-base", "--is-ancestor", sha, head); err != nil {
		return false
	}
	out, err := e.Git(ctx, "diff", "--name-only", sha+".."+head)
	if err != nil {
		return false
	}
	for f := range S.SplitSeq(normNL(string(out)), "\n") {
		if f = S.TrimSpace(f); f != "" && !slices.Contains(receiptPaths, f) {
			return false
		}
	}
	return true
}

// hwBankScenes is the union of the A/B scenes of several receipts (the first receipt to name a scene wins, so one scene never
// counts twice), sorted by name. A metric one side did not report is zero on both sides: it neither earns nor costs.
func hwBankScenes(rs []hwReceipt) []ratchet.HWSceneSample {
	var out []ratchet.HWSceneSample
	seen := map[string]bool{}
	for _, r := range rs {
		if r.Base == nil || r.Head == nil {
			continue
		}
		baseBy := map[string]hwScene{}
		for _, b := range r.Base.Scenes {
			baseBy[b.Scene] = b
		}
		noiseBy := map[string]int64{}
		cpuNoiseBy := map[string]int64{}
		gpuNoiseBy := map[string]int64{}
		for _, d := range r.SceneDeltas {
			if d.Scene != "" {
				if d.NoiseMS > 0 {
					noiseBy[d.Scene] = microsOf(d.NoiseMS)
				}
				if d.CPUNoiseMS > 0 {
					cpuNoiseBy[d.Scene] = microsOf(d.CPUNoiseMS)
				}
				if d.GPUNoiseMS > 0 {
					gpuNoiseBy[d.Scene] = microsOf(d.GPUNoiseMS)
				}
			}
		}
		for _, h := range r.Head.Scenes {
			b, ok := baseBy[h.Scene]
			if !ok || h.Scene == "" || seen[h.Scene] {
				continue
			}
			seen[h.Scene] = true
			cn := cpuNoiseBy[h.Scene]
			if cn == 0 {
				cn = max(microsOf(b.CPUNoiseMS), microsOf(h.CPUNoiseMS))
			}
			gn := gpuNoiseBy[h.Scene]
			if gn == 0 {
				gn = max(microsOf(b.GPUNoiseMS), microsOf(h.GPUNoiseMS))
			}
			s := ratchet.HWSceneSample{Scene: h.Scene, NoiseUs: noiseBy[h.Scene], CPUNoiseUs: cn, GPUNoiseUs: gn}
			both := func(bv, hv float64, conv func(float64) int64, bd, hd *int64) {
				if bv > 0 && hv > 0 {
					*bd, *hd = conv(bv), conv(hv)
				}
			}
			both(b.MedianMS, h.MedianMS, microsOf, &s.BaseFrameUs, &s.HeadFrameUs)
			both(b.CPUMS, h.CPUMS, microsOf, &s.BaseCPUUs, &s.HeadCPUUs)
			both(b.GPUMS, h.GPUMS, microsOf, &s.BaseGPUUs, &s.HeadGPUUs)
			both(b.PeakRAMMB, h.PeakRAMMB, func(mb float64) int64 { return int64(mb*1024 + 0.5) }, &s.BaseRAMKB, &s.HeadRAMKB)
			out = append(out, s)
		}
	}
	slices.SortFunc(out, func(a, b ratchet.HWSceneSample) int { return S.Compare(a.Scene, b.Scene) })
	return out
}

// judgeHWBank settles the console bank of head from its receipts.
func judgeHWBank(rs []hwReceipt, bank int64, bug, waived bool) *HWBankStamp {
	sc := hwBankScenes(rs)
	return &HWBankStamp{Scenes: sc, Result: ratchet.JudgeHWBank(ratchet.HWBankInput{Scenes: sc, BankPts: bank, BugIssue: bug, Waived: waived})}
}

// judgeHWBankWithPressure (#1250) always judges normal receipts first (normal must have scenes, stay
// under 118 MB, and not stall unless waived). When valid mem_pressure receipts exist and are themselves
// non-stalled/under-cap, the higher NetPts receipt wins independently (zero double-counting).
func judgeHWBankWithPressure(normRs, pressRs []hwReceipt, bank int64, bug, waived bool) *HWBankStamp {
	norm := judgeHWBank(normRs, bank, bug, waived)
	normBlocked := len(norm.Scenes) == 0 || norm.Result.RAMCapExceeded || (len(norm.Result.StallScenes) > 0 && !waived)
	if normBlocked || len(pressRs) == 0 {
		return norm
	}
	press := judgeHWBank(pressRs, bank, bug, waived)
	pressBlocked := len(press.Scenes) == 0 || press.Result.RAMCapExceeded || (len(press.Result.StallScenes) > 0 && !waived)
	if !pressBlocked && press.Result.NetPts > norm.Result.NetPts {
		press.Source = "mem_pressure"
		return press
	}
	return norm
}

// toolExeOf is the executable whose bank a tools/<pkg> change belongs to, "" when it has none.
func toolExeOf(pkg string) string {
	if wt := workloadTool(pkg); wt != "" {
		return wt
	}
	if slices.Contains(toolExes, pkg) {
		return pkg
	}
	return ""
}

// toolExeCode is the code tokens of an executable: ratchet's belong to h7.
func toolExeCode(v map[string]int64, exe string) int64 {
	n := v["tools/code/"+exe]
	if exe == "h7" {
		n += v["tools/code/ratchet"]
	}
	return n
}

// judgeToolBanks settles one bank per touched PC tool executable: code tokens from tools/code/<tool>, CPU and RSS from the
// tool's ab-tool receipt (code only when it has none: h7 merge refuses a missing receipt unless the owner waives it).
func judgeToolBanks(touchedPkgs []string, head, base map[string]int64, approvals []byte, mb, headSHA string, bug bool) []ratchet.ToolBankResult {
	var exes []string
	for _, p := range touchedPkgs {
		if x := toolExeOf(p); x != "" && !slices.Contains(exes, x) {
			exes = append(exes, x)
		}
	}
	slices.Sort(exes)
	var out []ratchet.ToolBankResult
	for _, x := range exes {
		in := ratchet.ToolBankInput{Tool: x, BaseCode: toolExeCode(base, x), HeadCode: toolExeCode(head, x),
			BankPts: base[ratchet.ToolBankPrefix+x], BugIssue: bug, Waived: toolWaivedStrict(approvals, x)}
		if wl, ok := toolWorkloads[x]; ok {
			if tr, _, err := readToolReceipt(x, headSHA); err == nil && toolReceiptOK(&tr, x, mb, headSHA, wl[0], toolArgvHash(wl[0], wl[1:]...)) {
				in.BaseCPUMs, in.HeadCPUMs = int64(tr.BaseCPUMS+0.5), int64(tr.HeadCPUMS+0.5)
				in.BaseRSSKB, in.HeadRSSKB = int64(tr.BaseRSSKB+0.5), int64(tr.HeadRSSKB+0.5)
				in.NoiseCPUMs, in.NoiseRSSKB = int64(tr.NoiseCPUMS+0.5), int64(tr.NoiseRSSKB+0.5)
			}
		}
		out = append(out, ratchet.JudgeToolBank(in))
	}
	return out
}

// bankLines are the one-line summaries the gate and the merge print.
func bankLines(rep *Report) []string {
	var l []string
	if rep.HWBank != nil {
		line := ratchet.HWBankKey + " " + rep.HWBank.Result.Line()
		if rep.HWBank.Source == "mem_pressure" {
			line += " [source=mem_pressure]"
		}
		l = append(l, line)
	}
	for _, t := range rep.ToolBanks {
		l = append(l, t.Line())
	}
	return l
}

// bankFindings turns a FAIL of any bank into a gate finding (fail closed).
func bankFindings(rep *Report) []Finding {
	var fs []Finding
	if hb := rep.HWBank; hb != nil && hb.Result.Verdict != "PASS" {
		fs = append(fs, Finding{Rule: "budget/hw-bank", Msg: ratchet.HWBankKey + " " + hb.Result.Line(),
			Fix: "earn points back on the console (CPU, GPU, RAM; 300 pts per ms or MB), stay under 118 MB and the frame-time stall guard, or ask the owner for 'hw-waive' (the 118 MB cap is never waived)"})
	}
	for _, t := range rep.ToolBanks {
		if t.Verdict != "PASS" {
			fs = append(fs, Finding{Rule: "budget/tool-bank", Msg: t.Line(),
				Fix: "shrink " + t.Tool + " (code, CPU, RSS: 1% = 100 pts; this bank never borrows from another tool), or ask the owner for 'tool-waive " + t.Tool + "'"})
		}
	}
	return fs
}

// applyBanks writes the settled banks of a merged report into the values map: hw/bank, tools/bank/<tool>, and the per-scene
// low-water marks best/hw/{cpu_us,gpu_us,ram_kb,frame_us}/<scene>. A bank that did not PASS never lands.
func applyBanks(v map[string]int64, rep *Report, setMin func(string, int64)) {
	if hb := rep.HWBank; hb != nil && hb.Result.Verdict == "PASS" {
		v[ratchet.HWBankKey] = hb.Result.NewBank
		for _, s := range hb.Scenes {
			for _, m := range []struct {
				k    string
				b, h int64
			}{{"cpu_us", s.BaseCPUUs, s.HeadCPUUs}, {"gpu_us", s.BaseGPUUs, s.HeadGPUUs}, {"ram_kb", s.BaseRAMKB, s.HeadRAMKB}, {"frame_us", s.BaseFrameUs, s.HeadFrameUs}} {
				if m.h > 0 {
					bk := ratchet.Best + "hw/" + m.k + "/" + s.Scene
					if _, ok := v[bk]; !ok && m.b > 0 {
						setMin(bk, m.b)
					}
					setMin(bk, m.h)
				}
			}
		}
	}
	for _, t := range rep.ToolBanks {
		if t.Verdict == "PASS" && t.Key != "" {
			v[t.Key] = t.NewBank
		}
	}
}

var pidRe = regexp.MustCompile(`\bpid (\d+)\b`)

// pidAlive is the seam for the liveness of a process (the real one is in proc_windows.go).
var pidAlive = pidAliveOS

// lockHolderPID is the pid the gate lock's owner file names, 0 when the file is unreadable (the holder is between Mkdir and
// writing it) or has no pid: such a lock is never taken for dead.
func lockHolderPID(dir string) int {
	who, err := os.ReadFile(filepath.Join(dir, "owner"))
	if err != nil {
		return 0
	}
	m := pidRe.FindStringSubmatch(string(who))
	if m == nil {
		return 0
	}
	n, _ := strconv.Atoi(m[1])
	return n
}
