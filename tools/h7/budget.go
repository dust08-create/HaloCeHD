package main

import (
	"context"
	"fmt"
	"math"
	"os"
	"path/filepath"
	"maps"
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
// file named by H7_APPROVALS. The ticket is the first `Closes/Part of #N` of the branch, as digits.

const (
	targetsFile = "tools/h7/data/targets.tsv"
	termsFile   = "tools/h7/data/terms.txt"
)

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
			n, m := count(p, s), int64(0)
			if terms != nil {
				m, _ = ratchet.Matches(s, terms)
			}
			v["tools/code"] += n
			v["tools/code/"+d[1]] += n
			v["tools/terms/"+d[1]] += m
			if d[1] == "h7" {
				c, _ := ratchet.Matches(s, []string{`registerCheck\(&Check\{`})
				v["tools/h7/checks"] += c
			}
		}
	}
	return v
}

// addedGo is the lines the change adds (git diff since the merge base) to each Go file under tools/.
func addedGo(ctx context.Context, e *Env) (map[string]string, error) {
	out, err := e.Git(ctx, "diff", "-U0", "--no-color", e.MergeBase, "HEAD", "--", "tools")
	if err != nil {
		return nil, err
	}
	add, cur := map[string]string{}, ""
	for _, l := range strings.Split(string(out), "\n") {
		if f, ok := strings.CutPrefix(l, "+++ b/"); ok {
			cur = f
		} else if s, ok := strings.CutPrefix(l, "+"); ok && !strings.HasPrefix(l, "+++") {
			add[cur] += s + "\n"
		}
	}
	return add, nil
}

// moduleBytes is the bytes of the release's text symbols by module (the code map's rule: a symbol runs to the next text
// symbol), and the cave bytes no symbol covers.
func moduleBytes(ctx context.Context, e *Env, rev string, a *artifacts) (map[string]int64, error) {
	files, err := mapSourceFromGit(ctx, e.Root, rev)
	if err != nil {
		return nil, err
	}
	mods, err := sxParseModules(files[mapModulesJSON])
	if err != nil {
		return nil, err
	}
	byName, sizeOf := mapSizes(append(mapParseNm(string(a.Nm)), mapParseNasm(string(a.Map))...))
	v, seen, sum := map[string]int64{}, map[uint32]bool{}, int64(0)
	for _, s := range sxBuild(files).Syms {
		at, found := uint32(0), false
		for _, c := range byName[s.Name] {
			if (c.typ == 'T' || c.typ == 't' || c.typ == 'L') && (!found || c.addr < at) {
				at, found = c.addr, true
			}
		}
		if found && !seen[at] {
			seen[at] = true
			n := int64(sizeOf(at))
			v["xbe/release/bytes/module/"+strings.Trim(mapModOf(s.File, mods), "()")] += n
			sum += n
		}
	}
	v["xbe/release/bytes/unassigned"] = max(0, a.CaveUsed-sum)
	return v, nil
}

// imageVals are the xbe rows of the builds: cave bytes, the playtest and dev flavours' bytes over the release, module bytes.
func imageVals(ctx context.Context, e *Env, rev string, rel, play, dev *artifacts) (map[string]int64, error) {
	v, err := moduleBytes(ctx, e, rev, rel)
	if err != nil {
		return nil, err
	}
	v["xbe/release/bytes"] = rel.CaveUsed
	if play != nil {
		v["xbe/playtest/extra"] = play.CaveUsed - rel.CaveUsed
	}
	if dev != nil {
		v["xbe/dev/region"] = dev.CaveUsed - rel.CaveUsed
	}
	return v, nil
}

func pageVals(items []pcItem) map[string]int64 {
	v := map[string]int64{"xbe/release/pages": int64(pcTotal(items))}
	for _, it := range items {
		v["xbe/release/pages/"+it.Name] = int64(it.Pages)
	}
	return v
}

// pmCode is the code lines of the PM's hooks and scripts: .claude/hooks and .claude/pm of the project folder above the checkout.
func pmCode(root string) (n int64, ok bool) {
	for d := root; ; d = filepath.Dir(d) {
		if fi, err := os.Stat(filepath.Join(d, ".claude", "hooks")); err == nil && fi.IsDir() {
			for _, g := range []string{"hooks/*", "pm/*.sh", "pm/*.py"} {
				fs, _ := filepath.Glob(filepath.Join(d, ".claude", filepath.FromSlash(g)))
				for _, f := range fs {
					if b, err := os.ReadFile(f); err == nil {
						n += ratchet.CodeLines(f, string(b))
					}
				}
			}
			return n, true
		} else if filepath.Dir(d) == d {
			return 0, false
		}
	}
}

// readValues reads values.tsv (`key<TAB>value`); a missing file is no values.
func readValues(dir string) map[string]int64 {
	v := map[string]int64{}
	b, _ := os.ReadFile(filepath.Join(dir, "values.tsv"))
	for _, l := range strings.Split(string(b), "\n") {
		if k, s, ok := strings.Cut(strings.TrimSpace(l), "\t"); ok && !strings.HasPrefix(k, "#") {
			if n, err := strconv.ParseInt(s, 10, 64); err == nil {
				v[k] = n
			}
		}
	}
	return v
}

