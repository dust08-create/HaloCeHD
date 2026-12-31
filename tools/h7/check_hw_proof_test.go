package main

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func memReader(files map[string]string) func(string) ([]byte, error) {
	return func(p string) ([]byte, error) {
		if s, ok := files[p]; ok {
			return []byte(s), nil
		}
		return nil, errors.New("not found")
	}
}

func hasRule(fs []Finding, rule string) bool {
	for _, f := range fs {
		if f.Rule == rule {
			return true
		}
	}
	return false
}

func TestJudgeHWProof_NonRuntimeNoClose(t *testing.T) {
	fs := judgeHWProof(hwProofInput{
		Paths:   []string{"docs/notes.md"},
		Message: "docs: clarify notes",
	})
	if len(fs) != 0 {
		t.Fatalf("expected 0 findings for non-runtime non-closeout PR, got %+v", fs)
	}
}

const testMotionJSON = `"motion_profile":"walk_strafe_pan_v1","motion_phases":["fwd","back","strafe_l","strafe_r","pan_slow","pan_fast"],"scenes":["a10_owner1","b30_warthog","dropship_shadow"]`

func TestJudgeHWProof_RuntimePass(t *testing.T) {
	in := hwProofInput{
		Paths:      []string{"src/pf_ov.c"},
		Message:    "Closes #987\nCaller: src/pf_ov.c:pf_ov_draw\nHW-Receipt: receipts/987.json\nVisual-Shot: receipts/987.png\n",
		HeadSHA:    "662084aa11223344556677889900aabbccddeeff",
		HeadTree:   "deadbeef11223344556677889900aabbccddeeff",
		PlaytestOK: true,
		ReadFile: memReader(map[string]string{
			"receipts/987.json": `{"verdict":"PASS","commit":"662084aa","tree":"deadbeef","hit_blocks":["src/pf_ov.c:10"],"missed_blocks":[],` + testMotionJSON + `}`,
			"receipts/987.png":  "PNG",
		}),
	}
	if fs := judgeHWProof(in); len(fs) != 0 {
		t.Fatalf("expected pass, got %+v", fs)
	}
}

func TestJudgeHWProof_MissingCallerAndReceipt(t *testing.T) {
	fs := judgeHWProof(hwProofInput{
		Paths:   []string{"oxos/kernel/sched.c"},
		Message: "oxos: adjust tick handler",
		HeadSHA: "662084aa11223344556677889900aabbccddeeff",
	})
	if !hasRule(fs, "hw-proof/caller") || !hasRule(fs, "hw-proof/receipt") {
		t.Fatalf("expected caller and receipt findings, got %+v", fs)
	}
}

func TestJudgeHWProof_UnwiredHelperBlocksCloseout(t *testing.T) {
	in := hwProofInput{
		Paths:   []string{"src/dev/telem.c"},
		Message: "Fixes #763\nunwired-helper\nHW-Receipt: receipts/763.json\n",
		HeadSHA: "662084aa11223344556677889900aabbccddeeff",
		ReadFile: memReader(map[string]string{
			"receipts/763.json": `{"verdict":"PASS","commit":"662084aa"}`,
		}),
	}
	fs := judgeHWProof(in)
	if !hasRule(fs, "hw-proof/unwired-closeout") {
		t.Fatalf("expected hw-proof/unwired-closeout finding, got %+v", fs)
	}
}

func TestJudgeHWProof_StaleAndFailingReceipt(t *testing.T) {
	cases := []struct {
		name    string
		json    string
		wantSub string
	}{
		{"invalid_json", `{not json`, "invalid HW-Receipt JSON"},
		{"fail_verdict", `{"verdict":"FAIL","commit":"662084aa"}`, "expected PASS"},
		{"missing_anchor", `{"verdict":"PASS"}`, "lacks commit, tree, and build_tag"},
		{"stale_commit", `{"verdict":"PASS","commit":"11111111"}`, "stale HW-Receipt commit"},
		{"stale_tree", `{"verdict":"PASS","tree":"22222222"}`, "stale HW-Receipt tree"},
		{"stale_tag", `{"verdict":"PASS","build_tag":"v1"}`, "stale HW-Receipt build_tag"},
		{"zero_coverage", `{"verdict":"PASS","commit":"662084aa","coverage":{"fn":0}}`, "no executed counts > 0"},
		{"failed_assertion", `{"verdict":"PASS","commit":"662084aa","assertions":[{"name":"res","ok":false,"got":"720p","want":"480p"}]}`, "assertion \"res\" failed"},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			in := hwProofInput{
				Paths:    []string{"src/core.c"},
				Message:  "Caller: src/core.c:init\nHW-Receipt: receipts/r.json\n",
				HeadSHA:  "662084aa11223344556677889900aabbccddeeff",
				HeadTree: "deadbeef11223344556677889900aabbccddeeff",
				BuildTag: "v2",
				ReadFile: memReader(map[string]string{"receipts/r.json": tc.json}),
			}
			fs := judgeHWProof(in)
			if len(fs) != 1 || !strings.Contains(fs[0].Msg, tc.wantSub) {
				t.Fatalf("case %s: expected msg containing %q, got %+v", tc.name, tc.wantSub, fs)
			}
		})
	}
}

