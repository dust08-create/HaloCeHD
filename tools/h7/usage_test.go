package main

import (
	"context"
	"fmt"
	"strings"
	"testing"
)

const usageTargets = "key\tmeasure\trule\tparam\tband\tgrow\tstate\tnote\npm/usage/ticket\tmodel-tokens\tcap\t1000\t-\tbudget\ton\tt\n"

func usageRowText(ticket string, in, out int, agent string) string {
	return fmt.Sprintf("2026-12-14T10:00\t%s\tauthor\tm\t%d\t%d\t%s\n", ticket, in, out, agent)
}

// The gate judges the ticket's usage against the cap row: the latest row of an agent counts once, an agent past the cap
// FAILs, the owner's grant PASSes it, and `h7 usage over` says the same through its exit code.
func TestUsageCapThroughTheGate(t *testing.T) {
	state := t.TempDir()
	t.Setenv("H7_STATE", state)
	t.Setenv("H7_TICKET", "7")
	dir := t.TempDir()
	gitFx(t, dir, "init", "-q", "-b", "main")
	write(t, dir, targetsFile, usageTargets)
	write(t, dir, termsFile, "halo\n")
	write(t, dir, "HaloCeHD/"+targetsFile, usageTargets) // the checkout `h7 usage over` reads
	gitFx(t, dir, "add", "-A")
	gitFx(t, dir, "commit", "-q", "-m", "base")
	gitFx(t, dir, "checkout", "-q", "-b", "work")
	write(t, dir, "tools/x/a.go", "package x\n")
	gitFx(t, dir, "add", "-A")
	gitFx(t, dir, "commit", "-q", "-m", "work")
	run := func(context.Context, string, string, ...string) (string, error) { return "", nil }
	verdict := func(models, grants string) (string, int) {
		write(t, state, "models.tsv", models)
		write(t, state, "granted.tsv", grants)
		e, _, err := prepare(context.Background(), dir, "main", ModeGate, realClock{})
		fatalIf(t, err != nil, "%v", err)
		r := &Report{}
		addBudget(context.Background(), e, r)
		fatalIf(t, len(r.Checks) != 1, "%+v", r)
		return r.Checks[0].Verdict, usageMain(context.Background(), &Ctx{Out: &strings.Builder{}}, run, dir, []string{"over", "7"})
	}
	one := usageRowText("7", 400, 50, "a1") + usageRowText("7", 600, 100, "a1") + usageRowText("8", 5000, 0, "b1") // a1 counts once: 700
	two := one + usageRowText("7", 250, 50, "a2") // 700 + 300 = the cap
	over := two + usageRowText("7", 1, 0, "a3")
	for _, c := range []struct{ models, grants, verdict, name string }{
		{one, "", VPass, "two rows of one agent"},
		{two, "", VPass, "at the cap"},
		{over, "", VFail, "over it"},
		{over, "t\t7\tpm/usage/ticket\t500\n", VPass, "with a grant"},
		{over, "t\t8\tpm/usage/ticket\t500\n", VFail, "another ticket's grant"},
	} {
		v, x := verdict(c.models, c.grants)
		errIf(t, v != c.verdict || (x == ExitFail) != (v == VFail || c.name == "at the cap"), "%s: %s, exit %d", c.name, v, x)
	}
	errIf(t, usageMain(context.Background(), &Ctx{Out: &strings.Builder{}}, run, t.TempDir(), []string{"over", "7"}) != ExitTool, "no targets.tsv: want the tool exit")
}

// The cap tightens to 3x the median of the last merged tickets and never rises above its row; the table counts a week.
func TestUsageTightensAndReports(t *testing.T) {
	state := t.TempDir()
	t.Setenv("H7_STATE", state)
	var models, log string
	for i := 1; i <= 12; i++ { // tickets 1..12 merged, 100 tokens each, 12 a child of 11, even ones changed src/
		models += fmt.Sprintf("2026-12-1%dT10:00\t%d\tauthor\tm\t90\t10\ta%d\n", i%5, i, i)
		log += fmt.Sprintf("@2026-12-1%d\tMerge pull request #%d from o/task/%d-x\n%s\n", i%5, i+100, i, []string{"src/a.c", "tools/a.go"}[i%2])
	}
	write(t, state, "family.tsv", "12\t11\n")
	write(t, state, "models.tsv", models+usageRowText("5", 250, 0, "a5b")+"2026-12-14T10:00\t-\tpm\tm\t500\t0\tpm-s\n")
	u, land := loadUsage(), landings(log)
	fatalIf(t, len(land) != 12 || land[0].src || !land[1].src, "landings %+v", land)
	errIf(t, u.caps(land)[usageKey] != 300, "cap %v: 3x the median 100", u.caps(land))
	for _, c := range []struct {
		ticket string
		over   bool
	}{{"9", false}, {"11", false}, {"5", true}} { // 100; 100 plus its child 12; 350 against 300
		over, err := usageOver(u, []byte(usageTargets), c.ticket, land)
		errIf(t, over != c.over || err != nil, "ticket %s over=%v %v", c.ticket, over, err)
	}
	errIf(t, u.caps(land[:5]) != nil, "5 tickets tighten nothing")
	tab := u.weekly(land, "x\tlaunch\t5\treview\tm\nx\tlaunch\t5\treview\tm\nx\tlaunch\t5\treview\tm\n2026-12-14T12:00\toutcome\t3\tauthor\tm\tfail\tx\n", []string{"4"})
	for _, w := range []string{"week\ttickets", "2026-W50\t9\t100\t60\t0\t10\t1\n", "2026-W51\t2\t100\t10\t52\t10\t0\n"} {
		errIf(t, !strings.Contains(tab, w), "table lacks %q:\n%s", w, tab)
	}
}
