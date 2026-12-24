package main

import (
	"encoding/json"
	"os"
	"path"
	"path/filepath"
	"slices"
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
		Inputs: sxStrs{"src/**", "oxos/kernel/**"},
		Run:    checkHWProof,
	})
}

var (
	hwCloseIssueRe = sxRe(`(?im)\b(?:closes|fixes)\s+#(\d+)\b`)
	hwCallerRe     = sxRe(`(?im)^Caller:\s*(\S+:\S+)\s*$`)
	hwUnwiredRe    = sxRe(`(?im)\bunwired-helper\b`)
	hwReceiptRe    = sxRe(`(?im)^HW-Receipt:\s*(\S+)\s*$`)
	hwVisualShotRe = sxRe(`(?im)^Visual-Shot:\s*(\S+)\s*$`)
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
	OK            *bool              `json:"ok,omitempty"`
	Commit        string             `json:"commit"`
	HeadSHA       string             `json:"head_sha,omitempty"`
	Head          json.RawMessage    `json:"head,omitempty"`
	SHA           string             `json:"sha"`
	Tree          string             `json:"tree"`
	BuildTag      string             `json:"build_tag"`
	Coverage      map[string]int     `json:"coverage,omitempty"`
	ExecutedFuncs sxStrs             `json:"executed_funcs,omitempty"`
	Assertions    []hwAssertion      `json:"assertions,omitempty"`
	CrashDumps    []hwCrashDumpProof `json:"crash_dumps,omitempty"`
	VisualShots   sxStrs             `json:"visual_shots,omitempty"`
	// Branch coverage written by `xbx bench --cov-branch-elf --cov-branch-diff` (#1222): sorted "path:line" keys; nil means absent.
	HitBlocks    sxStrs `json:"hit_blocks,omitempty"`
	MissedBlocks sxStrs `json:"missed_blocks,omitempty"`
}

func (r hwProofReceipt) headString() string {
	var s string
	if len(r.Head) > 0 && json.Unmarshal(r.Head, &s) == nil {
		return s
	}
	return ""
}

type hwProofInput struct {
	Paths    sxStrs
	Message  string
	HeadSHA  string
	HeadTree string
	BuildTag string
	ReadFile func(p string) ([]byte, error)
	// OwnerApprovals are owner approval lines (valve/hw-waive/branch-waive ...); judged for `branch-waive <file:line>`.
	OwnerApprovals []string
}

func hwFail(file, rule, msg, fix string) *Finding {
	return &Finding{File: file, Rule: rule, Msg: msg, Fix: fix}
}

func hwPathMatch(p string, exact, pfx sxStrs) bool {
	p = path.Clean(strings.TrimPrefix(p, "./"))
	if slices.Contains(exact, p) {
		return true
	}
	for _, s := range pfx {
		if hp(p, s) {
			return true
		}
	}
	return false
}

func isRuntimePath(p string) bool {
	return hwPathMatch(p, nil, sxStrs{"src/", "oxos/kernel/"})
}

func isVisualPath(p string) bool {
	return hwPathMatch(p,
		sxStrs{"src/pf_ov.c", "src/asm/61_stats.asm", "src/res_modes.c", "src/res_switch.c", "src/gpu_res.c", "src/gpu_hybrid.c", "src/gpu_resolve.c", "src/dyn_res.c", "src/present_pacing.c", "src/asm/20_menu.asm"},
		sxStrs{"src/occ", "src/shd", "src/refl", "src/asm/30_", "src/asm/31_", "src/asm/32_", "src/asm/33_", "src/asm/34_", "src/asm/35_", "src/asm/36_", "src/asm/50_", "src/asm/51_", "src/ui_", "oxos/kernel/src/hardware/video/"})
}

func isCrashPath(p string) bool {
	return hwPathMatch(p,
		sxStrs{"src/dev/rl.c", "src/dev/crumb.c", "oxos/kernel/src/core/exceptions.cpp"},
		sxStrs{"src/dev/crash_", "src/dev/ep_wd", "oxos/kernel/src/diagnostics/"})
}

func isRemoteURL(s string) bool {
	ls := xlo(xtr(s))
	return hp(ls, "http://") || hp(ls, "https://")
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
	want = xlo(xtr(want))
	got = xlo(xtr(got))
	if want == "" || got == "" {
		return false
	}
	if want == got {
		return true
	}
	return len(want) >= 7 && hp(got, want)
}

