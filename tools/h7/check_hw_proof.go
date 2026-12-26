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

type hwLeverRung struct {
	Rung       int     `json:"rung"`
	Label      string  `json:"label"`
	Role       string  `json:"role"` // "enhance", "baseline", "degrade"
	CPUMS      float64 `json:"cpu_ms"`
	GPUMS      float64 `json:"gpu_ms"`
	MedianMS   float64 `json:"median_ms"`
	DeltaCPUMS float64 `json:"delta_cpu_ms,omitempty"`
	DeltaGPUMS float64 `json:"delta_gpu_ms,omitempty"`
	DeltaMS    float64 `json:"delta_ms,omitempty"`
}

type hwLeverSweep struct {
	Lever         string        `json:"lever"`
	Scene         string        `json:"scene"`
	Axis          string        `json:"axis"`           // "gpu", "cpu", "cpu+gpu"
	Adds          string        `json:"adds,omitempty"` // "", "gpu", "cpu"
	BaselineLabel string        `json:"baseline_label"`
	BaselineMS    float64       `json:"baseline_ms"`
	BaselineCPUMS float64       `json:"baseline_cpu_ms"`
	BaselineGPUMS float64       `json:"baseline_gpu_ms"`
	NoiseMS       float64       `json:"noise_ms"`
	Rungs         []hwLeverRung `json:"rungs"`
	OK            bool          `json:"ok"`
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
	Scene       string            `json:"scene,omitempty"`
	Scenes      []json.RawMessage `json:"scenes,omitempty"`
	LeverSweeps []hwLeverSweep    `json:"lever_sweeps,omitempty"`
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
	Paths    sxStrs
	Message  string
	HeadSHA  string
	HeadTree string
	BuildTag string
	ReadFile func(p string) ([]byte, error)
	// OwnerApprovals are owner approval lines (valve/hw-waive/branch-waive/lever-waive ...); judged for `branch-waive <file:line>` and `lever-waive <LEVER>`.
	OwnerApprovals []string
	ChangedDiff    string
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
		sxStrs{"src/pf_ov.c", "src/asm/61_stats.asm", "src/res_modes.c", "src/res_switch.c", "src/gpu_res.c", "src/gpu_hybrid.c", "src/gpu_resolve.c", "src/dyn_res.c", "src/present_pacing.c", "src/asm/20_menu.asm"},
		sxStrs{"src/occ", "src/shd", "src/refl", "src/asm/30_", "src/asm/31_", "src/asm/32_", "src/asm/33_", "src/asm/34_", "src/asm/35_", "src/asm/36_", "src/asm/50_", "src/asm/51_", "src/ui_", "oxos/kernel/src/hardware/video/"})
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
	for b := range missed {
		if !hit[b] && !waives[b] {
			bad = append(bad, b)
		}
	}
	if len(bad) == 0 {
		return nil
	}
	slices.Sort(bad)
	shown := bad[:min(len(bad), 20)]
	msg := xsp("%d changed branch block(s) not covered by any HW-Receipt: %s", len(bad), strings.Join(shown, ", "))
	if len(bad) > len(shown) {
		msg += xsp(" (+%d more)", len(bad)-len(shown))
	}
	return sxFindings{*hwFail(bad[0], rule, msg, "add a bench scene exercising these branches in another HW-Receipt: or request owner 'branch-waive <file:line>'")}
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

