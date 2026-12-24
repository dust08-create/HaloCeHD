package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// The gate judges the merge result: a branch that is clean alone but loses the exec bit once main drops it.
func TestGateMergeJudgesTheMergeResult(t *testing.T) {
	t.Parallel()
	dir := fixture(t)
	write(t, dir, "tools/ok.sh", "#!/bin/sh\necho ok\n")
	git(t, dir, okEmail, "add", "tools/ok.sh")
	commit(t, dir, okEmail, "script")
	git(t, dir, okEmail, "checkout", "-q", "main")
	git(t, dir, okEmail, "update-index", "--chmod=-x", "tools/ok.sh")
	commit(t, dir, okEmail, "main drops the exec bit")
	git(t, dir, okEmail, "checkout", "-q", "work")
	shas := strings.Fields(git(t, dir, okEmail, "rev-parse", "work", "main"))
	head, mainSHA := shas[0], shas[1]

	var out, errb strings.Builder
	if fullE2E { // the branch alone is clean (the point of the test; one more run)
		if code := realMain([]string{"gate", "-C", dir, "--base", "main", "--allow-base"}, &out, &errb); code != ExitPass {
			t.Fatalf("alone the branch is clean: %d %s %s", code, out.String(), errb.String())
		}
		out.Reset()
		errb.Reset()
	}
	code := realMain([]string{"gate", "-C", dir, "--base", "main", "--allow-base", "--merge"}, &out, &errb)
	txt := out.String() + errb.String()
	fatalIf(t, code != ExitFail || !strings.Contains(txt, "exec-bit"), "the merge result must fail exec-bit: %d %s", code, txt)
	st, err := readStamp(t, dir, head)
	fatalIf(t, err != nil || !st.Merge || st.Merged == "" || st.Head != head || st.BaseSHA != mainSHA || st.Verdict != VFail, "a merge stamp names the PR head, the base sha and the merge commit: %+v %v", st, err)
	if ents, _ := os.ReadDir(filepath.Join(dir, "builds", "merge")); len(ents) != 0 {
		t.Error("the temporary merge worktree was left behind")
	}
	if wl := git(t, dir, okEmail, "worktree", "list"); strings.Count(wl, "\n") != 1 {
		t.Errorf("worktrees left: %s", wl)
	}
	errIf(t, strings.Contains(strings.TrimSpace(git(t, dir, okEmail, "status", "--porcelain", "--untracked-files=no")), " "), "the merge touched the branch's tree")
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
	fatalIf(t, code != ExitFail || finding(rep, "merge") == nil || finding(rep, "merge").Findings[0].File != "README.md" || !strings.Contains(txt, "h7 merge-check --apply"), "a conflict is a FAIL naming the file and the fix: %d %s", code, txt)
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
	errIf(t, code != ExitPass || !rep.Merge || rep.Merged == "", "clean merge: %d %s", code, txt)
}

func TestMergeFlagIsGateOnly(t *testing.T) {
	t.Parallel()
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
	errIf(t, !strings.Contains(git(t, dir, okEmail, "branch", "--list", "task/1-x"), "task/1-x"), "the branch must stay")
}

// TestStockXBEPath runs its tree under the drive root, outside every checkout: stockXBEPath walks up from root,
// and go test's GOTMPDIR sits inside the project. If the drive root cannot take a tree or remove it, the test skips.
func TestStockXBEPath(t *testing.T) {
	wd, err := os.Getwd()
	if err != nil {
		t.Fatal(err)
	}
	vol := filepath.VolumeName(wd)
	if vol == "" {
		t.Skip("the project is not on a drive letter; no drive root to build the tree under")
	}
	base := vol + string(filepath.Separator)
	probe, err := os.MkdirTemp(base, "h7stockxbe-probe")
	if err != nil {
		t.Skipf("cannot create under %s: %v", base, err)
	}
	write(t, probe, "a/b.xbe", "x")
	if err := os.RemoveAll(probe); err != nil {
		t.Skipf("cannot remove %s: %v", probe, err)
	}
	proj, err := os.MkdirTemp(base, "h7stockxbe")
	if err != nil {
		t.Skipf("cannot create under %s: %v", base, err)
	}
	t.Cleanup(func() {
		if err := os.RemoveAll(proj); err != nil {
			t.Logf("leftover %s: %v", proj, err)
		}
	})
	root := filepath.Join(proj, "wt", "9")
	write(t, root, "src/recipe/image.tsv", "stock_name\tstock.xbe\n")
	t.Setenv("H7_BASE_XBE", "")
	if got := stockXBEPath(root); got != filepath.Join(root, "base", "stock.xbe") {
		t.Errorf("nothing exists: %s", got)
	}
	write(t, proj, "HaloCeHD/base/stock.xbe", "stock")
	if got := stockXBEPath(root); got != filepath.Join(proj, "HaloCeHD", "base", "stock.xbe") {
		t.Errorf("the project folder's checkout: %s", got)
	}
	write(t, root, "base/stock.xbe", "own")
	if got := stockXBEPath(root); got != filepath.Join(root, "base", "stock.xbe") {
		t.Errorf("the root's own copy wins: %s", got)
	}
	t.Setenv("H7_BASE_XBE", "elsewhere.xbe")
	if got := stockXBEPath(root); got != "elsewhere.xbe" {
		t.Errorf("the env var wins: %s", got)
	}
}

func TestCapToolKeepsTheErrorLines(t *testing.T) {
	t.Parallel()
	var b strings.Builder
	for i := 0; i < 300; i++ {
		b.WriteString("note: line of a long link log\n")
	}
	b.WriteString("a.o: in function `f': undefined reference to `g'\nld: error: link failed\n")
	got := capTool(b.String())
	errIf(t, !strings.Contains(got, "undefined reference to `g'") || strings.Count(got, "\n") > toolMsgLines+2, "capTool: %q", got)
	if short := "one line"; capTool(short) != short {
		t.Error("a short message must be untouched")
	}
}
