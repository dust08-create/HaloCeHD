package main

import (
	"cmp"
	"encoding/json"
	"os"
	"path"
	"path/filepath"
	"slices"
	"strings"
)

// hw-proof (#1151, #1099, #1222): fail-closed gate requiring Caller/unwired-helper, PASS HW-Receipt(s),
// branch coverage on runtime C closeouts, decoded crash_dumps on #763/crash closeouts, and Visual-Shot.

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
	hwCloseIssueRe  = sxRe(`(?im)\b(?:closes|fixes)\s+#(\d+)\b`)
	hwParentIssueRe = sxRe(`(?im)^\s*Parent:\s*#(\d+)\b`)
	hwPlaytestOKRe  = sxRe(`(?im)\bplaytest-ok\s+([0-9a-f]{7,40})\b`)
	hwCallerRe      = sxRe(`(?im)^Caller:\s*(\S+:\S+)\s*$`)
	hwUnwiredRe     = sxRe(`(?im)\bunwired-helper\b`)
	hwReceiptRe     = sxRe(`(?im)^HW-Receipt:\s*(\S+)\s*$`)
	hwVisualShotRe  = sxRe(`(?im)^Visual-Shot:\s*(\S+)\s*$`)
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
	// Scripted player/camera motion proof written by `xbx bench --motion=true` (#1237).
	MotionProfile string `json:"motion_profile,omitempty"`
	MotionPhases  sxStrs `json:"motion_phases,omitempty"`
	// Distinct benchmark scene names (#1354: union across HW-Receipt trailers must be >= 3).
	Scene  string            `json:"scene,omitempty"`
	Scenes []json.RawMessage `json:"scenes,omitempty"`
	// Per-scene deltas, visual oracle & gown_chk=2 violations (#1383).
	Mode           string              `json:"mode,omitempty"`
	SceneDeltas    []hwProofSceneDelta `json:"scene_deltas,omitempty"`
	VisualDiffs    []hwVisualDiff      `json:"visual_diffs,omitempty"`
	GownViolations *uint32             `json:"gown_violations,omitempty"`
}

type hwProofSceneDelta struct {
	Scene         string  `json:"scene"`
	DeltaMedianMS float64 `json:"delta_median_ms"`
	DeltaCPUMS    float64 `json:"delta_cpu_ms,omitempty"`
	DeltaGPUMS    float64 `json:"delta_gpu_ms,omitempty"`
	NoiseMS       float64 `json:"noise_ms"`
	CPUNoiseMS    float64 `json:"cpu_noise_ms,omitempty"`
	GPUNoiseMS    float64 `json:"gpu_noise_ms,omitempty"`
	Regressed     bool    `json:"regressed,omitempty"`
}

type hwVisualDiff struct {
	Scene  string `json:"scene"`
	OK     bool   `json:"ok"`
	Reason string `json:"reason,omitempty"`
}

func (r hwProofReceipt) headString() string {
	var s string
	if len(r.Head) > 0 && json.Unmarshal(r.Head, &s) == nil {
		return s
	}
	return ""
}

func (r hwProofReceipt) sceneNames() sxStrs {
	var out sxStrs
	add := func(s string) {
		if s = xlo(xtr(s)); s != "" {
			out = append(out, s)
		}
	}
	add(r.Scene)
	for _, raw := range r.Scenes {
		var s string
		var obj struct {
			Scene string `json:"scene"`
		}
		if json.Unmarshal(raw, &s) == nil {
			add(s)
		} else if json.Unmarshal(raw, &obj) == nil {
			add(obj.Scene)
		}
	}
	var headObj struct {
		Scenes []struct {
			Scene string `json:"scene"`
		} `json:"scenes"`
	}
	if len(r.Head) > 0 && json.Unmarshal(r.Head, &headObj) == nil {
		for _, sc := range headObj.Scenes {
			add(sc.Scene)
		}
	}
	return out
}

type hwProofInput struct {
	Paths      sxStrs
	Message    string
	HeadSHA    string
	HeadTree   string
	PlaytestOK bool
	BuildTag   string
	ReadFile   func(p string) ([]byte, error)
	// OwnerApprovals are owner approval lines (valve/hw-waive/branch-waive ...); judged for `branch-waive <file:line>`.
	OwnerApprovals []string
}

