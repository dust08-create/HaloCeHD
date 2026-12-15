package main

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"halo720/tools/ratchet"
)

func TestParseCover(t *testing.T) {
	out := "ok  \thalo720/tools/h7\t12.3s\tcoverage: 81.2% of statements\nok  \thalo720/tools/ratchet\t(cached)\tcoverage: 100.0% of statements\n" +
		"\thalo720/tools/hooks\t\tcoverage: 0.0% of statements\nFAIL\thalo720/tools/xbx\t1s\tcoverage: 5.5% of statements\nok  \thalo720/tools/z\t1s\n"
	got := parseCover([]byte(out))
	want := map[string]int64{"tools/h7": 812, "tools/ratchet": 1000, "tools/hooks": 0, "tools/xbx": 55}
	if len(got) != len(want) {
		t.Fatalf("got %v", got)
	}
	for k, v := range want {
		if got[k] != v {
			t.Errorf("%s: %d, want %d", k, got[k], v)
		}
	}
}

// A deleted test that drops coverage FAILs; equal or higher coverage, and a package with no recorded base, PASS.
func TestJudgeCover(t *testing.T) {
	base := map[string]int64{"tools/h7": 812, "tools/xbx": 500}
	if fs := judgeCover(map[string]int64{"tools/h7": 811, "tools/xbx": 600, "tools/new": 1}, base); len(fs) != 1 || fs[0].File != "tools/h7" || !strings.Contains(fs[0].Msg, "81.2% (main) to 81.1%") {
		t.Errorf("a drop of 0.1 must FAIL once: %+v", fs)
	}
	if fs := judgeCover(map[string]int64{"tools/h7": 812, "tools/xbx": 500}, base); len(fs) != 0 {
		t.Errorf("a refactor that keeps coverage must PASS: %+v", fs)
	}
}

// A check leaves only by expiry or an owner approval for this ticket; one that stays or moves to another file is no removal.
func TestJudgeRemoved(t *testing.T) {
	base := map[string]bool{"a": true, "b": true, "c": true}
	line := "valve check/c " + ratchet.Token("923\tcheck c", "")
	fs := judgeRemoved(base, map[string]bool{"a": true}, map[string]bool{"b": true}, "x\n"+line+"\n", "923")
	if len(fs) != 0 {
		t.Errorf("a stays, b expired, c approved: %+v", fs)
	}
	fs = judgeRemoved(base, map[string]bool{"a": true}, nil, "x\n"+line+"\n", "924")
	if len(fs) != 2 || !strings.Contains(fs[0].Fix, "valve check/b "+ratchet.Token("924\tcheck b", "")) {
		t.Errorf("b and c removed, the approval was for another ticket: %+v", fs)
	}
}

func TestCoverValues(t *testing.T) {
	rep := &Report{Checks: []CheckResult{{ID: "cover", Info: []string{"tools/h7 1.0% (main x)"}}, {ID: "gotest", Info: []string{"tools/h7 81.2% (main 81.0%)", "tools/xbx 5.5% (main unrecorded)", "go test ./tools/h7: ok"}}}}
	if v := coverValues(rep); len(v) != 2 || v["cover/tools/h7"] != 812 || v["cover/tools/xbx"] != 55 {
		t.Errorf("%v", v)
	}
}

// The check end to end on a repository: a registerCheck line deleted from a changed file FAILs, the same line moved does not.
func TestCheckCoverRemovedLine(t *testing.T) {
	dir := t.TempDir()
	t.Setenv("H7_STATE", filepath.Join(dir, "state"))
	t.Setenv("H7_TICKET", "923")
	git := func(a ...string) string {
		out, err := gitIn(context.Background(), dir, append([]string{"-c", "user.name=t", "-c", "user.email=t@t"}, a...)...)
		if err != nil {
			t.Fatal(err)
		}
		return strings.TrimSpace(string(out))
	}
	put := func(name, text string) {
		p := filepath.Join(dir, "tools", "h7", name)
		os.MkdirAll(filepath.Dir(p), 0o755)
		if err := os.WriteFile(p, []byte(text), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	git("init", "-q")
	put("x.go", "package main\n\nfunc init() {\n\tregisterCheck(&Check{\n\t\tID: \"gone\",\n\t})\n\tregisterCheck(&Check{ID: \"kept\"})\n}\n")
	git("add", "-A")
	git("commit", "-qm", "base")
	mb := git("rev-parse", "HEAD")
	put("x.go", "package main\n\nfunc init() {\n\tregisterCheck(&Check{ID: \"kept\"})\n}\n")
	git("add", "-A")
	git("commit", "-qm", "head")
	e := &Env{Root: dir, MergeBase: mb, Mode: ModeGate, Changes: []Change{{Status: 'M', Path: "tools/h7/x.go"}}}
	cv := map[string]int64{"tools/h7": 700}
	if fs, err := coverFindings(context.Background(), e, cv); err != nil || len(fs) != 1 || !strings.Contains(fs[0].Msg, "gone") {
		t.Fatalf("a removed line must FAIL: %v %+v", err, fs)
	}
	put("y.go", "package main\n\nfunc init() {\n\tregisterCheck(&Check{ID: \"gone\"})\n}\n")
	git("add", "-A")
	git("commit", "-qm", "moved")
	e.Changes = append(e.Changes, Change{Status: 'A', Path: "tools/h7/y.go"})
	if fs, err := coverFindings(context.Background(), e, cv); err != nil || len(fs) != 0 {
		t.Fatalf("a moved line must PASS: %v %+v", err, fs)
	}
	os.MkdirAll(stateDir(), 0o755)
	os.WriteFile(filepath.Join(stateDir(), "values.tsv"), []byte("cover/tools/h7\t712\n"), 0o644)
	if fs, err := coverFindings(context.Background(), e, cv); err != nil || len(fs) != 1 || fs[0].File != "tools/h7" {
		t.Fatalf("coverage below main's must FAIL: %v %+v", err, fs)
	}
}
