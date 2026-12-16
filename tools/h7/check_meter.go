package main

import (
	"context"
	"fmt"
	"maps"
	"slices"
	"strconv"
	"strings"
)

// meter (#317 S0 = #326, D-arch-86, D-arch-93, D-arch-94; ported from git:archive/gate-pre-h7:gate/crates/archcheck/src/meter.rs): every
// rdtsc / rdpmc / wrmsr site (also __builtin_ia32_rdtsc, __builtin_ia32_rdpmc, __rdtsc) under src/ outside the
// profiling module (src/pf.h, src/pf.c, src/pf_q.h) is listed in tools/h7/data/meter_exceptions.tsv
// (`path<TAB>class<TAB>sites`, class asm-only, c or clock). D-proc-124: the Rust twin only warned; here a file not
// on the list, a file with more sites than its line says, a line with no site left and a line that does not parse
// are all findings. The list only shrinks. Not ported: the literal-733 note (information, never a failure) and the
// lever rule over lr_tab (slice S8, `lever`).

const meterExceptions = "tools/h7/data/meter_exceptions.tsv"

var (
	meterModule  = map[string]bool{"src/pf.h": true, "src/pf.c": true, "src/pf_q.h": true}
	meterWords   = []string{"rdtsc", "rdpmc", "wrmsr", "__builtin_ia32_rdtsc", "__builtin_ia32_rdpmc", "__rdtsc"}
	meterClasses = map[string]bool{"asm-only": true, "c": true, "clock": true}
)

// reuseMaskComments blanks the comments and keeps the string and character literals: C inline asm spells an
// instruction in a string, and the check must see it.
func reuseMaskComments(text string) string {
	return sxCMaskRe.ReplaceAllStringFunc(text, func(s string) string {
		if s[0] == '/' {
			return sxBlank(s)
		}
		return s
	})
}

func init() {
	registerCheck(&Check{
		ID:     "meter",
		Short:  "rdtsc / rdpmc / wrmsr only in the profiling module, else on the shrink-only exception list",
		Rule:   "D-arch-86, D-arch-93, D-proc-124",
		Inputs: []string{"src/**/*.c", "src/**/*.h", "src/**/*.asm", "src/**/*.inc", meterExceptions},
		Run:    checkMeter,
	})
}

// meterCount counts needle in line as a whole word (no letter, digit or underscore on either side), ASCII case-folded.
func meterCount(line, needle string) int {
	low := strings.ToLower(line)
	n, from := 0, 0
	for {
		k := strings.Index(low[from:], needle)
		if k < 0 {
			return n
		}
		at := from + k
		before := at > 0 && isASCIIWord(low[at-1])
		after := at+len(needle) < len(low) && isASCIIWord(low[at+len(needle)])
		if !before && !after {
			n++
		}
		from = at + len(needle)
	}
}

// meterSites counts the meter sites per file over the given sources (path to text).
func meterSites(files map[string]string) map[string]int {
	out := map[string]int{}
	for rel, text := range files {
		if meterModule[rel] {
			continue
		}
		asm := strings.HasSuffix(rel, ".asm") || strings.HasSuffix(rel, ".inc")
		n := 0
		if !asm { // the comments are blanked, the strings kept: C inline asm spells the instruction in one
			text = reuseMaskComments(text)
		}
		for _, line := range strings.Split(text, "\n") {
			if asm { // ; to the end of the line
				line, _, _ = strings.Cut(line, ";")
			}
			for _, w := range meterWords {
				n += meterCount(line, w)
			}
		}
		if n > 0 {
			out[rel] = n
		}
	}
	return out
}

type meterRow struct {
	Class string
	Sites int
}

// parseMeterList reads the exception list; a line that does not parse is returned as a finding.
func parseMeterList(text string) (map[string]meterRow, []Finding) {
	list := map[string]meterRow{}
	var bad []Finding
	for i, line := range strings.Split(text, "\n") {
		l := strings.TrimSpace(line)
		if l == "" || strings.HasPrefix(l, "#") {
			continue
		}
		f := strings.Split(l, "\t")
		n, err := 0, error(nil)
		if len(f) == 3 {
			n, err = strconv.Atoi(strings.TrimSpace(f[2]))
		}
		if len(f) != 3 || err != nil || n < 0 || !meterClasses[f[1]] {
			bad = append(bad, Finding{File: meterExceptions, Line: i + 1, Rule: "meter",
				Msg: "not `path<TAB>asm-only|c|clock<TAB>sites`: " + l, Fix: "write the line as path, TAB, class (asm-only, c or clock), TAB, the site count"})
			continue
		}
		list[f[0]] = meterRow{f[1], n}
	}
	return list, bad
}

func judgeMeter(sites map[string]int, list map[string]meterRow, bad []Finding) []Finding {
	out := append([]Finding(nil), bad...)
	paths := slices.Sorted(maps.Keys(sites))
	for _, p := range paths {
		n := sites[p]
		row, ok := list[p]
		switch {
		case !ok:
			out = append(out, Finding{File: p, Rule: "meter", Msg: fmt.Sprintf("NEW: %d rdtsc/rdpmc/wrmsr site(s), not on the exception list", n),
				Fix: "read the clock through the profiling module (src/pf.h: pf_now, pf_clk); the list in " + meterExceptions + " only shrinks, it does not take new files"})
		case n > row.Sites:
			out = append(out, Finding{File: p, Rule: "meter", Msg: fmt.Sprintf("GREW: %d site(s), the list says %d", n, row.Sites),
				Fix: "remove the new rdtsc/rdpmc/wrmsr site and use the profiling module (src/pf.h)"})
		}
	}
	listed := slices.Sorted(maps.Keys(list))
	for _, p := range listed {
		if _, ok := sites[p]; !ok {
			out = append(out, Finding{File: meterExceptions, Rule: "meter", Msg: fmt.Sprintf("STALE %s: listed with %d site(s), none left", p, list[p].Sites),
				Fix: "delete that line from " + meterExceptions})
		}
	}
	return out
}

func checkMeter(ctx context.Context, e *Env) ([]Finding, error) {
	t, err := treeOf(ctx, e)
	if err != nil {
		return nil, err
	}
	paths := t.Under("src", ".c", ".h", ".asm", ".inc")
	if err := t.Prefetch(ctx, paths); err != nil {
		return nil, err
	}
	files := map[string]string{}
	for _, p := range paths {
		if files[p], err = t.Text(ctx, p); err != nil {
			return nil, err
		}
	}
	listText := ""
	if t.set[meterExceptions] {
		if listText, err = t.Text(ctx, meterExceptions); err != nil {
			return nil, err
		}
	}
	list, bad := parseMeterList(listText)
	return judgeMeter(meterSites(files), list, bad), nil
}