func shortSHA(s string) string {
	if len(s) > 9 {
		return s[:9]
	}
	return s
}

func hwFail(file, rule, msg, fix string) *Finding {
	return &Finding{File: file, Rule: rule, Msg: msg, Fix: fix}
}

func hwPathMatch(p string, exact, pfx sxStrs) bool {
	p = path.Clean(strings.TrimPrefix(p, "./"))
	return slices.Contains(exact, p) || slices.ContainsFunc(pfx, func(s string) bool { return hp(p, s) })
}

func isRuntimePath(p string) bool { return hwPathMatch(p, nil, sxStrs{"src/", "oxos/kernel/"}) }

func isVisualPath(p string) bool {
	return hwPathMatch(p,
		sxStrs{"src/pf_ov.c", "src/asm/61_stats.asm", "src/res_modes.c", "src/res_switch.c", "src/gpu_res.c", "src/gpu_hybrid.c", "src/gpu_resolve.c", "src/present_pacing.c", "src/asm/20_menu.asm", "src/late_sky.c", "src/geaa.c", "src/gpu_own.c", "src/gpu_ctx.c", "src/gpu_rs.c", "src/gpu_preempt.c"},
		sxStrs{"src/occ", "src/shd", "src/refl", "src/asm/30_", "src/asm/31_", "src/asm/32_", "src/asm/34_", "src/asm/35_", "src/asm/36_", "src/asm/50_", "src/asm/51_", "src/ui_", "oxos/kernel/src/hardware/video/"})
}

func isCrashPath(p string) bool {
	return hwPathMatch(p, sxStrs{"src/dev/rl.c", "src/dev/crumb.c", "oxos/kernel/src/core/exceptions.cpp"}, sxStrs{"src/dev/crash_", "src/dev/ep_wd", "oxos/kernel/src/diagnostics/"})
}

func hexPrefixMatch(want, got string) bool {
	want, got = xlo(xtr(want)), xlo(xtr(got))
	return want != "" && got != "" && (want == got || (len(want) >= 7 && hp(got, want)))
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
	if len(r.Coverage) > 0 {
		anyHit := false
		for _, n := range r.Coverage {
			anyHit = anyHit || n > 0
		}
		if !anyHit {
			return hwFail(clean, "hw-proof/coverage", "HW-Receipt coverage map has no executed counts > 0", "exercise the changed code path on hardware and record non-zero coverage counts")
		}
	}
	for _, a := range r.Assertions {
		if !a.OK {
			return hwFail(clean, "hw-proof/assertion", xsp("HW-Receipt assertion %q failed (got %q, want %q)", cmp.Or(xtr(a.Name), "(unnamed)"), a.Got, a.Want), "fix the failing hardware behavior and re-run xbx verification until all assertions pass")
		}
	}
	const cr = "hw-proof/crash-dump"
	if requireCrash && len(r.CrashDumps) == 0 {
		return hwFail(clean, cr, "HW-Receipt lacks decoded crash_dumps entries required for crash/#763 closeout", "pull and decode CRASH.BIN with `xbx verify-crash --in CRASH.BIN --out ...` and list it in crash_dumps")
	}
	for i, cd := range r.CrashDumps {
		cf := strings.ReplaceAll(xtr(cd.File), "\\", "/")
		switch {
		case xtr(cd.Case) == "" || xtr(cd.File) == "":
			return hwFail(clean, cr, xsp("HW-Receipt crash_dumps[%d] lacks case or file", i), "populate case and file for each verified crash dump")
		case hp(cf, "/") || (len(cf) >= 2 && cf[1] == ':') || sxContains(cf, ".."):
			return hwFail(clean, cr, xsp("HW-Receipt crash_dumps[%d] (%s) file %q must be a repo-relative basename without ..", i, cd.Case, cd.File), "re-run `xbx verify-crash` to emit a clean basename-only receipt file field")
		case !cd.Decoded || !cd.CRCOk:
			return hwFail(clean, cr, xsp("HW-Receipt crash_dumps[%d] (%s) is not verified (decoded=%t crc_ok=%t)", i, cd.Case, cd.Decoded, cd.CRCOk), "decode and CRC-verify the pulled CRASH.BIN using `xbx verify-crash`")
		case cd.Vector == nil && xtr(cd.EIP) == "":
			return hwFail(clean, cr, xsp("HW-Receipt crash_dumps[%d] (%s) lacks diagnostic cause (vector or eip)", i, cd.Case), "record decoded vector and eip from `xbx verify-crash` in crash_dumps")
		}
	}
	return nil
}

