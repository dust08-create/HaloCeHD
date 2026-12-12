package main

import (
	"context"
	"fmt"
	"regexp"
	"sort"
	"strings"
	"time"
)

// lever (#133, D-arch-18 check 4, owner rule D-proc-96; ported from git:archive/gate-pre-h7:gate/crates/checks/src/integ/lever.rs, #753):
// every tunable is classified, and a lever is a lever of the governor.
//
// docs/modules/knobs.tsv (`knob<TAB>class<TAB>lever id or -<TAB>why`, `#` lines and blank lines ignored, kept by the
// owner) has one row per knob of the code map (sxControls, the list the module cards print). The class is `lever`
// (changes frame cost, so it trades quality) or `fixed` (no frame-cost effect: debug, correctness, owner settings).
// The visibility rank lives only in `lr_ord` of src/gov.c; the table never copies it.
//
// Keys (set baseline tests/integ_lever_baseline.txt): `unlisted K` (no row), `class K` (a class that is neither lever
// nor fixed, a lever id on a fixed row, or `-` on a lever row), `lever K` (the id is not in the LR_* enum of gov.c, or
// the enum id has no LR_RK(rank, id) row in lr_ord), `write K path:fn` (a lever knob written by a function that is
// neither in src/gov.c nor in the knob's owning module; the writes are lexical, so a host-side poke is not seen). A
// malformed table, a duplicate row or a row for a knob the code map no longer has fails outright (not baselinable).

const (
	leverTable    = "docs/modules/knobs.tsv"
	leverGov      = "src/gov.c"
	leverModules  = "docs/modules/modules.json"
	leverBaseline = "tests/integ_lever_baseline.txt"
)

func init() {
	registerCheck(&Check{
		ID:     "lever",
		Short:  "every knob is classified (lever or fixed); a lever has an LR_* id and is written only by the governor or its module",
		Rule:   "D-arch-18 check 4, D-proc-96, #133",
		Inputs: []string{"src/**", leverTable, leverModules, leverBaseline},
		Budget: 20 * time.Second,
		Run:    checkLever,
	})
}

type leverRow struct{ class, id string }

// parseKnobs reads knobs.tsv: knob to row; the errors of a malformed table.
func parseKnobs(text string) (map[string]leverRow, []string) {
	out := map[string]leverRow{}
	var bad []string
	for i, line := range strings.Split(text, "\n") {
		if strings.TrimSpace(line) == "" || strings.HasPrefix(line, "#") {
			continue
		}
		f := strings.SplitN(strings.TrimRight(line, "\r"), "\t", 4)
		if len(f) != 4 || f[0] == "" || f[1] == "" || f[2] == "" || strings.TrimSpace(f[3]) == "" {
			bad = append(bad, fmt.Sprintf("%s:%d: want `knob<TAB>class<TAB>lever id or -<TAB>why`, all four set", leverTable, i+1))
			continue
		}
		if _, dup := out[f[0]]; dup {
			bad = append(bad, fmt.Sprintf("%s:%d: duplicate row for %s", leverTable, i+1, f[0]))
			continue
		}
		out[f[0]] = leverRow{f[1], f[2]}
	}
	return out, bad
}

var (
	leverEnumRe = regexp.MustCompile(`enum\s*\{([^}]*\bLR_N\b[^}]*)\}`)
	leverOrdRe  = regexp.MustCompile(`(?s)\blr_ord\s*\[[^\]]*\]\s*=\s*\{(.*?)\};`)
	leverRkRe   = regexp.MustCompile(`LR_RK\(\s*\d+\s*,\s*(LR_\w+)\s*\)`)
)

// leverIDs is the LR_* ids of the enum ending in LR_N and the ids that have an LR_RK(rank, id) row in lr_ord.
func leverIDs(gov string) (ids, ord map[string]bool) {
	ids, ord = map[string]bool{}, map[string]bool{}
	if m := leverEnumRe.FindStringSubmatch(gov); m != nil {
		for _, s := range strings.Split(m[1], ",") {
			s = pyStrip(s)
			if strings.HasPrefix(s, "LR_") && s != "LR_N" {
				ids[s] = true
			}
		}
	}
	if m := leverOrdRe.FindStringSubmatch(gov); m != nil {
		for _, r := range leverRkRe.FindAllStringSubmatch(m[1], -1) {
			ord[r[1]] = true
		}
	}
	return
}