func touchedLeversFrom(paths sxStrs, diff string) sxStrs {
	seen := map[string]bool{}
	add := func(l string) { seen[l] = true }
	for _, p := range paths {
		if p == "src/texfilter_modes.h" {
			add("GL_TFILT")
		}
	}
	anyHit := false
	for ln := range strings.SplitSeq(diff, "\n") {
		if len(ln) == 0 || (ln[0] != '+' && ln[0] != '-') || strings.HasPrefix(ln, "+++") || strings.HasPrefix(ln, "---") {
			continue
		}
		body := ln[1:]
		if strings.Contains(body, "GL_TFILT") || strings.Contains(body, "tfl_rungs") || strings.Contains(body, "g_tfl_cur") || strings.Contains(body, "tfl_sync_") {
			add("GL_TFILT")
		}
		if strings.Contains(body, "GL_WLDN") || strings.Contains(body, "wldn_p4") {
			add("GL_WLDN")
		}
		if strings.Contains(body, "GL_RAD") {
			add("GL_RAD")
		}
		if strings.Contains(body, "GL_DEC") {
			add("GL_DEC")
		}
		if strings.Contains(body, "GL_SHD") || strings.Contains(body, "gov_lod") || strings.Contains(body, "gov_shd_lv") {
			add("GL_SHD")
		}
		if strings.Contains(body, "GL_LTRI") {
			add("GL_LTRI")
		}
		if strings.Contains(body, "GL_RES") {
			add("GL_RES")
		}
		if strings.Contains(body, "CL_PTL") {
			add("CL_PTL")
		}
		if strings.Contains(body, "CL_TL") {
			add("CL_TL")
		}
		if strings.Contains(body, "CL_AI") {
			add("CL_AI")
		}
		if strings.Contains(body, "lr_tab") || strings.Contains(body, "gl[") || strings.Contains(body, "gov_lv[") || strings.Contains(body, "gov_level(") || strings.Contains(body, "cl_lv") {
			anyHit = true
		}
	}
	if len(seen) == 0 && anyHit {
		return sxStrs{"ANY"}
	}
	out := make(sxStrs, 0, len(seen))
	for k := range seen {
		out = append(out, k)
	}
	slices.Sort(out)
	return out
}

func judgeLeverSweepOne(s hwLeverSweep) sxFindings {
	const rule = "hw-proof/lever-sweep"
	fix := xsp("re-run `xbx bench --lever-sweep %s` or fix the lever perf regression (or request owner 'lever-waive %s')", cmp.Or(s.Lever, "<LEVER>"), cmp.Or(s.Lever, "<LEVER>"))
	fail := func(msg string) sxFindings { return sxFindings{*hwFail("", rule, xsp("lever %s: %s", s.Lever, msg), fix)} }
	if !s.OK || xtr(s.Scene) == "" || s.BaselineMS <= 0 || len(s.Rungs) < 2 {
		return fail("invalid or failing lever_sweep entry (need ok=true, scene, baseline_ms>0, >=2 rungs)")
	}
	axis := xlo(xtr(s.Axis))
	axisVal := func(r hwLeverRung) (float64, float64) {
		switch axis {
		case "gpu":
			return r.GPUMS, s.BaselineGPUMS
		case "cpu":
			return r.CPUMS, s.BaselineCPUMS
		default:
			return r.MedianMS, s.BaselineMS
		}
	}
	tolBase, tolDeg, tolMono := max(s.NoiseMS, 0.25), max(s.NoiseMS, 0.15), max(s.NoiseMS, 0.25)
	var out sxFindings
	haveBase, haveDeg, prevDeg, deepestDeg, baseRef := false, false, 0.0, 0.0, 0.0
	for _, r := range s.Rungs {
		v, b := axisVal(r)
		baseRef = b
		role := xlo(xtr(r.Role))
		switch role {
		case "baseline":
			haveBase = true
			if v <= 0 {
				out = append(out, *hwFail("", rule, xsp("%s baseline rung %s unmeasured (%.2fms)", s.Lever, r.Label, v), fix))
			} else if v-b > tolBase {
				out = append(out, *hwFail("", rule, xsp("%s baseline rung %s regressed (+%.2fms > %.2fms)", s.Lever, r.Label, v-b, tolBase), fix))
			}
		case "degrade":
			if v <= 0 {
				out = append(out, *hwFail("", rule, xsp("%s degrade rung %s unmeasured (%.2fms)", s.Lever, r.Label, v), fix))
			} else if v-b > tolDeg {
				out = append(out, *hwFail("", rule, xsp("%s degrade rung %s slower than baseline (+%.2fms > %.2fms)", s.Lever, r.Label, v-b, tolDeg), fix))
			}
			if haveDeg && v > prevDeg+tolMono {
				out = append(out, *hwFail("", rule, xsp("%s degrade rung %s broke monotonicity (%.2fms > %.2fms + %.2fms)", s.Lever, r.Label, v, prevDeg, tolMono), fix))
			}
			haveDeg, prevDeg, deepestDeg = true, v, v
		case "enhance":
			if v <= 0 {
				out = append(out, *hwFail("", rule, xsp("%s enhance rung %s unmeasured (%.2fms)", s.Lever, r.Label, v), fix))
			}
		}
		if strings.TrimSpace(s.Adds) == "" && (role == "baseline" || role == "degrade") {
			if axis == "gpu" && r.CPUMS-s.BaselineCPUMS > tolBase {
				out = append(out, *hwFail("", rule, xsp("%s rung %s cross-axis CPU regression (+%.2fms > %.2fms)", s.Lever, r.Label, r.CPUMS-s.BaselineCPUMS, tolBase), fix))
			} else if axis == "cpu" && r.GPUMS-s.BaselineGPUMS > tolBase {
				out = append(out, *hwFail("", rule, xsp("%s rung %s cross-axis GPU regression (+%.2fms > %.2fms)", s.Lever, r.Label, r.GPUMS-s.BaselineGPUMS, tolBase), fix))
			}
		}
	}
	if !haveBase {
		out = append(out, *hwFail("", rule, xsp("%s sweep missing required baseline rung", s.Lever), fix))
	}
	if !haveDeg {
		out = append(out, *hwFail("", rule, xsp("%s sweep missing required degrade rung", s.Lever), fix))
	} else if deepestDeg >= baseRef {
		out = append(out, *hwFail("", rule, xsp("%s deepest degrade rung did not improve over baseline (%.2fms >= %.2fms; catches no-op stubs)", s.Lever, deepestDeg, baseRef), fix))
	}
	return out
}