func validateHWReceipt(receiptPath string, in hwProofInput, requireCrash bool) (*hwProofReceipt, *Finding) {
	fail := func(f, msg, fix string) (*hwProofReceipt, *Finding) {
		return nil, hwFail(f, "hw-proof/receipt", msg, fix)
	}
	clean := path.Clean(strings.TrimPrefix(receiptPath, "./"))
	if clean == "." || hp(clean, "/") || hp(clean, "..") {
		return fail(receiptPath, "HW-Receipt path must be a repo-relative path without '..'", "point HW-Receipt: to a committed or reachable repo-relative xbx receipt JSON")
	}
	if in.ReadFile == nil {
		return fail(clean, "cannot read HW-Receipt JSON (no file reader configured)", "ensure the xbx receipt JSON is readable by the gate")
	}
	raw, err := in.ReadFile(clean)
	if err != nil {
		return fail(clean, xsp("missing or unreadable HW-Receipt JSON: %v", err), "run xbx hardware proof and commit/attach the receipt JSON at "+clean)
	}
	var r hwProofReceipt
	if err := json.Unmarshal(raw, &r); err != nil {
		return fail(clean, xsp("invalid HW-Receipt JSON: %v", err), "regenerate the xbx receipt JSON with valid JSON fields (verdict, commit/tree/build_tag)")
	}
	verdict := strings.ToUpper(firstNonEmpty(r.Verdict, r.Status))
	if verdict == "" && r.OK != nil {
		verdict = map[bool]string{true: "PASS", false: "FAIL"}[*r.OK]
	}
	if verdict != "PASS" {
		return fail(clean, xsp("HW-Receipt verdict is %s (expected PASS)", cmp.Or(verdict, "MISSING")), "re-run the xbx hardware proof on the current HEAD until verdict is PASS")
	}
	rcCommit, rcTree, rcTag := firstNonEmpty(r.Commit, r.HeadSHA, r.headString(), r.SHA), xtr(r.Tree), xtr(r.BuildTag)
	switch {
	case rcCommit == "" && rcTree == "" && rcTag == "":
		return fail(clean, "HW-Receipt JSON lacks commit, tree, and build_tag (cannot verify freshness)", "include commit/tree (or build_tag) in the xbx receipt JSON matching HEAD")
	case rcCommit != "" && !hexPrefixMatch(rcCommit, in.HeadSHA):
		return fail(clean, xsp("stale HW-Receipt commit %s does not match HEAD %s", rcCommit, in.HeadSHA), "re-run xbx hardware proof on the current HEAD commit")
	case rcTree != "" && !hexPrefixMatch(rcTree, in.HeadTree):
		return fail(clean, xsp("stale HW-Receipt tree %s does not match HEAD tree %s", rcTree, in.HeadTree), "re-run xbx hardware proof on the current HEAD tree")
	case rcTag != "" && in.BuildTag != "" && rcTag != xtr(in.BuildTag):
		return fail(clean, xsp("stale HW-Receipt build_tag %s does not match %s", rcTag, in.BuildTag), "re-run xbx hardware proof for build_tag "+in.BuildTag)
	}
	if f := validateHWReceiptEvidence(clean, r, requireCrash); f != nil {
		return nil, f
	}
	return &r, nil
}

func touchesRuntimeC(paths sxStrs) bool {
	return slices.ContainsFunc(paths, func(p string) bool {
		p = path.Clean(strings.TrimPrefix(p, "./"))
		return hp(p, "src/") && strings.HasSuffix(p, ".c") && !hp(p, "src/dev/") && !hp(p, "src/playtest/")
	})
}

