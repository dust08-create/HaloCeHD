package main

import (
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

// Tests of the static checks (#742 S5). The rule tests run on in-memory trees; one fixture repository checks the
// path through git (tree listing, merge-base copy, gate mode reading HEAD).

func fileNames(fs []Finding) string {
	var s []string
	for _, f := range fs {
		s = append(s, f.File)
	}
	return strings.Join(s, " ")
}

func TestStackLiteral(t *testing.T) {
	t.Parallel()
	ok := map[string]int64{
		"0x2000": 8192, "dword 5000": 5000, "1000h": 4096, "(0x10 << 8) + 1": 4097, "100 & 0xff | 3": 103,
		"2*2048+1": 4097, "0b101": 5, "-4": -4, "5000 - 1000": 4000, "word 0x10": 16, "1 << 32": 1 << 32,
		"0x7fffffffffffffff": 1<<63 - 1,
	}
	for in, want := range ok {
		if got, o := stackLiteral(in); !o || got != want {
			t.Errorf("%q = %d,%v want %d", in, got, o, want)
		}
	}
	for _, in := range []string{"", "eax", "08", "1e3", "3 ** 2", "5 < 6", "(4", "1 << 40", "1 << 33", "[ebp+8]", "~4", "0x1_000",
		"10000000000000*10000000", "1 << -1", "4)", "0x", "12ab"} {
		if got, o := stackLiteral(in); o {
			t.Errorf("%q must not be a constant, got %d", in, got)
		}
	}
	if n, o := stackReservation("add", "-8192"); !o || n != 8192 {
		t.Error("add esp, -X reserves X")
	}
	if n, o := stackReservation("add", "64"); !o || n != 0 {
		t.Error("a positive add releases")
	}
	if n, o := stackReservation("sub", "-4"); !o || n != 0 {
		t.Error("sub esp, -X reserves nothing")
	}
}

func TestStackJudge(t *testing.T) {
	t.Parallel()
	asm := "f1:\n sub esp, 0x2000 ; sub esp, 0x9000\n lea esp, [esp-8]\n sub esp, eax\ng: add esp, -5000\nh: sub esp, 'sub esp, 9999'\n"
	tr := newMemTree(map[string]string{"src/asm/a.asm": asm, "src/gen/x.asm": "sub esp, 0x9999\n"})
	sites, err := stackSites(context.Background(), tr, tr.Under("src", ".asm", ".inc"))
	if err != nil || len(sites) != 5 {
		t.Fatalf("%d sites, %v: the comment is blanked and src/gen is skipped", len(sites), err)
	}
	fs := judgeStack(sites, "")
	if len(fs) != 4 { // 0x2000, eax, -5000, the quoted operand (a string is not a constant)
		t.Fatalf("%+v", fs)
	}
	if fs[0].File != "src/asm/a.asm" || fs[0].Line != 2 || !strings.Contains(fs[0].Msg, "in f1: stack reservation of 8192 bytes") || !strings.Contains(fs[0].Fix, "src/asm/a.asm:f1") {
		t.Errorf("%+v", fs[0])
	}
	// the baseline allows by path:function; a line without a reason is a finding of its own
	fs = judgeStack(sites, "# c\nsrc/asm/a.asm:f1 big table\nsrc/asm/a.asm:g ok\nsrc/asm/a.asm:h ok\nnoreason:x\n")
	if len(fs) != 1 || fs[0].File != stackBaseline || fs[0].Line != 5 {
		t.Fatalf("%+v", fs)
	}
}

func TestMeter(t *testing.T) {
	t.Parallel()
	files := map[string]string{
		"src/a.c":     "x = rdtsc(); /* rdtsc\n wrmsr */ y = __rdtsc(); // rdpmc\nxrdtsc rdtsc_ rdtsc\n",
		"src/b.asm":   "  rdtsc ; rdtsc\n  RDTSC\n",
		"src/pf.h":    "rdtsc rdtsc\n",
		"src/clean.c": "int x;\n",
	}
	got := meterSites(files)
	if len(got) != 2 || got["src/a.c"] != 3 || got["src/b.asm"] != 2 {
		t.Fatalf("%v", got)
	}
	list, bad := parseMeterList("# h\nsrc/a.c\tc\t3\nsrc/gone.c\tclock\t1\nsrc/b.asm\tasm-only\t1\nweird\tline\nsrc/x.c\tnope\t1\n")
	if len(list) != 3 || len(bad) != 2 || bad[0].Line != 5 {
		t.Fatalf("%v %+v", list, bad)
	}
	fs := judgeMeter(got, list, bad)
	want := "tools/h7/data/meter_exceptions.tsv tools/h7/data/meter_exceptions.tsv src/b.asm tools/h7/data/meter_exceptions.tsv"
	if fileNames(fs) != want || !strings.Contains(fs[2].Msg, "GREW") || !strings.Contains(fs[3].Msg, "STALE src/gone.c") {
		t.Fatalf("%+v", fs)
	}
	fs = judgeMeter(map[string]int{"src/new.c": 1}, nil, nil)
	if len(fs) != 1 || !strings.Contains(fs[0].Msg, "NEW") || fs[0].Fix == "" {
		t.Fatalf("%+v", fs)
	}
}

func TestAsm(t *testing.T) {
	t.Parallel()
	src := "; comment\n\nfoo:\n    mov eax, 1\n.local:\n    ret\nbar: nop\n  baz:\n"
	n, labels := asmScan(src)
	if n != 6 || strings.Join(labels, ",") != "foo,bar,baz" {
		t.Fatalf("%d %v", n, labels)
	}
	cur := asmCounts(map[string]string{"src/asm/a.asm": src})
	base := "# h\nlines src/asm/a.asm\t6\nlabel foo\t1\nlabel bar\t1\nlabel baz\t1\n"
	if fs := judgeAsm(cur, base, &base); len(fs) != 0 {
		t.Fatalf("clean: %+v", fs)
	}
	grown := asmCounts(map[string]string{"src/asm/a.asm": src + "qux:\n nop\n"})
	fs := judgeAsm(grown, base, &base)
	if len(fs) != 2 {
		t.Fatalf("grown: %+v", fs)
	}
	if !strings.Contains(fs[0].Msg+fs[1].Msg, "new key label qux") {
		t.Errorf("grown: no new-label finding: %+v", fs)
	}
	shrunk := asmCounts(map[string]string{"src/asm/a.asm": "foo:\n    ret\n"})
	fs = judgeAsm(shrunk, base, &base)
	if len(fs) != 3 { // lines down, bar and baz stale
		t.Fatalf("shrunk: %+v", fs)
	}
	// a baseline raised above the merge base fails; a lowered one passes against it
	raised := strings.Replace(base, "\t6\n", "\t7\n", 1)
	seven := asmCounts(map[string]string{"src/asm/a.asm": src + " nop\n"})
	if fs := judgeAsm(seven, raised, &base); len(fs) != 1 || !strings.Contains(fs[0].Msg, "the merge base has 6") {
		t.Fatalf("raised: %+v", fs)
	}
	if fs := judgeAsm(seven, raised, nil); len(fs) != 0 {
		t.Fatalf("a baseline new in this change has no merge-base copy: %+v", fs)
	}
	for _, bad := range []string{"no tab\n", "a\t0\n", "a\t1\na\t2\n", "a\tx\n"} {
		if fs := judgeAsm(cur, bad, nil); len(fs) != 1 {
			t.Errorf("%q must be one finding: %+v", bad, fs)
		}
	}
}

func TestRelint(t *testing.T) {
	t.Parallel()
	const hdr = "addr\tname\tsignature\tcomment\ttrust\tevidence\tkind\n"
	row := func(k int, v string) string {
		f := []string{"0x00185100", "canonical_draw", "", "alias: old\\nkeep", "reviewed", "evidence", "func"}
		f[k] = v
		return strings.Join(f, "\t") + "\n"
	}
	stock := "#define STK_DRAW 0x185100u /* named */\n#define STK_OFFSET 0x040Cu\n"
	if m := relintJudge(hdr+row(0, "0x00185100"), stock); m != "" {
		t.Fatalf("valid ledger: %s", m)
	}
	cases := []struct{ rows, want string }{
		{row(0, "0x00185100") + row(1, "other"), "duplicate address"},
		{row(0, "0x00185100") + strings.Replace(row(0, "0x00185200"), "canonical", "canonical", 1), "used at two addresses"},
		{row(4, "trusted"), "invalid trust"},
		{row(5, "   "), "empty evidence"},
		{row(0, "0x185100"), "8 hex digits"},
		{row(0, "0x0018510g"), "8 hex digits"},
		{row(6, "code"), "kind"},
		{row(1, "q_guess"), "q_ names must remain provisional"},
		{strings.TrimSuffix(row(6, ""), "\t\n") + "\n", "missing provenance fields"},
		{"", "STK_DRAW=0x00185100 (line 1)"},
	}
	for i, c := range cases {
		if m := relintJudge(hdr+c.rows, stock); !strings.Contains(m, c.want) {
			t.Errorf("case %d: %q does not contain %q", i, m, c.want)
		}
	}
	if reUnescape("a\\nb\\\\c\\q") != "a\nb\\c\\q" || reEscape("a\nb\t") != "a\\nb\\t" {
		t.Error("escapes")
	}
}

func TestRefReferences(t *testing.T) {
	t.Parallel()
	text := "See docs/a.md:12 and [x](b/c.md#frag) and https://x.org/q/r.md and /abs/dir/f.c, `foo.c` and bar.md.\n" +
		"#include \"inc/h.h\"\nglob src/*.c, tmpl <x>/y.md\n"
	var got []string
	for _, c := range refReferences(text, ".md") {
		got = append(got, c.Target)
	}
	if strings.Join(got, " ") != "docs/a.md b/c.md bar.md foo.c inc/h.h" && strings.Join(got, " ") != "docs/a.md b/c.md foo.c bar.md inc/h.h" {
		t.Fatalf("%v", got)
	}
	if refUnquote("ga%74e%2Fx%+1%") != "gate/x%+1%" {
		t.Error("unquote")
	}
	// python: file names count only in comments and strings; f-string text is not a string token
	py := "import os\n# note.md here\ns = 'see str.md'\nf = f'{x} fstr.md'\ncode = bare.md\n"
	var pys []string
	for _, c := range refReferences(py, ".py") {
		pys = append(pys, c.Target)
	}
	if strings.Join(pys, " ") != "note.md str.md" {
		t.Fatalf("%v", pys)
	}
	if fx := pyFixturePaths("t.put('tools/z/out.txt')\n(root / 'tests/w.json').write_text(x)\nREFCHECK_FIXTURES = {'a/b.md', 'c/d.md'}\nz.write('a\\nb')\n"); !fx["tools/z/out.txt"] || !fx["tests/w.json"] || !fx["a/b.md"] || !fx["c/d.md"] || fx["a\\nb"] {
		t.Fatalf("%v", fx)
	}
}

func TestRefDangling(t *testing.T) {
	t.Parallel()
	tr := newMemTree(map[string]string{
		"README.md":         "docs/there.md ok, docs/missing.md bad, [l](docs/there.md), [m](nope/x.md)\n",
		"docs/there.md":     "../src/a.c ok, a.c ok by name, ../src/gone.c bad, builds/x.map generated, SRCDIR/x.c template\n",
		"src/a.c":           "#include \"a.h\"\n#include \"fr_imports.h\"\n",
		"src/a.h":           "",
		"tests/t.py":        "x.put('tools/made.txt')\n# tools/made.txt tools/real.md\n",
		"tools/real.md":     "",
		"docs/codemap/m.md": "docs/nowhere.md\n",
	})
	got, err := refDangling(context.Background(), tr, []string{"README.md", "docs/there.md", "src/a.c", "tests/t.py"}, nil)
	if err != nil {
		t.Fatal(err)
	}
	var s []string
	for _, d := range got {
		s = append(s, d.File+":"+d.Target)
	}
	want := "README.md:docs/missing.md README.md:nope/x.md docs/there.md:../src/gone.c"
	if strings.Join(s, " ") != want {
		t.Fatalf("%v", s)
	}
	for p, want := range map[string]bool{"README.md": true, "docs/x.md": true, "docs/codemap/m.md": false, "src/gen/x.c": false, "src/a.c": true, "tools/a.py": true, "tools/a.bin": false, "base/x.md": false, "x.c": false} {
		if isAuthored(p) != want {
			t.Errorf("isAuthored(%s) != %v", p, want)
		}
	}
}

func TestOwners(t *testing.T) {
	t.Parallel()
	mods := `{"gpu": ["src/gpu_*.c", "src/asm/3*.asm"], "gov": ["src/gov.c", "src/asm/*.asm"], "dev": ["src/dev/*"]}`
	fs := judgeOwners([]string{"src/gpu_a.c", "src/gov.c", "src/orphan.c", "src/asm/30_x.asm", "src/dev/deep/x.c"}, mods, "gpu = [\"a\"]\ngov = [\n  \"b\", # c\n]\n")
	if fileNames(fs) != "src/orphan.c src/asm/30_x.asm" || !strings.Contains(fs[1].Msg, "2 module owners (gpu, gov)") {
		t.Fatalf("%+v", fs)
	}
	if fs := judgeOwners(nil, mods, "ghost = []\n"); len(fs) != 1 || !strings.Contains(fs[0].Msg, "module ghost") {
		t.Fatalf("%+v", fs)
	}
	if fs := judgeOwners(nil, `{"a": 5}`, ""); len(fs) != 1 || fs[0].File != ownersModules {
		t.Fatalf("%+v", fs)
	}
	if fs := judgeOwners(nil, `{"a": []}`, "junk\n"); len(fs) != 1 || fs[0].File != ownersEntries {
		t.Fatalf("%+v", fs)
	}
	for _, c := range []struct {
		n, p string
		w    bool
	}{{"src/a/b.c", "src/*.c", true}, {"src/a.c", "src/?.c", true}, {"src/ab.c", "src/[a-b]b.c", true}, {"src/ab.c", "src/[!a]b.c", false}, {"x", "src/*", false}} {
		if fnmatch(c.n, c.p) != c.w {
			t.Errorf("fnmatch(%q, %q) != %v", c.n, c.p, c.w)
		}
	}
}

// Each static check is selected by the paths of its rule.
func TestStaticSelection(t *testing.T) {
	t.Parallel()
	want := map[string][]string{
		"stack":    {"src/asm/a.asm", "src/dev/x.inc", "tests/stack_baseline.txt"},
		"meter":    {"src/a.c", "src/stock/b.h", "tools/h7/data/meter_exceptions.tsv", "src/asm/x.asm"},
		"asm":      {"src/asm/a.asm", "tests/integ_asm_baseline.txt"},
		"relint":   {"re/names.tsv", "src/stock/stock.h"},
		"refcheck": {"README.md", "docs/a/b.md", "src/a.c", "tools/x.go", "tests/a.txt"},
		"owners":   {"src/a.c", "docs/modules/modules.json", "docs/modules/entries.toml"},
	}
	for id, paths := range want {
		for _, p := range paths {
			ds := Select(checks, []Change{{Status: 'M', Path: p}}, nil, false)
			ran := false
			for _, d := range ds {
				if d.Check.ID == id {
					ran = d.Run
				}
			}
			if !ran {
				t.Errorf("%s does not run for %s", id, p)
			}
		}
	}
	for _, p := range []string{"docs/a.md", "tools/h7/main.go"} {
		for _, d := range Select(checks, []Change{{Status: 'M', Path: p}}, nil, false) {
			if d.Run && (d.Check.ID == "stack" || d.Check.ID == "asm" || d.Check.ID == "relint" || d.Check.ID == "meter" || d.Check.ID == "owners") {
				t.Errorf("%s must not run for %s", d.Check.ID, p)
			}
		}
	}
}

func gitFx(t *testing.T, dir string, args ...string) {
	t.Helper()
	cmd := exec.Command("git", append([]string{"-C", dir, "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"}, args...)...)
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("git %v: %v %s", args, err, out)
	}
}

