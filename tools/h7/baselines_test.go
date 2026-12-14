package main

import (
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"testing"
	"time"
)

// Every baseline path the code names is in data/baselines.txt, and every row of the list is well formed. A new
// constant such as "tests/integ_new_baseline.txt" without a row fails here.
func TestEveryBaselinePathConstantIsListed(t *testing.T) {
	t.Parallel()
	list, err := os.ReadFile("data/baselines.txt")
	if err != nil {
		t.Fatal(err)
	}
	rows, err := parseBaselines(string(list))
	if err != nil {
		t.Fatal(err)
	}
	re := regexp.MustCompile(`"(tests/[A-Za-z0-9_./-]*(?:baseline|allow)[A-Za-z0-9_.-]*\.txt)"`)
	files, _ := filepath.Glob("*.go")
	found := 0
	for _, f := range files {
		if strings.HasSuffix(f, "_test.go") {
			continue
		}
		src, err := os.ReadFile(f)
		if err != nil {
			t.Fatal(err)
		}
		for _, m := range re.FindAllStringSubmatch(string(src), -1) {
			found++
			if _, ok := rows[m[1]]; !ok {
				t.Errorf("%s names the baseline %s, which is not in data/baselines.txt", f, m[1])
			}
		}
	}
	if found < 8 {
		t.Errorf("the scan found only %d baseline constants; the pattern is stale", found)
	}
	for p, r := range rows {
		body, err := os.ReadFile(filepath.Join("..", "..", filepath.FromSlash(p)))
		if err != nil {
			continue // a baseline that does not exist yet (alloc, S10) is allowed to be listed early
		}
		if n := baselineRows(string(body)); n > r.Max {
			t.Errorf("%s has %d rows, above its max %d: a baseline only shrinks", p, n, r.Max)
		}
	}
}

func TestJudgeNewBaseline(t *testing.T) {
	t.Parallel()
	list := "tests/a_baseline.txt\t2\tPM 12-11 test\n"
	two := "# c\nk1\tw\nk2\tw\n"
	three := two + "k3\tw\n"
	if f := judgeNewBaseline("own", "tests/a_baseline.txt", two, list, true); len(f) != 0 {
		t.Errorf("a listed baseline within its max failed: %+v", f)
	}
	if f := judgeNewBaseline("own", "tests/a_baseline.txt", three, list, true); len(f) != 1 || !strings.Contains(f[0].Msg, "at most 2") {
		t.Errorf("over its max: %+v", f)
	}
	if f := judgeNewBaseline("own", "tests/b_baseline.txt", two, list, true); len(f) != 1 || !strings.Contains(f[0].Msg, "not in tools/h7/data/baselines.txt") {
		t.Errorf("unlisted: %+v", f)
	}
	if f := judgeNewBaseline("own", "tests/a_baseline.txt", two, "", false); len(f) != 1 {
		t.Errorf("no list at all: %+v", f)
	}
	if f := judgeNewBaseline("own", "tests/a_baseline.txt", two, "garbage\n", true); len(f) != 1 {
		t.Errorf("bad list: %+v", f)
	}
}

func TestParseBaselinesRefusesBadRows(t *testing.T) {
	t.Parallel()
	for _, bad := range []string{"tests/a.txt\tx\tline\n", "tests/a.txt\t3\n", "tests/a.txt\t3\t\n", "tests/a.txt\t1\tl\ntests/a.txt\t1\tl\n"} {
		if _, err := parseBaselines(bad); err == nil {
			t.Errorf("%q parsed", bad)
		}
	}
}