func TestJudgeHWProof_VisualPathRequiresShot(t *testing.T) {
	visuals := []string{
		"src/occ_pass.c",
		"src/shd_main.c",
		"src/refl_probe.c",
		"src/pf_ov.c",
		"src/res_modes.c",
		"src/res_switch.c",
		"src/gpu_res.c",
		"src/gpu_hybrid.c",
		"src/gpu_resolve.c",
		"src/present_pacing.c",
		"src/asm/20_menu.asm",
		"src/asm/30_hud.asm",
		"src/asm/31_menu.asm",
		"src/asm/32_post.asm",
		"src/asm/34_vid.asm",
		"src/asm/35_ui.asm",
		"src/asm/36_tex_filter.asm",
		"src/asm/50_zoom.asm",
		"src/asm/51_vid.asm",
		"src/asm/61_stats.asm",
		"src/ui_menu.c",
		"oxos/kernel/src/hardware/video/nv2a.cpp",
	}
	for _, vp := range visuals {
		in := hwProofInput{
			Paths:   []string{vp},
			Message: "Caller: " + vp + ":fn\nHW-Receipt: receipts/v.json\n",
			HeadSHA: "662084aa11223344556677889900aabbccddeeff",
			ReadFile: memReader(map[string]string{
				"receipts/v.json": `{"verdict":"PASS","commit":"662084aa"}`,
			}),
		}
		fs := judgeHWProof(in)
		if !hasRule(fs, "hw-proof/visual-shot") {
			t.Fatalf("expected visual-shot finding for %s, got %+v", vp, fs)
		}
	}
}

func TestJudgeHWProof_MissingVisualShotFile(t *testing.T) {
	in := hwProofInput{
		Paths:   []string{"src/res_switch.c"},
		Message: "Caller: src/res_switch.c:apply\nHW-Receipt: receipts/v.json\nVisual-Shot: receipts/missing.png\n",
		HeadSHA: "662084aa11223344556677889900aabbccddeeff",
		ReadFile: memReader(map[string]string{
			"receipts/v.json": `{"verdict":"PASS","commit":"662084aa"}`,
		}),
	}
	fs := judgeHWProof(in)
	if !hasRule(fs, "hw-proof/visual-shot") {
		t.Fatalf("expected missing Visual-Shot file finding, got %+v", fs)
	}
}

func TestJudgeHWProof_CrashCloseoutRequiresDecodedDumps(t *testing.T) {
	base := hwProofInput{
		Paths:   []string{"src/dev/rl.c"},
		Message: "Closes #763\nCaller: src/dev/rl.c:rl_fault\nHW-Receipt: receipts/763.json\n",
		HeadSHA: "662084aa11223344556677889900aabbccddeeff",
	}

	// Missing crash_dumps blocks closeout.
	inMissing := base
	inMissing.ReadFile = memReader(map[string]string{
		"receipts/763.json": `{"verdict":"PASS","commit":"662084aa"}`,
	})
	if fs := judgeHWProof(inMissing); !hasRule(fs, "hw-proof/crash-dump") {
		t.Fatalf("expected crash-dump finding when missing on #763 closeout, got %+v", fs)
	}

	// Bad CRC or undecoded dump fails.
	inBadCRC := base
	inBadCRC.ReadFile = memReader(map[string]string{
		"receipts/763.json": `{"verdict":"PASS","commit":"662084aa","crash_dumps":[{"case":"pf_null","file":"crash/pf.bin","decoded":true,"crc_ok":false,"vector":14,"eip":"0x00123456"}]}`,
	})
	if fs := judgeHWProof(inBadCRC); !hasRule(fs, "hw-proof/crash-dump") {
		t.Fatalf("expected crash-dump finding on bad crc, got %+v", fs)
	}

	// Missing vector and eip fails.
	inNoCause := base
	inNoCause.ReadFile = memReader(map[string]string{
		"receipts/763.json": `{"verdict":"PASS","commit":"662084aa","crash_dumps":[{"case":"pf_null","file":"crash/pf.bin","decoded":true,"crc_ok":true}]}`,
	})
	if fs := judgeHWProof(inNoCause); !hasRule(fs, "hw-proof/crash-dump") {
		t.Fatalf("expected crash-dump finding on missing cause, got %+v", fs)
	}

	// Absolute or traversal file path fails.
	inAbs := base
	inAbs.ReadFile = memReader(map[string]string{
		"receipts/763.json": `{"verdict":"PASS","commit":"662084aa","crash_dumps":[{"case":"pf_null","file":"/tmp/pf.bin","decoded":true,"crc_ok":true,"vector":14,"eip":"0x00123456"}]}`,
	})
	if fs := judgeHWProof(inAbs); !hasRule(fs, "hw-proof/crash-dump") {
		t.Fatalf("expected crash-dump finding on absolute file path, got %+v", fs)
	}

	// Valid decoded dump passes.
	inOK := base
	inOK.PlaytestOK = true
	inOK.ReadFile = memReader(map[string]string{
		"receipts/763.json": `{"verdict":"PASS","commit":"662084aa","coverage":{"rl_fault":1},"assertions":[{"name":"recovered","ok":true}],"crash_dumps":[{"case":"pf_null","file":"crash/pf.bin","decoded":true,"crc_ok":true,"vector":14,"eip":"0x00123456","map_name":"ui"}]}`,
	})
	if fs := judgeHWProof(inOK); len(fs) != 0 {
		t.Fatalf("expected valid #763 closeout to pass, got %+v", fs)
	}
}