func putFx(t *testing.T, dir, rel, body string) {
	t.Helper()
	p := filepath.Join(dir, filepath.FromSlash(rel))
	if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(p, []byte(body), 0o644); err != nil {
		t.Fatal(err)
	}
}

// One fixture repository: the checks through git, in check mode (working tree) and gate mode (committed HEAD).
func TestStaticChecksThroughGit(t *testing.T) {
	t.Parallel()
	if _, err := exec.LookPath("git"); err != nil {
		t.Skip("git not installed")
	}
	dir := t.TempDir()
	gitFx(t, dir, "init", "-q", "-b", "main")
	putFx(t, dir, "src/asm/a.asm", "f:\n    ret\n")
	putFx(t, dir, "tests/integ_asm_baseline.txt", "# h\nlines src/asm/a.asm\t2\nlabel f\t1\n")
	putFx(t, dir, "docs/modules/modules.json", `{"m": ["src/asm/*"]}`)
	putFx(t, dir, "docs/modules/entries.toml", "m = []\n")
	putFx(t, dir, "README.md", "old docs/gone.md stays dangling\nline two\n")
	gitFx(t, dir, "add", "-A")
	gitFx(t, dir, "commit", "-q", "-m", "base")
	gitFx(t, dir, "checkout", "-q", "-b", "work")
	putFx(t, dir, "src/asm/a.asm", "f:\n    sub esp, 0x4000\n    ret\n")
	putFx(t, dir, "src/asm/new.asm", "g:\n    ret\n")
	putFx(t, dir, "tests/integ_asm_baseline.txt", "# h\nlines src/asm/a.asm\t9\nlabel f\t1\n")
	putFx(t, dir, "src/owned_not.c", "int x;\n")
	putFx(t, dir, "README.md", "old docs/gone.md stays dangling\nline two\nnew docs/fresh_gone.md added\n")
	ctx := context.Background()
	run := func(mode Mode) map[string][]Finding {
		e, rep, err := prepare(ctx, dir, "main", mode, realClock{})
		if err != nil || rep != nil {
			t.Fatalf("%v %+v", err, rep)
		}
		// through the runner: the checks share one tree listing while each has its own context (a cancelled
		// context of a finished check must not break the others)
		out := map[string][]Finding{}
		for _, r := range runChecks(ctx, e, roomy(Select(checks, nil, []string{"stack", "asm", "owners", "meter", "refcheck"}, false))) {
			if r.Verdict == VTool || r.Verdict == VBudget {
				t.Fatalf("%s: %s %s", r.ID, r.Verdict, r.ToolError)
			}
			out[r.ID] = r.Findings
		}
		return out
	}
	got := run(ModeCheck)
	if len(got["stack"]) != 1 || got["stack"][0].Line != 2 {
		t.Errorf("stack: %+v", got["stack"])
	}
	var asm []string
	for _, f := range got["asm"] {
		asm = append(asm, f.Msg)
	}
	j := strings.Join(asm, "|")
	if !strings.Contains(j, "src/asm/a.asm is down to 3, baseline 9") {
		t.Errorf("asm: no down-to finding: %v", asm)
	}
	if !strings.Contains(j, "the merge base has 2") {
		t.Errorf("asm: no merge-base finding: %v", asm)
	}
	if !strings.Contains(j, "new key label g") {
		t.Errorf("asm: no new-label finding: %v", asm)
	}
	if fileNames(got["owners"]) != "src/owned_not.c" {
		t.Errorf("owners: %+v", got["owners"])
	}
	if len(got["refcheck"]) != 1 || got["refcheck"][0].Line != 3 || !strings.Contains(got["refcheck"][0].Msg, "fresh_gone") {
		t.Errorf("refcheck judges only the added line, not the old dangling one: %+v", got["refcheck"])
	}
	if len(got["meter"]) != 0 {
		t.Errorf("meter: %+v", got["meter"])
	}
	// gate mode judges the commit: after committing it finds the same
	gitFx(t, dir, "add", "-A")
	gitFx(t, dir, "commit", "-q", "-m", "work")
	g := run(ModeGate)
	if len(g["stack"]) != 1 || len(g["asm"]) != len(got["asm"]) || len(g["owners"]) != len(got["owners"]) || len(g["refcheck"]) != 1 {
		t.Errorf("gate mode differs from check mode: %+v", g)
	}
}