// leverFindings returns the findings (key to reason) and the hard errors (a row for a knob the map does not have).
func leverFindings(ix *sxIndex, mods []sxModule, rows map[string]leverRow, ids, ord map[string]bool) (map[string]string, []string) {
	knobs := sxControls(ix, mods)
	out := map[string]string{}
	var bad []string
	names := map[string]bool{}
	for _, k := range knobs {
		names[k.Name] = true
	}
	for _, k := range sortedStrKeys(rows) {
		if !names[k] {
			bad = append(bad, fmt.Sprintf("%s: %s is not a knob of the code map (delete the row)", leverTable, k))
		}
	}
	for _, k := range knobs {
		row, ok := rows[k.Name]
		if !ok {
			out["unlisted "+k.Name] = fmt.Sprintf("%s:%d has no row in %s (grandfathered, #133)", k.File, k.Line, leverTable)
			continue
		}
		lever := row.class == "lever"
		if !lever && row.class != "fixed" {
			out["class "+k.Name] = fmt.Sprintf("class `%s` is neither lever nor fixed (grandfathered, #133)", row.class)
		} else if lever == (row.id == "-") {
			out["class "+k.Name] = fmt.Sprintf("a %s row has lever id `%s` (grandfathered, #133)", row.class, row.id)
		}
		if !lever {
			continue
		}
		if row.id != "-" && !(ids[row.id] && ord[row.id]) {
			why := "is not an LR_* id of src/gov.c"
			if ids[row.id] {
				why = "has no lr_ord row"
			}
			out["lever "+k.Name] = fmt.Sprintf("lever id %s %s (grandfathered, #133)", row.id, why)
		}
		if k.Module == "" {
			continue
		}
		for _, s := range ix.Syms {
			if s.File == leverGov || sxOwner(s.File, mods) == k.Module {
				continue
			}
			for _, w := range s.Writes {
				if w == k.Name {
					out[fmt.Sprintf("write %s %s:%s", k.Name, s.File, s.Name)] = fmt.Sprintf(
						"lever knob of %s written outside %s and %s (grandfathered, #133)", k.Module, leverGov, k.Module)
					break
				}
			}
		}
	}
	return out, bad
}

// leverRun computes the findings of a tree (key to reason); hard is non-nil when the check fails outright (a malformed
// table, a row for a knob the code map no longer has): not baselinable.
func leverRun(ctx context.Context, t *fileTree, getIx func() (*sxIndex, error)) (cur map[string]string, hard []Finding, err error) {
	read := func(p string) (string, error) {
		if !t.set[p] {
			return "", nil
		}
		return t.Text(ctx, p)
	}
	if !t.set[leverModules] && !t.set[leverTable] {
		return nil, nil, nil // no module map and no knob table: a tree that has no code map to classify
	}
	modText, err := read(leverModules)
	if err != nil {
		return nil, nil, err
	}
	mods, err := sxParseModules(modText)
	if err != nil {
		return nil, failFindings(leverModules, "lever", []string{leverModules + ": " + err.Error()}, "repair modules.json"), nil
	}
	tbl, err := read(leverTable)
	if err != nil {
		return nil, nil, err
	}
	rows, bad := parseKnobs(tbl)
	if len(bad) > 0 {
		return nil, failFindings(leverTable, "lever", bad, "repair knobs.tsv: one row per knob, four fields"), nil
	}
	gov, err := read(leverGov)
	if err != nil {
		return nil, nil, err
	}
	ix, err := getIx()
	if err != nil {
		return nil, nil, err
	}
	ids, ord := leverIDs(gov)
	cur, bad = leverFindings(ix, mods, rows, ids, ord)
	if len(bad) > 0 {
		sort.Strings(bad)
		return nil, failFindings(leverTable, "lever", bad, "delete the row of a knob the code map no longer has"), nil
	}
	return cur, nil, nil
}

func checkLever(ctx context.Context, e *Env) ([]Finding, error) {
	t, err := treeOf(ctx, e)
	if err != nil {
		return nil, err
	}
	cur, hard, err := leverRun(ctx, t, func() (*sxIndex, error) { return sxOf(ctx, e) })
	if err != nil || hard != nil {
		return hard, err
	}
	return setBaselineFor(ctx, e, t, leverBaseline, "lever", cur)
}
