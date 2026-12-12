package main

import (
	"context"
	"fmt"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"
)

// asm (#109, D-arch-18 check 6, D-arch-129; ported from git:archive/gate-pre-h7:gate/crates/checks/src/integ/asm.rs and baseline.rs): the
// assembly only shrinks. Per *.asm / *.inc file under src/ the count of non-blank, non-comment lines never grows,
// and the global labels (a name ending in `:`, indented or not, not .local) are baselined: a new label fails.
// One count baseline, tests/integ_asm_baseline.txt: `lines <path>` keys count lines, `label <name>` keys are 1.
// The rules keep it shrinking only:
//   - a finding with no baseline line (a new key) is measured against 0 and fails, so new asm and new labels are
//     refused (D-arch-129); a baseline line with no finding (a stale key) fails: delete it;
//   - a count above its baseline fails; a count below it fails too (lower the line);
//   - a baseline count above the merge-base copy of the file fails (a baseline only shrinks); a file new in this
//     change has no merge-base copy and is not measured against one.

const asmBaseline = "tests/integ_asm_baseline.txt"

func init() {
	registerCheck(&Check{
		ID:     "asm",
		Short:  "asm only shrinks: line counts and global labels against a shrink-only baseline",
		Rule:   "D-arch-129, D-arch-18 check 6",
		Inputs: []string{"src/**/*.asm", "src/**/*.inc", asmBaseline},
		Budget: 5 * time.Second,
		Run:    checkAsm,
	})
}

var asmLabelRe = regexp.MustCompile(`^\s*([A-Za-z_@$?][A-Za-z0-9_@$?#~]*):`)

// asmScan counts the code lines and lists the global labels of one asm source.
func asmScan(text string) (int64, []string) {
	var n int64
	var labels []string
	for _, l := range strings.Split(text, "\n") {
		t := pyStrip(l)
		if t == "" || strings.HasPrefix(t, ";") {
			continue
		}
		n++
		if m := asmLabelRe.FindStringSubmatch(l); m != nil {
			labels = append(labels, m[1])
		}
	}
	return n, labels
}

// asmCounts is the `lines <path>` / `label <name>` keys of the given sources.
func asmCounts(files map[string]string) map[string]int64 {
	out := map[string]int64{}
	for rel, text := range files {
		n, labels := asmScan(text)
		if n > 0 {
			out["lines "+rel] = n
		}
		for _, l := range labels {
			out["label "+l] = 1
		}
	}
	return out
}

// parseCountBaseline reads `key<TAB>N` rows: blank and # lines skipped; a key twice, a line without TAB or a count
// that is not a positive integer is an error.
func parseCountBaseline(text string) (map[string]int64, error) {
	out := map[string]int64{}
	for i, line := range strings.Split(text, "\n") {
		line = strings.TrimRight(line, " \t\r\n")
		if strings.TrimSpace(line) == "" || strings.HasPrefix(line, "#") {
			continue
		}
		k, v, ok := strings.Cut(line, "\t")
		if !ok {
			return nil, fmt.Errorf("line %d: expected key<TAB>value", i+1)
		}
		v = strings.TrimSpace(v)
		if k == "" || v == "" {
			return nil, fmt.Errorf("line %d: empty key or value", i+1)
		}
		if _, dup := out[k]; dup {
			return nil, fmt.Errorf("line %d: key %s listed twice", i+1, k)
		}
		n, err := strconv.ParseInt(v, 10, 64)
		if err != nil || n <= 0 {
			return nil, fmt.Errorf("%s: count %q is not a positive integer", k, v)
		}
		out[k] = n
	}
	return out, nil
}

// judgeAsm compares the counts with the baseline at head and the baseline at the merge base (mb nil: none).
func judgeAsm(cur map[string]int64, head string, mb *string) []Finding {
	mk := func(msg, fix string) Finding { return Finding{File: asmBaseline, Rule: "asm", Msg: msg, Fix: fix} }
	base, err := parseCountBaseline(head)
	if err != nil {
		return []Finding{mk(err.Error(), "repair the baseline file")}
	}
	var out []Finding
	keys := sortedKeys(cur)
	for _, k := range keys {
		n := cur[k]
		if n <= 0 {
			continue
		}
		b, ok := base[k]
		switch {
		case !ok:
			out = append(out, mk(fmt.Sprintf("new key %s (count %d)", k, n),
				"remove the new asm line or label (asm is frozen, D-arch-129): write the code in C; do not baseline it"))
		case n > b:
			out = append(out, mk(fmt.Sprintf("%s grew to %d, baseline %d", k, n, b), "remove the added asm lines: write the code in C"))
		case n < b:
			out = append(out, mk(fmt.Sprintf("%s is down to %d, baseline %d", k, n, b), "lower that line in "+asmBaseline+" to the new count"))
		}
	}
	for _, k := range sortedKeys(base) {
		if cur[k] <= 0 {
			out = append(out, mk("stale key "+k, "delete that line from "+asmBaseline))
		}
	}
	if mb != nil {
		old, err := parseCountBaseline(*mb)
		if err != nil {
			return append(out, mk("at the merge base: "+err.Error(), "repair the baseline file"))
		}
		for _, k := range sortedKeys(base) {
			if was := old[k]; base[k] > was {
				out = append(out, mk(fmt.Sprintf("baseline %s is %d, the merge base has %d (a baseline only shrinks)", k, base[k], was),
					"restore the merge-base value; a baseline never grows"))
			}
		}
	}
	return out
}

func sortedKeys(m map[string]int64) []string {
	ks := make([]string, 0, len(m))
	for k := range m {
		ks = append(ks, k)
	}
	sort.Strings(ks)
	return ks
}

func checkAsm(ctx context.Context, e *Env) ([]Finding, error) {
	t, err := treeOf(ctx, e)
	if err != nil {
		return nil, err
	}
	paths := t.Under("src", ".asm", ".inc")
	if err := t.Prefetch(ctx, paths); err != nil {
		return nil, err
	}
	files := map[string]string{}
	for _, p := range paths {
		if files[p], err = t.Text(ctx, p); err != nil {
			return nil, err
		}
	}
	head := ""
	if t.set[asmBaseline] {
		if head, err = t.Text(ctx, asmBaseline); err != nil {
			return nil, err
		}
	}
	mb, extra, err := baselineAtMergeBase(ctx, e, "asm", asmBaseline, head, t.set[asmBaseline])
	if err != nil {
		return nil, err
	}
	return append(extra, judgeAsm(asmCounts(files), head, mb)...), nil
}