const hwBranchCovMinTenths = 950 // #1462: >= 95.0% unioned coverage (rounded to 0.1%) passes without per-guard waivers

func judgeBranchCoverage(receipts []*hwProofReceipt, waives map[string]bool) sxFindings {
	if waives["*"] {
		return nil
	}
	const rule = "hw-proof/branch-coverage"
	hit, missed, hasData := map[string]bool{}, map[string]bool{}, false
	for _, r := range receipts {
		hasData = hasData || r.HitBlocks != nil || r.MissedBlocks != nil
		for _, b := range r.HitBlocks {
			hit[normBlock(b)] = true
		}
		for _, b := range r.MissedBlocks {
			missed[normBlock(b)] = true
		}
	}
	if !hasData {
		return sxFindings{*hwFail("", rule, "closeout touches runtime C but no HW-Receipt carries branch coverage (hit_blocks/missed_blocks)", "run `h7 build <tag> --dev --cov-branch`, then `xbx bench --cov-branch-elf <occ.elf> --cov-branch-diff <diff>` (several HW-Receipt: trailers are united), or ask the owner for 'branch-waive *'")}
	}
	var bad []string
	waivedN := 0
	for b := range missed {
		if hit[b] {
			continue
		}
		if waives[b] {
			waivedN++
			continue
		}
		bad = append(bad, b)
	}
	if len(bad) == 0 {
		return nil
	}
	covered := len(hit) + waivedN
	total := covered + len(bad)
	tenths := (covered*1000 + total/2) / total
	if covered > 0 && tenths >= hwBranchCovMinTenths {
		return nil
	}
	slices.Sort(bad)
	shown := bad[:min(len(bad), 20)]
	msg := xsp("branch coverage %d/%d (%d.%d%% < 95.0%%); %d changed branch block(s) not covered by any HW-Receipt: %s", covered, total, tenths/10, tenths%10, len(bad), strings.Join(shown, ", "))
	if len(bad) > len(shown) {
		msg += xsp(" (+%d more)", len(bad)-len(shown))
	}
	return sxFindings{*hwFail(bad[0], rule, msg, "add a bench scene exercising these branches in another HW-Receipt: (target >= 95.0%) or request owner 'branch-waive <file:line>'")}
}

var hwMotionPhases = sxStrs{"fwd", "back", "strafe_l", "strafe_r", "pan_slow", "pan_fast"}

func judgeMotionProof(receipts []*hwProofReceipt, waived bool) sxFindings {
	if waived {
		return nil
	}
	const (
		rule = "hw-proof/motion"
		fix  = "run xbx bench with default --motion=true, or ask owner for 'motion-waive'"
	)
	hasProfile, seen := false, map[string]bool{}
	for _, r := range receipts {
		if xtr(r.MotionProfile) == "walk_strafe_pan_v1" {
			hasProfile = true
		}
		for _, ph := range r.MotionPhases {
			if p := xlo(xtr(ph)); p != "" {
				seen[p] = true
			}
		}
	}
	var missing sxStrs
	for _, req := range hwMotionPhases {
		if !seen[req] {
			missing = append(missing, req)
		}
	}
	if !hasProfile {
		msg := `closeout touches runtime C but no HW-Receipt carries motion_profile "walk_strafe_pan_v1" (static-camera benchmark refused)`
		if len(missing) > 0 {
			msg += xsp("; missing motion_phases: %s", strings.Join(missing, ", "))
		}
		return sxFindings{*hwFail("", rule, msg, fix)}
	}
	if len(missing) > 0 {
		return sxFindings{*hwFail("", rule, xsp("HW-Receipt motion_phases missing required phase(s): %s", strings.Join(missing, ", ")), fix)}
	}
	return nil
}

const hwMinScenes = 3

