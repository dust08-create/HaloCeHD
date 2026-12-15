package main

import (
	"context"
	"fmt"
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
	errIf(t, len(got) != len(want), "got %v", got)
	for k, v := range want {
		errIf(t, got[k] != v, "%s: %d, want %d", k, got[k], v)
	}
}

// A coverage drop beyond 0.2% jitter FAILs with the approval line in the Fix; within 0.2% PASSes.
func TestJudgeCover(t *testing.T) {
	base := map[string]int64{"cover/tools/h7": 812, "cover/tools/xbx": 500}
	drop := map[string]int64{"tools/h7": 809, "tools/xbx": 600, "tools/new": 1}
	fs := judgeCover(drop, base, "", "923")
	line := "valve cover/tools/h7 " + ratchet.Token("923\tcover/tools/h7", "80.9%")
	errIf(t, len(fs) != 1 || fs[0].File != "tools/h7" || !strings.Contains(fs[0].Msg, "81.2% (main) to 80.9%") || !strings.HasSuffix(fs[0].Fix, line), "a drop of 0.3 must FAIL once: %+v", fs)
	errIf(t, len(judgeCover(map[string]int64{"tools/h7": 810, "tools/xbx": 498}, base, "", "923")) != 0, "a drop within 0.2%% jitter must PASS")
	errIf(t, len(judgeCover(drop, base, "x\n"+line+"\n", "923")) != 0, "the approved drop must PASS")
	errIf(t, len(judgeCover(drop, base, line, "924")) != 1, "an approval for another ticket does not count")
	errIf(t, len(judgeCover(map[string]int64{"tools/h7": 700}, base, line, "923")) != 1, "an approval for another value does not count")
}

// A check leaves only by expiry or an owner approval for this ticket; one that stays or moves to another file is no removal.
func TestJudgeRemoved(t *testing.T) {
	base := map[string]bool{"a": true, "b": true, "c": true}
	line := "valve check/c " + ratchet.Token("923\tcheck/c", "")
	fs := judgeRemoved(base, map[string]bool{"a": true}, map[string]bool{"b": true}, "x\n"+line+"\n", "923")
	errIf(t, len(fs) != 0, "a stays, b expired, c approved: %+v", fs)
	fs = judgeRemoved(base, map[string]bool{"a": true}, nil, "x\n"+line+"\n", "924")
	errIf(t, len(fs) != 2 || !strings.Contains(fs[0].Fix, "valve check/b "+ratchet.Token("924\tcheck/b", "")), "b and c removed, the approval was for another ticket: %+v", fs)
}

// Only a real registerCheck call counts: not a comment, not a string.
func TestCheckIDs(t *testing.T) {
	src := "package main\n\n// registerCheck(&Check{ID: \"commented\"})\nvar s = `registerCheck(&Check{ID: \"quoted\"})`\n\nfunc init() {\n\t/* registerCheck(&Check{ID: \"block\"}) */\n\tregisterCheck(&Check{\n\t\tShort: \"x\",\n\t\tID:    \"real\",\n\t})\n\tregisterCheck(&Check{ID: \"second\"})\n}\n"
	got := map[string]bool{}
	errIf(t, checkIDs(src, got) != nil || len(got) != 2 || !got["real"] || !got["second"], "got %v", got)
	errIf(t, checkIDs("package main\nfunc {", got) == nil, "a file that does not parse is an error")
}

func TestCoverValues(t *testing.T) {
	rep := &Report{Checks: []CheckResult{{ID: "cover", Info: []string{"tools/h7 1.0% (main x)"}}, {ID: "gotest", Info: []string{"tools/h7 81.2% (main 81.0%)", "tools/xbx 5.5% (main unrecorded)", "go test ./tools/h7: ok"}}}}
	v := coverValues(rep)
	errIf(t, len(v) != 2 || v["cover/tools/h7"] != 812 || v["cover/tools/xbx"] != 55, "%v", v)
}

// h7 merge records main's coverage without needing any PM folder.
func TestWriteValuesRecordsCoverage(t *testing.T) {
	root := t.TempDir()
	t.Setenv("H7_STATE", filepath.Join(root, "state"))
	writeValues(root, &Report{Checks: []CheckResult{{ID: "gotest", Info: []string{"tools/h7 81.2% (main unrecorded)"}}}})
	v := readValues()
	_, hasPM := v["pm/code"]
	errIf(t, v["cover/tools/h7"] != 812 || hasPM, "values %v", v)
}

