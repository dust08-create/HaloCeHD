package main

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"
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
	want := map[string]int64{"tools/code": 6, "tools/code/a": 2, "tools/code/h7": 4, "tools/test": 2, "tools/terms/a": 2, "tools/terms/h7": 0, "tools/h7/checks": 1,
		"tools/code/a/x.go": 2, "tools/code/h7/c.go": 4}
	for k, v := range want {
		if got[k] != v {
			t.Errorf("%s = %d, want %d", k, got[k], v)
		}
	}
	if len(got) != len(want) {
		t.Errorf("%v", got)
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
	putFx(t, dir, "tools/y/a.go", code(50)) // never touched: its row is not judged, so it never fails even at head = base
	gitFx(t, dir, "add", "-A")
	gitFx(t, dir, "commit", "-q", "-m", "base")
	gitFx(t, dir, "checkout", "-q", "-b", "work")
	for _, c := range []struct {
		name  string
		lines int
		want  string
	}{{"grows", 210, "FAIL"}, {"touched", 200, "FAIL"}, {"shrinks", 150, "PASS"}} { // D-proc-293: a touched row pays 1 % of its base
		putFx(t, dir, "tools/x/a.go", strings.Replace(code(c.lines), "1", c.name[:1], 1))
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
		if c.want == "FAIL" && !strings.Contains(r.Checks[0].Findings[0].Msg, " FAIL allowed=198 pay=") || c.want == "FAIL" && !strings.Contains(r.Checks[0].Findings[0].Msg, " tools/code/x/a.go") || c.want == "FAIL" && strings.Contains(r.Checks[0].Findings[0].Msg, "tools/code/y") {
			t.Errorf("%s: %s", c.name, r.Checks[0].Findings[0].Msg)
		}
	}
	if b, _ := os.ReadFile(filepath.Join(state, "ratchet.tsv")); strings.Count(string(b), "\ttools/code/x\t") != 3 {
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

// The release rows through the whole budget stage (#904): synthetic images in a build stage over a git fixture, the real rows of
// targets.tsv. Each FAIL case is a rule that would pass if its code were gone.
func TestReleaseRows(t *testing.T) {
	t.Setenv("H7_STATE", t.TempDir())
	rows, _ := os.ReadFile("data/targets.tsv")
	targets := "key\tmeasure\trule\tparam\tband\tgrow\tstate\tnote\n"
	for _, l := range strings.Split(string(rows), "\n") {
		if strings.HasPrefix(l, "xbe/") {
			targets += l + "\n"
		}
	}
	dir := t.TempDir()
	gitFx(t, dir, "init", "-q", "-b", "main")
	putFx(t, dir, targetsFile, targets)
	putFx(t, dir, termsFile, "halo\n")
	putFx(t, dir, "tools/x/a.go", "package x\n")
	gitFx(t, dir, "add", "-A")
	gitFx(t, dir, "commit", "-q", "-m", "base")
	gitFx(t, dir, "checkout", "-q", "-b", "work")
	putFx(t, dir, "tools/x/a.go", "package x\n\nvar a = 1\n")
	gitFx(t, dir, "commit", "-q", "-a", "-m", "work")
	e, _, err := prepare(context.Background(), dir, "main", ModeGate, realClock{})
	if err != nil {
		t.Fatal(err)
	}
	fb := func(name string, asm int64, x, pin string) *flavBuild { // main: asm 1000, C module 500
		return &flavBuild{Name: name, sp: &spec{kern: &kernelPin{SHA: pin}}, A: &artifacts{AsmUsed: asm, OccSize: 500, CaveUsed: asm + 600, Xbe: []byte(x)}}
	}
	for _, c := range []struct {
		name, want, x, pin string
		asm, extra         int64
		pg                 int
		noBase             bool
	}{
		{"identical release, nothing paid", "PASS", "A", "k1", 1000, 200, 2, false},
		{"asm-only saving", "PASS", "B", "k1", 990, 200, 2, false},
		{"changed with equal bytes", "FAIL xbe/release/bytes", "B", "k1", 1000, 200, 2, false},
		{"bytes up", "FAIL xbe/release/bytes", "B", "k1", 1010, 200, 2, false},
		{"pinned kernel differs", "FAIL xbe/release/bytes", "A", "k2", 1000, 200, 2, false},
		{"playtest extra up", "FAIL xbe/playtest/extra", "B", "k1", 995, 210, 2, false},
		{"pages up", "FAIL xbe/release/pages", "A", "k1", 1000, 200, 3, false},
		{"missing base image", "TOOL", "A", "k1", 1000, 200, 2, true},
	} {
		st := &buildStage{Head: []*flavBuild{fb("release", c.asm, c.x, c.pin), fb("playtest", c.asm+c.extra, c.x, c.pin), fb("dev", c.asm+300, c.x, c.pin)},
			Base: fb("release", 1000, "A", "k1"), BasePlay: fb("playtest", 1200, "A", "k1")}
		if c.noBase {
			st.Base.A = nil
		}
		e.stage.Store(st)
		e.pages.Store(&[2][]pcItem{{{Name: "cave:asm", Pages: c.pg}}, {{Name: "cave:asm", Pages: 2}}})
		r := &Report{}
		addBudget(context.Background(), e, r)
		got := r.Checks[0].Verdict
		if len(r.Checks[0].Findings) > 0 {
			got += " " + r.Checks[0].Findings[0].Msg
		}
		verdict, key, _ := strings.Cut(c.want, " ")
		hit := key == ""
		for _, seg := range strings.Split(got, " | ") {
			hit = hit || strings.HasPrefix(seg, key+" ") && strings.Contains(seg, " FAIL ")
		}
		if !strings.HasPrefix(got, verdict) || !hit {
			t.Errorf("%s: want %s, got %s", c.name, c.want, got)
		}
	}
}

// Hole 12 (#904): the build code selects the build stage and keys its cache; each merge that changes targets.tsv is counted.
func TestBuildCodeSelectsAndKeys(t *testing.T) {
	for _, p := range append([]string{"src/recipe/kernel.tsv"}, buildCode...) {
		ran := map[string]bool{}
		for _, d := range Select(checks, []Change{{Status: 'M', Path: p}}, nil, false) {
			ran[d.Check.ID] = d.Run
		}
		if !ran["build"] || !ran["release"] || !ran["pagecost"] {
			t.Errorf("%s does not select the build stage: %v", p, ran)
		}
	}
	dir := t.TempDir()
	gitFx(t, dir, "init", "-q", "-b", "main")
	putFx(t, dir, "tools/h7/build.go", "package main\n")
	gitFx(t, dir, "add", "-A")
	gitFx(t, dir, "commit", "-q", "-m", "a")
	putFx(t, dir, "tools/h7/other.go", "package main\n")
	gitFx(t, dir, "add", "-A")
	gitFx(t, dir, "commit", "-q", "-m", "b")
	putFx(t, dir, "tools/h7/build.go", "package main\n\nvar x = 1\n")
	gitFx(t, dir, "commit", "-q", "-a", "-m", "c")
	ctx := context.Background()
	if a, b, c := codeID(ctx, dir, "HEAD~2"), codeID(ctx, dir, "HEAD~1"), codeID(ctx, dir, "HEAD"); a == "" || a != b || b == c {
		t.Errorf("the id follows the build code only: %q %q %q", a, b, c)
	}
	t.Setenv("H7_STATE", t.TempDir())
	writeValues(dir, true)
	writeValues(dir, false)
	writeValues(dir, true)
	if readValues()["ratchet/touches"] != 2 {
		t.Errorf("touches: %v", readValues())
	}
}