// The loophole through git: a baseline file the merge base does not have is a finding unless the merge base's list
// allows it, and a list row added in the same change does not count.
func TestNewBaselineThroughGit(t *testing.T) {
	t.Parallel()
	if _, err := exec.LookPath("git"); err != nil {
		t.Skip("git not installed")
	}
	const asmBase = "tests/integ_asm_baseline.txt"
	row := asmBase + "\t3\tPM test row\n"
	cases := []struct {
		name, baseList, headList, baseline, want string
	}{
		{"listed in the same change only", "x\t1\tother\n" + "", row, "# h\nlines src/asm/a.asm\t2\nlabel f\t1\n", "is a new baseline and is not in tools/h7/data/baselines.txt"},
		{"listed at the merge base, over its max", row, row, "# h\nlines src/asm/a.asm\t2\nlabel f\t1\nlabel g\t1\nlabel h\t1\n", "allows at most 3"},
		{"listed at the merge base, within its max", row, row, "# h\nlines src/asm/a.asm\t2\nlabel f\t1\n", ""},
	}
	for _, c := range cases {
		if !fullE2E && !strings.HasPrefix(c.name, "listed in the same") {
			continue
		}
		t.Run(c.name, func(t *testing.T) {
			dir := t.TempDir()
			gitFx(t, dir, "init", "-q", "-b", "main")
			putFx(t, dir, "src/asm/a.asm", "f:\n    ret\n")
			if c.baseList != "" {
				putFx(t, dir, baselinesFile, c.baseList)
			}
			gitFx(t, dir, "add", "-A")
			gitFx(t, dir, "commit", "-q", "-m", "base")
			gitFx(t, dir, "checkout", "-q", "-b", "work")
			putFx(t, dir, asmBase, c.baseline)
			if c.headList != "" {
				putFx(t, dir, baselinesFile, c.headList)
			}
			gitFx(t, dir, "add", "-A")
			gitFx(t, dir, "commit", "-q", "-m", "work")
			ctx := context.Background()
			e, rep, err := prepare(ctx, dir, "main", ModeGate, realClock{})
			if err != nil || rep != nil {
				t.Fatalf("%v %+v", err, rep)
			}
			var msgs []string
			for _, r := range runChecks(ctx, e, roomy(Select(checks, nil, []string{"asm"}, false))) {
				if r.Verdict == VTool || r.Verdict == VBudget {
					t.Fatalf("%s: %s %s", r.ID, r.Verdict, r.ToolError)
				}
				for _, f := range r.Findings {
					msgs = append(msgs, f.Msg)
				}
			}
			j := strings.Join(msgs, "|")
			if c.want == "" {
				for _, m := range msgs {
					if strings.Contains(m, "baseline") && strings.Contains(m, "allow") {
						t.Errorf("a listed baseline within its max was refused: %v", msgs)
					}
				}
			} else if !strings.Contains(j, c.want) {
				t.Errorf("want a finding with %q, got %v", c.want, msgs)
			}
		})
	}
}

func TestFirstKeys(t *testing.T) {
	t.Parallel()
	k := firstKeys("# c\nsrc/a.asm:f reason here\n\nsym\tfile\twhy\n")
	if len(k) != 2 || !k["src/a.asm:f"] || !k["sym"] {
		t.Errorf("%v", k)
	}
}

// The debt lists (stack baseline, dead allow, reldev allow) only shrink, and the `baselines` check ties the path
// constants of the code to the list at the merge base.
func TestDebtListsAndPathConstantsThroughGit(t *testing.T) {
	t.Parallel()
	fullOnly(t)
	dir := t.TempDir()
	gitFx(t, dir, "init", "-q", "-b", "main")
	putFx(t, dir, "src/asm/a.asm", "f:\n    sub esp, 0x2000\n    ret\n")
	putFx(t, dir, "tests/stack_baseline.txt", "# h\nsrc/asm/a.asm:f reason\n")
	putFx(t, dir, baselinesFile, "tests/stack_baseline.txt\t1\tPM test\n")
	putFx(t, dir, "tools/h7/x.go", "package main\n\nconst x = \"tests/stack_baseline.txt\"\n")
	gitFx(t, dir, "add", "-A")
	gitFx(t, dir, "commit", "-q", "-m", "base")
	gitFx(t, dir, "checkout", "-q", "-b", "work")
	putFx(t, dir, "src/asm/a.asm", "f:\n    sub esp, 0x2000\n    ret\ng:\n    sub esp, 0x3000\n    ret\n")
	putFx(t, dir, "tests/stack_baseline.txt", "# h\nsrc/asm/a.asm:f reason\nsrc/asm/a.asm:g new debt\n")
	putFx(t, dir, "tools/h7/x.go", "package main\n\nconst x = \"tests/renamed_baseline.txt\"\n")
	putFx(t, dir, baselinesFile, "tests/stack_baseline.txt\t5\tPM test\n")
	gitFx(t, dir, "add", "-A")
	gitFx(t, dir, "commit", "-q", "-m", "work")
	ctx := context.Background()
	e, rep, err := prepare(ctx, dir, "main", ModeGate, realClock{})
	if err != nil || rep != nil {
		t.Fatalf("%v %+v", err, rep)
	}
	got := map[string]string{}
	for _, r := range runChecks(ctx, e, roomy(Select(checks, nil, []string{"stack", "baselines"}, false))) {
		for _, f := range r.Findings {
			got[r.ID] += f.Msg + "|"
		}
	}
	if !strings.Contains(got["stack"], "row added vs the merge base: src/asm/a.asm:g") {
		t.Errorf("stack: %q", got["stack"])
	}
	if !strings.Contains(got["baselines"], "tests/renamed_baseline.txt") || !strings.Contains(got["baselines"], "rose from 1 to 5") {
		t.Errorf("baselines: %q", got["baselines"])
	}
}

// roomy gives every selected check a budget of at least a minute. These tests judge a check's findings through real git
// and real processes; the production budget (5 s for asm) is exercised by the runner tests, and on a loaded PC (the
// whole gate runs at once) a test that borrows the production budget fails with BUDGET instead of judging (#860).
func roomy(ds []Decision) []Decision {
	out := make([]Decision, len(ds))
	for i, d := range ds {
		out[i] = d
		if d.Check.Budget < time.Minute {
			c := *d.Check
			c.Budget = time.Minute
			out[i].Check = &c
		}
	}
	return out
}