func judgeMinScenes(receipts []*hwProofReceipt) sxFindings {
	seen := map[string]bool{}
	for _, r := range receipts {
		for _, s := range r.sceneNames() {
			seen[s] = true
		}
	}
	if len(seen) >= hwMinScenes {
		return nil
	}
	return sxFindings{*hwFail("", "hw-proof/min-scenes",
		xsp("HW-Receipt union covers %d distinct scene(s); minimum %d required (#1354)", len(seen), hwMinScenes),
		"run xbx bench across at least 3 distinct scenes (e.g. a10_owner1,b30_warthog,dropship_shadow) and attach HW-Receipt: trailers")}
}

func judgeScenePerfAndOracle(receipts []*hwProofReceipt, hasVisual bool) sxFindings {
	var out sxFindings
	hasVisualDiffs := false
	hasGownChk := false
	hasAB := false
	for _, r := range receipts {
		if r.Mode == "ab" || len(r.SceneDeltas) > 0 {
			hasAB = true
		}
		if r.GownViolations != nil {
			hasGownChk = true
			if *r.GownViolations > 0 {
				out = append(out, *hwFail("", "hw-proof/gown-chk",
					xsp("HW-Receipt reports %d gown_chk=2 GOK_* violation(s)", *r.GownViolations),
					"fix the GPU ownership/shadow violation until gown_chk=2 reports 0 violations"))
			}
		}
		for _, vd := range r.VisualDiffs {
			hasVisualDiffs = true
			if !vd.OK {
				out = append(out, *hwFail("", "hw-proof/visual-oracle",
					xsp("visual oracle failed on %s: %s", vd.Scene, vd.Reason),
					"inspect base-vs-head PNG diff / flicker burst and fix the rendering regression"))
			}
		}
		if len(r.SceneDeltas) == 0 {
			continue
		}
		sysGPU, sysCPU := 0, 0
		sumGPU, sumCPU := 0.0, 0.0
		for _, d := range r.SceneDeltas {
			gth := max(d.GPUNoiseMS, 0.20)
			cth := max(d.CPUNoiseMS, 0.20)
			if d.Regressed || d.DeltaGPUMS > gth {
				out = append(out, *hwFail("", "hw-proof/per-scene-perf",
					xsp("scene %s regressed (gpu %+.3fms, band %.3fms)", d.Scene, d.DeltaGPUMS, gth),
					"fix the per-scene regression; noisy combat scenes cannot mask quiet scenes"))
			}
			if d.DeltaCPUMS > cth {
				out = append(out, *hwFail("", "hw-proof/per-scene-perf",
					xsp("scene %s regressed (cpu %+.3fms, band %.3fms)", d.Scene, d.DeltaCPUMS, cth),
					"fix the per-scene CPU regression; noisy scenes cannot mask quiet scenes"))
			}
			sumGPU += d.DeltaGPUMS
			sumCPU += d.DeltaCPUMS
			if d.DeltaGPUMS > max(0.25, 0.5*d.GPUNoiseMS) {
				sysGPU++
			}
			if d.DeltaCPUMS > max(0.25, 0.5*d.CPUNoiseMS) {
				sysCPU++
			}
		}
		if len(r.SceneDeltas) >= 2 && sysGPU > len(r.SceneDeltas)/2 && sumGPU > 0.15 {
			out = append(out, *hwFail("", "hw-proof/per-scene-perf",
				xsp("systematic GPU regression on %d/%d scenes (>max(0.25,0.5*noise), sum %+.2fms)", sysGPU, len(r.SceneDeltas), sumGPU),
				"eliminate systematic GPU overhead across scenes before merge"))
		}
		if len(r.SceneDeltas) >= 2 && sysCPU > len(r.SceneDeltas)/2 && sumCPU > 0.15 {
			out = append(out, *hwFail("", "hw-proof/per-scene-perf",
				xsp("systematic CPU regression on %d/%d scenes (>max(0.25,0.5*noise), sum %+.2fms)", sysCPU, len(r.SceneDeltas), sumCPU),
				"eliminate systematic CPU overhead across scenes before merge"))
		}
	}
	if hasAB && !hasGownChk {
		out = append(out, *hwFail("", "hw-proof/gown-chk",
			"A/B HW-Receipt omits gown_violations (must run xbx bench --gown-chk=true)",
			"re-run xbx bench with --gown-chk=true (default) and attach the receipt"))
	}
	if hasAB && hasVisual && !hasVisualDiffs {
		out = append(out, *hwFail("", "hw-proof/visual-oracle",
			"visual PR A/B HW-Receipt omits visual_diffs (must run xbx bench --visual-oracle=true)",
			"re-run xbx bench --base ... --head ... --visual-oracle=true and attach the receipt"))
	}
	return out
}

