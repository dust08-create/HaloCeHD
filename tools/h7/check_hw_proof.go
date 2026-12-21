package main

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path"
	"regexp"
	"strings"
)

// hw-proof (#1151, companion to #1099): fail-closed mechanical gate for runtime,
// closeout, visual, and crash-recovery PRs.
//
// Rules enforced:
//  1. Runtime changes (src/**, oxos/kernel/**) declare either `Caller: <file:func>`
//     or `unwired-helper`; `unwired-helper` blocks closing an owning issue.
//  2. Closing an owning issue (`Closes #N` / `Fixes #N`) or touching runtime code
//     requires a valid `HW-Receipt: <path>` pointing to an xbx receipt JSON with
//     verdict PASS matching HEAD commit/tree or build tag (fail closed if missing
//     or stale), plus passing typed evidence:
//       - `assertions`: every entry must have `ok: true`.
//       - `coverage`: when present, at least one counter must be > 0.
//       - `crash_dumps`: required when closing #763 or closing a crash-path PR;
//         every entry must have `decoded: true`, `crc_ok: true`, and valid
//         cause/scene fields (`case`, `file`, and `vector` or `eip`).
//  3. Visual changes (rendering, UI, resolution/display/video paths) require at
//     least one `Visual-Shot: <path-or-url>` hardware screencapture reference
//     (or `visual_shots` in the receipt JSON); non-URL repo-relative paths must
//     exist and be readable when a file reader is configured.

func init() {
	registerCheck(&Check{
		ID:     "hw-proof",
		Short:  "runtime/closeout PRs declare Caller, PASS HW-Receipt JSON, crash proofs, and Visual-Shot",
		Rule:   "#1151 / #1099 hw-proof gate",
		Inputs: []string{"src/**", "oxos/kernel/**"},
		Run:    checkHWProof,
	})
}

var (
	hwCloseIssueRe = regexp.MustCompile(`(?im)\b(?:closes|fixes)\s+#(\d+)\b`)
	hwCallerRe     = regexp.MustCompile(`(?im)^Caller:\s*(\S+:\S+)\s*$`)
	hwUnwiredRe    = regexp.MustCompile(`(?im)\bunwired-helper\b`)
	hwReceiptRe    = regexp.MustCompile(`(?im)^HW-Receipt:\s*(\S+)\s*$`)
	hwVisualShotRe = regexp.MustCompile(`(?im)^Visual-Shot:\s*(\S+)\s*$`)
)

type hwAssertion struct {
	Name string `json:"name"`
	OK   bool   `json:"ok"`
	Got  string `json:"got,omitempty"`
	Want string `json:"want,omitempty"`
}

type hwCrashDumpProof struct {
	Case    string  `json:"case"`
	File    string  `json:"file"`
	Decoded bool    `json:"decoded"`
	CRCOk   bool    `json:"crc_ok"`
	Vector  *uint32 `json:"vector,omitempty"`
	EIP     string  `json:"eip,omitempty"`
	MapName string  `json:"map_name,omitempty"`
}

type hwProofReceipt struct {
	Verdict       string             `json:"verdict"`
	Status        string             `json:"status"`
	Commit        string             `json:"commit"`
	Head          string             `json:"head"`
	SHA           string             `json:"sha"`
	Tree          string             `json:"tree"`
	BuildTag      string             `json:"build_tag"`
	Coverage      map[string]int     `json:"coverage,omitempty"`
	ExecutedFuncs []string           `json:"executed_funcs,omitempty"`
	Assertions    []hwAssertion      `json:"assertions,omitempty"`
	CrashDumps    []hwCrashDumpProof `json:"crash_dumps,omitempty"`
	VisualShots   []string           `json:"visual_shots,omitempty"`
}

type hwProofInput struct {
	Paths    []string
	Message  string
	HeadSHA  string
	HeadTree string
	BuildTag string
	ReadFile func(p string) ([]byte, error)
}

func isRuntimePath(p string) bool {
	p = path.Clean(strings.TrimPrefix(p, "./"))
	return strings.HasPrefix(p, "src/") || strings.HasPrefix(p, "oxos/kernel/")
}

