package main

import (
	"context"
	"encoding/binary"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestToolVals(t *testing.T) {
	t.Parallel()
	files := map[string]string{
		"tools/a/x.go":         "package a\n\n// halo here\nvar x = 1 // xbe\n",
		"tools/a/x_test.go":    "package a\n\nfunc T() {}\n",
		"tools/h7/c.go":        "package main\n\nfunc init() {\n\tregisterCheck(&Check{ID: \"c\"})\n}\n",
		"tools/README.md":      "halo\n",
		"tools/b/S.java":       "// halo\nint x = 1; /* c */\n",
		"tools/b/run.xbx":      "# c\nwait 30\n",
		"tools/b/testdata/t.c": "int x;\n",
		"tools/a/data/t.tsv":          "# c\nk\tv\n\nz\n",
		"tools/a/data/x_baseline.txt": "a\n# b\nc\n",
		"tests/other.txt":             "a\n",
		"tools/a/data/g.go":    "package d\n",    // code in a data folder is code
		"tools/p.toml":         "a = 1 # halo\n", // no tool, no tool row
	}
	got := toolVals(files, []string{`\bhalo\b`, `\bxbe\b`})
	want := map[string]int64{"tools/code": 36, "tools/code/a": 8, "tools/code/a/data/g.go": 2, "tools/code/b": 7, "tools/code/h7": 18, "tools/test": 8, "tools/terms/a": 2, "tools/terms/b": 1, "tools/terms/h7": 0, "tools/h7/checks": 1,
		"tools/code/a/x.go": 6, "tools/code/b/S.java": 5, "tools/code/b/run.xbx": 2, "tools/code/h7/c.go": 18,
		"tools/data": 4, "tools/data/a/data/t.tsv": 2, "tools/data/a/data/x_baseline.txt": 2}
	for k, v := range want {
		if got[k] != v {
			t.Errorf("%s = %d, want %d", k, got[k], v)
		}
	}
	errIf(t, len(got) != len(want), "%v", got)
}

// Packing lines pays nothing: the same tokens on one line count the same (hole 8).// Nor does code moved into a string.
func TestTokensIgnoreLayout(t *testing.T) {
	t.Parallel()
	a, b := "package a\nfunc f() {\n\tx := 1\n\ty := 2\n\t_, _ = x, y\n}\n", "package a; func f() { x := 1; y := 2; _, _ = x, y }\n"
	if toolTokens("a.go", a) != toolTokens("a.go", b)-3 { // the three explicit semicolons of the packed form are tokens
		t.Errorf("%d vs %d", toolTokens("a.go", a), toolTokens("a.go", b))
	}
	s := "package a\nvar s = `" + strings.Repeat("x", 158) + "`\n"
	errIf(t, toolTokens("a.go", s) != 8, "a 160-byte string is %d tokens of 8", toolTokens("a.go", s))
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
	t.Parallel()
	base := t.TempDir()
	ratchetLog := filepath.Join(stateDir(), "ratchet.tsv")
	beforeBytes, _ := os.ReadFile(ratchetLog)
	before := strings.Count(string(beforeBytes), "\ttools/code/x\t")
	code := func(n int) string { return "package x\n\n" + strings.Repeat("var a = 1\n", n) }
	gitFx(t, base, "init", "-q", "-b", "main")
	write(t, base, targetsFile, "key\tmeasure\trule\tparam\tband\tgrow\tstate\tnote\ntools/code/*\tgo-code\tstep\t1\t-\tnone\ton\tt\ntargets/rows\trows\tcap\t20\t-\tnone\ton\tt\n")
	write(t, base, termsFile, "halo\n")
	write(t, base, "tools/x/a.go", code(200))
	write(t, base, "tools/y/a.go", code(50)) // never touched: its row is not judged, so it never fails even at head = base
	gitFx(t, base, "add", "-A")
	gitFx(t, base, "commit", "-q", "-m", "base")
	gitFx(t, base, "checkout", "-q", "-b", "work")
	t.Cleanup(func() {
		if b, _ := os.ReadFile(ratchetLog); strings.Count(string(b), "\ttools/code/x\t")-before != 3 {
			t.Errorf("ratchet.tsv: %q", b)
		}
	})
	for _, c := range []struct {
		name  string
		lines int
		want  string
	}{{"grows", 210, "FAIL"}, {"touched", 200, "FAIL"}, {"shrinks", 150, "PASS"}} { // D-proc-293: a touched row pays 1 % of its base
		t.Run(c.name, func(t *testing.T) {
			t.Parallel()
			dir := t.TempDir()
			copyTree(t, base, dir)
			write(t, dir, "tools/x/a.go", strings.Replace(code(c.lines), "1", c.name[:1], 1))
			gitFx(t, dir, "commit", "-q", "-a", "-m", c.name)
			e, rep, err := prepare(context.Background(), dir, "main", ModeGate, realClock{})
			fatalIf(t, err != nil || rep != nil, "%v %+v", err, rep)
			r := &Report{}
			addBudget(context.Background(), e, r)
			fatalIf(t, len(r.Checks) != 1 || r.Checks[0].Verdict != c.want || r.Ratchet == nil, "%s: %+v", c.name, r)
			if c.want == "FAIL" && !strings.Contains(r.Checks[0].Findings[0].Msg, " FAIL allowed=793 pay=") || c.want == "FAIL" && !strings.Contains(r.Checks[0].Findings[0].Msg, " tools/code/x/a.go") || c.want == "FAIL" && strings.Contains(r.Checks[0].Findings[0].Msg, "tools/code/y") {
				t.Errorf("%s: %s", c.name, r.Checks[0].Findings[0].Msg)
			}
		})
	}
	t.Run("bad_terms", func(t *testing.T) {
		t.Parallel()
		dir := t.TempDir()
		copyTree(t, base, dir)
		write(t, dir, termsFile, "[")
		gitFx(t, dir, "commit", "-q", "-a", "-m", "bad terms")
		e, _, _ := prepare(context.Background(), dir, "main", ModeGate, realClock{})
		if r := (&Report{}); func() bool { addBudget(context.Background(), e, r); return r.Checks[0].Verdict != "FAIL" }() {
			t.Error("a pattern that does not compile was accepted")
		}
	})
}

// A deleted targets.tsv is not an escape (every row is a removal), and an `on` image row is not judged when no build ran.
func TestBudgetDeletedFileAndImageRowWithoutBuild(t *testing.T) {
	t.Parallel()
	base := t.TempDir()
	gitFx(t, base, "init", "-q", "-b", "main")
	write(t, base, targetsFile, "key\tmeasure\trule\tparam\tband\tgrow\tstate\tnote\nxbe/dev/region\tcave-bytes\tcap\t100\t-\tnone\ton\tt\n")
	write(t, base, termsFile, "halo\n")
	write(t, base, "tools/x/a.go", "package x\n")
	gitFx(t, base, "add", "-A")
	gitFx(t, base, "commit", "-q", "-m", "base")
	gitFx(t, base, "checkout", "-q", "-b", "work")
	judge := func(t *testing.T, dir string) CheckResult {
		t.Helper()
		e, rep, err := prepare(context.Background(), dir, "main", ModeGate, realClock{})
		fatalIf(t, err != nil || rep != nil, "%v %+v", err, rep)
		r := &Report{}
		addBudget(context.Background(), e, r)
		fatalIf(t, len(r.Checks) != 1, "no budget row: %+v", r)
		return r.Checks[0]
	}
	t.Run("tools_only", func(t *testing.T) {
		t.Parallel()
		dir := t.TempDir()
		copyTree(t, base, dir)
		write(t, dir, "tools/x/a.go", "package x\n\nvar a = 1\n")
		gitFx(t, dir, "commit", "-q", "-a", "-m", "tools only")
		if c := judge(t, dir); c.Verdict != "PASS" {
			t.Errorf("an on image row failed with no build: %+v", c)
		}
	})
	t.Run("delete_targets", func(t *testing.T) {
		t.Parallel()
		dir := t.TempDir()
		copyTree(t, base, dir)
		gitFx(t, dir, "rm", "-q", targetsFile)
		gitFx(t, dir, "commit", "-q", "-m", "delete the targets")
		if c := judge(t, dir); c.Verdict != "FAIL" || !strings.Contains(c.Findings[0].Msg, "loosen xbe/dev/region needs") {
			t.Errorf("deleting targets.tsv escaped: %+v", c)
		}
	})
}

func TestTicketHere(t *testing.T) {
	t.Parallel()
	if a, b, c := ticketHere("885", "task/1-x"), ticketHere("HaloCeHD", "task/9-x\n"), ticketHere("HaloCeHD", "main"); a != "885" || b != "9" || c != "" {
		t.Errorf("%q %q %q", a, b, c)
	}
}

// The release rows through the whole budget stage (#904): synthetic images in a build stage over a git fixture, the real rows of
// targets.tsv. Each FAIL case is a rule that would pass if its code were gone.
func TestReleaseRows(t *testing.T) {
	t.Parallel()
	rows, _ := os.ReadFile("data/targets.tsv")
	targets := "key\tmeasure\trule\tparam\tband\tgrow\tstate\tnote\n"
	for _, l := range strings.Split(string(rows), "\n") {
		if !strings.HasPrefix(l, "xbe/") {
			continue
		}
		switch {
		case strings.HasPrefix(l, "xbe/release/bytes\t"), strings.HasPrefix(l, "xbe/release/bytes/unassigned\t"),
			strings.HasPrefix(l, "xbe/playtest/extra\t"), strings.HasPrefix(l, "xbe/dev/region\t"):
			l = strings.Replace(l, "\treport\t", "\ton\t", 1)
		}
		targets += l + "\n"
	}
	dir := t.TempDir()
	gitFx(t, dir, "init", "-q", "-b", "main")
	write(t, dir, targetsFile, targets)
	write(t, dir, termsFile, "halo\n")
	write(t, dir, "tools/x/a.go", "package x\n")
	gitFx(t, dir, "add", "-A")
	gitFx(t, dir, "commit", "-q", "-m", "base")
	gitFx(t, dir, "checkout", "-q", "-b", "work")
	write(t, dir, "tools/x/a.go", "package x\n\nvar a = 1\n")
	gitFx(t, dir, "commit", "-q", "-a", "-m", "work")
	e, _, err := prepare(context.Background(), dir, "main", ModeGate, realClock{})
	if err != nil {
		t.Fatal(err)
	}
	// main: asm 1000, C module 500; the cave pad grows with the asm and the playtest cave is 11 MB over, so only the code bytes and the
	// image end (one section, as the xbe table says) give the rows their numbers
	fb := func(name string, asm int64, x, pin string, over int64) *flavBuild {
		xbe := make([]byte, 0x300)
		for o, v := range map[int]uint32{0x104: 0x10000, 0x11C: 1, 0x120: 0x10200, 0x204: 0x1000, 0x208: 1<<24 + uint32(over), 0x214: 0x102c0} { // base, one section at 0x200: va, size, name
			binary.LittleEndian.PutUint32(xbe[o:], v)
		}
		used := 2*asm - 400
		if name == "playtest" {
			used += 11 << 20
		}
		return &flavBuild{Name: name, sp: &spec{kern: &kernelPin{SHA: pin}}, A: &artifacts{AsmUsed: asm, OccSize: 500, CaveUsed: used, Xbe: append(xbe, x...)}}
	}
	for _, c := range []struct {
		name, want, x, pin string
		asm, extra, devEx  int64
		pg                 int
		noBase             bool
	}{
		{"identical release, nothing paid", "PASS", "A", "k1", 1000, 200, 0, 2, false},
		{"saving under 1 %", "FAIL xbe/release/bytes", "B", "k1", 990, 200, 0, 2, false},
		{"saving of 1 %", "PASS", "B", "k1", 980, 200, 0, 2, false},
		{"unassigned owes its 1 % too", "FAIL xbe/release/bytes/unassigned", "B", "k1", 1000, 200, 0, 2, false},
		{"changed with equal bytes", "FAIL xbe/release/bytes", "B", "k1", 1000, 200, 0, 2, false},
		{"bytes up", "FAIL xbe/release/bytes", "B", "k1", 1010, 200, 0, 2, false},
		{"pinned kernel differs (judged by oxos/kernel/bytes)", "PASS", "A", "k2", 1000, 200, 0, 2, false},
		{"playtest over the 10 MB cap", "FAIL xbe/playtest/extra", "B", "k1", 980, 11 << 20, 0, 2, false},
		{"dev over the 10 MB memEnd cap", "FAIL xbe/dev/region", "B", "k1", 980, 200, 11 << 20, 2, false},
		{"missing base image", "TOOL", "A", "k1", 1000, 200, 0, 2, true},
	} {
		t.Run(c.name, func(t *testing.T) {
			t.Parallel()
			ec := &Env{Root: e.Root, Base: e.Base, BaseSHA: e.BaseSHA, MergeBase: e.MergeBase, Head: e.Head, Mode: e.Mode, Changes: e.Changes, Clock: e.Clock}
			st := &buildStage{Head: []*flavBuild{fb("release", c.asm, c.x, c.pin, 0), fb("playtest", c.asm+c.extra, c.x, c.pin, c.extra), fb("dev", c.asm+300, c.x, c.pin, c.devEx)},
				Base: fb("release", 1000, "A", "k1", 0)}
			if c.noBase {
				st.Base.A = nil
			}
			ec.stage.Store(st)
			r := &Report{}
			addBudget(context.Background(), ec, r)
			got := r.Checks[0].Verdict
			if len(r.Checks[0].Findings) > 0 {
				got += " " + r.Checks[0].Findings[0].Msg
			}
			verdict, key, _ := strings.Cut(c.want, " ")
			hit := key == ""
			for _, seg := range strings.Split(got, " | ") {
				hit = hit || strings.HasPrefix(seg, key+" ") && strings.Contains(seg, " FAIL ")
			}
			errIf(t, !strings.HasPrefix(got, verdict) || !hit, "%s: want %s, got %s", c.name, c.want, got)
		})
	}
}

// Hole 12 (#904): the build code selects the build stage and keys its cache.
func TestBuildCodeSelectsAndKeys(t *testing.T) {
	t.Parallel()
	for _, p := range append([]string{"src/recipe/kernel.tsv"}, buildCode...) {
		ran := map[string]bool{}
		for _, d := range Select(checks, []Change{{Status: 'M', Path: p}}, nil, false) {
			ran[d.Check.ID] = d.Run
		}
		errIf(t, !ran["build"] || !ran["release"], "%s does not select the build stage: %v", p, ran)
	}
	dir := t.TempDir()
	gitFx(t, dir, "init", "-q", "-b", "main")
	write(t, dir, "tools/h7/build.go", "package main\n")
	write(t, dir, "src/a.c", "int a;\n")
	gitFx(t, dir, "add", "-A")
	gitFx(t, dir, "commit", "-q", "-m", "a")
	write(t, dir, "tools/h7/other.go", "package main\n")
	gitFx(t, dir, "add", "-A")
	gitFx(t, dir, "commit", "-q", "-m", "b")
	write(t, dir, "tools/h7/build.go", "package main\n\nvar x = 1\n")
	gitFx(t, dir, "commit", "-q", "-a", "-m", "c")
	ctx := context.Background()
	k := func(rev string) string { s, _ := srcKey(ctx, dir, rev); return s }
	if a, b, c := k("HEAD~2"), k("HEAD~1"), k("HEAD"); a == "" || a != b || b == c || (&spec{root: dir}).snapshot(ctx).treeID != c {
		t.Errorf("the key of a build (head and merge base) follows src/ and the build code only: %q %q %q", a, b, c)
	}
}

// The per-function and per-module keys of the release bytes come from the code map's symbol rule (#904).
func TestImageValsBySymbol(t *testing.T) {
	t.Parallel()
	root, commit := mpRepo(t)
	v, err := imageVals(context.Background(), &Env{Root: root}, commit, &flavBuild{A: &artifacts{AsmUsed: 100, OccSize: 400, Nm: []byte(mpNm), Map: []byte(mpNasm)}}, nil, nil)
	if k := "xbe/release/bytes/module/"; err != nil || v[k+"alpha/a_main"] != 0x40 || v[k+"alpha"] != 0x40 || v[k+"beta/b_entry"] != 0x20 || v["xbe/release/bytes"] != 500 || v["xbe/release/bytes/unassigned"] >= 500 {
		t.Errorf("%v %v", err, v)
	}
}

// Console hardware wins must never credit or pay for tooling rows (tools/code domain isolation, #1103).
func TestConsoleWinNeverCreditsToolsCode(t *testing.T) {
	dir := t.TempDir()
	t.Setenv("H7_STATE", filepath.Join(dir, "state"))
	gitFx(t, dir, "init", "-q", "-b", "main")
	write(t, dir, targetsFile, "key\tmeasure\trule\tparam\tband\tgrow\tstate\tnote\ntools/code\tgo-code\tlock\t-\t-\tbudget\ton\tlock\n")
	write(t, dir, termsFile, "halo\n")
	write(t, dir, "tools/x/a.go", "package x\n")
	gitFx(t, dir, "add", "-A")
	gitFx(t, dir, "commit", "-q", "-m", "base")
	gitFx(t, dir, "checkout", "-q", "-b", "work")
	write(t, dir, "tools/x/a.go", "package x\n\nvar grew = 1\n")
	gitFx(t, dir, "commit", "-q", "-a", "-m", "grow")
	e, _, err := prepare(context.Background(), dir, "main", ModeGate, realClock{})
	if err != nil {
		t.Fatal(err)
	}
	os.MkdirAll(filepath.Join(stateDir(), "receipts"), 0o755)
	write(t, stateDir(), "receipts/"+short(e.Head)+".json", `{"ok":true,"mode":"ab","head_sha":"`+e.Head+`","base":{"scenes":[{"scene":"a30_sun","median_ms":16.0,"noise_ms":0.2,"peak_ram_mb":110.0}]},"head":{"peak_ram_mb":110.0,"scenes":[{"scene":"a30_sun","median_ms":14.0,"noise_ms":0.2,"peak_ram_mb":110.0}]}}`)
	rep := &Report{}
	addBudget(context.Background(), e, rep)
	errIf(t, len(rep.Checks) == 0 || rep.Checks[0].Verdict != VFail, "console HW win must not pay for tools/code growth: %+v", rep.Checks)
}

// A verified A/B win for one tool executable (h7) must never pay for growth in another tool executable (xbx) (#1103).
func TestToolWinIsolatedPerExecutable(t *testing.T) {
	dir := t.TempDir()
	t.Setenv("H7_STATE", filepath.Join(dir, "state"))
	gitFx(t, dir, "init", "-q", "-b", "main")
	write(t, dir, targetsFile, "key\tmeasure\trule\tparam\tband\tgrow\tstate\tnote\ntools/code/*\tgo-code\tlock\t-\t-\tbudget\ton\tper-tool\n")
	write(t, dir, termsFile, "halo\n")
	pad := "var pad = []int{" + strings.Repeat("0,", 250) + "}\n"
	write(t, dir, "tools/h7/a.go", "package h7\n"+pad)
	write(t, dir, "tools/xbx/b.go", "package xbx\n"+pad)
	gitFx(t, dir, "add", "-A")
	gitFx(t, dir, "commit", "-q", "-m", "base")
	gitFx(t, dir, "checkout", "-q", "-b", "work")
	write(t, dir, "tools/h7/a.go", "package h7\n"+pad+"var h7grew = 1\n")
	write(t, dir, "tools/xbx/b.go", "package xbx\n"+pad+"var xbxgrew = 1\n")
	gitFx(t, dir, "commit", "-q", "-a", "-m", "grow-both")
	e, _, err := prepare(context.Background(), dir, "main", ModeGate, realClock{})
	if err != nil {
		t.Fatal(err)
	}
	os.MkdirAll(filepath.Join(stateDir(), "receipts"), 0o755)
	h := toolArgvHash("h7_gate", "gate", "--merge")
	write(t, stateDir(), "receipts/tool_ab_h7_"+short(e.Head)+".json",
		`{"ok":true,"mode":"ab","tool":"h7","base_sha":"`+e.MergeBase+`","head_sha":"`+e.Head+`","workload":"h7_gate","argv_hash":"`+h+`","exit_match":true,"samples":3,"base_cpu_ms":100,"head_cpu_ms":80,"base_rss_kb":8192,"head_rss_kb":8192,"delta_cpu_ms":-20,"noise_cpu_ms":1,"delta_rss_kb":0,"noise_rss_kb":10}`)
	rep := &Report{}
	addBudget(context.Background(), e, rep)
	errIf(t, len(rep.Checks) == 0 || rep.Checks[0].Verdict != VFail, "h7 A/B win must not pay for tools/code/xbx growth: %+v", rep.Checks)
	if rep.Ratchet == nil {
		t.Fatalf("expected non-nil ratchet report")
	}
	msg := rep.Ratchet.Line()
	var seenH7, seenXBX bool
	for _, row := range rep.Ratchet.Rows {
		switch row.Key {
		case "tools/code/h7":
			seenH7 = true
			errIf(t, row.Verdict != "PASS", "expected h7 PASS, got %s", msg)
		case "tools/code/xbx":
			seenXBX = true
			errIf(t, row.Verdict != "FAIL", "expected xbx FAIL, got %s", msg)
		}
	}
	if !seenH7 || !seenXBX {
		t.Fatalf("expected both tools/code/h7 and tools/code/xbx rows, got %s", msg)
	}
}

// When every touched tool executable proves its own Pareto win, aggregate tools/code is credited (#1103).
func TestAllTouchedToolsPaidCreditsAggregate(t *testing.T) {
	dir := t.TempDir()
	t.Setenv("H7_STATE", filepath.Join(dir, "state"))
	gitFx(t, dir, "init", "-q", "-b", "main")
	write(t, dir, targetsFile, "key\tmeasure\trule\tparam\tband\tgrow\tstate\tnote\ntools/code\tgo-code\tlock\t-\t-\tbudget\ton\tlock\n")
	write(t, dir, termsFile, "halo\n")
	pad := "var pad = []int{" + strings.Repeat("0,", 250) + "}\n"
	write(t, dir, "tools/h7/a.go", "package h7\n"+pad)
	gitFx(t, dir, "add", "-A")
	gitFx(t, dir, "commit", "-q", "-m", "base")
	gitFx(t, dir, "checkout", "-q", "-b", "work")
	write(t, dir, "tools/h7/a.go", "package h7\n"+pad+"var h7grew = 1\n")
	gitFx(t, dir, "commit", "-q", "-a", "-m", "grow-h7")
	e, _, err := prepare(context.Background(), dir, "main", ModeGate, realClock{})
	if err != nil {
		t.Fatal(err)
	}
	os.MkdirAll(filepath.Join(stateDir(), "receipts"), 0o755)
	h := toolArgvHash("h7_gate", "gate", "--merge")
	write(t, stateDir(), "receipts/tool_ab_h7_"+short(e.Head)+".json",
		`{"ok":true,"mode":"ab","tool":"h7","base_sha":"`+e.MergeBase+`","head_sha":"`+e.Head+`","workload":"h7_gate","argv_hash":"`+h+`","exit_match":true,"samples":3,"base_cpu_ms":100,"head_cpu_ms":80,"base_rss_kb":8192,"head_rss_kb":8192,"delta_cpu_ms":-20,"noise_cpu_ms":1,"delta_rss_kb":0,"noise_rss_kb":10}`)
	rep := &Report{}
	addBudget(context.Background(), e, rep)
	errIf(t, len(rep.Checks) == 0 || rep.Checks[0].Verdict != VPass, "all-touched-tools-paid should pass aggregate tools/code: %+v", rep.Checks)
}

func seedBudgetRepo(t *testing.T, priorParent string) string {
	t.Helper()
	seed := t.TempDir()
	gitFx(t, seed, "init", "-q", "-b", "main")
	write(t, seed, targetsFile, "key\tmeasure\trule\tparam\tband\tgrow\tstate\tnote\ntools/code/*\tgo-code\tstep\t1\t-\tbudget\ton\tper-tool\n")
	write(t, seed, termsFile, "halo\n")
	write(t, seed, "tools/x/a.go", "package x\nvar a = 1\nvar b = 2\n")
	gitFx(t, seed, "add", "-A")
	gitFx(t, seed, "commit", "-q", "-m", "base")
	if priorParent != "" {
		write(t, seed, "src/s1.c", "int s1;\n")
		gitFx(t, seed, "add", "-A")
		gitFx(t, seed, "commit", "-q", "-m", "slice 1\n\nParent: #"+priorParent)
	}
	return seed
}

func cloneBudgetRepo(t *testing.T, seed, msg string) (string, *Env) {
	t.Helper()
	dir := t.TempDir()
	if err := os.CopyFS(dir, os.DirFS(seed)); err != nil {
		t.Fatal(err)
	}
	gitFx(t, dir, "checkout", "-q", "-b", "work")
	write(t, dir, "docs/note.md", "work\n")
	gitFx(t, dir, "add", "-A")
	gitFx(t, dir, "commit", "-q", "-m", msg)
	e, _, err := prepare(context.Background(), dir, "main", ModeGate, realClock{})
	if err != nil {
		t.Fatal(err)
	}
	e.Merged = true
	return dir, e
}

func TestBudgetMergeRequiresOwningIssueAndFailClosedLedger(t *testing.T) {
	t.Setenv("H7_STATE", filepath.Join(t.TempDir(), "state"))
	seedBase := seedBudgetRepo(t, "")
	seedP1206 := seedBudgetRepo(t, "1206")

	// Fast in-memory trailer matrix (< 1 ms): checks all 5 trailer forms without 5x git repos.
	t.Run("trailer matrix", func(t *testing.T) {
		t.Parallel()
		for _, tc := range []struct {
			msg   string
			slice bool
		}{
			{"fix: x\n\nCloses #1220", false},
			{"fix: x\n\nFixes #1220", false},
			{"fix: x\n\nResolves #1220", false},
			{"feat: s1\n\nParent: #1220", true},
			{"feat: s1\n\nPart of: #1220", true},
		} {
			errIf(t, (parentSliceWhy(tc.msg) != "") != tc.slice, "parentSliceWhy(%q)", tc.msg)
			errIf(t, !tc.slice && !closesRe.MatchString(tc.msg), "closesRe(%q)", tc.msg)
		}
	})

	// 1. Merge-mode PR without an owning issue fails closed.
	t.Run("missing owning issue fails", func(t *testing.T) {
		t.Parallel()
		_, e := cloneBudgetRepo(t, seedBase, "chore: tweak note")
		rep := &Report{Merge: true}
		addBudget(context.Background(), e, rep)
		errIf(t, len(rep.Checks) == 0 || rep.Checks[0].Verdict != VFail || !hasRule(rep.Checks[0].Findings, "budget/issue"),
			"expected budget/issue fail: %+v", rep.Checks)
	})

	// 2. End-to-end Closes #N and Parent: #N integration checks (main vs integration branch).
	for _, msg := range []string{"fix: x\n\nCloses #1220", "feat: s1\n\nParent: #1220"} {
		msg := msg
		t.Run("owning issue "+strings.Fields(msg)[2], func(t *testing.T) {
			t.Parallel()
			_, e := cloneBudgetRepo(t, seedBase, msg)
			slice := strings.Contains(msg, "Parent")
			rep := &Report{Merge: true}
			addBudget(context.Background(), e, rep)
			errIf(t, len(rep.Checks) == 0 || slice != (rep.Checks[0].Verdict == VFail) || slice != hasRule(rep.Checks[0].Findings, "budget/parent-slice"),
				"slice=%t: wrong verdict for %q: %+v", slice, msg, rep.Checks)
			e.Base = "origin/task/1220-integration"
			rep = &Report{Merge: true}
			addBudget(context.Background(), e, rep)
			errIf(t, len(rep.Checks) == 0 || rep.Checks[0].Verdict != VPass, "expected PASS on an integration branch for %q: %+v", msg, rep.Checks)
		})
	}

	// 3. Prior code-touching Parent: #1206 slices on main without issue/1206/* in values.tsv fail closed on Closes #1206.
	for _, msg := range []string{"close\n\nParent: #1206\nCloses #1206", "close without parent trailer\n\nCloses #1206"} {
		msg := msg
		t.Run("missing ledger fails closed", func(t *testing.T) {
			t.Parallel()
			_, e := cloneBudgetRepo(t, seedP1206, msg)
			rep := &Report{Merge: true}
			addBudget(context.Background(), e, rep)
			errIf(t, len(rep.Checks) == 0 || rep.Checks[0].Verdict != VFail || !hasRule(rep.Checks[0].Findings, "budget/ledger") ||
				!strings.Contains(rep.Checks[0].Findings[0].Msg, "issue/1206/*"),
				"expected budget/ledger fail for %q: %+v", msg, rep.Checks)
		})
	}

	// 4. Mixing Parent: #200 with closing tracked #1206 or two distinct Parent issues fails closed.
	for _, msg := range []string{"mix\n\nParent: #200\nCloses #1206", "two parents\n\nParent: #200\nPart of: #201"} {
		msg := msg
		t.Run("mixed parent trailers fail", func(t *testing.T) {
			t.Parallel()
			_, e := cloneBudgetRepo(t, seedP1206, msg)
			rep := &Report{Merge: true}
			addBudget(context.Background(), e, rep)
			errIf(t, len(rep.Checks) == 0 || rep.Checks[0].Verdict != VFail || !hasRule(rep.Checks[0].Findings, "budget/issue"),
				"expected budget/issue fail for %q: %+v", msg, rep.Checks)
		})
	}

	// 5. Reopened issue (prior Parent: #1206 already settled by Closes #1206 on main) does not false-fail on a new Fixes #1206.
	t.Run("reopened issue after prior close passes", func(t *testing.T) {
		t.Parallel()
		dir := t.TempDir()
		if err := os.CopyFS(dir, os.DirFS(seedP1206)); err != nil {
			t.Fatal(err)
		}
		write(t, dir, "src/s2.c", "int s2;\n")
		gitFx(t, dir, "add", "-A")
		gitFx(t, dir, "commit", "-q", "-m", "settle 1\n\nCloses #1206")
		gitFx(t, dir, "checkout", "-q", "-b", "work")
		write(t, dir, "docs/hotfix.md", "hotfix\n")
		gitFx(t, dir, "add", "-A")
		gitFx(t, dir, "commit", "-q", "-m", "hotfix\n\nFixes #1206")
		e, _, err := prepare(context.Background(), dir, "main", ModeGate, realClock{})
		if err != nil {
			t.Fatal(err)
		}
		e.Merged = true
		rep := &Report{Merge: true}
		addBudget(context.Background(), e, rep)
		errIf(t, len(rep.Checks) == 0 || rep.Checks[0].Verdict != VPass, "expected PASS on reopened issue: %+v", rep.Checks)
	})
}