// gotest is a core check: expiry cannot switch the tests and their coverage off.
func TestGotestIsCore(t *testing.T) {
	for _, c := range checks {
		errIf(t, c.ID == "gotest" && !c.Core, "gotest must be Core")
	}
}

// A failed package gets one rerun and the rerun's output (its coverage line) is kept.
func TestGoTestRunKeepsTheRerun(t *testing.T) {
	e := &Env{}
	n := 0
	run := func(a ...string) ([]byte, error) {
		if n++; n == 1 {
			return []byte("FAIL\thalo720/tools/x\t1s\n"), fmt.Errorf("exit 1")
		}
		return []byte("ok  \thalo720/tools/x\t1s\tcoverage: 50.0% of statements\n"), nil
	}
	out, err := goTestRun(context.Background(), e, run, []string{"test"})
	errIf(t, err != nil || parseCover(out)["tools/x"] != 500 || n != 2, "err %v out %q runs %d", err, out, n)
	notes := e.takeNotes("gotest")
	errIf(t, len(notes) != 1 || !strings.HasPrefix(notes[0], "flaky: ./tools/x"), "notes %v", notes)
}

// The check on a repository: what a change may and may not do to the registry and the coverage.
func TestCoverFindingsOnARepository(t *testing.T) {
	reg := func(ids ...string) string {
		s := "package main\n\nfunc init() {\n"
		for _, id := range ids {
			s += "\tregisterCheck(&Check{ID: \"" + id + "\"})\n"
		}
		return s + "}\n"
	}
	base := map[string]string{"tools/h7/x.go": reg("gone", "kept"), "tools/h7/y.go": reg("yy"), "tools/xbx/o.go": reg("other"), "tools/h7/a.go": "package main\n"}
	ch := func(s string, p string, old ...string) Change {
		return Change{Status: s[0], Path: p, Old: strings.Join(old, "")}
	}
	cases := []struct {
		name    string
		head    map[string]string
		del     []string
		changes []Change
		want    string // the finding's text, "" for none
	}{
		{"a removed line", map[string]string{"tools/h7/x.go": reg("kept")}, nil, []Change{ch("M", "tools/h7/x.go")}, "check gone"},
		{"a commented line is no registration", map[string]string{"tools/h7/x.go": reg("kept") + "// registerCheck(&Check{ID: \"gone\"})\n"}, nil, []Change{ch("M", "tools/h7/x.go")}, "check gone"},
		{"a deleted file", nil, []string{"tools/h7/y.go"}, []Change{ch("D", "tools/h7/y.go")}, "check yy"},
		{"a rename that drops it", map[string]string{"tools/h7/z.go": "package main\n"}, []string{"tools/h7/y.go"}, []Change{ch("R", "tools/h7/z.go", "tools/h7/y.go")}, "check yy"},
		{"a rename that keeps it", map[string]string{"tools/h7/z.go": reg("yy")}, []string{"tools/h7/y.go"}, []Change{ch("R", "tools/h7/z.go", "tools/h7/y.go")}, ""},
		{"a line moved to another file", map[string]string{"tools/h7/x.go": reg("kept"), "tools/h7/a.go": reg("gone")}, nil, []Change{ch("M", "tools/h7/x.go"), ch("M", "tools/h7/a.go")}, ""},
		{"another tool has no registry", nil, []string{"tools/xbx/o.go"}, []Change{ch("D", "tools/xbx/o.go")}, ""},
		{"a package that lost all its tests holds 0 %", map[string]string{"tools/h7/a.go": "package main\n\n// edited\n"}, nil, []Change{ch("M", "tools/h7/a.go")}, "statement coverage of tools/h7 fell from 71.2% (main) to 0.0%"},
	}
	// Set read-only H7_STATE and H7_TICKET once for this serial test so its 8 subtests can run in parallel.
	// Parent runs serially, and t.Cleanup runs only after all parallel subtests finish.
	state := filepath.Join(t.TempDir(), "state")
	os.MkdirAll(state, 0o755)
	os.WriteFile(filepath.Join(state, "values.tsv"), []byte("cover/tools/h7\t712\n"), 0o644)
	prevState, hadState := os.LookupEnv("H7_STATE")
	prevTicket, hadTicket := os.LookupEnv("H7_TICKET")
	os.Setenv("H7_STATE", state)
	os.Setenv("H7_TICKET", "923")
	t.Cleanup(func() {
		if hadState {
			os.Setenv("H7_STATE", prevState)
		} else {
			os.Unsetenv("H7_STATE")
		}
		if hadTicket {
			os.Setenv("H7_TICKET", prevTicket)
		} else {
			os.Unsetenv("H7_TICKET")
		}
	})
	baseDir := t.TempDir()
	runGit := func(t *testing.T, dir string, a ...string) string {
		t.Helper()
		out, err := gitIn(context.Background(), dir, append([]string{"-c", "user.name=t", "-c", "user.email=t@t"}, a...)...)
		fatalIf(t, err != nil, "%v", err)
		return strings.TrimSpace(string(out))
	}
	runGit(t, baseDir, "init", "-q")
	for p, s := range base {
		write(t, baseDir, p, s)
	}
	runGit(t, baseDir, "add", "-A")
	runGit(t, baseDir, "commit", "-qm", "base")
	mb := runGit(t, baseDir, "rev-parse", "HEAD")
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			t.Parallel()
			dir := t.TempDir()
			copyTree(t, baseDir, dir)
			for p, s := range c.head {
				write(t, dir, p, s)
			}
			for _, p := range c.del {
				os.Remove(filepath.Join(dir, p))
			}
			runGit(t, dir, "add", "-A")
			runGit(t, dir, "commit", "-qm", "head")
			cv := map[string]int64{"tools/h7": 712}
			if strings.Contains(c.name, "lost all") {
				cv = map[string]int64{}
			}
			e := &Env{Root: dir, MergeBase: mb, Mode: ModeGate, Changes: c.changes}
			fs, err := coverFindings(context.Background(), e, cv)
			fatalIf(t, err != nil, "%v", err)
			errIf(t, c.want == "" && len(fs) != 0 || c.want != "" && (len(fs) != 1 || !strings.Contains(fs[0].Msg, c.want)), "want %q: %+v", c.want, fs)
			if c.want == "" {
				notes := e.takeNotes("gotest")
				errIf(t, len(notes) != 1 || notes[0] != "tools/h7 71.2% (main 71.2%)", "the per-package value is noted: %v", notes)
			}
		})
	}
}