func judgeHWProof(in hwProofInput) sxFindings {
	var hasRuntime, hasVisual, hasCrash bool
	var visualPath string
	for _, p := range in.Paths {
		hasRuntime, hasCrash = hasRuntime || isRuntimePath(p), hasCrash || isCrashPath(p)
		if isVisualPath(p) {
			hasVisual, visualPath = true, cmp.Or(visualPath, p)
		}
	}
	closes := hwCloseIssueRe.FindAllStringSubmatch(in.Message, -1)
	hasClose := len(closes) > 0
	isSlice := hwParentIssueRe.MatchString(in.Message) && !hasClose
	_ = isSlice
	requireCrash := hasClose && (hasCrash || slices.ContainsFunc(closes, func(m []string) bool { return len(m) > 1 && m[1] == "763" }))
	if !hasRuntime && !hasClose && !hasVisual && !hasCrash {
		return nil
	}
	var out sxFindings
	add := func(file, rule, msg, fix string) { out = append(out, *hwFail(file, rule, msg, fix)) }
	if hasRuntime {
		hasCaller, hasUnwired := hwCallerRe.MatchString(in.Message), hwUnwiredRe.MatchString(in.Message)
		if !hasCaller && !hasUnwired {
			add("", "hw-proof/caller", "runtime change lacks `Caller: <file:func>` or `unwired-helper` declaration", "add `Caller: <file:func>` (or `unwired-helper` if staging an unwired helper) to the PR/commit message")
		} else if hasUnwired && hasClose {
			add("", "hw-proof/unwired-closeout", xsp("cannot close #%s with `unwired-helper`", closes[0][1]), "wire the helper and declare `Caller: <file:func>`, or remove Closes/Fixes #"+closes[0][1])
		}
	}
	var receipts []*hwProofReceipt
	if hasRuntime || hasClose {
		ms := hwReceiptRe.FindAllStringSubmatch(in.Message, -1)
		if len(ms) == 0 {
			add("", "hw-proof/receipt", "missing `HW-Receipt: <path>` trailer for runtime change or issue closeout", "add `HW-Receipt: <repo-relative-path-to-xbx-receipt.json>` with verdict PASS matching HEAD")
		}
		for _, m := range ms {
			if r, f := validateHWReceipt(m[1], in, requireCrash); f != nil {
				out = append(out, *f)
			} else {
				receipts = append(receipts, r)
			}
		}
	}
	if hasClose && len(receipts) > 0 && touchesRuntimeC(in.Paths) {
		out = append(out, judgeBranchCoverage(receipts, branchWaivesFrom(in.OwnerApprovals))...)
		out = append(out, judgeMotionProof(receipts, motionWaivedFrom(in.OwnerApprovals))...)
		out = append(out, judgeMinScenes(receipts)...)
		out = append(out, judgeScenePerfAndOracle(receipts, hasVisual)...)
	}
	if hasClose && hasRuntime && !in.PlaytestOK {
		add("", "hw-proof/playtest-ok",
			xsp("missing owner `playtest-ok <sha>` on owning issue #%s matching HEAD or HEAD^{tree}", closes[0][1]),
			xsp("post `playtest-ok %s` on issue #%s after live Xbox playtest (strict tree-match carry-forward supported)",
				shortSHA(in.HeadSHA), closes[0][1]))
	}
	if hasVisual {
		var shots sxStrs
		for _, m := range hwVisualShotRe.FindAllStringSubmatch(in.Message, -1) {
			shots = append(shots, m[1])
		}
		for _, r := range receipts {
			shots = append(shots, r.VisualShots...)
		}
		if len(shots) == 0 {
			add(visualPath, "hw-proof/visual-shot", "visual change lacks `Visual-Shot: <path-or-url>` hardware screencapture reference", "add at least one `Visual-Shot: <path-or-url>` capturing the changed rendering/UI on hardware")
		} else if in.ReadFile != nil {
			for _, s := range shots {
				if ls := xlo(xtr(s)); hp(ls, "http://") || hp(ls, "https://") {
					continue
				}
				clean := path.Clean(strings.TrimPrefix(s, "./"))
				if clean == "." || hp(clean, "/") || hp(clean, "..") {
					add(s, "hw-proof/visual-shot", "Visual-Shot local path must be repo-relative without '..'", "commit/stage the PNG at a repo-relative path or use an https:// URL")
					break
				}
				if _, err := in.ReadFile(clean); err != nil {
					add(clean, "hw-proof/visual-shot", xsp("Visual-Shot file missing or unreadable: %v", err), "attach the hardware screencapture PNG at "+clean+" or update Visual-Shot:")
					break
				}
			}
		}
	}
	return out
}

