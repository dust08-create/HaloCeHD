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
// closeout, and visual PRs.
//
// Rules enforced:
//  1. Runtime changes (src/**, oxos/kernel/**) declare either `Caller: <file:func>`
//     or `unwired-helper`; `unwired-helper` blocks closing an owning issue.
//  2. Closing an owning issue (`Closes #N` / `Fixes #N`) or touching runtime code
//     requires a valid `HW-Receipt: <path>` pointing to an xbx receipt JSON with
//     verdict PASS matching HEAD commit/tree or build tag (fail closed if missing
//     or stale).
//  3. Visual changes (src/occ*, src/shd*, src/refl*, src/pf_ov.c,
//     src/asm/61_stats.asm, src/asm/30_*, src/asm/32_*, src/ui_*) require at
//     least one `Visual-Shot: <path-or-url>` hardware screencapture reference.

func init() {
	registerCheck(&Check{
		ID:     "hw-proof",
		Short:  "runtime/closeout PRs declare Caller, PASS HW-Receipt JSON, and Visual-Shot",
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

type hwProofReceipt struct {
	Verdict  string `json:"verdict"`
	Status   string `json:"status"`
	Commit   string `json:"commit"`
	Head     string `json:"head"`
	SHA      string `json:"sha"`
	Tree     string `json:"tree"`
	BuildTag string `json:"build_tag"`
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
	case p == "src/pf_ov.c", p == "src/asm/61_stats.asm":
		return true
	case strings.HasPrefix(p, "src/occ"),
		strings.HasPrefix(p, "src/shd"),
		strings.HasPrefix(p, "src/refl"),
		strings.HasPrefix(p, "src/asm/30_"),
		strings.HasPrefix(p, "src/asm/32_"),
		strings.HasPrefix(p, "src/ui_"):
		return true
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

func validateHWReceipt(receiptPath string, in hwProofInput) *Finding {
	clean := path.Clean(strings.TrimPrefix(receiptPath, "./"))
	if clean == "." || strings.HasPrefix(clean, "/") || strings.HasPrefix(clean, "..") {
		f := Finding{
			File: receiptPath, Rule: "hw-proof/receipt",
			Msg: "HW-Receipt path must be a repo-relative path without '..'",
			Fix: "point HW-Receipt: to a committed or reachable repo-relative xbx receipt JSON",
		}
		return &f
	}
	if in.ReadFile == nil {
		f := Finding{
			File: clean, Rule: "hw-proof/receipt",
			Msg: "cannot read HW-Receipt JSON (no file reader configured)",
			Fix: "ensure the xbx receipt JSON is readable by the gate",
		}
		return &f
	}
	raw, err := in.ReadFile(clean)
	if err != nil {
		f := Finding{
			File: clean, Rule: "hw-proof/receipt",
			Msg: fmt.Sprintf("missing or unreadable HW-Receipt JSON: %v", err),
			Fix: "run xbx hardware proof and commit/attach the receipt JSON at " + clean,
		}
		return &f
	}
	var r hwProofReceipt
	if err := json.Unmarshal(raw, &r); err != nil {
		f := Finding{
			File: clean, Rule: "hw-proof/receipt",
			Msg: fmt.Sprintf("invalid HW-Receipt JSON: %v", err),
			Fix: "regenerate the xbx receipt JSON with valid JSON fields (verdict, commit/tree/build_tag)",
		}
		return &f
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
		return &f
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
		return &f
	}
	if rcCommit != "" && !hexPrefixMatch(rcCommit, in.HeadSHA) {
		f := Finding{
			File: clean, Rule: "hw-proof/receipt",
			Msg: fmt.Sprintf("stale HW-Receipt commit %s does not match HEAD %s", rcCommit, in.HeadSHA),
			Fix: "re-run xbx hardware proof on the current HEAD commit",
		}
		return &f
	}
	if rcTree != "" && !hexPrefixMatch(rcTree, in.HeadTree) {
		f := Finding{
			File: clean, Rule: "hw-proof/receipt",
			Msg: fmt.Sprintf("stale HW-Receipt tree %s does not match HEAD tree %s", rcTree, in.HeadTree),
			Fix: "re-run xbx hardware proof on the current HEAD tree",
		}
		return &f
	}
	if rcTag != "" && in.BuildTag != "" && rcTag != strings.TrimSpace(in.BuildTag) {
		f := Finding{
			File: clean, Rule: "hw-proof/receipt",
			Msg: fmt.Sprintf("stale HW-Receipt build_tag %s does not match %s", rcTag, in.BuildTag),
			Fix: "re-run xbx hardware proof for build_tag " + in.BuildTag,
		}
		return &f
	}
	return nil
}

func judgeHWProof(in hwProofInput) []Finding {
	var hasRuntime, hasVisual bool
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
	}
	closes := hwCloseIssueRe.FindAllStringSubmatch(in.Message, -1)
	hasClose := len(closes) > 0

	if !hasRuntime && !hasClose && !hasVisual {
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
	if hasRuntime || hasClose {
		m := hwReceiptRe.FindStringSubmatch(in.Message)
		if m == nil {
			out = append(out, Finding{
				Rule: "hw-proof/receipt",
				Msg:  "missing `HW-Receipt: <path>` trailer for runtime change or issue closeout",
				Fix:  "add `HW-Receipt: <repo-relative-path-to-xbx-receipt.json>` with verdict PASS matching HEAD",
			})
		} else if f := validateHWReceipt(m[1], in); f != nil {
			out = append(out, *f)
		}
	}

	// Rule 3: Visual-Shot reference required for visual path changes.
	if hasVisual && !hwVisualShotRe.MatchString(in.Message) {
		out = append(out, Finding{
			File: visualPath,
			Rule: "hw-proof/visual-shot",
			Msg:  "visual change lacks `Visual-Shot: <path-or-url>` hardware screencapture reference",
			Fix:  "add at least one `Visual-Shot: <path-or-url>` capturing the changed rendering/UI on hardware",
		})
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