func TestJudgeHWProof_ReceiptRejectsTraversal(t *testing.T) {
	in := hwProofInput{
		Paths:   []string{"src/a.c"},
		Message: "Caller: src/a.c:f\nHW-Receipt: ../outside.json\n",
		HeadSHA: "662084aa11223344556677889900aabbccddeeff",
	}
	fs := judgeHWProof(in)
	if !hasRule(fs, "hw-proof/receipt") {
		t.Fatalf("expected receipt traversal failure, got %+v", fs)
	}
}

func TestJudgeHWProof_PlaytestOK(t *testing.T) {
	base := hwProofInput{
		Paths:    []string{"src/pf_ov.c"},
		Message:  "Closes #1480\nCaller: src/pf_ov.c:pf_ov_draw\nHW-Receipt: receipts/1480.json\nVisual-Shot: receipts/1480.png\n",
		HeadSHA:  "662084aa11223344556677889900aabbccddeeff",
		HeadTree: "deadbeef11223344556677889900aabbccddeeff",
		ReadFile: memReader(map[string]string{
			"receipts/1480.json": `{"verdict":"PASS","commit":"662084aa","tree":"deadbeef","hit_blocks":["src/pf_ov.c:10"],"missed_blocks":[],` + testMotionJSON + `}`,
			"receipts/1480.png":  "PNG",
		}),
	}
	if fs := judgeHWProof(base); !hasRule(fs, "hw-proof/playtest-ok") {
		t.Fatalf("expected playtest-ok failure when missing, got %+v", fs)
	}
	okCarry := base
	okCarry.PlaytestOK = true
	if fs := judgeHWProof(okCarry); len(fs) != 0 {
		t.Fatalf("expected pass with verified playtest-ok tree match, got %+v", fs)
	}
	mismatch := base
	mismatch.Paths = []string{"src/pf_ov.c", "tools/hosttest/x_test.go"}
	mismatch.PlaytestOK = false
	if fs := judgeHWProof(mismatch); !hasRule(fs, "hw-proof/playtest-ok") {
		t.Fatalf("expected strict fail-closed on tree mismatch, got %+v", fs)
	}
	slice := base
	slice.Message = "Parent: #1480\nCaller: src/pf_ov.c:pf_ov_draw\nHW-Receipt: receipts/1480.json\nVisual-Shot: receipts/1480.png\n"
	if fs := judgeHWProof(slice); hasRule(fs, "hw-proof/playtest-ok") {
		t.Fatalf("expected Parent slice exemption, got %+v", fs)
	}
}

func branchCovInput(msg string, paths []string, approvals []string, receipts map[string]string) hwProofInput {
	return hwProofInput{
		Paths:          paths,
		Message:        msg,
		HeadSHA:        "662084aa11223344556677889900aabbccddeeff",
		PlaytestOK:     true,
		OwnerApprovals: approvals,
		ReadFile:       memReader(receipts),
	}
}

const branchCovMsg = "Closes #1222\nCaller: src/occ_hyb.c:occ_hyb\nHW-Receipt: receipts/a.json\nHW-Receipt: receipts/b.json\nVisual-Shot: https://example.invalid/s.png\n"

func TestJudgeHWProof_BranchCoverageUnion(t *testing.T) {
	paths := []string{"src/occ_hyb.c"}
	a := `{"verdict":"PASS","commit":"662084aa","hit_blocks":["src/occ_hyb.c:50"],"missed_blocks":["src/occ_hyb.c:100"],` + testMotionJSON + `}`
	b := `{"verdict":"PASS","commit":"662084aa","hit_blocks":["src/occ_hyb.c:100"],"missed_blocks":[]}`
	in := branchCovInput(branchCovMsg, paths, nil, map[string]string{"receipts/a.json": a, "receipts/b.json": b})
	if fs := judgeHWProof(in); len(fs) != 0 {
		t.Fatalf("union of receipts should cover src/occ_hyb.c:100, got %+v", fs)
	}
}

