package main

import (
	"context"
	"fmt"
	"maps"
	"slices"
)

// The shrink-only set baseline of the analysis checks (#752; port of check_set in git:archive/gate-pre-h7:gate/crates/checks/src/integ/baseline.rs):
// tests/integ_<check>_baseline.txt holds `key<TAB>reason` lines; a finding with no line (a new key) fails, a line with no
// finding (a stale key) fails, and a line the merge-base copy of the file does not have fails (a baseline only shrinks).
// When the file does not exist at the merge base it is being created by this change and its lines are not measured
// against a copy that is not there.

// setFinding is one current finding: its key, why, and the file to show it at.
type setFinding struct{ Why, File string }

// judgeAnBaseline compares the current findings with the baseline text at head (headOK false: no file) and at the
// merge base (mb nil: none).
func judgeAnBaseline(rule, file string, cur map[string]setFinding, head string, mb *string, newFix string) []Finding {
	mk := func(f, msg, fix string) Finding { return Finding{File: f, Rule: rule, Msg: msg, Fix: fix} }
	base, err := parseSetBaseline(head)
	if err != nil {
		return []Finding{mk(file, err.Error(), "repair the baseline file")}
	}
	var out []Finding
	keys := slices.Sorted(maps.Keys(cur))
	for _, k := range keys {
		if _, ok := base[k]; !ok {
			out = append(out, mk(cur[k].File, fmt.Sprintf("new key %s (%s)", k, cur[k].Why), newFix+"; a baseline never grows, do not add the row"))
		}
	}
	for _, k := range slices.DeleteFunc(slices.Sorted(maps.Keys(base)), func(k string) bool { _, ok := cur[k]; return ok }) {
		out = append(out, mk(file, "stale key "+k, "delete that line from "+file))
	}
	if mb != nil {
		old, err := parseSetBaseline(*mb)
		if err != nil {
			return append(out, mk(file, "at the merge base: "+err.Error(), "repair the baseline file"))
		}
		for _, k := range slices.DeleteFunc(slices.Sorted(maps.Keys(base)), func(k string) bool { _, ok := old[k]; return ok }) {
			out = append(out, mk(file, "line added vs the merge base: "+k+" (a baseline only shrinks)", "delete that line from "+file))
		}
	}
	return out
}

// runSetBaseline reads the baseline at head and at the merge base and judges.
func runSetBaseline(ctx context.Context, e *Env, t *fileTree, rule, file string, cur map[string]setFinding, newFix string) ([]Finding, error) {
	head := ""
	if t.set[file] {
		var err error
		if head, err = t.Text(ctx, file); err != nil {
			return nil, err
		}
	}
	mb, extra, err := baselineAtMergeBase(ctx, e, rule, file, head, t.set[file])
	if err != nil {
		return nil, err
	}
	return append(extra, judgeAnBaseline(rule, file, cur, head, mb, newFix)...), nil
}
