package main

import (
	"context"
	"os/exec"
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
	fatalIf(t, err != nil || len(sites) != 5, "%d sites, %v: the comment is blanked and src/gen is skipped", len(sites), err)
	fs := judgeStack(sites, "")
	if len(fs) != 4 { // 0x2000, eax, -5000, the quoted operand (a string is not a constant)
		t.Fatalf("%+v", fs)
	}
	if fs[0].File != "src/asm/a.asm" || fs[0].Line != 2 || !strings.Contains(fs[0].Msg, "in f1: stack reservation of 8192 bytes") || !strings.Contains(fs[0].Fix, "src/asm/a.asm:f1") {
		t.Errorf("%+v", fs[0])
	}
	// the baseline allows by path:function; a line without a reason is a finding of its own
	fs = judgeStack(sites, "# c\nsrc/asm/a.asm:f1 big table\nsrc/asm/a.asm:g ok\nsrc/asm/a.asm:h ok\nnoreason:x\n")
	fatalIf(t, len(fs) != 1 || fs[0].File != stackBaseline || fs[0].Line != 5, "%+v", fs)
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
	fatalIf(t, len(got) != 2 || got["src/a.c"] != 3 || got["src/b.asm"] != 2, "%v", got)
	list, bad := parseMeterList("# h\nsrc/a.c\tc\t3\nsrc/gone.c\tclock\t1\nsrc/b.asm\tasm-only\t1\nweird\tline\nsrc/x.c\tnope\t1\n")
	fatalIf(t, len(list) != 3 || len(bad) != 2 || bad[0].Line != 5, "%v %+v", list, bad)
	fs := judgeMeter(got, list, bad)
	want := "tools/h7/data/meter_exceptions.tsv tools/h7/data/meter_exceptions.tsv src/b.asm tools/h7/data/meter_exceptions.tsv"
	fatalIf(t, fileNames(fs) != want || !strings.Contains(fs[2].Msg, "GREW") || !strings.Contains(fs[3].Msg, "STALE src/gone.c"), "%+v", fs)
	fs = judgeMeter(map[string]int{"src/new.c": 1}, nil, nil)
	fatalIf(t, len(fs) != 1 || !strings.Contains(fs[0].Msg, "NEW") || fs[0].Fix == "", "%+v", fs)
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
	errIf(t, reUnescape("a\\nb\\\\c\\q") != "a\nb\\c\\q" || reEscape("a\nb\t") != "a\\nb\\t", "escapes")
}

func TestOwners(t *testing.T) {
	t.Parallel()
	mods := `{"gpu": ["src/gpu_*.c", "src/asm/3*.asm"], "gov": ["src/gov.c", "src/asm/*.asm"], "dev": ["src/dev/*"]}`
	fs := judgeOwners([]string{"src/gpu_a.c", "src/gov.c", "src/orphan.c", "src/asm/30_x.asm", "src/dev/deep/x.c"}, mods, "gpu = [\"a\"]\ngov = [\n  \"b\", # c\n]\n")
	fatalIf(t, fileNames(fs) != "src/orphan.c src/asm/30_x.asm" || !strings.Contains(fs[1].Msg, "2 module owners (gpu, gov)"), "%+v", fs)
	if fs := judgeOwners(nil, mods, "ghost = []\n"); len(fs) != 1 || !strings.Contains(fs[0].Msg, "module ghost") {
		t.Fatalf("%+v", fs)
	}
	if fs := judgeOwners(nil, `{"a": 5}`, ""); len(fs) != 1 || fs[0].File != mapModulesJSON {
		t.Fatalf("%+v", fs)
	}
	if fs := judgeOwners(nil, `{"a": []}`, "junk\n"); len(fs) != 1 || fs[0].File != mapEntriesTOML {
		t.Fatalf("%+v", fs)
	}
	for _, c := range []struct {
		n, p string
		w    bool
	}{{"src/a/b.c", "src/*.c", true}, {"src/a.c", "src/?.c", true}, {"src/ab.c", "src/[a-b]b.c", true}, {"src/ab.c", "src/[!a]b.c", false}, {"x", "src/*", false}, {"src/a", "src/[z-a]", false}} {
		errIf(t, fnmatch(c.n, c.p) != c.w, "fnmatch(%q, %q) != %v", c.n, c.p, c.w)
	}
}