// budgetVals measures head and base. A measurer that cannot run leaves its keys out (unmeasured).
func budgetVals(ctx context.Context, e *Env, rep *Report, headT, baseT []byte) (head, base, added map[string]int64, err error) {
	tb, err := e.Read(ctx, termsFile)
	if err != nil {
		return
	}
	var terms []string
	for _, l := range strings.Split(string(tb), "\n") {
		if l = strings.TrimSpace(l); l != "" && l[0] != '#' {
			terms = append(terms, l)
		}
	}
	if _, err = ratchet.Matches("", terms); err != nil {
		return
	}
	isGo := func(p string) bool { return strings.HasSuffix(p, ".go") }
	hf, err := gitFiles(ctx, e.Root, "HEAD", isGo, "tools")
	if err != nil {
		return
	}
	bf, err := gitFiles(ctx, e.Root, e.MergeBase, isGo, "tools")
	if err != nil {
		return
	}
	af, err := addedGo(ctx, e)
	if err != nil {
		return
	}
	dir := stateDir()
	head, base, added = toolVals(hf, terms, ratchet.CodeLines), readValues(dir), toolVals(af, terms, ratchet.AddedCodeLines)
	maps.Copy(base, toolVals(bf, terms, ratchet.CodeLines))
	rows, _ := ratchet.ParseTargets(headT)
	head["targets/rows"] = int64(len(rows))
	if rows, err = ratchet.ParseTargets(baseT); err == nil {
		base["targets/rows"] = int64(len(rows))
	}
	err = nil
	if n, ok := pmCode(e.Root); ok {
		head["pm/code"] = n
	}
	cpu := ownCPU().Seconds()
	for _, c := range rep.Checks {
		cpu += c.CPUS
	}
	rep.CPUS = cpu
	head["tools/h7/bench"] = int64(math.Ceil(cpu))
	st := e.stage.Load()
	if st != nil {
		if rel := st.head("release"); rel != nil && rel.A != nil {
			play, dev := st.head("playtest"), st.head("dev")
			var pa, da *artifacts
			if play != nil {
				pa = play.A
			}
			if dev != nil {
				da = dev.A
			}
			if v, err := imageVals(ctx, e, "HEAD", rel.A, pa, da); err == nil {
				maps.Copy(head, v)
			}
			if st.Base != nil && st.Base.A != nil {
				if v, err := imageVals(ctx, e, e.MergeBase, st.Base.A, nil, nil); err == nil {
					maps.Copy(base, v)
				}
			}
		}
	}
	if p := e.pages.Load(); p != nil {
		maps.Copy(head, pageVals(p.head))
		if p.base != nil {
			maps.Copy(base, pageVals(p.base))
		}
	}
	for k, v := range head { // src/ is the same tree: the image rows are unchanged
		if st != nil && st.SameTree && strings.HasPrefix(k, "xbe/") {
			base[k] = v
		}
	}
	for k, v := range base { // no src change, no build: the image rows are the last known ones
		if _, ok := head[k]; !ok && strings.HasPrefix(k, "xbe/") {
			head[k] = v
		}
	}
	return
}

// addBudget adds the `budget` row to a gate report. A head without targets.tsv has no budget yet: nothing is added.
func addBudget(ctx context.Context, e *Env, rep *Report) {
	start := e.Clock.Now()
	row := CheckResult{ID: "budget", Verdict: VPass}
	fail := func(msg string) { row.Verdict, row.Findings = VFail, []Finding{{File: targetsFile, Rule: "budget", Msg: msg, Fix: "see the line above; targets.tsv is judged by tools/ratchet"}} }
	headT, err := e.Read(ctx, targetsFile)
	if err != nil {
		return
	}
	baseT, _, _ := mergeBaseText(ctx, e, targetsFile)
	var bt []byte
	if baseT != "" {
		bt = []byte(baseT)
	}
	hv, bv, added, err := budgetVals(ctx, e, rep, headT, bt)
	ticket := ""
	if t := slices.Sorted(maps.Keys(pcBranchTickets(ctx, e))); len(t) > 0 {
		ticket = strings.TrimPrefix(t[0], "#")
	}
	if err == nil {
		in := ratchet.Input{Head: headT, Base: bt, HeadVal: hv, BaseVal: bv, Added: added, Ticket: ticket}
		in.Grants, _ = os.ReadFile(filepath.Join(stateDir(), "grants.tsv"))
		in.Approvals, _ = os.ReadFile(os.Getenv("H7_APPROVALS"))
		var r ratchet.Report
		if r, err = ratchet.Judge(in); err == nil {
			rep.Ratchet = &r
			if r.Verdict != "PASS" {
				fail(r.Line())
			} else {
				row.Info = []string{r.Line()}
			}
			appendRatchetLog(r.LogLines(time.Now().UTC().Format(time.RFC3339), short(e.Head), ticket))
		}
	}
	if err != nil {
		fail("targets.tsv cannot be judged: " + err.Error())
	}
	row.WallS = e.Clock.Now().Sub(start).Seconds()
	rep.Checks = append(rep.Checks, row)
}

// appendRatchetLog adds the lines to H7_STATE/ratchet.tsv; a log that cannot be written is skipped.
func appendRatchetLog(lines []string) {
	dir := stateDir()
	if dir == "" || os.MkdirAll(dir, 0o755) != nil {
		return
	}
	if f, err := os.OpenFile(filepath.Join(dir, "ratchet.tsv"), os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o644); err == nil {
		defer f.Close()
		fmt.Fprintln(f, strings.Join(lines, "\n"))
	}
}