func TestRefcheckOnlyAddedLines(t *testing.T) {
	t.Parallel()
	diff := "diff --git a/a.md b/a.md\n--- a/a.md\n+++ b/a.md\n@@ -1,0 +2,2 @@\n+x\n+y\n@@ -9 +11 @@\n-o\n+n\n--- a/gone.md\n+++ /dev/null\n@@ -1 +0,0 @@\n-z\n"
	got := parseAddedLines(diff)
	if len(got) != 1 || len(got["a.md"]) != 3 || !got["a.md"][2] || !got["a.md"][3] || !got["a.md"][11] || got["a.md"][1] {
		t.Fatalf("%v", got)
	}
	tr := newMemTree(map[string]string{"a.md": "docs/old1.md\ndocs/new2.md\ndocs/old3.md\n"})
	all, _ := refDangling(context.Background(), tr, []string{"a.md"}, nil)
	one, _ := refDangling(context.Background(), tr, []string{"a.md"}, map[string]map[int]bool{"a.md": {2: true}})
	if len(all) != 3 || len(one) != 1 || one[0].Target != "docs/new2.md" {
		t.Fatalf("%v %v", all, one)
	}
}

func TestStackIsCaseInsensitive(t *testing.T) {
	t.Parallel()
	tr := newMemTree(map[string]string{"src/asm/u.asm": "F:\n    SUB ESP, 0x3000\n    Lea Esp, [ESP-0x2000]\n    ADD esp, -0x2000\n"})
	sites, err := stackSites(context.Background(), tr, []string{"src/asm/u.asm"})
	if err != nil || len(sites) != 3 {
		t.Fatalf("%d sites, %v", len(sites), err)
	}
	if fs := judgeStack(sites, ""); len(fs) != 3 {
		t.Fatalf("upper-case instructions are judged too: %+v", fs)
	}
}

func TestParseAddedLinesIgnoresContentThatLooksLikeHeaders(t *testing.T) {
	t.Parallel()
	// the added line `++ x` shows in the diff as `+++ x`; the second hunk must still belong to a.md
	diff := "diff --git a/a.md b/a.md\n--- a/a.md\n+++ b/a.md\n@@ -1,0 +2,2 @@\n+++ x\n+--- y\n@@ -9,2 +12,0 @@\n-@@ -1 +1 @@\n--- z\n@@ -20 +21 @@\n-o\n+docs/n.md\n\\ No newline at end of file\n" +
		"diff --git a/b.md b/b.md\n--- a/b.md\n+++ b/b.md\n@@ -3 +3 @@\n-q\n+r\n"
	got := parseAddedLines(diff)
	for _, l := range []int{2, 3, 21} {
		if !got["a.md"][l] {
			t.Errorf("a.md line %d missing: %v", l, got)
		}
	}
	if len(got["a.md"]) != 3 || len(got["b.md"]) != 1 || !got["b.md"][3] || len(got) != 2 {
		t.Fatalf("%v", got)
	}
}
