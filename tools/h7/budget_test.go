package main

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"halo720/tools/ratchet"
)

func TestToolVals(t *testing.T) {
	t.Parallel()
	files := map[string]string{
		"tools/a/x.go":      "package a\n\n// halo here\nvar x = 1 // xbe\n",
		"tools/a/x_test.go": "package a\n\nfunc T() {}\n",
		"tools/h7/c.go":     "package main\n\nfunc init() {\n\tregisterCheck(&Check{ID: \"c\"})\n}\n",
		"tools/README.md":   "halo\n",
	}
	got := toolVals(files, []string{`\bhalo\b`, `\bxbe\b`})
	want := map[string]int64{"tools/code": 6, "tools/code/a": 2, "tools/code/h7": 4, "tools/test": 2, "tools/terms/a": 2, "tools/terms/h7": 0, "tools/h7/checks": 1}
	for k, v := range want {
		if got[k] != v {
			t.Errorf("%s = %d, want %d", k, got[k], v)
		}
	}
	if len(got) != len(want) {
		t.Errorf("%v", got)
	}
}

// D-proc-293: a touched row pays 1 % of its base, an untouched row nothing.
func TestTouchedRowPaysOnePercent(t *testing.T) {
	t.Parallel()
	f := func(n int, v string) string { return "package x\n" + strings.Repeat("var a = "+v+"\n", n-1) }
	base := map[string]string{"tools/x/a.go": f(500, "1"), "tools/x/b.go": f(500, "1")}
	rows := []byte("key\tmeasure\trule\tparam\tband\tgrow\tstate\tnote\ntools/code/*\tgo-code\tstep\t1\t-\tnone\ton\tt\n")
	for _, c := range []struct {
		a    string
		n    int
		want string
	}{{"1", 500, "PASS"}, {"2", 500, "FAIL"}, {"2", 490, "PASS"}} {
		head := map[string]string{"tools/x/a.go": f(c.n, c.a), "tools/x/b.go": base["tools/x/b.go"]}
		r, err := ratchet.Judge(ratchet.Input{Head: rows, Base: rows, HeadVal: toolVals(head, nil), BaseVal: toolVals(base, nil), Added: addedVals(head, base, nil)})
		if err != nil || r.Verdict != c.want || c.want == "FAIL" && !strings.Contains(r.Line(), "pay=10") {
			t.Errorf("%v: %v %s", c, err, r.Line())
		}
	}
}

// The check count the row reads from the source is the registry's own.
func TestCheckCountIsTheRegistry(t *testing.T) {
	t.Parallel()
	disk := map[string]string{}
	fs, _ := filepath.Glob("*.go")
	for _, f := range fs {
		b, err := os.ReadFile(f)
		if err != nil {
			t.Fatal(err)
		}
		disk["tools/h7/"+f] = string(b)
	}
	if n := toolVals(disk, nil)["tools/h7/checks"]; n != int64(len(checks)) {
		t.Errorf("source says %d registered checks, the registry has %d", n, len(checks))
	}
}

// addBudget through git: the merge base and head sizes, the added lines, the report row, the stamp part and the log.
func TestBudgetRowThroughGit(t *testing.T) {
	state := t.TempDir()
	t.Setenv("H7_STATE", state)
	dir := t.TempDir()
	code := func(n int) string { return "package x\n\n" + strings.Repeat("var a = 1\n", n) }
	gitFx(t, dir, "init", "-q", "-b", "main")
	putFx(t, dir, targetsFile, "key\tmeasure\trule\tparam\tband\tgrow\tstate\tnote\ntools/code/*\tgo-code\tstep\t1\t-\tnone\ton\tt\ntargets/rows\trows\tcap\t20\t-\tnone\ton\tt\n")
	putFx(t, dir, termsFile, "halo\n")
	putFx(t, dir, "tools/x/a.go", code(200))
	gitFx(t, dir, "add", "-A")
	gitFx(t, dir, "commit", "-q", "-m", "base")
	gitFx(t, dir, "checkout", "-q", "-b", "work")
	for _, c := range []struct {
		name  string
		lines int
		want  string
	}{{"grows", 210, "FAIL"}, {"shrinks", 150, "PASS"}} {
		putFx(t, dir, "tools/x/a.go", code(c.lines))
		gitFx(t, dir, "commit", "-q", "-a", "-m", c.name)
		e, rep, err := prepare(context.Background(), dir, "main", ModeGate, realClock{})
		if err != nil || rep != nil {
			t.Fatalf("%v %+v", err, rep)
		}
		r := &Report{}
		addBudget(context.Background(), e, r)
		if len(r.Checks) != 1 || r.Checks[0].Verdict != c.want || r.Ratchet == nil {
			t.Fatalf("%s: %+v", c.name, r)
		}
		if c.want == "FAIL" && !strings.Contains(r.Checks[0].Findings[0].Msg, "tools/code/x 201>211 FAIL allowed=198") {
			t.Errorf("%s: %s", c.name, r.Checks[0].Findings[0].Msg)
		}
	}
	if b, _ := os.ReadFile(filepath.Join(state, "ratchet.tsv")); strings.Count(string(b), "\ttools/code/x\t") != 2 {
		t.Errorf("ratchet.tsv: %q", b)
	}
	putFx(t, dir, termsFile, "[")
	gitFx(t, dir, "commit", "-q", "-a", "-m", "bad terms")
	e, _, _ := prepare(context.Background(), dir, "main", ModeGate, realClock{})
	if r := (&Report{}); func() bool { addBudget(context.Background(), e, r); return r.Checks[0].Verdict != "FAIL" }() {
		t.Error("a pattern that does not compile was accepted")
	}
}

// A deleted targets.tsv is not an escape (every row is a removal), and an `on` image row is not judged when no build ran.
func TestBudgetDeletedFileAndImageRowWithoutBuild(t *testing.T) {
	state := t.TempDir()
	t.Setenv("H7_STATE", state)
	dir := t.TempDir()
	gitFx(t, dir, "init", "-q", "-b", "main")
	putFx(t, dir, targetsFile, "key\tmeasure\trule\tparam\tband\tgrow\tstate\tnote\nxbe/dev/region\tcave-bytes\tcap\t100\t-\tnone\ton\tt\n")
	putFx(t, dir, termsFile, "halo\n")
	putFx(t, dir, "tools/x/a.go", "package x\n")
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
		if len(r.Checks) != 1 {
			t.Fatalf("no budget row: %+v", r)
		}
		return r.Checks[0]
	}
	putFx(t, dir, "tools/x/a.go", "package x\n\nvar a = 1\n")
	gitFx(t, dir, "commit", "-q", "-a", "-m", "tools only")
	if c := judge(); c.Verdict != "PASS" {
		t.Errorf("an on image row failed with no build: %+v", c)
	}
	gitFx(t, dir, "rm", "-q", targetsFile)
	gitFx(t, dir, "commit", "-q", "-m", "delete the targets")
	if c := judge(); c.Verdict != "FAIL" || !strings.Contains(c.Findings[0].Msg, "loosen xbe/dev/region needs") {
		t.Errorf("deleting targets.tsv escaped: %+v", c)
	}
}

func TestTicketHere(t *testing.T) {
	if a, b, c := ticketHere("885", "task/1-x"), ticketHere("HaloCeHD", "task/9-x\n"), ticketHere("HaloCeHD", "main"); a != "885" || b != "9" || c != "" {
		t.Errorf("%q %q %q", a, b, c)
	}
}