func isVisualPath(p string) bool {
	p = path.Clean(strings.TrimPrefix(p, "./"))
	switch {
	case p == "src/pf_ov.c",
		p == "src/asm/61_stats.asm",
		p == "src/res_modes.c",
		p == "src/res_switch.c",
		p == "src/gpu_res.c",
		p == "src/gpu_hybrid.c",
		p == "src/gpu_resolve.c",
		p == "src/dyn_res.c",
		p == "src/present_pacing.c",
		p == "src/asm/20_menu.asm":
		return true
	case strings.HasPrefix(p, "src/occ"),
		strings.HasPrefix(p, "src/shd"),
		strings.HasPrefix(p, "src/refl"),
		strings.HasPrefix(p, "src/asm/30_"),
		strings.HasPrefix(p, "src/asm/31_"),
		strings.HasPrefix(p, "src/asm/32_"),
		strings.HasPrefix(p, "src/asm/33_"),
		strings.HasPrefix(p, "src/asm/34_"),
		strings.HasPrefix(p, "src/asm/35_"),
		strings.HasPrefix(p, "src/asm/36_"),
		strings.HasPrefix(p, "src/asm/50_"),
		strings.HasPrefix(p, "src/asm/51_"),
		strings.HasPrefix(p, "src/ui_"),
		strings.HasPrefix(p, "oxos/kernel/src/hardware/video/"):
		return true
	}
	return false
}

func isCrashPath(p string) bool {
	p = path.Clean(strings.TrimPrefix(p, "./"))
	switch {
	case p == "src/dev/rl.c",
		p == "src/dev/crumb.c",
		p == "oxos/kernel/src/core/exceptions.cpp":
		return true
	case strings.HasPrefix(p, "src/dev/crash_"),
		strings.HasPrefix(p, "src/dev/ep_wd"),
		strings.HasPrefix(p, "oxos/kernel/src/diagnostics/"):
		return true
	}
	return false
}

func isRemoteURL(s string) bool {
	ls := strings.ToLower(strings.TrimSpace(s))
	return strings.HasPrefix(ls, "http://") || strings.HasPrefix(ls, "https://")
}

func closesIssue(closes [][]string, num string) bool {
	for _, m := range closes {
		if len(m) > 1 && m[1] == num {
			return true
		}
	}
	return false
}

func hexPrefixMatch(want, got string) bool {
	want = strings.ToLower(strings.TrimSpace(want))
	got = strings.ToLower(strings.TrimSpace(got))
	if want == "" || got == "" {
		return false
	}
	if want == got {
		return true
	}
	return len(want) >= 7 && strings.HasPrefix(got, want)
}

func firstNonEmpty(vals ...string) string {
	for _, v := range vals {
		if s := strings.TrimSpace(v); s != "" {
			return s
		}
	}
	return ""
}

