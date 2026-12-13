package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// The gate judges the merge result: a branch that is clean alone but dangles once main removed the file it names.
func TestGateMergeJudgesTheMergeResult(t *testing.T) {
	t.Parallel()
	dir := fixture(t)
	write(t, dir, "docs/a.md", "see `tools/ok.sh` for the script\n")
	git(t, dir, okEmail, "add", "docs/a.md")
	commit(t, dir, okEmail, "docs")
	head := strings.TrimSpace(git(t, dir, okEmail, "rev-parse", "HEAD"))
	git(t, dir, okEmail, "checkout", "-q", "main")
	git(t, dir, okEmail, "rm", "-q", "tools/ok.sh")
	commit(t, dir, okEmail, "main removes the script")
	mainSHA := strings.TrimSpace(git(t, dir, okEmail, "rev-parse", "HEAD"))
	git(t, dir, okEmail, "checkout", "-q", "work")

	if fullE2E { // the branch alone is clean (the point of the test; one more run)
		if code, _, txt := h7(t, "gate", "-C", dir, "--base", "main", "--allow-base"); code != ExitPass {
			t.Fatalf("alone the branch is clean: %d %s", code, txt)
		}
	}
	code, rep, txt := h7(t, "gate", "-C", dir, "--base", "main", "--allow-base", "--merge")
	if code != ExitFail || finding(rep, "refcheck") == nil || finding(rep, "refcheck").Verdict != VFail {
		t.Fatalf("the merge result must fail refcheck: %d %s", code, txt)
	}
	st, err := readStamp(t, dir, head)
	if err != nil || !st.Merge || st.Merged == "" || st.Head != head || st.BaseSHA != mainSHA || st.Verdict != VFail {
		t.Fatalf("a merge stamp names the PR head, the base sha and the merge commit: %+v %v", st, err)
	}
	if ents, _ := os.ReadDir(filepath.Join(dir, "builds", "merge")); len(ents) != 0 {
		t.Error("the temporary merge worktree was left behind")
	}
	if wl := git(t, dir, okEmail, "worktree", "list"); strings.Count(wl, "\n") != 1 {
		t.Errorf("worktrees left: %s", wl)
	}
	if strings.Contains(strings.TrimSpace(git(t, dir, okEmail, "status", "--porcelain", "--untracked-files=no")), " ") {
		t.Error("the merge touched the branch's tree")
	}
}

func TestGateMergeConflictAndClean(t *testing.T) {
	fullOnly(t)
	t.Parallel()
	dir := fixture(t)
	write(t, dir, "README.md", "branch side\n")
	git(t, dir, okEmail, "add", "README.md")
	commit(t, dir, okEmail, "branch edit")
	git(t, dir, okEmail, "checkout", "-q", "main")
	write(t, dir, "README.md", "main side\n")
	git(t, dir, okEmail, "add", "README.md")
	commit(t, dir, okEmail, "main edit")
	git(t, dir, okEmail, "checkout", "-q", "work")
	code, rep, txt := h7(t, "gate", "-C", dir, "--base", "main", "--allow-base", "--merge")
	if code != ExitFail || finding(rep, "merge") == nil || finding(rep, "merge").Findings[0].File != "README.md" || !strings.Contains(txt, "h7 merge-check --apply") {
		t.Fatalf("a conflict is a FAIL naming the file and the fix: %d %s", code, txt)
	}
	// merge-check says the same, and --apply leaves the conflict for a person
	var out, errb strings.Builder
	_ = errb
	c := &Ctx{Out: &out, Err: &errb}
	if code := runMergeCheck(t.Context(), c, dir, "main", false, true); code != ExitFail || !strings.Contains(out.String(), "CONFLICT") || !strings.Contains(out.String(), "README.md") {
		t.Errorf("merge-check: %d %s", code, out.String())
	}
	// resolve by merging main with our side, then the merge is clean
	git(t, dir, okEmail, "merge", "-q", "-s", "ours", "main")
	out.Reset()
	if code := runMergeCheck(t.Context(), c, dir, "main", false, true); code != ExitPass || !strings.Contains(out.String(), "already contains") {
		t.Errorf("merge-check after the merge: %d %s", code, out.String())
	}
	code, rep, txt = h7(t, "gate", "-C", dir, "--base", "main", "--allow-base", "--merge")
	if code != ExitPass || !rep.Merge || rep.Merged == "" {
		t.Errorf("clean merge: %d %s", code, txt)
	}
}

func TestMergeFlagIsGateOnly(t *testing.T) {
	var out, errb strings.Builder
	_ = errb
	dir := t.TempDir()
	if code := realMain([]string{"check", "-C", dir, "--merge"}, &out, &errb); code != ExitRefused || !strings.Contains(out.String(), "--merge is for the gate") {
		t.Errorf("%d %s", code, out.String())
	}
}

