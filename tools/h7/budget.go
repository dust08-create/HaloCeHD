package main

import (
	"context"
	"errors"
	"maps"
	"math"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"

	"halo720/tools/ratchet"
)

// The budget stage of the gate (#874, spec #866 sections 6-10): measures the rows of tools/h7/data/targets.tsv on the merge
// base and on head, judges them with tools/ratchet and adds one row `budget` to the report; the report goes into the stamp
// (ratchet) and one line per row into H7_STATE/ratchet.tsv. Everything is an adapter: sizes come from git, the images and the
// code map's symbol sizes from the build stage, the pages from pagecost. Things outside the repository take their base
// from H7_STATE/values.tsv (`key<TAB>value`); a key it lacks is unmeasured. Grants: H7_STATE/grants.tsv, approvals: the
// file named by H7_APPROVALS. The ticket is H7_TICKET when set, else the one
// `Closes #N` of the branch's commits (as digits); none or several distinct ones: no ticket, so no grants. Image rows are
// measured when the build stage ran (a src/ change); without one src/ is unchanged and they carry their last known value
// (values.tsv); a row with none stays unmeasured, which fails in `on`. A deleted targets.tsv is judged as empty.

const (
	targetsFile = "tools/h7/data/targets.tsv"
	termsFile   = "tools/h7/data/terms.txt"
)

var closesRe = regexp.MustCompile(`(?i)\bcloses\s+#(\d+)`)

// pageTables are the page items of the release at head and at the merge base (what pagecost printed).
type pageTables struct{ head, base []pcItem }

// toolVals measures Go files (path -> text): code lines by tool, test lines, term matches by tool, registered checks.
// count is ratchet.CodeLines, or ratchet.AddedCodeLines when the texts are the added lines of a diff.
func toolVals(files map[string]string, terms []string, count func(string, string) int64) map[string]int64 {
	v := map[string]int64{}
	for p, s := range files {
		d := strings.Split(p, "/")
		switch {
		case len(d) < 3 || !strings.HasSuffix(p, ".go"):
		case strings.HasSuffix(p, "_test.go"):
			v["tools/test"] += count(p, s)
		default:
			m, _ := ratchet.Matches(s, terms)
			v["tools/code"] += count(p, s)
			v["tools/code/"+d[1]] += count(p, s)
			v["tools/terms/"+d[1]] += m
			if d[1] == "h7" {
				v["tools/h7/checks"] += int64(strings.Count(s, "\n\tregisterCheck(&Check{"))
			}
		}
	}
	return v
}

// addedGo is the lines the change adds (git diff since the merge base) to each file under tools/.
func addedGo(ctx context.Context, e *Env) (map[string]string, error) {
	out, err := e.Git(ctx, "diff", "-U0", "--no-color", e.MergeBase, "HEAD", "--", "tools")
	add, cur := map[string]string{}, ""
	for _, l := range strings.Split(string(out), "\n") {
		if f, ok := strings.CutPrefix(l, "+++ b/"); ok {
			cur = f
		} else if s, ok := strings.CutPrefix(l, "+"); ok && !strings.HasPrefix(l, "+++") {
			add[cur] += s + "\n"
		}
	}
	return add, err
}

