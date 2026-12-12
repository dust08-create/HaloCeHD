package main

import (
	"context"
	"fmt"
	"strconv"
	"strings"
)

// The baseline allow-list (#757, S9; closes the S6 review item). A shrink-only baseline compares itself with its
// merge-base copy; a file with no merge-base copy was a free first write, so a new path constant would have bypassed
// shrink-only. tools/h7/data/baselines.txt names every baseline file allowed to exist: `path<TAB>max rows<TAB>line`
// (the rows the file had when it was created, and the PM or owner line that allowed it). A baseline missing at the
// merge base must be listed there and hold no more rows than its max.
//
// The list is read from the MERGE BASE (git), not from the h7 binary and not from HEAD: a change cannot allow its own
// new baseline, and adding a row is a change the PM reviews (it shows in the diff of this file). Only when the merge
// base has no list (the change that creates it) is the HEAD copy used.

const baselinesFile = "tools/h7/data/baselines.txt"

type baselineRow struct {
	Max  int
	Line string
}

// parseBaselines reads the list: `path<TAB>max rows<TAB>line`, `#` comment lines and blank lines ignored.
func parseBaselines(text string) (map[string]baselineRow, error) {
	out := map[string]baselineRow{}
	for i, line := range strings.Split(normNL(text), "\n") {
		if strings.TrimSpace(line) == "" || strings.HasPrefix(line, "#") {
			continue
		}
		f := strings.SplitN(line, "\t", 3)
		if len(f) != 3 || strings.TrimSpace(f[0]) == "" || strings.TrimSpace(f[2]) == "" {
			return nil, fmt.Errorf("%s:%d: want `path<TAB>max rows<TAB>PM or owner line`", baselinesFile, i+1)
		}
		n, err := strconv.Atoi(strings.TrimSpace(f[1]))
		if err != nil || n < 0 {
			return nil, fmt.Errorf("%s:%d: max rows %q is not a number", baselinesFile, i+1, f[1])
		}
		if _, dup := out[f[0]]; dup {
			return nil, fmt.Errorf("%s:%d: %s is listed twice", baselinesFile, i+1, f[0])
		}
		out[f[0]] = baselineRow{Max: n, Line: strings.TrimSpace(f[2])}
	}
	return out, nil
}

// baselineRows is the number of rows of a baseline file: the lines that are neither blank nor `#` comments.
func baselineRows(text string) int {
	n := 0
	for _, l := range strings.Split(normNL(text), "\n") {
		if strings.TrimSpace(l) != "" && !strings.HasPrefix(l, "#") {
			n++
		}
	}
	return n
}

// judgeNewBaseline is the verdict on a baseline file this change creates (no merge-base copy): it must be listed and
// within its max. list is the allow-list text (listOK false: there is none).
func judgeNewBaseline(rule, file, head, list string, listOK bool) []Finding {
	mk := func(msg, fix string) []Finding {
		return []Finding{{File: file, Rule: rule, Msg: msg, Fix: fix}}
	}
	if !listOK {
		return mk("a new baseline file and no "+baselinesFile+" to allow it", "fix the findings instead of baselining them")
	}
	rows, err := parseBaselines(list)
	if err != nil {
		return mk(err.Error(), "repair "+baselinesFile)
	}
	row, ok := rows[file]
	if !ok {
		return mk(file+" is a new baseline and is not in "+baselinesFile+" (a baseline missing at the merge base is a free first write)",
			"fix the findings instead of baselining them; a baseline the PM or owner allows is a row in "+baselinesFile+" merged in an earlier change")
	}
	if n := baselineRows(head); n > row.Max {
		return mk(fmt.Sprintf("%s is created with %d rows; %s allows at most %d (%s)", file, n, baselinesFile, row.Max, row.Line),
			"fix findings until the file has at most "+strconv.Itoa(row.Max)+" rows")
	}
	return nil
}

// baselineAtMergeBase reads a baseline at the merge base. mb is nil when the merge base has no copy (the change
// creates it); then the findings say whether the creation is allowed. headHas false: no file at HEAD either, nothing to judge.
func baselineAtMergeBase(ctx context.Context, e *Env, rule, file, head string, headHas bool) (mb *string, extra []Finding, err error) {
	txt, ok, err := mergeBaseText(ctx, e, file)
	if err != nil {
		return nil, nil, err
	}
	if ok {
		return &txt, nil, nil
	}
	if !headHas {
		return nil, nil, nil
	}
	list, listOK, err := mergeBaseText(ctx, e, baselinesFile)
	if err != nil {
		return nil, nil, err
	}
	if !listOK {
		if b, rerr := e.Read(ctx, baselinesFile); rerr == nil {
			list, listOK = normNL(string(b)), true
		}
	}
	return nil, judgeNewBaseline(rule, file, head, list, listOK), nil
}
