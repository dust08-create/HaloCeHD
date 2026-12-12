package main

import (
	"context"
	"fmt"
	"sort"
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

func sortedStrKeys[V any](m map[string]V) []string {
	ks := make([]string, 0, len(m))
	for k := range m {
		ks = append(ks, k)
	}
	sort.Strings(ks)
	return ks
}

// judgeSetBaseline compares the findings (key to reason) with the baseline at head and at the merge base (mb nil: none).
func judgeSetBaseline(file, rule, head string, mb *string, cur map[string]string) []Finding {
	mk := func(msg, fix string) Finding { return Finding{File: file, Rule: rule, Msg: msg, Fix: fix} }
	base, err := parseSetBaseline(head)
	if err != nil {
		return []Finding{mk(err.Error(), "repair the baseline file")}
	}
	var out []Finding
	for _, k := range sortedStrKeys(cur) {
		if _, ok := base[k]; !ok {
			out = append(out, mk(fmt.Sprintf("new key %s (%s)", k, cur[k]), "fix it, do not baseline it"))
		}
	}
	for _, k := range sortedStrKeys(base) {
		if _, ok := cur[k]; !ok {
			out = append(out, mk("stale key "+k, "delete that line from "+file))
		}
	}
	if mb != nil {
		old, err := parseSetBaseline(*mb)
		if err != nil {
			return append(out, mk("at the merge base: "+err.Error(), "repair the baseline file"))
		}
		for _, k := range sortedStrKeys(base) {
			if _, ok := old[k]; !ok {
				out = append(out, mk("line added vs the merge base: "+k+" (a baseline only shrinks)", "remove that line: fix the finding instead"))
			}
		}
	}
	return out
}

// setBaselineFor reads the baseline of a check (head text, merge-base copy) and judges the findings against it.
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
	mb, extra, err := baselineAtMergeBase(ctx, e, rule, file, head, t.set[file])
	if err != nil {
		return nil, err
	}
	return append(extra, judgeSetBaseline(file, rule, head, mb, cur)...), nil
}

func failFindings(file, rule string, msgs []string, fix string) []Finding {
	out := make([]Finding, len(msgs))
	for i, m := range msgs {
		out[i] = Finding{File: file, Rule: rule, Msg: m, Fix: fix}
	}
	return out
}