func TestJudgeHWProof_BranchCoverageMissingData(t *testing.T) {
	paths := []string{"src/occ_hyb.c"}
	rc := `{"verdict":"PASS","commit":"662084aa"}`
	files := map[string]string{"receipts/a.json": rc, "receipts/b.json": rc}
	if fs := judgeHWProof(branchCovInput(branchCovMsg, paths, nil, files)); !hasRule(fs, "hw-proof/branch-coverage") {
		t.Fatalf("expected hw-proof/branch-coverage without coverage data, got %+v", fs)
	}
	if fs := judgeHWProof(branchCovInput(branchCovMsg, paths, []string{"branch-waive *\n"}, files)); hasRule(fs, "hw-proof/branch-coverage") {
		t.Fatalf("branch-waive * should waive missing coverage, got %+v", fs)
	}
	// hit_blocks with an empty missed_blocks is valid data.
	ok := `{"verdict":"PASS","commit":"662084aa","hit_blocks":["src/occ_hyb.c:1"],"missed_blocks":[]}`
	files = map[string]string{"receipts/a.json": ok, "receipts/b.json": rc}
	if fs := judgeHWProof(branchCovInput(branchCovMsg, paths, nil, files)); hasRule(fs, "hw-proof/branch-coverage") {
		t.Fatalf("hit_blocks with empty missed_blocks is valid coverage, got %+v", fs)
	}
}

func TestJudgeHWProof_BranchCoverageUncoveredAndWaive(t *testing.T) {
	paths := []string{"src/occ_hyb.c"}
	a := `{"verdict":"PASS","commit":"662084aa","hit_blocks":["src/occ_hyb.c:50"],"missed_blocks":["src/occ_hyb.c:100","src/occ_hyb.c:200"]}`
	b := `{"verdict":"PASS","commit":"662084aa","hit_blocks":["src/occ_hyb.c:60"],"missed_blocks":["src/occ_hyb.c:100"]}`
	files := map[string]string{"receipts/a.json": a, "receipts/b.json": b}
	fs := judgeHWProof(branchCovInput(branchCovMsg, paths, nil, files))
	if !hasRule(fs, "hw-proof/branch-coverage") {
		t.Fatalf("expected uncovered finding, got %+v", fs)
	}
	for _, f := range fs {
		if f.Rule == "hw-proof/branch-coverage" && (!strings.Contains(f.Msg, "src/occ_hyb.c:100") || !strings.Contains(f.Msg, "src/occ_hyb.c:200")) {
			t.Fatalf("finding must name both blocks, got %q", f.Msg)
		}
	}
	fs = judgeHWProof(branchCovInput(branchCovMsg, paths, []string{"hw-waive\nbranch-waive src/occ_hyb.c:100\n"}, files))
	var msg string
	for _, f := range fs {
		if f.Rule == "hw-proof/branch-coverage" {
			msg = f.Msg
		}
	}
	if msg == "" || strings.Contains(msg, "src/occ_hyb.c:100") || !strings.Contains(msg, "src/occ_hyb.c:200") {
		t.Fatalf("branch-waive :100 must waive only :100, still failing :200; got %+v", fs)
	}
	fs = judgeHWProof(branchCovInput(branchCovMsg, paths, []string{"branch-waive src/occ_hyb.c:100\nbranch-waive .\\src\\occ_hyb.c:200\n"}, files))
	if hasRule(fs, "hw-proof/branch-coverage") {
		t.Fatalf("both blocks waived (slash-normalized), got %+v", fs)
	}
}

func TestJudgeHWProof_BranchCoverage95PercentTarget(t *testing.T) {
	paths := []string{"src/late_sky.c"}
	makeList := func(prefix string, start, n int) string {
		parts := make([]string, n)
		for i := 0; i < n; i++ {
			parts[i] = xsp(`"%s:%d"`, prefix, start+i)
		}
		return strings.Join(parts, ",")
	}
	// 19/20 (95.0%) passes.
	ok95 := `{"verdict":"PASS","commit":"662084aa","hit_blocks":[` + makeList("src/late_sky.c", 1, 19) + `],"missed_blocks":["src/late_sky.c:20"],` + testMotionJSON + `}`
	if fs := judgeHWProof(branchCovInput(branchCovMsg, paths, nil, map[string]string{"receipts/a.json": ok95})); hasRule(fs, "hw-proof/branch-coverage") {
		t.Fatalf("19/20 (95.0%%) must pass, got %+v", fs)
	}
	// 18/20 (90.0%) fails.
	fail90 := `{"verdict":"PASS","commit":"662084aa","hit_blocks":[` + makeList("src/late_sky.c", 1, 18) + `],"missed_blocks":["src/late_sky.c:19","src/late_sky.c:20"],` + testMotionJSON + `}`
	if fs := judgeHWProof(branchCovInput(branchCovMsg, paths, nil, map[string]string{"receipts/a.json": fail90})); !hasRule(fs, "hw-proof/branch-coverage") {
		t.Fatalf("18/20 (90.0%%) must fail, got %+v", fs)
	}
	// 113/119 (94.96% -> 95.0% rounded to 0.1%) passes; 112/119 (94.1%) fails.
	ok113 := `{"verdict":"PASS","commit":"662084aa","hit_blocks":[` + makeList("src/late_sky.c", 1, 113) + `],"missed_blocks":[` + makeList("src/late_sky.c", 200, 6) + `],` + testMotionJSON + `}`
	if fs := judgeHWProof(branchCovInput(branchCovMsg, paths, nil, map[string]string{"receipts/a.json": ok113})); hasRule(fs, "hw-proof/branch-coverage") {
		t.Fatalf("113/119 (95.0%% rounded) must pass, got %+v", fs)
	}
	fail112 := `{"verdict":"PASS","commit":"662084aa","hit_blocks":[` + makeList("src/late_sky.c", 1, 112) + `],"missed_blocks":[` + makeList("src/late_sky.c", 200, 7) + `],` + testMotionJSON + `}`
	if fs := judgeHWProof(branchCovInput(branchCovMsg, paths, nil, map[string]string{"receipts/a.json": fail112})); !hasRule(fs, "hw-proof/branch-coverage") {
		t.Fatalf("112/119 (94.1%%) must fail, got %+v", fs)
	}
}

