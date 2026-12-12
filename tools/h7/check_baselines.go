package main

import (
	"context"
	"fmt"
	"regexp"
	"strings"
	"time"
)

// baselines (#757 review): every baseline or allow-list path the Go code names must be a row of
// tools/h7/data/baselines.txt as it stands at the merge base, so renaming a path constant cannot give a file a free
// first write. A row the merge base has keeps its path (unless the file itself is gone) and its max may not rise.
// With no list at the merge base (the change that creates it) the HEAD list is the reference.

var baselinePathRe = regexp.MustCompile(`"(tests/[A-Za-z0-9_./-]*(?:baseline|allow)[A-Za-z0-9_.-]*\.txt)"`)

func init() {
	registerCheck(&Check{
		ID:     "baselines",
		Short:  "every baseline path the code names is listed in baselines.txt at the merge base; a row keeps its path and its max",
		Rule:   "#757 review, D-proc-124",
		Inputs: []string{"tools/h7/*.go", baselinesFile},
		Budget: 5 * time.Second,
		Run:    checkBaselines,
	})
}

func checkBaselines(ctx context.Context, e *Env) ([]Finding, error) {
	t, err := treeOf(ctx, e)
	if err != nil {
		return nil, err
	}
	mk := func(file, msg, fix string) Finding { return Finding{File: file, Rule: "baselines", Msg: msg, Fix: fix} }
	headText := ""
	if t.set[baselinesFile] {
		if headText, err = t.Text(ctx, baselinesFile); err != nil {
			return nil, err
		}
	}
	head, herr := parseBaselines(headText)
	if herr != nil {
		return []Finding{mk(baselinesFile, herr.Error(), "repair "+baselinesFile)}, nil
	}
	refText, refOK, err := mergeBaseText(ctx, e, baselinesFile)
	if err != nil {
		return nil, err
	}
	ref := head
	if refOK {
		if ref, err = parseBaselines(refText); err != nil {
			return []Finding{mk(baselinesFile, "at the merge base: "+err.Error(), "repair "+baselinesFile)}, nil
		}
	}
	var paths []string
	for _, p := range t.Under("tools/h7", ".go") {
		if strings.Count(p, "/") == 2 && !strings.HasSuffix(p, "_test.go") {
			paths = append(paths, p)
		}
	}
	if err := t.Prefetch(ctx, paths); err != nil {
		return nil, err
	}
	var out []Finding
	seen := map[string]bool{}
	for _, p := range paths {
		src, err := t.Text(ctx, p)
		if err != nil {
			return nil, err
		}
		for _, m := range baselinePathRe.FindAllStringSubmatch(src, -1) {
			if _, ok := ref[m[1]]; !ok && !seen[m[1]] {
				out = append(out, mk(p, fmt.Sprintf("%s names the baseline %s, which is not in %s at the merge base", p, m[1], baselinesFile),
					"keep the path the list has; a new baseline is a row the PM or owner merges first"))
			}
			seen[m[1]] = true
		}
	}
	if refOK {
		for _, k := range sortedStrKeys(ref) {
			h, ok := head[k]
			switch {
			case !ok && t.set[k]:
				out = append(out, mk(baselinesFile, "the row of "+k+" was removed or renamed while the file is still there", "restore the row"))
			case ok && h.Max > ref[k].Max:
				out = append(out, mk(baselinesFile, fmt.Sprintf("the max of %s rose from %d to %d (a baseline only shrinks)", k, ref[k].Max, h.Max), "restore the max"))
			}
		}
	}
	return out, nil
}