func firstNonEmpty(vals ...string) string {
	for _, v := range vals {
		if s := xtr(v); s != "" {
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
			return hwFail(clean, "hw-proof/coverage",
				"HW-Receipt coverage map has no executed counts > 0",
				"exercise the changed code path on hardware and record non-zero coverage counts")
		}
	}

	// Assertions: every declared assertion must pass.
	for _, a := range r.Assertions {
		if !a.OK {
			name := xtr(a.Name)
			if name == "" {
				name = "(unnamed)"
			}
			return hwFail(clean, "hw-proof/assertion",
				xsp("HW-Receipt assertion %q failed (got %q, want %q)", name, a.Got, a.Want),
				"fix the failing hardware behavior and re-run xbx verification until all assertions pass")
		}
	}

	// Crash dumps (#763): required on closeout of #763 or crash-path closeouts;
	// whenever present, every entry must be decoded with a verified CRC and cause.
	if requireCrash && len(r.CrashDumps) == 0 {
		return hwFail(clean, "hw-proof/crash-dump",
			"HW-Receipt lacks decoded crash_dumps entries required for crash/#763 closeout",
			"pull and decode CRASH.BIN with `xbx verify-crash --in CRASH.BIN --out ...` and list it in crash_dumps")
	}
	for i, cd := range r.CrashDumps {
		if xtr(cd.Case) == "" || xtr(cd.File) == "" {
			return hwFail(clean, "hw-proof/crash-dump",
				xsp("HW-Receipt crash_dumps[%d] lacks case or file", i),
				"populate case and file for each verified crash dump")
		}
		cf := strings.ReplaceAll(xtr(cd.File), "\\", "/")
		if hp(cf, "/") || (len(cf) >= 2 && cf[1] == ':') || sxContains(cf, "..") {
			return hwFail(clean, "hw-proof/crash-dump",
				xsp("HW-Receipt crash_dumps[%d] (%s) file %q must be a repo-relative basename without ..", i, cd.Case, cd.File),
				"re-run `xbx verify-crash` to emit a clean basename-only receipt file field")
		}
		if !cd.Decoded || !cd.CRCOk {
			return hwFail(clean, "hw-proof/crash-dump",
				xsp("HW-Receipt crash_dumps[%d] (%s) is not verified (decoded=%t crc_ok=%t)", i, cd.Case, cd.Decoded, cd.CRCOk),
				"decode and CRC-verify the pulled CRASH.BIN using `xbx verify-crash`")
		}
		if cd.Vector == nil && xtr(cd.EIP) == "" {
			return hwFail(clean, "hw-proof/crash-dump",
				xsp("HW-Receipt crash_dumps[%d] (%s) lacks diagnostic cause (vector or eip)", i, cd.Case),
				"record decoded vector and eip from `xbx verify-crash` in crash_dumps")
		}
	}
	return nil
}

func validateHWReceipt(receiptPath string, in hwProofInput, requireCrash bool) (*hwProofReceipt, *Finding) {
	clean := path.Clean(strings.TrimPrefix(receiptPath, "./"))
	if clean == "." || hp(clean, "/") || hp(clean, "..") {
		return nil, hwFail(receiptPath, "hw-proof/receipt",
			"HW-Receipt path must be a repo-relative path without '..'",
			"point HW-Receipt: to a committed or reachable repo-relative xbx receipt JSON")
	}
	if in.ReadFile == nil {
		return nil, hwFail(clean, "hw-proof/receipt",
			"cannot read HW-Receipt JSON (no file reader configured)",
			"ensure the xbx receipt JSON is readable by the gate")
	}
	raw, err := in.ReadFile(clean)
	if err != nil {
		return nil, hwFail(clean, "hw-proof/receipt",
			xsp("missing or unreadable HW-Receipt JSON: %v", err),
			"run xbx hardware proof and commit/attach the receipt JSON at "+clean)
	}
	var r hwProofReceipt
	if err := json.Unmarshal(raw, &r); err != nil {
		return nil, hwFail(clean, "hw-proof/receipt",
			xsp("invalid HW-Receipt JSON: %v", err),
			"regenerate the xbx receipt JSON with valid JSON fields (verdict, commit/tree/build_tag)")
	}
	verdict := strings.ToUpper(firstNonEmpty(r.Verdict, r.Status))
	if verdict == "" && r.OK != nil {
		if *r.OK {
			verdict = "PASS"
		} else {
			verdict = "FAIL"
		}
	}
	if verdict != "PASS" {
		if verdict == "" {
			verdict = "MISSING"
		}
		return nil, hwFail(clean, "hw-proof/receipt",
			xsp("HW-Receipt verdict is %s (expected PASS)", verdict),
			"re-run the xbx hardware proof on the current HEAD until verdict is PASS")
	}

	rcCommit := firstNonEmpty(r.Commit, r.HeadSHA, r.headString(), r.SHA)
	rcTree := xtr(r.Tree)
	rcTag := xtr(r.BuildTag)
	if rcCommit == "" && rcTree == "" && rcTag == "" {
		return nil, hwFail(clean, "hw-proof/receipt",
			"HW-Receipt JSON lacks commit, tree, and build_tag (cannot verify freshness)",
			"include commit/tree (or build_tag) in the xbx receipt JSON matching HEAD")
	}
	if rcCommit != "" && !hexPrefixMatch(rcCommit, in.HeadSHA) {
		return nil, hwFail(clean, "hw-proof/receipt",
			xsp("stale HW-Receipt commit %s does not match HEAD %s", rcCommit, in.HeadSHA),
			"re-run xbx hardware proof on the current HEAD commit")
	}
	if rcTree != "" && !hexPrefixMatch(rcTree, in.HeadTree) {
		return nil, hwFail(clean, "hw-proof/receipt",
			xsp("stale HW-Receipt tree %s does not match HEAD tree %s", rcTree, in.HeadTree),
			"re-run xbx hardware proof on the current HEAD tree")
	}
	if rcTag != "" && in.BuildTag != "" && rcTag != xtr(in.BuildTag) {
		return nil, hwFail(clean, "hw-proof/receipt",
			xsp("stale HW-Receipt build_tag %s does not match %s", rcTag, in.BuildTag),
			"re-run xbx hardware proof for build_tag "+in.BuildTag)
	}
	if f := validateHWReceiptEvidence(clean, r, requireCrash); f != nil {
		return nil, f
	}
	return &r, nil
}