func TestWtMakesAndRemovesAWorktree(t *testing.T) {
	fullOnly(t)
	t.Parallel()
	dir := fixture(t)
	wt := filepath.Join(t.TempDir(), "w1")
	var out strings.Builder
	run := func(f func() int) int { out.Reset(); return f() }
	ctx := t.Context()
	if code := run(func() int { return wtSetup(ctx, &out, dir, strings.Repeat("a", 40), wt, "main") }); code != ExitRefused {
		t.Errorf("a sha as a branch name: %d %s", code, out.String())
	}
	if code := run(func() int { return wtSetup(ctx, &out, dir, "task/1 x", wt, "main") }); code != ExitRefused {
		t.Errorf("a malformed branch name: %d %s", code, out.String())
	}
	// the fixture has no src/recipe: the worktree is made, the assets step reports it
	if code := run(func() int { return wtSetup(ctx, &out, dir, "task/1-x", wt, "main") }); code != ExitTool || !strings.Contains(out.String(), "new branch task/1-x from main") {
		t.Fatalf("new branch: %d %s", code, out.String())
	}
	if _, err := os.Stat(filepath.Join(wt, "README.md")); err != nil {
		t.Fatal("the worktree has no checkout")
	}
	if code := run(func() int { return wtRemove(ctx, &out, dir, false) }); code != ExitRefused || !strings.Contains(out.String(), "main checkout") {
		t.Errorf("removing the main checkout: %d %s", code, out.String())
	}
	write(t, wt, "scratch.txt", "work\n")
	if code := run(func() int { return wtRemove(ctx, &out, wt, false) }); code != ExitRefused || !strings.Contains(out.String(), "--force") {
		t.Errorf("untracked work: %d %s", code, out.String())
	}
	if code := run(func() int { return wtRemove(ctx, &out, wt, true) }); code != ExitPass {
		t.Errorf("forced removal: %d %s", code, out.String())
	}
	if _, err := os.Stat(wt); err == nil {
		t.Error("the worktree is still there")
	}
	if !strings.Contains(git(t, dir, okEmail, "branch", "--list", "task/1-x"), "task/1-x") {
		t.Error("the branch must stay")
	}
}

func TestStockXBEPath(t *testing.T) {
	proj := t.TempDir()
	root := filepath.Join(proj, "wt", "9")
	write(t, root, "README.md", "x\n")
	t.Setenv("H7_BASE_XBE", "")
	// stockXBEPath walks up from root. go test's temp dir sits inside the project (GOTMPDIR), so a stock copy
	// above the temp dir is found by design: the no-copy outcome is that ancestor copy when one exists.
	want := filepath.Join(root, "base", stockXBEName)
	if up := ancestorStock(root); up != "" {
		want = up
	}
	if got := stockXBEPath(root); got != want {
		t.Errorf("nothing under the root: want %s, got %s", want, got)
	}
	write(t, proj, "HaloCeHD/base/"+stockXBEName, "stock")
	if got := stockXBEPath(root); got != filepath.Join(proj, "HaloCeHD", "base", stockXBEName) {
		t.Errorf("the project folder's checkout: %s", got)
	}
	write(t, root, "base/"+stockXBEName, "own")
	if got := stockXBEPath(root); got != filepath.Join(root, "base", stockXBEName) {
		t.Errorf("the root's own copy wins: %s", got)
	}
	t.Setenv("H7_BASE_XBE", "elsewhere.xbe")
	if got := stockXBEPath(root); got != "elsewhere.xbe" {
		t.Errorf("the env var wins: %s", got)
	}
}

// ancestorStock is the first stock copy the walk meets above root (the candidates stockXBEPath checks), or "".
func ancestorStock(root string) string {
	abs, err := filepath.Abs(root)
	if err != nil {
		return ""
	}
	for a := filepath.Dir(abs); ; a = filepath.Dir(a) {
		for _, c := range []string{
			filepath.Join(a, "base", stockXBEName),
			filepath.Join(a, "HaloCeHD", "base", stockXBEName),
		} {
			if fileExists(c) {
				return c
			}
		}
		if filepath.Dir(a) == a {
			return ""
		}
	}
}

func TestCapToolKeepsTheErrorLines(t *testing.T) {
	var b strings.Builder
	for i := 0; i < 300; i++ {
		b.WriteString("note: line of a long link log\n")
	}
	b.WriteString("a.o: in function `f': undefined reference to `g'\nld: error: link failed\n")
	got := capTool(b.String())
	if !strings.Contains(got, "undefined reference to `g'") || strings.Count(got, "\n") > toolMsgLines+2 {
		t.Errorf("capTool: %q", got)
	}
	if short := "one line"; capTool(short) != short {
		t.Error("a short message must be untouched")
	}
}
