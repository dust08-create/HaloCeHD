package main

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// The data row and the terms row through git (#915): a data line added with none removed FAILs, a grant lets it PASS, and a
// touched tool whose term count stays FAILs.
func TestDataAndTermsRows(t *testing.T) {
	state, dir := t.TempDir(), t.TempDir()
	t.Setenv("H7_STATE", state)
	t.Setenv("H7_TICKET", "7")
	gitFx(t, dir, "init", "-q", "-b", "main")
	putFx(t, dir, targetsFile, "key\tmeasure\trule\tparam\tband\tgrow\tstate\tnote\ntools/data\tdata-lines\tlock\t-\t-\tbudget\ton\tt\ntools/terms/*\tterms\tstep\t1\t-\tnone\ton\tt\n")
	putFx(t, dir, termsFile, "halo\n")
	putFx(t, dir, "tools/x/data/a.tsv", "# c\na\nb\n")
	putFx(t, dir, "tests/x_baseline.txt", "a\n")
	putFx(t, dir, "tools/x/a.go", "package x\n\n// halo\nvar a = 1\n")
	gitFx(t, dir, "add", "-A")
	gitFx(t, dir, "commit", "-q", "-m", "base")
	gitFx(t, dir, "checkout", "-q", "-b", "work")
	judge := func() CheckResult {
		e, rep, err := prepare(context.Background(), dir, "main", ModeGate, realClock{})
		if err != nil || rep != nil {
			t.Fatalf("%v %+v", err, rep)
		}
		r := &Report{}
		addBudget(context.Background(), e, r)
		return r.Checks[0]
	}
	step := func(rel, body string) CheckResult {
		putFx(t, dir, rel, body)
		gitFx(t, dir, "commit", "-q", "-a", "-m", "step")
		return judge()
	}
	for _, c := range []struct{ rel, body, want string }{
		{"tools/x/data/a.tsv", "# c\na\nb\nc\n", "FAIL"},
		{"tests/x_baseline.txt", "a\nb\n", "FAIL"},
		{"tools/x/data/a.tsv", "# c\na\n# a comment more\n", "PASS"},
	} {
		r := step(c.rel, c.body)
		if r.Verdict != c.want || c.want == "FAIL" && !strings.Contains(r.Findings[0].Msg, "tools/data 7>8 FAIL") {
			t.Errorf("%s: %+v", c.body, r)
		}
		gitFx(t, dir, "reset", "-q", "--hard", "HEAD~1")
	}
	step("tools/x/data/a.tsv", "# c\na\nb\nc\n")
	if err := os.WriteFile(filepath.Join(state, "granted.tsv"), []byte("t\t7\ttools/data\t1\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if r := judge(); r.Verdict != "PASS" {
		t.Errorf("a grant of 1 for one more data line: %+v", r)
	}
	os.Remove(filepath.Join(state, "granted.tsv"))
	gitFx(t, dir, "reset", "-q", "--hard", "HEAD~1")
	if r := step("tools/x/a.go", "package x\n\n// halo\nvar a = 2\n"); r.Verdict != "FAIL" || !strings.Contains(r.Findings[0].Msg, "tools/terms/x 1>1 FAIL") {
		t.Errorf("a touched tool with the same term count: %+v", r)
	}
	if r := step("tools/x/a.go", "package x\n\nvar a = 3\n"); r.Verdict != "PASS" {
		t.Errorf("a touched tool with fewer terms: %+v", r)
	}
}

func TestOriginRepo(t *testing.T) {
	dir := t.TempDir()
	gitFx(t, dir, "init", "-q", "-b", "main")
	if got := originRepo(dir); got != "" {
		t.Errorf("no remote: %q", got)
	}
	for url, want := range map[string]string{"https://github.com/o/n.git": "o/n", "git@github.com:o/n": "o/n"} {
		gitFx(t, dir, "remote", "add", "origin", url)
		if got := originRepo(dir); got != want {
			t.Errorf("%s: %q, want %q", url, got, want)
		}
		gitFx(t, dir, "remote", "remove", "origin")
	}
}