// touchesRuntimeC reports whether any path is a non-dev, non-playtest runtime C file (src/*.c).
func touchesRuntimeC(paths sxStrs) bool {
	for _, p := range paths {
		p = path.Clean(strings.TrimPrefix(p, "./"))
		if hp(p, "src/") && strings.HasSuffix(p, ".c") && !hp(p, "src/dev/") && !hp(p, "src/playtest/") {
			return true
		}
	}
	return false
}

// judgeBranchCoverage unites hit_blocks and missed_blocks over all valid receipts: a block is covered when any
// receipt hit it or the owner waived it (`branch-waive <file:line>`, or `branch-waive *`).
func judgeBranchCoverage(receipts []*hwProofReceipt, waives map[string]bool) sxFindings {
	const rule = "hw-proof/branch-coverage"
	hit, missed := map[string]bool{}, map[string]bool{}
	hasData := false
	for _, r := range receipts {
		if r.HitBlocks != nil || r.MissedBlocks != nil {
			hasData = true
		}
		for _, b := range r.HitBlocks {
			hit[normBlock(b)] = true
		}
		for _, b := range r.MissedBlocks {
			missed[normBlock(b)] = true
		}
	}
	if waives["*"] {
		return nil
	}
	if !hasData {
		return sxFindings{*hwFail("", rule,
			"closeout touches runtime C but no HW-Receipt carries branch coverage (hit_blocks/missed_blocks)",
			"run `h7 build <tag> --dev --cov-branch`, then `xbx bench --cov-branch-elf <occ.elf> --cov-branch-diff <diff>` (several HW-Receipt: trailers are united), or ask the owner for 'branch-waive *'")}
	}
	var bad []string
	for b := range missed {
		if !hit[b] && !waives[b] {
			bad = append(bad, b)
		}
	}
	if len(bad) == 0 {
		return nil
	}
	slices.Sort(bad)
	shown := bad
	if len(shown) > 20 {
		shown = shown[:20]
	}
	msg := xsp("%d changed branch block(s) not covered by any HW-Receipt: %s", len(bad), strings.Join(shown, ", "))
	if len(bad) > len(shown) {
		msg += xsp(" (+%d more)", len(bad)-len(shown))
	}
	return sxFindings{*hwFail(bad[0], rule, msg,
		"add a bench scene exercising these branches in another HW-Receipt: or request owner 'branch-waive <file:line>'")}
}