func TestJudgeHWProof_BranchCoverageNotRequired(t *testing.T) {
	rc := `{"verdict":"PASS","commit":"662084aa"}`
	// Closeout touching only src/dev: no branch coverage needed.
	in := branchCovInput("Closes #1222\nCaller: src/dev/cov_pc.c:f\nHW-Receipt: receipts/a.json\n", []string{"src/dev/cov_pc.c"}, nil, map[string]string{"receipts/a.json": rc})
	if fs := judgeHWProof(in); hasRule(fs, "hw-proof/branch-coverage") {
		t.Fatalf("src/dev-only closeout must not need branch coverage, got %+v", fs)
	}
	// Runtime change without Closes: no branch coverage needed.
	in = branchCovInput("Parent: #1222\nCaller: src/occ_hyb.c:f\nHW-Receipt: receipts/a.json\nVisual-Shot: https://example.invalid/s.png\n", []string{"src/occ_hyb.c"}, nil, map[string]string{"receipts/a.json": rc})
	if fs := judgeHWProof(in); hasRule(fs, "hw-proof/branch-coverage") {
		t.Fatalf("non-closeout PR must not need branch coverage, got %+v", fs)
	}
}

func TestBranchWaivesFrom(t *testing.T) {
	w := branchWaivesFrom([]string{"valve xbe/release/bytes 0123abcd\r\nBranch-Waive  .\\src\\a.c:7 \nbranch-waive *\nbranch-waive\n"})
	if !w["src/a.c:7"] || !w["*"] || len(w) != 2 {
		t.Fatalf("unexpected waives %v", w)
	}
	if !reApproveLine.MatchString("branch-waive src/occ_hyb.c:412") || !reApproveLine.MatchString("branch-waive *") {
		t.Fatal("reApproveLine must recognize branch-waive")
	}
}

func TestJudgeHWProof_AcceptsXbxBenchJSON(t *testing.T) {
	xbxJSON := `{"ok":true,"head_sha":"662084aa11223344556677889900aabbccddeeff","head":{"build_tag":"s1225ddev","cpu_ms":10.5},"hit_blocks":["src/occ_hyb.c:12"],"missed_blocks":[],` + testMotionJSON + `}`
	in := branchCovInput("Closes #1227\nCaller: src/occ_hyb.c:hyb_e\nHW-Receipt: .tmp/bench.json\nVisual-Shot: https://example.invalid/s.png\n",
		[]string{"src/occ_hyb.c"}, nil, map[string]string{".tmp/bench.json": xbxJSON})
	if fs := judgeHWProof(in); len(fs) != 0 {
		t.Fatalf("xbx bench JSON with ok:true, head object, and head_sha must pass hw-proof, got %+v", fs)
	}
	failJSON := `{"ok":false,"head_sha":"662084aa"}`
	in2 := branchCovInput("Closes #1227\nCaller: src/occ_hyb.c:hyb_e\nHW-Receipt: .tmp/fail.json\nVisual-Shot: https://example.invalid/s.png\n",
		[]string{"src/occ_hyb.c"}, nil, map[string]string{".tmp/fail.json": failJSON})
	if fs := judgeHWProof(in2); !hasRule(fs, "hw-proof/receipt") {
		t.Fatalf("ok:false receipt must fail hw-proof/receipt, got %+v", fs)
	}
}

func TestParseAsmFileDirectiveEdgeCases(t *testing.T) {
	for _, bad := range []string{".file", `.file 1 "unterminated`, `.file 1 notquoted`} {
		if _, _, ok := parseAsmFileDirective(bad); ok {
			t.Fatalf("expected parseAsmFileDirective(%q) false", bad)
		}
	}
}