// A check that expired may go; a core check never expires, whatever the log says.
func TestCoverCoreChecksDoNotExpire(t *testing.T) {
	dir := t.TempDir()
	t.Setenv("H7_STATE", filepath.Join(dir, "state"))
	t.Setenv("H7_TICKET", "923")
	var log strings.Builder
	for i := 0; i < expiryRuns; i++ {
		fmt.Fprintf(&log, "t%02d\th\ttrue\tgotest\tPASS\n t%02d\th\ttrue\tzz\tPASS\n", i, i)
	}
	os.MkdirAll(stateDir(), 0o755)
	os.WriteFile(filepath.Join(stateDir(), "gate.tsv"), []byte(strings.ReplaceAll(log.String(), "\n ", "\n")), 0o644)
	git := func(a ...string) string {
		out, err := gitIn(context.Background(), dir, append([]string{"-c", "user.name=t", "-c", "user.email=t@t"}, a...)...)
		fatalIf(t, err != nil, "%v", err)
		return strings.TrimSpace(string(out))
	}
	git("init", "-q")
	write(t, dir, "tools/h7/x.go", "package main\n\nfunc init() {\n\tregisterCheck(&Check{ID: \"gotest\"})\n\tregisterCheck(&Check{ID: \"zz\"})\n}\n")
	git("add", "-A")
	git("commit", "-qm", "base")
	mb := git("rev-parse", "HEAD")
	write(t, dir, "tools/h7/x.go", "package main\n")
	git("add", "-A")
	git("commit", "-qm", "head")
	e := &Env{Root: dir, MergeBase: mb, Mode: ModeGate, Changes: []Change{{Status: 'M', Path: "tools/h7/x.go"}}}
	fs, err := coverFindings(context.Background(), e, map[string]int64{})
	errIf(t, err != nil || len(fs) != 1 || !strings.Contains(fs[0].Msg, "check gotest"), "gotest cannot expire, zz did: %v %+v", err, fs)
}