func judgeLeverSweeps(receipts []*hwProofReceipt, touchedLevers sxStrs, waives map[string]bool) sxFindings {
	if len(touchedLevers) == 0 || waives["*"] {
		return nil
	}
	byLever := map[string]hwLeverSweep{}
	for _, r := range receipts {
		for _, s := range r.LeverSweeps {
			byLever[strings.ToUpper(xtr(s.Lever))] = s
		}
	}
	var out sxFindings
	for _, L := range touchedLevers {
		if waives[L] {
			continue
		}
		if L == "ANY" {
			if len(byLever) == 0 {
				out = append(out, *hwFail("", "hw-proof/lever-sweep", "governor lever table modified without any lever_sweeps entry in HW-Receipt", "run `xbx bench --lever-sweep <LEVER>` or request owner 'lever-waive *'"))
				continue
			}
			for _, s := range byLever {
				out = append(out, judgeLeverSweepOne(s)...)
			}
			continue
		}
		s, ok := byLever[L]
		if !ok {
			out = append(out, *hwFail("", "hw-proof/lever-sweep", xsp("PR touches lever %s but HW-Receipt lacks lever_sweeps entry for %s", L, L), xsp("run `xbx bench --lever-sweep %s` or request owner 'lever-waive %s'", L, L)))
			continue
		}
		out = append(out, judgeLeverSweepOne(s)...)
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
		out = append(out, judgeLeverSweeps(receipts, touchedLeversFrom(in.Paths, in.ChangedDiff), leverWaivesFrom(in.OwnerApprovals))...)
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
	var diffText string
	if hwCloseIssueRe.MatchString(msg) && touchesRuntimeC(paths) {
		_, b := ownerTexts(ctx, e, runTicket(ctx, e))
		ap = []string{string(b)}
		base := cmp.Or(e.MergeBase, ref+"~1")
		diffText = gitOut("diff", "-U0", base+".."+ref, "--", "src/")
	}
	return judgeHWProof(hwProofInput{
		Paths: paths, Message: msg,
		HeadSHA: cmp.Or(e.OrigHead, xtr(gitOut("rev-parse", "HEAD"))), HeadTree: xtr(gitOut("rev-parse", ref+"^{tree}")),
		BuildTag: os.Getenv("H7_BUILD_TAG"), OwnerApprovals: ap, ChangedDiff: diffText,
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