func TestCheckHWProof_DiskFallback(t *testing.T) {
	dir := t.TempDir()
	tmp := filepath.Join(dir, ".tmp")
	if err := os.MkdirAll(tmp, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(tmp, "ok.json"), []byte(`{"ok":true,"build_tag":"t1dev"}`), 0o644); err != nil {
		t.Fatal(err)
	}
	t.Setenv("H7_PR_BODY", "Caller: src/dev/x.c:f\nHW-Receipt: .tmp/ok.json\n")
	t.Setenv("H7_BUILD_TAG", "t1dev")
	e := &Env{Root: dir, Changes: []Change{{Status: 'M', Path: "src/dev/x.c"}}}
	fs, err := checkHWProof(t.Context(), e)
	if err != nil || len(fs) != 0 {
		t.Fatalf("expected disk fallback PASS, got err=%v fs=%+v", err, fs)
	}
	t.Setenv("H7_PR_BODY", "Caller: src/dev/x.c:f\nHW-Receipt: ..\\escape.json\n")
	fs, err = checkHWProof(t.Context(), e)
	if err != nil || !hasRule(fs, "hw-proof/receipt") {
		t.Fatalf("expected traversal rejection, got err=%v fs=%+v", err, fs)
	}
	// OrigRoot + OrigHead fallback when running inside gate --merge temp worktree (#1229).
	mDir := t.TempDir()
	if err := os.WriteFile(filepath.Join(tmp, "m.json"), []byte(`{"ok":true,"head_sha":"b2296d5e"}`), 0o644); err != nil {
		t.Fatal(err)
	}
	t.Setenv("H7_PR_BODY", "Caller: src/dev/x.c:f\nHW-Receipt: .tmp/m.json\n")
	e2 := &Env{Root: mDir, OrigRoot: dir, OrigHead: "b2296d5e0296e18fec2ab4ac3e035bc2cc77e711", Merged: true, Changes: e.Changes}
	if fs, err := checkHWProof(t.Context(), e2); err != nil || len(fs) != 0 {
		t.Fatalf("expected OrigRoot/OrigHead fallback PASS, got err=%v fs=%+v", err, fs)
	}
}

func TestJudgeHWProof_MotionProof(t *testing.T) {
	paths := []string{"src/occ_hyb.c"}
	const msg = "Closes #1237\nCaller: src/occ_hyb.c:hyb_e\nHW-Receipt: receipts/a.json\nVisual-Shot: https://example.invalid/s.png\n"
	const cov = `"hit_blocks":["src/occ_hyb.c:10"],"missed_blocks":[],"scenes":["a10_owner1","b30_warthog","dropship_shadow"]`

	okJSON := `{"verdict":"PASS","commit":"662084aa",` + cov + `,"motion_profile":"walk_strafe_pan_v1","motion_phases":[" FWD ","back","strafe_l","strafe_r","pan_slow","PAN_FAST"]}`
	if fs := judgeHWProof(branchCovInput(msg, paths, nil, map[string]string{"receipts/a.json": okJSON})); len(fs) != 0 {
		t.Fatalf("expected motion proof PASS, got %+v", fs)
	}

	staticJSON := `{"verdict":"PASS","commit":"662084aa",` + cov + `}`
	fs := judgeHWProof(branchCovInput(msg, paths, nil, map[string]string{"receipts/a.json": staticJSON}))
	if !hasRule(fs, "hw-proof/motion") {
		t.Fatalf("expected hw-proof/motion for static receipt, got %+v", fs)
	}

	badProfJSON := `{"verdict":"PASS","commit":"662084aa",` + cov + `,"motion_profile":"static","motion_phases":["fwd","back","strafe_l","strafe_r","pan_slow","pan_fast"]}`
	fs = judgeHWProof(branchCovInput(msg, paths, nil, map[string]string{"receipts/a.json": badProfJSON}))
	if !hasRule(fs, "hw-proof/motion") {
		t.Fatalf("expected hw-proof/motion for non-walk_strafe_pan_v1 profile, got %+v", fs)
	}

	partialJSON := `{"verdict":"PASS","commit":"662084aa",` + cov + `,"motion_profile":"walk_strafe_pan_v1","motion_phases":["fwd","back","strafe_l","strafe_r"]}`
	fs = judgeHWProof(branchCovInput(msg, paths, nil, map[string]string{"receipts/a.json": partialJSON}))
	if !hasRule(fs, "hw-proof/motion") || !strings.Contains(fs[0].Msg, "pan_slow") || !strings.Contains(fs[0].Msg, "pan_fast") {
		t.Fatalf("expected missing pan_slow/pan_fast finding, got %+v", fs)
	}

	partA := `{"verdict":"PASS","commit":"662084aa",` + cov + `,"motion_profile":"walk_strafe_pan_v1","motion_phases":["fwd","back","strafe_l"]}`
	partB := `{"verdict":"PASS","commit":"662084aa","motion_phases":["strafe_r","pan_slow","pan_fast"]}`
	if fs = judgeHWProof(branchCovInput(branchCovMsg, paths, nil, map[string]string{"receipts/a.json": partA, "receipts/b.json": partB})); len(fs) != 0 {
		t.Fatalf("multi-receipt motion union should pass, got %+v", fs)
	}

	if fs = judgeHWProof(branchCovInput(msg, paths, []string{"motion-waive\n"}, map[string]string{"receipts/a.json": staticJSON})); len(fs) != 0 {
		t.Fatalf("motion-waive should pass static receipt, got %+v", fs)
	}
	if !motionWaivedFrom([]string{"Motion-Waive #1237\r\n"}) || motionWaivedFrom([]string{"branch-waive *\n"}) {
		t.Fatal("motionWaivedFrom mismatch")
	}
	if !reApproveLine.MatchString("motion-waive") || !reApproveLine.MatchString("motion-waive #1237") {
		t.Fatal("reApproveLine must recognize motion-waive")
	}

	devIn := branchCovInput("Closes #1237\nCaller: src/dev/x.c:f\nHW-Receipt: receipts/a.json\n", []string{"src/dev/x.c"}, nil, map[string]string{"receipts/a.json": staticJSON})
	if fs = judgeHWProof(devIn); hasRule(fs, "hw-proof/motion") {
		t.Fatalf("src/dev closeout must not require motion proof, got %+v", fs)
	}
	nonClose := branchCovInput("Parent: #1237\nCaller: src/occ_hyb.c:f\nHW-Receipt: receipts/a.json\nVisual-Shot: https://example.invalid/s.png\n", paths, nil, map[string]string{"receipts/a.json": staticJSON})
	if fs = judgeHWProof(nonClose); hasRule(fs, "hw-proof/motion") {
		t.Fatalf("non-closeout PR must not require motion proof, got %+v", fs)
	}
}