func validateHWReceiptEvidence(clean string, r hwProofReceipt, requireCrash bool) *Finding {
	// Coverage sanity: if provided, at least one symbol/branch must have executed.
	if len(r.Coverage) > 0 {
		anyHit := false
		for _, n := range r.Coverage {
			if n > 0 {
				anyHit = true
				break
			}
		}
		if !anyHit {
			f := Finding{
				File: clean, Rule: "hw-proof/coverage",
				Msg: "HW-Receipt coverage map has no executed counts > 0",
				Fix: "exercise the changed code path on hardware and record non-zero coverage counts",
			}
			return &f
		}
	}

	// Assertions: every declared assertion must pass.
	for _, a := range r.Assertions {
		if !a.OK {
			name := strings.TrimSpace(a.Name)
			if name == "" {
				name = "(unnamed)"
			}
			f := Finding{
				File: clean, Rule: "hw-proof/assertion",
				Msg: fmt.Sprintf("HW-Receipt assertion %q failed (got %q, want %q)", name, a.Got, a.Want),
				Fix: "fix the failing hardware behavior and re-run xbx verification until all assertions pass",
			}
			return &f
		}
	}

	// Crash dumps (#763): required on closeout of #763 or crash-path closeouts;
	// whenever present, every entry must be decoded with a verified CRC and cause.
	if requireCrash && len(r.CrashDumps) == 0 {
		f := Finding{
			File: clean, Rule: "hw-proof/crash-dump",
			Msg: "HW-Receipt lacks decoded crash_dumps entries required for crash/#763 closeout",
			Fix: "pull and decode CRASH.BIN with `xbx verify-crash --in CRASH.BIN --out ...` and list it in crash_dumps",
		}
		return &f
	}
	for i, cd := range r.CrashDumps {
		if strings.TrimSpace(cd.Case) == "" || strings.TrimSpace(cd.File) == "" {
			f := Finding{
				File: clean, Rule: "hw-proof/crash-dump",
				Msg: fmt.Sprintf("HW-Receipt crash_dumps[%d] lacks case or file", i),
				Fix: "populate case and file for each verified crash dump",
			}
			return &f
		}
		cf := strings.ReplaceAll(strings.TrimSpace(cd.File), "\\", "/")
		if strings.HasPrefix(cf, "/") || (len(cf) >= 2 && cf[1] == ':') || strings.Contains(cf, "..") {
			f := Finding{
				File: clean, Rule: "hw-proof/crash-dump",
				Msg: fmt.Sprintf("HW-Receipt crash_dumps[%d] (%s) file %q must be a repo-relative basename without ..", i, cd.Case, cd.File),
				Fix: "re-run `xbx verify-crash` to emit a clean basename-only receipt file field",
			}
			return &f
		}
		if !cd.Decoded || !cd.CRCOk {
			f := Finding{
				File: clean, Rule: "hw-proof/crash-dump",
				Msg: fmt.Sprintf("HW-Receipt crash_dumps[%d] (%s) is not verified (decoded=%t crc_ok=%t)", i, cd.Case, cd.Decoded, cd.CRCOk),
				Fix: "decode and CRC-verify the pulled CRASH.BIN using `xbx verify-crash`",
			}
			return &f
		}
		if cd.Vector == nil && strings.TrimSpace(cd.EIP) == "" {
			f := Finding{
				File: clean, Rule: "hw-proof/crash-dump",
				Msg: fmt.Sprintf("HW-Receipt crash_dumps[%d] (%s) lacks diagnostic cause (vector or eip)", i, cd.Case),
				Fix: "record decoded vector and eip from `xbx verify-crash` in crash_dumps",
			}
			return &f
		}
	}
	return nil
}

