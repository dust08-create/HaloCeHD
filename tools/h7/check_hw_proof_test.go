package main

import (
	"errors"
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

func TestJudgeHWProof_RuntimePass(t *testing.T) {
	in := hwProofInput{
		Paths:    []string{"src/pf_ov.c"},
		Message:  "Closes #987\nCaller: src/pf_ov.c:pf_ov_draw\nHW-Receipt: receipts/987.json\nVisual-Shot: receipts/987.png\n",
		HeadSHA:  "662084aa11223344556677889900aabbccddeeff",
		HeadTree: "deadbeef11223344556677889900aabbccddeeff",
		ReadFile: memReader(map[string]string{
			"receipts/987.json": `{"verdict":"PASS","commit":"662084aa","tree":"deadbeef"}`,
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
		"src/asm/61_stats.asm",
		"src/asm/30_hud.asm",
		"src/asm/32_post.asm",
		"src/ui_menu.c",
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