func checkHWProof(ctx xctx, e *Env) (sxFindings, error) {
	var paths sxStrs
	for _, ch := range e.Changes {
		if ch.Status != 'D' {
			paths = append(paths, ch.Path)
		}
	}
	gitOut := func(args ...string) string {
		if out, err := e.Git(ctx, args...); err == nil {
			return string(out)
		}
		return ""
	}
	ref := cmp.Or(e.OrigHead, "HEAD")
	msg := os.Getenv("H7_PR_BODY")
	if body := gitOut("log", "-1", "--format=%B", ref); body != "" {
		msg = strings.TrimLeft(msg+"\n"+body, "\n")
	}
	var ap []string
	var playtestOK bool
	headSHA := cmp.Or(e.OrigHead, xtr(gitOut("rev-parse", "HEAD")))
	headTree := xtr(gitOut("rev-parse", ref+"^{tree}"))
	if ms := hwCloseIssueRe.FindAllStringSubmatch(msg, -1); len(ms) > 0 {
		for _, m := range ms {
			if len(m) > 1 {
				_, ib := ownerTexts(ctx, e, m[1])
				ap = append(ap, string(ib))
			}
		}
		_, b := ownerTexts(ctx, e, runTicket(ctx, e))
		ap = append(ap, string(b))
		for _, txt := range ap {
			for _, pm := range hwPlaytestOKRe.FindAllStringSubmatch(txt, -1) {
				sha := xlo(pm[1])
				if (len(sha) >= 7 && hp(xlo(headSHA), sha)) ||
					(headTree != "" && xtr(gitOut("rev-parse", sha+"^{tree}")) == headTree) {
					playtestOK = true
				}
			}
		}
	}
	return judgeHWProof(hwProofInput{
		Paths: paths, Message: msg,
		HeadSHA: headSHA, HeadTree: headTree, PlaytestOK: playtestOK,
		BuildTag: os.Getenv("H7_BUILD_TAG"), OwnerApprovals: ap,
		ReadFile: func(p string) ([]byte, error) {
			if b, err := e.Read(ctx, p); err == nil {
				return b, nil
			}
			clean := path.Clean(strings.ReplaceAll(strings.TrimSpace(p), "\\", "/"))
			if clean == "." || hp(clean, "/") || hp(clean, "..") || strings.Contains(clean, "/..") {
				return nil, xef("refusing non-repo-relative path %q", p)
			}
			var lastErr error
			for _, root := range [2]string{e.Root, e.OrigRoot} {
				if root == "" {
					continue
				}
				full := filepath.Join(root, filepath.FromSlash(clean))
				rel, err := filepath.Rel(root, full)
				if err != nil || filepath.IsAbs(rel) || rel == ".." || hp(rel, ".."+string(os.PathSeparator)) {
					return nil, xef("refusing path outside repo root: %q", p)
				}
				b, err := os.ReadFile(full)
				if err == nil {
					return b, nil
				}
				lastErr = err
			}
			return nil, lastErr
		},
	}), nil
}
