package main

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func dataTermsBaseRepo(t *testing.T) string {
	t.Helper()
	dir := t.TempDir()
	gitFx(t, dir, "init", "-q", "-b", "main")
	b, err := os.ReadFile("data/targets.tsv")
	_, row, _ := strings.Cut(string(b), "\ntools/data\t")
	row, _, _ = strings.Cut(row, "\n")
	fatalIf(t, err != nil || row == "", "no tools/data row: %v", err)
	row = strings.Replace(row, "\treport\t", "\ton\t", 1)
	write(t, dir, targetsFile, "key\tmeasure\trule\tparam\tband\tgrow\tstate\tnote\ntools/data\t"+row+"\ntools/terms/*\tterms\tstep\t1\t-\tnone\ton\tt\n")
	write(t, dir, termsFile, "halo\n")
	write(t, dir, "tools/x/data/a.tsv", "# c\na\nb\n")
	write(t, dir, "tools/x/data/x_baseline.txt", "a\n")
	write(t, dir, "tools/x/a.go", "package x\n\n// halo\nvar a = 1\n")
	gitFx(t, dir, "add", "-A")
	gitFx(t, dir, "commit", "-q", "-m", "base")
	gitFx(t, dir, "checkout", "-q", "-b", "work")
	return dir
}

func judgeDataRepo(t *testing.T, dir string) CheckResult {
	t.Helper()
	e, rep, err := prepare(context.Background(), dir, "main", ModeGate, realClock{})
	if err != nil || rep != nil {
		t.Fatalf("%v %+v", err, rep)
	}
	r := &Report{}
	addBudget(context.Background(), e, r)
	return r.Checks[0]
}

// The data row and the terms row through git (#915): a touched data row owes its 1 % (D-proc-293, the
// shipped row), and a touched tool whose term count stays FAILs.
func TestDataAndTermsRows(t *testing.T) {
	t.Parallel()
	base := dataTermsBaseRepo(t)
	errIf(t, isToolData(targetsFile) || isToolCode(targetsFile), "targets.tsv must be exempt from tools/data and tools/code")
	for _, c := range []struct{ name, rel, body, want string }{
		{"add_data_line", "tools/x/data/a.tsv", "# c\na\nb\nc\n", "5 FAIL"},
		{"swap_data_line", "tools/x/data/a.tsv", "# c\na\nc\n", "4 FAIL"},
		{"add_baseline_line", "tools/x/data/x_baseline.txt", "a\nb\n", "5 FAIL"},
		{"shrink_data_with_comment", "tools/x/data/a.tsv", "# c\na\n# a comment more\n", "PASS"},
	} {
		t.Run(c.name, func(t *testing.T) {
			t.Parallel()
			dir := t.TempDir()
			copyTree(t, base, dir)
			write(t, dir, c.rel, c.body)
			gitFx(t, dir, "commit", "-q", "-a", "-m", "step")
			r := judgeDataRepo(t, dir)
			if (r.Verdict == "PASS") != (c.want == "PASS") || c.want != "PASS" && !strings.Contains(r.Findings[0].Msg, "tools/data 4>"+c.want) {
				t.Errorf("%s: %+v", c.body, r)
			}
		})
	}
	t.Run("terms", func(t *testing.T) {
		t.Parallel()
		dir := t.TempDir()
		copyTree(t, base, dir)
		write(t, dir, "tools/x/a.go", "package x\n\n// halo\nvar a = 2\n")
		gitFx(t, dir, "commit", "-q", "-a", "-m", "same")
		if r := judgeDataRepo(t, dir); r.Verdict != "FAIL" || !strings.Contains(r.Findings[0].Msg, "tools/terms/x 1>1 FAIL") {
			t.Errorf("a touched tool with the same term count: %+v", r)
		}
		write(t, dir, "tools/x/a.go", "package x\n\nvar a = 3\n")
		gitFx(t, dir, "commit", "-q", "-a", "-m", "fewer")
		if r := judgeDataRepo(t, dir); r.Verdict != "PASS" {
			t.Errorf("a touched tool with fewer terms: %+v", r)
		}
	})
}

// A grant lets a new tools/data line PASS (#915).
func TestDataRowGrant(t *testing.T) {
	state := t.TempDir()
	t.Setenv("H7_STATE", state)
	t.Setenv("H7_TICKET", "7")
	dir := dataTermsBaseRepo(t)
	write(t, dir, "tools/x/data/a.tsv", "# c\na\nb\nc\n")
	gitFx(t, dir, "commit", "-q", "-a", "-m", "step")
	if err := os.WriteFile(filepath.Join(state, "granted.tsv"), []byte("t\t7\ttools/data\t2\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if r := judgeDataRepo(t, dir); r.Verdict != "PASS" {
		t.Errorf("a grant of the line and the fee for one more data line: %+v", r)
	}
}

func TestOriginRepo(t *testing.T) {
	t.Parallel()
	dir := t.TempDir()
	gitFx(t, dir, "init", "-q", "-b", "main")
	if got := originRepo(dir); got != "" {
		t.Errorf("no remote: %q", got)
	}
	gitFx(t, dir, "remote", "add", "origin", "git@github.com:o/n.git")
	if got := originRepo(dir); got != "o/n" {
		t.Errorf("%q", got)
	}
}