func validateHWReceipt(receiptPath string, in hwProofInput, requireCrash bool) (*hwProofReceipt, *Finding) {
	clean := path.Clean(strings.TrimPrefix(receiptPath, "./"))
	if clean == "." || strings.HasPrefix(clean, "/") || strings.HasPrefix(clean, "..") {
		f := Finding{
			File: receiptPath, Rule: "hw-proof/receipt",
			Msg: "HW-Receipt path must be a repo-relative path without '..'",
			Fix: "point HW-Receipt: to a committed or reachable repo-relative xbx receipt JSON",
		}
		return nil, &f
	}
	if in.ReadFile == nil {
		f := Finding{
			File: clean, Rule: "hw-proof/receipt",
			Msg: "cannot read HW-Receipt JSON (no file reader configured)",
			Fix: "ensure the xbx receipt JSON is readable by the gate",
		}
		return nil, &f
	}
	raw, err := in.ReadFile(clean)
	if err != nil {
		f := Finding{
			File: clean, Rule: "hw-proof/receipt",
			Msg: fmt.Sprintf("missing or unreadable HW-Receipt JSON: %v", err),
			Fix: "run xbx hardware proof and commit/attach the receipt JSON at " + clean,
		}
		return nil, &f
	}
	var r hwProofReceipt
	if err := json.Unmarshal(raw, &r); err != nil {
		f := Finding{
			File: clean, Rule: "hw-proof/receipt",
			Msg: fmt.Sprintf("invalid HW-Receipt JSON: %v", err),
			Fix: "regenerate the xbx receipt JSON with valid JSON fields (verdict, commit/tree/build_tag)",
		}
		return nil, &f
	}
	verdict := strings.ToUpper(firstNonEmpty(r.Verdict, r.Status))
	if verdict != "PASS" {
		if verdict == "" {
			verdict = "MISSING"
		}
		f := Finding{
			File: clean, Rule: "hw-proof/receipt",
			Msg: fmt.Sprintf("HW-Receipt verdict is %s (expected PASS)", verdict),
			Fix: "re-run the xbx hardware proof on the current HEAD until verdict is PASS",
		}
		return nil, &f
	}

	rcCommit := firstNonEmpty(r.Commit, r.Head, r.SHA)
	rcTree := strings.TrimSpace(r.Tree)
	rcTag := strings.TrimSpace(r.BuildTag)
	if rcCommit == "" && rcTree == "" && rcTag == "" {
		f := Finding{
			File: clean, Rule: "hw-proof/receipt",
			Msg: "HW-Receipt JSON lacks commit, tree, and build_tag (cannot verify freshness)",
			Fix: "include commit/tree (or build_tag) in the xbx receipt JSON matching HEAD",
		}
		return nil, &f
	}
	if rcCommit != "" && !hexPrefixMatch(rcCommit, in.HeadSHA) {
		f := Finding{
			File: clean, Rule: "hw-proof/receipt",
			Msg: fmt.Sprintf("stale HW-Receipt commit %s does not match HEAD %s", rcCommit, in.HeadSHA),
			Fix: "re-run xbx hardware proof on the current HEAD commit",
		}
		return nil, &f
	}
	if rcTree != "" && !hexPrefixMatch(rcTree, in.HeadTree) {
		f := Finding{
			File: clean, Rule: "hw-proof/receipt",
			Msg: fmt.Sprintf("stale HW-Receipt tree %s does not match HEAD tree %s", rcTree, in.HeadTree),
			Fix: "re-run xbx hardware proof on the current HEAD tree",
		}
		return nil, &f
	}
	if rcTag != "" && in.BuildTag != "" && rcTag != strings.TrimSpace(in.BuildTag) {
		f := Finding{
			File: clean, Rule: "hw-proof/receipt",
			Msg: fmt.Sprintf("stale HW-Receipt build_tag %s does not match %s", rcTag, in.BuildTag),
			Fix: "re-run xbx hardware proof for build_tag " + in.BuildTag,
		}
		return nil, &f
	}
	if f := validateHWReceiptEvidence(clean, r, requireCrash); f != nil {
		return nil, f
	}
	return &r, nil
}