// imageVals are the xbe rows of the builds: the release's cave bytes, the playtest and dev flavours' bytes over it (when
// given), and the release's text symbols by module (the code map's rule: a symbol runs to the next text symbol) with the
// cave bytes no symbol covers.
func imageVals(ctx context.Context, e *Env, rev string, rel, play, dev *artifacts) (map[string]int64, error) {
	files, err := mapSourceFromGit(ctx, e.Root, rev)
	if err != nil {
		return nil, err
	}
	mods, _ := sxParseModules(files[mapModulesJSON])
	byName, sizeOf := mapSizes(append(mapParseNm(string(rel.Nm)), mapParseNasm(string(rel.Map))...))
	v, seen, sum := map[string]int64{"xbe/release/bytes": rel.CaveUsed}, map[uint32]bool{}, int64(0)
	for _, s := range sxBuild(files).Syms {
		at, found := uint32(0), false
		for _, c := range byName[s.Name] {
			if (c.typ == 'T' || c.typ == 't' || c.typ == 'L') && (!found || c.addr < at) {
				at, found = c.addr, true
			}
		}
		if found && !seen[at] {
			seen[at] = true
			v["xbe/release/bytes/module/"+strings.Trim(mapModOf(s.File, mods), "()")] += int64(sizeOf(at))
			sum += int64(sizeOf(at))
		}
	}
	v["xbe/release/bytes/unassigned"] = max(0, rel.CaveUsed-sum)
	if play != nil {
		v["xbe/playtest/extra"] = play.CaveUsed - rel.CaveUsed
	}
	if dev != nil {
		v["xbe/dev/region"] = dev.CaveUsed - rel.CaveUsed
	}
	return v, nil
}

// pmCode is the code lines of the PM's hooks and scripts: .claude/hooks and .claude/pm of the project folder above the checkout.
func pmCode(root string) (n int64, ok bool) {
	for d := root; filepath.Dir(d) != d; d = filepath.Dir(d) {
		fs, _ := filepath.Glob(filepath.Join(d, ".claude", "hooks", "*"))
		if len(fs) == 0 {
			continue
		}
		for _, g := range []string{"*.sh", "*.py"} {
			more, _ := filepath.Glob(filepath.Join(d, ".claude", "pm", g))
			fs = append(fs, more...)
		}
		for _, f := range fs {
			if b, err := os.ReadFile(f); err == nil {
				n += ratchet.CodeLines(f, string(b))
			}
		}
		return n, true
	}
	return 0, false
}

// readValues reads values.tsv (`key<TAB>value`); a missing file is no values.
func readValues() map[string]int64 {
	v := map[string]int64{}
	b, _ := os.ReadFile(filepath.Join(stateDir(), "values.tsv"))
	for _, l := range strings.Split(string(b), "\n") {
		k, s, _ := strings.Cut(strings.TrimSpace(l), "\t")
		if n, err := strconv.ParseInt(s, 10, 64); err == nil {
			v[k] = n
		}
	}
	return v
}

// budgetVals measures head and base: what git, the build stage and pagecost know. A measurer that did not run leaves its
// keys out (unmeasured).
func budgetVals(ctx context.Context, e *Env, rep *Report, headT []byte) (head, base, added map[string]int64, err error) {
	tb, err := e.Read(ctx, termsFile)
	terms := strings.Fields(string(tb))
	if err == nil {
		_, err = ratchet.Matches("", terms)
	}
	isGo := func(p string) bool { return strings.HasSuffix(p, ".go") }
	hf, err1 := gitFiles(ctx, e.Root, "HEAD", isGo, "tools")
	bf, err2 := gitFiles(ctx, e.Root, e.MergeBase, isGo, "tools")
	af, err3 := addedGo(ctx, e)
	if err = errors.Join(err, err1, err2, err3); err != nil {
		return
	}
	head, base, added = toolVals(hf, terms, ratchet.CodeLines), readValues(), toolVals(af, terms, ratchet.AddedCodeLines)
	maps.Copy(base, toolVals(bf, terms, ratchet.CodeLines))
	rows, _ := ratchet.ParseTargets(headT)
	head["targets/rows"] = int64(len(rows))
	if n, ok := pmCode(e.Root); ok {
		head["pm/code"] = n
	}
	for _, c := range rep.Checks {
		rep.CPUS += c.CPUS
	}
	rep.CPUS += ownCPU().Seconds()
	head["tools/h7/bench"] = int64(math.Ceil(rep.CPUS))
	if st := e.stage.Load(); st != nil {
		art := func(n string) (a *artifacts) {
			if fb := st.head(n); fb != nil {
				a = fb.A
			}
			return
		}
		if rel := art("release"); rel != nil {
			hv, err := imageVals(ctx, e, "HEAD", rel, art("playtest"), art("dev"))
			maps.Copy(head, hv)
			if st.SameTree && err == nil { // src/ is the same tree: the image rows are unchanged
				maps.Copy(base, hv)
			} else if st.Base != nil && st.Base.A != nil {
				bv, err := imageVals(ctx, e, e.MergeBase, st.Base.A, nil, nil)
				if err != nil {
					e.Note("budget", "the image rows of the merge base were not measured: %v", err)
				}
				maps.Copy(base, bv)
			}
		}
	} else {
		for k, v := range base { // no build ran, so src/ is unchanged: the image rows are the last known ones
			if _, ok := head[k]; !ok && strings.HasPrefix(k, "xbe/") {
				head[k] = v
			}
		}
	}
	if p := e.pages.Load(); p != nil {
		for _, t := range []struct {
			items []pcItem
			into  map[string]int64
		}{{p.head, head}, {p.base, base}} {
			if t.items != nil {
				t.into["xbe/release/pages"] = int64(pcTotal(t.items))
			}
			for _, it := range t.items {
				t.into["xbe/release/pages/"+it.Name] = int64(it.Pages)
			}
		}
	}
	return
}

