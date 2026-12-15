package main

import (
	"context"
	"fmt"
	"maps"
	"slices"
	"strings"
)

// A set baseline (tests/integ_<check>_baseline.txt): `#` comment lines, then `key<TAB>reason` per grandfathered
// finding. Ported from git:archive/gate-pre-h7:gate/crates/checks/src/integ/baseline.rs (check_set) for lever, reuse and reuse_asm (#753):
//   - a finding with no line (a new key) fails; a line with no finding (a stale key) fails: delete it;
//   - a line the merge-base copy of the file does not have fails (a baseline only shrinks); a file new in this change
//     has no merge-base copy and is not measured against one.

// parseSetBaseline is key to reason; a line without TAB, an empty key or reason, or a key twice is an error.
func parseSetBaseline(text string) (map[string]string, error) {
	out := map[string]string{}
	for i, line := range strings.Split(text, "\n") {
		line = strings.TrimRightFunc(line, pySpace)
		if strings.TrimSpace(line) == "" || strings.HasPrefix(line, "#") {
			continue
		}
		k, v, ok := strings.Cut(line, "\t")
		if !ok {
			return nil, fmt.Errorf("line %d: expected key<TAB>value", i+1)
		}
		if k == "" || strings.TrimSpace(v) == "" {
			return nil, fmt.Errorf("line %d: empty key or value", i+1)
		}
		if _, dup := out[k]; dup {
			return nil, fmt.Errorf("line %d: key %s listed twice", i+1, k)
		}
		out[k] = strings.TrimSpace(v)
	}
	return out, nil
}

func sortedStrKeys[V any](m map[string]V) []string { return slices.Sorted(maps.Keys(m)) }

// setBaselineFor judges the findings (key to reason) of a check against its baseline file (see runSetBaseline).
func setBaselineFor(ctx context.Context, e *Env, t *fileTree, file, rule string, cur map[string]string) ([]Finding, error) {
	head := ""
	if t.set[file] {
		var err error
		if head, err = t.Text(ctx, file); err != nil {
			return nil, err
		}
	}
	if base, err := parseSetBaseline(head); err == nil && len(base) == 0 && len(cur) == 0 {
		return nil, nil // nothing found and nothing grandfathered: no merge-base copy to compare (saves two git calls)
	}
	fs := map[string]setFinding{}
	for k, why := range cur {
		fs[k] = setFinding{why, file}
	}
	return runSetBaseline(ctx, e, t, rule, file, fs, "fix it, do not baseline it")
}

func failFindings(file, rule string, msgs []string, fix string) []Finding {
	out := make([]Finding, len(msgs))
	for i, m := range msgs {
		out[i] = Finding{File: file, Rule: rule, Msg: m, Fix: fix}
	}
	return out
}