func judgeHWProof(in hwProofInput) []Finding {
	var hasRuntime, hasVisual, hasCrash bool
	var visualPath string
	for _, p := range in.Paths {
		if isRuntimePath(p) {
			hasRuntime = true
		}
		if isVisualPath(p) {
			hasVisual = true
			if visualPath == "" {
				visualPath = p
			}
		}
		if isCrashPath(p) {
			hasCrash = true
		}
	}
	closes := hwCloseIssueRe.FindAllStringSubmatch(in.Message, -1)
	hasClose := len(closes) > 0
	requireCrash := hasClose && (hasCrash || closesIssue(closes, "763"))

	if !hasRuntime && !hasClose && !hasVisual && !hasCrash {
		return nil
	}

	var out []Finding
	hasCaller := hwCallerRe.MatchString(in.Message)
	hasUnwired := hwUnwiredRe.MatchString(in.Message)

	// Rule 1: Caller declaration for runtime changes; unwired-helper blocks closeout.
	if hasRuntime {
		if !hasCaller && !hasUnwired {
			out = append(out, Finding{
				Rule: "hw-proof/caller",
				Msg:  "runtime change lacks `Caller: <file:func>` or `unwired-helper` declaration",
				Fix:  "add `Caller: <file:func>` (or `unwired-helper` if staging an unwired helper) to the PR/commit message",
			})
		} else if hasUnwired && hasClose {
			out = append(out, Finding{
				Rule: "hw-proof/unwired-closeout",
				Msg:  fmt.Sprintf("cannot close #%s with `unwired-helper`", closes[0][1]),
				Fix:  "wire the helper and declare `Caller: <file:func>`, or remove Closes/Fixes #" + closes[0][1],
			})
		}
	}

	// Rule 2: HW-Receipt JSON required for runtime changes or issue closeout.
	var receipt *hwProofReceipt
	if hasRuntime || hasClose {
		m := hwReceiptRe.FindStringSubmatch(in.Message)
		if m == nil {
			out = append(out, Finding{
				Rule: "hw-proof/receipt",
				Msg:  "missing `HW-Receipt: <path>` trailer for runtime change or issue closeout",
				Fix:  "add `HW-Receipt: <repo-relative-path-to-xbx-receipt.json>` with verdict PASS matching HEAD",
			})
		} else {
			var f *Finding
			receipt, f = validateHWReceipt(m[1], in, requireCrash)
			if f != nil {
				out = append(out, *f)
			}
		}
	}

	// Rule 3: Visual-Shot reference required for visual path changes; local files must exist.
	if hasVisual {
		var shots []string
		for _, m := range hwVisualShotRe.FindAllStringSubmatch(in.Message, -1) {
			shots = append(shots, m[1])
		}
		if receipt != nil {
			shots = append(shots, receipt.VisualShots...)
		}
		if len(shots) == 0 {
			out = append(out, Finding{
				File: visualPath,
				Rule: "hw-proof/visual-shot",
				Msg:  "visual change lacks `Visual-Shot: <path-or-url>` hardware screencapture reference",
				Fix:  "add at least one `Visual-Shot: <path-or-url>` capturing the changed rendering/UI on hardware",
			})
		} else if in.ReadFile != nil {
			for _, s := range shots {
				if isRemoteURL(s) {
					continue
				}
				clean := path.Clean(strings.TrimPrefix(s, "./"))
				if clean == "." || strings.HasPrefix(clean, "/") || strings.HasPrefix(clean, "..") {
					out = append(out, Finding{
						File: s,
						Rule: "hw-proof/visual-shot",
						Msg:  "Visual-Shot local path must be repo-relative without '..'",
						Fix:  "commit/stage the PNG at a repo-relative path or use an https:// URL",
					})
					break
				}
				if _, err := in.ReadFile(clean); err != nil {
					out = append(out, Finding{
						File: clean,
						Rule: "hw-proof/visual-shot",
						Msg:  fmt.Sprintf("Visual-Shot file missing or unreadable: %v", err),
						Fix:  "attach the hardware screencapture PNG at " + clean + " or update Visual-Shot:",
					})
					break
				}
			}
		}
	}

	return out
}

func checkHWProof(ctx context.Context, e *Env) ([]Finding, error) {
	var paths []string
	for _, ch := range e.Changes {
		if ch.Status != 'D' {
			paths = append(paths, ch.Path)
		}
	}

	msg := os.Getenv("H7_PR_BODY")
	if out, err := e.Git(ctx, "log", "-1", "--format=%B", "HEAD"); err == nil && len(out) > 0 {
		if msg != "" {
			msg += "\n"
		}
		msg += string(out)
	}

	headSHA := ""
	if out, err := e.Git(ctx, "rev-parse", "HEAD"); err == nil {
		headSHA = strings.TrimSpace(string(out))
	}
	headTree := ""
	if out, err := e.Git(ctx, "rev-parse", "HEAD^{tree}"); err == nil {
		headTree = strings.TrimSpace(string(out))
	}

	in := hwProofInput{
		Paths:    paths,
		Message:  msg,
		HeadSHA:  headSHA,
		HeadTree: headTree,
		BuildTag: os.Getenv("H7_BUILD_TAG"),
		ReadFile: func(p string) ([]byte, error) {
			return e.Read(ctx, p)
		},
	}
	return judgeHWProof(in), nil
}