// addBudget adds the `budget` row to a gate report. A head without targets.tsv has no budget yet: nothing is added.
func addBudget(ctx context.Context, e *Env, rep *Report) {
	start := e.Clock.Now()
	row, msg := CheckResult{ID: "budget", Verdict: VPass}, ""
	ls, err := e.Git(ctx, "ls-tree", "--name-only", "HEAD", "--", targetsFile)
	txt, inBase, berr := mergeBaseText(ctx, e, targetsFile)
	hasHead := strings.TrimSpace(string(ls)) != ""
	if err = errors.Join(err, berr); err == nil && !hasHead && !inBase {
		return // neither has a budget yet
	}
	headT, baseT := []byte("key\tmeasure\trule\tparam\tband\tgrow\tstate\tnote\n"), []byte(nil)
	if inBase {
		baseT = []byte(txt)
	}
	if hasHead && err == nil {
		headT, err = e.Read(ctx, targetsFile) // a deleted file is judged as an empty one: every row is a removal
	}
	ticket := os.Getenv("H7_TICKET")
	if out, gerr := e.Git(ctx, "log", "--format=%B", e.MergeBase+"..HEAD"); ticket == "" && gerr == nil {
		set := map[string]bool{}
		for _, m := range closesRe.FindAllStringSubmatch(string(out), -1) {
			set[m[1]] = true
		}
		if len(set) == 1 {
			ticket = slices.Collect(maps.Keys(set))[0]
		}
	}
	ticket = strings.TrimPrefix(ticket, "#")
	var hv, bv, added map[string]int64
	if err == nil {
		hv, bv, added, err = budgetVals(ctx, e, rep, headT)
	}
	in := ratchet.Input{Head: headT, Base: baseT, HeadVal: hv, BaseVal: bv, Added: added, Ticket: ticket}
	in.Grants, _ = os.ReadFile(filepath.Join(stateDir(), "grants.tsv"))
	in.Approvals, _ = os.ReadFile(os.Getenv("H7_APPROVALS"))
	if err == nil {
		var r ratchet.Report
		if r, err = ratchet.Judge(in); err == nil {
			rep.Ratchet = &r
			row.Info = append(e.takeNotes("budget"), r.Line())
			if r.Verdict != "PASS" {
				row.Info, msg = nil, r.Line()
			}
			appendState("ratchet.tsv", strings.Join(append(r.LogLines(time.Now().UTC().Format(time.RFC3339), short(e.Head), ticket), ""), "\n"))
		}
	}
	if err != nil {
		msg = "targets.tsv cannot be judged: " + err.Error()
	}
	if msg != "" {
		row.Verdict, row.Findings = VFail, []Finding{{File: targetsFile, Rule: "budget", Msg: msg, Fix: "bring the measured rows back inside targets.tsv (see the line above)"}}
	}
	row.WallS = e.Clock.Now().Sub(start).Seconds()
	rep.Checks = append(rep.Checks, row)
}
