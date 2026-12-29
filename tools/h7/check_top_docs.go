package main

import (
	"context"
	"regexp"
	"strings"
)

// top-docs (#862, #1267, #1407): prevents docs/CONTRACT_CARD.md from carrying retired claims or falling behind coupled tool/recipe changes.
func init() {
	registerCheck(&Check{
		ID:     "top-docs",
		Rule:   "#862",
		Run:    checkTopDocs,
		Short:  "docs/CONTRACT_CARD.md has no retired claims, stays <= 50 lines, and coupled tool/recipe edits sync it",
		Inputs: []string{topDocFile, "src/recipe/kernel.tsv", "tools/h7/cmd_merge.go", "tools/xbx/cmd_launch.go", "tools/xbx/cmd_reboot.go", "tools/xbx/cmd_install.go"},
	})
}

const (
	topDocFile = "docs/CONTRACT_CARD.md"
	pmMaxLines = 50
)

type staleRule struct {
	re  *regexp.Regexp
	why string
}

var topDocStaleRules = []staleRule{
	{regexp.MustCompile(`models\.tsv`), "replaced by GitHub PR reviews (APPROVED / REVIEW: OK)"},
	{regexp.MustCompile(`(?i)refuses while our own kernel runs`), "fixed in #1154"},
	{regexp.MustCompile(`(?i)launch.*restart the whole Xbox`), "removed in #1164"},
	{regexp.MustCompile(`(?i)reboot.*restart the whole Xbox`), "removed in #1164"},
	{regexp.MustCompile(`(?i)One kernel for dev, playtest and release`), "superseded by split OXOS kernels (#763/task-364)"},
}

var topDocCoupledFiles = setOf(
	"src/recipe/kernel.tsv",
	"tools/h7/cmd_merge.go",
	"tools/xbx/cmd_launch.go",
	"tools/xbx/cmd_reboot.go",
	"tools/xbx/cmd_install.go",
)

func topDocFinding(file string, line int, msg, fix string) Finding {
	return Finding{File: file, Line: line, Rule: "top-docs", Msg: msg, Fix: fix}
}

func judgeTopDocStale(file, text string) []Finding {
	norm := strings.ReplaceAll(text, "\r\n", "\n")
	lines := strings.Split(norm, "\n")
	if len(lines) > 0 && lines[len(lines)-1] == "" {
		lines = lines[:len(lines)-1]
	}
	var out []Finding
	for i, ln := range lines {
		for _, r := range topDocStaleRules {
			if r.re.MatchString(ln) {
				out = append(out, topDocFinding(file, i+1, "retired claim: "+r.re.String(), "remove or update it ("+r.why+")"))
			}
		}
	}
	if file == topDocFile && len(lines) > pmMaxLines {
		out = append(out, topDocFinding(file, len(lines), xsp("docs/CONTRACT_CARD.md has %d lines (limit %d)", len(lines), pmMaxLines), "trim docs/CONTRACT_CARD.md back to <= 50 lines"))
	}
	return out
}

func judgeTopDocCoupled(changes []Change) []Finding {
	if len(changes) == 0 {
		return nil
	}
	var hit []string
	for _, ch := range changes {
		if ch.Path == topDocFile {
			return nil
		}
		if topDocCoupledFiles[ch.Path] {
			hit = append(hit, ch.Path)
		}
	}
	var out []Finding
	for _, p := range hit {
		out = append(out, topDocFinding(p, 0, "coupled-doc trigger without docs/CONTRACT_CARD.md in the diff",
			"update docs/CONTRACT_CARD.md, or add a No-Doc-Change: line to the commit"))
	}
	return out
}

func noDocChange(ctx context.Context, e *Env) bool {
	if e.MergeBase == "" {
		return false
	}
	out, err := e.Git(ctx, "log", "--format=%B", e.MergeBase+"..HEAD", "--")
	return err == nil && strings.Contains(string(out), "No-Doc-Change:")
}

func checkTopDocs(ctx context.Context, e *Env) ([]Finding, error) {
	var out []Finding
	if b, err := e.Read(ctx, topDocFile); err == nil {
		out = append(out, judgeTopDocStale(topDocFile, string(b))...)
	}
	if c := judgeTopDocCoupled(e.Changes); len(c) > 0 && !noDocChange(ctx, e) {
		out = append(out, c...)
	}
	return out, nil
}