func judgeHWProof(in hwProofInput) sxFindings {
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

	var out sxFindings
	hasCaller := hwCallerRe.MatchString(in.Message)
	hasUnwired := hwUnwiredRe.MatchString(in.Message)

	// Rule 1: Caller declaration for runtime changes; unwired-helper blocks closeout.
	if hasRuntime {
		if !hasCaller && !hasUnwired {
			out = append(out, Finding{
				Rule: "hw-proof/caller", Msg: "runtime change lacks `Caller: <file:func>` or `unwired-helper` declaration",
				Fix: "add `Caller: <file:func>` (or `unwired-helper` if staging an unwired helper) to the PR/commit message",
			})
		} else if hasUnwired && hasClose {
			out = append(out, *hwFail("", "hw-proof/unwired-closeout",
				xsp("cannot close #%s with `unwired-helper`", closes[0][1]),
				"wire the helper and declare `Caller: <file:func>`, or remove Closes/Fixes #"+closes[0][1]))
		}
	}

	// Rule 2: HW-Receipt JSON required for runtime changes or issue closeout.
	// A PR may carry several HW-Receipt: trailers (one per scene set, #1222); every one must be valid, and their scenes are united.
	var receipts []*hwProofReceipt
	if hasRuntime || hasClose {
		ms := hwReceiptRe.FindAllStringSubmatch(in.Message, -1)
		if len(ms) == 0 {
			out = append(out, *hwFail("", "hw-proof/receipt",
				"missing `HW-Receipt: <path>` trailer for runtime change or issue closeout",
				"add `HW-Receipt: <repo-relative-path-to-xbx-receipt.json>` with verdict PASS matching HEAD"))
		}
		for _, m := range ms {
			r, f := validateHWReceipt(m[1], in, requireCrash)
			if f != nil {
				out = append(out, *f)
			} else {
				receipts = append(receipts, r)
			}
		}
	}

	// Rule 4 (#1222): closeout touching non-dev runtime C needs all changed branches covered by the union of the receipts.
	if hasClose && len(receipts) > 0 && touchesRuntimeC(in.Paths) {
		out = append(out, judgeBranchCoverage(receipts, branchWaivesFrom(in.OwnerApprovals))...)
	}

	// Rule 3: Visual-Shot reference required for visual path changes; local files must exist.
	if hasVisual {
		var shots sxStrs
		for _, m := range hwVisualShotRe.FindAllStringSubmatch(in.Message, -1) {
			shots = append(shots, m[1])
		}
		for _, r := range receipts {
			shots = append(shots, r.VisualShots...)
		}
		if len(shots) == 0 {
			out = append(out, *hwFail(visualPath, "hw-proof/visual-shot",
				"visual change lacks `Visual-Shot: <path-or-url>` hardware screencapture reference",
				"add at least one `Visual-Shot: <path-or-url>` capturing the changed rendering/UI on hardware"))
		} else if in.ReadFile != nil {
			for _, s := range shots {
				if isRemoteURL(s) {
					continue
				}
				clean := path.Clean(strings.TrimPrefix(s, "./"))
				if clean == "." || hp(clean, "/") || hp(clean, "..") {
					out = append(out, *hwFail(s, "hw-proof/visual-shot",
						"Visual-Shot local path must be repo-relative without '..'",
						"commit/stage the PNG at a repo-relative path or use an https:// URL"))
					break
				}
				if _, err := in.ReadFile(clean); err != nil {
					out = append(out, *hwFail(clean, "hw-proof/visual-shot",
						xsp("Visual-Shot file missing or unreadable: %v", err),
						"attach the hardware screencapture PNG at "+clean+" or update Visual-Shot:"))
					break
				}
			}
		}
	}

	return out
}

// hwOwnerApprovals loads the owner approval lines (local owner.tsv plus the ticket's owner comments, best-effort
// like the budget check) only when a closeout touches runtime C, so other PRs never query GitHub.
func hwOwnerApprovals(ctx xctx, e *Env, paths sxStrs, msg string) []string {
	if !hwCloseIssueRe.MatchString(msg) || !touchesRuntimeC(paths) {
		return nil
	}
	_, ap := ownerTexts(ctx, e, runTicket(ctx, e))
	return []string{string(ap)}
}

func checkHWProof(ctx xctx, e *Env) (sxFindings, error) {
	var paths sxStrs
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
		headSHA = xtr(string(out))
	}
	headTree := ""
	if out, err := e.Git(ctx, "rev-parse", "HEAD^{tree}"); err == nil {
		headTree = xtr(string(out))
	}

	in := hwProofInput{
		Paths:          paths,
		Message:        msg,
		HeadSHA:        headSHA,
		HeadTree:       headTree,
		BuildTag:       os.Getenv("H7_BUILD_TAG"),
		OwnerApprovals: hwOwnerApprovals(ctx, e, paths, msg),
		ReadFile: func(p string) ([]byte, error) {
			if b, err := e.Read(ctx, p); err == nil {
				return b, nil
			}
			clean := path.Clean(strings.ReplaceAll(strings.TrimSpace(p), "\\", "/"))
			if clean == "." || strings.HasPrefix(clean, "/") || strings.HasPrefix(clean, "..") || strings.Contains(clean, "/..") {
				return nil, xef("refusing non-repo-relative path %q", p)
			}
			full := filepath.Join(e.Root, filepath.FromSlash(clean))
			rel, err := filepath.Rel(e.Root, full)
			if err != nil || filepath.IsAbs(rel) || rel == ".." || strings.HasPrefix(rel, ".."+string(os.PathSeparator)) {
				return nil, xef("refusing path outside repo root: %q", p)
			}
			return os.ReadFile(full)
		},
	}
	return judgeHWProof(in), nil
}