func TestJudgeHWProof_MinScenes(t *testing.T) {
	paths := []string{"src/occ_hyb.c"}
	const base = `"verdict":"PASS","commit":"662084aa","hit_blocks":["src/occ_hyb.c:10"],"missed_blocks":[],"motion_profile":"walk_strafe_pan_v1","motion_phases":["fwd","back","strafe_l","strafe_r","pan_slow","pan_fast"]`
	const msg1 = "Closes #1354\nCaller: src/occ_hyb.c:hyb_e\nHW-Receipt: receipts/a.json\nVisual-Shot: https://example.invalid/s.png\n"

	if fs := judgeHWProof(branchCovInput(msg1, paths, nil, map[string]string{"receipts/a.json": `{` + base + `}`})); !hasRule(fs, "hw-proof/min-scenes") {
		t.Fatalf("0 scenes must fail hw-proof/min-scenes, got %+v", fs)
	}
	one := `{` + base + `,"head":{"scenes":[{"scene":"b30_warthog"}]}}`
	if fs := judgeHWProof(branchCovInput(msg1, paths, nil, map[string]string{"receipts/a.json": one})); !hasRule(fs, "hw-proof/min-scenes") {
		t.Fatalf("1 scene must fail hw-proof/min-scenes, got %+v", fs)
	}
	twoA := `{` + base + `,"head":{"scenes":[{"scene":"a10_owner1"},{"scene":"b30_warthog"}]}}`
	twoB := `{"verdict":"PASS","commit":"662084aa","head":{"scenes":[{"scene":"b30_warthog"}]}}`
	if fs := judgeHWProof(branchCovInput(branchCovMsg, paths, nil, map[string]string{"receipts/a.json": twoA, "receipts/b.json": twoB})); !hasRule(fs, "hw-proof/min-scenes") {
		t.Fatalf("2 distinct scenes must fail hw-proof/min-scenes, got %+v", fs)
	}
	three := `{` + base + `,"head":{"scenes":[{"scene":"a10_owner1"},{"scene":"b30_warthog"},{"scene":"dropship_shadow"}]}}`
	if fs := judgeHWProof(branchCovInput(msg1, paths, nil, map[string]string{"receipts/a.json": three})); len(fs) != 0 {
		t.Fatalf("3 distinct scenes must pass, got %+v", fs)
	}
	uB := `{"verdict":"PASS","commit":"662084aa","head":{"scenes":[{"scene":"dropship_shadow"}]}}`
	if fs := judgeHWProof(branchCovInput(branchCovMsg, paths, nil, map[string]string{"receipts/a.json": twoA, "receipts/b.json": uB})); len(fs) != 0 {
		t.Fatalf("3 distinct scenes across receipt union must pass, got %+v", fs)
	}
}