// Backbone doc sync (#862/#477): a backbone header or contract metadata change needs backbone.md or the owning module doc in the same change.
func TestBackboneSync(t *testing.T) {
	t.Parallel()
	mods := `{"memory": ["src/kio.h"], "frame": ["src/fctx.h"], "recovery": ["src/dev/crash_rec.h"], "hal": ["src/hal/*"], "gpu": ["src/seam.h"]}`
	ch := func(paths ...string) []Change {
		var cs []Change
		for _, p := range paths {
			cs = append(cs, Change{Status: 'M', Path: p})
		}
		return cs
	}
	fs := judgeBackbone(ch("src/kio.h"), mods)
	fatalIf(t, len(fs) != 1 || fs[0].File != "src/kio.h" || !strings.Contains(fs[0].Fix, "docs/modules/backbone.md") || !strings.Contains(fs[0].Fix, "No-Contract-Change"), "%+v", fs)
	for _, paths := range [][]string{
		{"src/kio.h", "docs/modules/backbone.md"},               // backbone doc syncs any backbone header
		{"src/fctx.h", "docs/modules/frame.md"},                 // owning module doc syncs its header
		{"src/seam.h"},                                          // non-backbone header
		{"src/gov.c"},                                           // not a header
		{"docs/modules/entries.toml", "docs/modules/memory.md"}, // a backbone module doc syncs metadata
		{"docs/modules/knobs.tsv", "docs/modules/backbone.md"},
		{}, // full-tree mode: no changes, no findings
	} {
		errIf(t, len(judgeBackbone(ch(paths...), mods)) != 0, "%v must pass", paths)
	}
	for _, paths := range [][]string{
		{"src/kio.h", "docs/modules/frame.md"}, // another module's doc does not sync memory
		{"src/dev/crash_rec.h"},                // recovery header under src/dev/
		{"src/hal/x.h"},                        // hal header under src/hal/
		{"docs/modules/modules.json"},          // contract metadata without a doc
		{"docs/modules/knobs.tsv"},
	} {
		errIf(t, len(judgeBackbone(ch(paths...), mods)) != 1, "%v must fail", paths)
	}
	errIf(t, judgeBackbone(ch("src/kio.h"), `{"a": 5}`) != nil, "unreadable modules.json is judgeOwners' finding, not a backbone one")
}

// Each static check is selected by the paths of its rule.
func TestStaticSelection(t *testing.T) {
	t.Parallel()
	want := map[string][]string{
		"stack":  {"src/asm/a.asm", "src/dev/x.inc", "tests/stack_baseline.txt"},
		"meter":  {"src/a.c", "src/stock/b.h", "tools/h7/data/meter_exceptions.tsv", "src/asm/x.asm"},
		"relint": {"re/names.tsv", "src/stock/stock.h"},
		"owners": {"src/a.c", "docs/modules/modules.json", "docs/modules/entries.toml", "docs/modules/knobs.tsv"},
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
			errIf(t, !ran, "%s does not run for %s", id, p)
		}
	}
	for _, p := range []string{"docs/a.md", "tools/h7/main.go"} {
		for _, d := range Select(checks, []Change{{Status: 'M', Path: p}}, nil, false) {
			errIf(t, d.Run && (d.Check.ID == "stack" || d.Check.ID == "relint" || d.Check.ID == "meter" || d.Check.ID == "owners"), "%s must not run for %s", d.Check.ID, p)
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

// One fixture repository: the checks through git, in check mode (working tree) and gate mode (committed HEAD).
func TestStaticChecksThroughGit(t *testing.T) {
	t.Parallel()
	if _, err := exec.LookPath("git"); err != nil {
		t.Skip("git not installed")
	}
	dir := t.TempDir()
	gitFx(t, dir, "init", "-q", "-b", "main")
	write(t, dir, "src/asm/a.asm", "f:\n    ret\n")
	write(t, dir, "docs/modules/modules.json", `{"m": ["src/asm/*"]}`)
	write(t, dir, "docs/modules/entries.toml", "m = []\n")
	write(t, dir, "README.md", "fixture\n")
	gitFx(t, dir, "add", "-A")
	gitFx(t, dir, "commit", "-q", "-m", "base")
	gitFx(t, dir, "checkout", "-q", "-b", "work")
	write(t, dir, "src/asm/a.asm", "f:\n    sub esp, 0x4000\n    ret\n")
	write(t, dir, "src/asm/new.asm", "g:\n    ret\n")
	write(t, dir, "src/owned_not.c", "int x;\n")
	ctx := context.Background()
	run := func(mode Mode) map[string][]Finding {
		e, rep, err := prepare(ctx, dir, "main", mode, realClock{})
		fatalIf(t, err != nil || rep != nil, "%v %+v", err, rep)
		// through the runner: the checks share one tree listing while each has its own context (a cancelled
		// context of a finished check must not break the others)
		out := map[string][]Finding{}
		for _, r := range runChecks(ctx, e, Select(checks, nil, []string{"stack", "owners", "meter"}, false)) {
			fatalIf(t, r.Verdict == VTool, "%s: %s %s", r.ID, r.Verdict, r.ToolError)
			out[r.ID] = r.Findings
		}
		return out
	}
	got := run(ModeCheck)
	if len(got["stack"]) != 1 || got["stack"][0].Line != 2 {
		t.Errorf("stack: %+v", got["stack"])
	}
	if fileNames(got["owners"]) != "src/owned_not.c" {
		t.Errorf("owners: %+v", got["owners"])
	}
	if len(got["meter"]) != 0 {
		t.Errorf("meter: %+v", got["meter"])
	}
	// gate mode judges the commit: after committing it finds the same
	gitFx(t, dir, "add", "-A")
	gitFx(t, dir, "commit", "-q", "-m", "work")
	g := run(ModeGate)
	errIf(t, len(g["stack"]) != 1 || len(g["owners"]) != len(got["owners"]), "gate mode differs from check mode: %+v", g)
}

func TestStackIsCaseInsensitive(t *testing.T) {
	t.Parallel()
	tr := newMemTree(map[string]string{"src/asm/u.asm": "F:\n    SUB ESP, 0x3000\n    Lea Esp, [ESP-0x2000]\n    ADD esp, -0x2000\n"})
	sites, err := stackSites(context.Background(), tr, []string{"src/asm/u.asm"})
	fatalIf(t, err != nil || len(sites) != 3, "%d sites, %v", len(sites), err)
	if fs := judgeStack(sites, ""); len(fs) != 3 {
		t.Fatalf("upper-case instructions are judged too: %+v", fs)
	}
}