func TestJudgeHWProof_ScenePerfVisualAndGownOracle(t *testing.T) {
	paths := []string{"src/late_sky.c"}
	const msg = "Closes #1383\nCaller: src/late_sky.c:late_sky_draw\nHW-Receipt: receipts/a.json\nVisual-Shot: https://example.invalid/s.png\n"
	const okHead = `"verdict":"PASS","commit":"662084aa","hit_blocks":["src/late_sky.c:10"],"missed_blocks":[],"motion_profile":"walk_strafe_pan_v1","motion_phases":["fwd","back","strafe_l","strafe_r","pan_slow","pan_fast"],"scenes":["a30","b30","dropship","c40_battle"]`

	// 1. Clean receipt with 0 gown violations, OK visual diffs, and clean per-scene GPU deltas passes.
	clean := `{` + okHead + `,"gown_violations":0,"visual_diffs":[{"scene":"a30","ok":true}],"scene_deltas":[{"scene":"a30","delta_gpu_ms":-0.10,"gpu_noise_ms":0.08},{"scene":"b30","delta_gpu_ms":0.05,"gpu_noise_ms":0.10},{"scene":"dropship","delta_gpu_ms":-0.02,"gpu_noise_ms":0.12}]}`
	if fs := judgeHWProof(branchCovInput(msg, paths, nil, map[string]string{"receipts/a.json": clean})); len(fs) != 0 {
		t.Fatalf("clean oracle receipt must pass, got %+v", fs)
	}

	// 2. Non-zero gown_chk=2 violations fail closed.
	gownBad := `{` + okHead + `,"gown_violations":2}`
	if fs := judgeHWProof(branchCovInput(msg, paths, nil, map[string]string{"receipts/a.json": gownBad})); !hasRule(fs, "hw-proof/gown-chk") {
		t.Fatalf("gown_violations=2 must fail hw-proof/gown-chk, got %+v", fs)
	}

	// 3. Visual diff failure (missing groundbox / flicker burst) fails closed.
	visBad := `{` + okHead + `,"visual_diffs":[{"scene":"a30","ok":false,"reason":"contiguous changed block 880px >= 80px"}]}`
	if fs := judgeHWProof(branchCovInput(msg, paths, nil, map[string]string{"receipts/a.json": visBad})); !hasRule(fs, "hw-proof/visual-oracle") {
		t.Fatalf("visual_diffs failure must fail hw-proof/visual-oracle, got %+v", fs)
	}

	// 4. PR #1363 exact 4-scene GPU regressions (masked by c40_battle 17.45ms noise) fail closed.
	pr1363 := `{` + okHead + `,"mode":"ab","gown_violations":0,"visual_diffs":[{"scene":"a30","ok":true}],"scene_deltas":[{"scene":"a30","delta_gpu_ms":0.243,"gpu_noise_ms":0.08},{"scene":"b30","delta_gpu_ms":0.465,"gpu_noise_ms":0.10},{"scene":"dropship","delta_gpu_ms":0.799,"gpu_noise_ms":0.12},{"scene":"c40_battle","delta_gpu_ms":1.354,"gpu_noise_ms":17.45}]}`
	if fs := judgeHWProof(branchCovInput(msg, paths, nil, map[string]string{"receipts/a.json": pr1363})); !hasRule(fs, "hw-proof/per-scene-perf") {
		t.Fatalf("PR #1363 exact GPU regressions must fail hw-proof/per-scene-perf, got %+v", fs)
	}

	// 5. Missing gown_violations or missing visual_diffs on visual A/B receipt fail closed (#1383).
	missingOracle := `{` + okHead + `,"mode":"ab","scene_deltas":[{"scene":"a30","delta_gpu_ms":0.0,"gpu_noise_ms":0.08}]}`
	fsMiss := judgeHWProof(branchCovInput(msg, paths, nil, map[string]string{"receipts/a.json": missingOracle}))
	if !hasRule(fsMiss, "hw-proof/gown-chk") || !hasRule(fsMiss, "hw-proof/visual-oracle") {
		t.Fatalf("omitted gown_violations/visual_diffs on visual A/B must fail closed, got %+v", fsMiss)
	}

	// 6. Per-scene CPU regression (even with regressed=false) fails closed (#1383).
	cpuReg := `{` + okHead + `,"mode":"ab","gown_violations":0,"visual_diffs":[{"scene":"a30","ok":true}],"scene_deltas":[{"scene":"a30","delta_cpu_ms":0.45,"cpu_noise_ms":0.10,"delta_gpu_ms":0.0,"gpu_noise_ms":0.08}]}`
	if fs := judgeHWProof(branchCovInput(msg, paths, nil, map[string]string{"receipts/a.json": cpuReg})); !hasRule(fs, "hw-proof/per-scene-perf") {
		t.Fatalf("per-scene CPU regression must fail hw-proof/per-scene-perf, got %+v", fs)
	}

	// 7. Noisy majority deltas within 0.5*noise or with net-faster aggregate pass (#1412), while quiet systematic regression fails closed.
	noisyPass := `{` + okHead + `,"mode":"ab","gown_violations":0,"visual_diffs":[{"scene":"a30","ok":true}],"scene_deltas":[{"scene":"a30","delta_gpu_ms":0.27,"gpu_noise_ms":1.43},{"scene":"b30","delta_gpu_ms":0.40,"gpu_noise_ms":0.58},{"scene":"a50","delta_gpu_ms":-0.97,"gpu_noise_ms":0.60}]}`
	if fs := judgeHWProof(branchCovInput(msg, paths, nil, map[string]string{"receipts/a.json": noisyPass})); len(fs) != 0 {
		t.Fatalf("noisy majority with net-faster aggregate must pass (#1412), got %+v", fs)
	}
	quietSys := `{` + okHead + `,"mode":"ab","gown_violations":0,"visual_diffs":[{"scene":"a30","ok":true}],"scene_deltas":[{"scene":"a30","delta_gpu_ms":0.30,"gpu_noise_ms":0.40},{"scene":"b30","delta_gpu_ms":0.32,"gpu_noise_ms":0.40},{"scene":"a50","delta_gpu_ms":-0.05,"gpu_noise_ms":0.40}]}`
	if fs := judgeHWProof(branchCovInput(msg, paths, nil, map[string]string{"receipts/a.json": quietSys})); !hasRule(fs, "hw-proof/per-scene-perf") {
		t.Fatalf("quiet systematic GPU regression (>max(0.25,0.5*noise) & sum>0.15) must fail closed, got %+v", fs)
	}
}
