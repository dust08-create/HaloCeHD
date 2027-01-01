package main

import (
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
// are all findings. The list only shrinks. Not ported: the literal-733 note (information, never a failure).

const meterExceptions = "tools/h7/data/meter_exceptions.tsv"

var (
	meterModule  = setOf("src/pf.h", "src/pf.c", "src/pf_q.h")
	meterWords   = sxStrs{"rdtsc", "rdpmc", "wrmsr", "__builtin_ia32_rdtsc", "__builtin_ia32_rdpmc", "__rdtsc"}
	meterClasses = setOf("asm-only", "c", "clock")
)

func init() {
	registerCheck(&Check{
		ID:     "meter",
		Short:  "rdtsc / rdpmc / wrmsr only in the profiling module, else on the shrink-only exception list",
		Rule:   "D-arch-86, D-arch-93, D-proc-124",
		Inputs: sxStrs{"src/**/*.c", "src/**/*.h", "src/**/*.asm", "src/**/*.inc", meterExceptions},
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
func meterSites(files sxStrMap) sxIntMap {
	out := sxIntMap{}
	for rel, text := range files {
		if meterModule[rel] {
			continue
		}
		asm := sxHasSuffix(rel, ".asm") || sxHasSuffix(rel, ".inc")
		n := 0
		if !asm { // the comments are blanked, the strings kept: C inline asm spells the instruction in one
			text = meterMaskC(text)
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

func meterMaskC(text string) string {
	return sxCMaskRe.ReplaceAllStringFunc(text, func(s string) string {
		if s[0] == '/' {
			return sxBlank(s)
		}
		return s
	})
}

func meterLoadSrc(ctx xctx, e *Env, f1 string, exts ...string) (sxStrMap, string, error) {
	t, err := treeOf(ctx, e)
	if err != nil {
		return nil, "", err
	}
	paths := t.Under("src", exts...)
	if err = t.Prefetch(ctx, paths); err != nil {
		return nil, "", err
	}
	files := sxStrMap{}
	for _, p := range paths {
		if files[p], err = t.Text(ctx, p); err != nil {
			return nil, "", err
		}
	}
	var s string
	if f1 != "" && t.set[f1] {
		s, err = t.Text(ctx, f1)
	}
	return files, s, err
}

// parseMeterList reads the exception list; a line that does not parse is returned as a finding.
func parseMeterList(text string) (sxIntMap, sxFindings) {
	list := sxIntMap{}
	var bad sxFindings
	for _, ln := range dataLines(text, xtr, false) {
		f := strings.Split(ln.text, "\t")
		n, err := 0, error(nil)
		if len(f) == 3 {
			n, err = strconv.Atoi(xtr(f[2]))
		}
		if len(f) != 3 || err != nil || n < 0 || !meterClasses[f[1]] {
			fnd := *hwFail(meterExceptions, "meter", "not `path<TAB>asm-only|c|clock<TAB>sites`: "+ln.text,
				"write the line as path, TAB, class (asm-only, c or clock), TAB, the site count")
			fnd.Line = ln.no
			bad = append(bad, fnd)
			continue
		}
		list[f[0]] += n
	}
	return list, bad
}

func judgeMeter(sites, list sxIntMap, bad sxFindings) sxFindings {
	out := append(sxFindings(nil), bad...)
	for _, p := range slices.Sorted(maps.Keys(sites)) {
		n := sites[p]
		if maxSites, ok := list[p]; !ok {
			out = append(out, *hwFail(p, "meter",
				xsp("NEW: %d rdtsc/rdpmc/wrmsr site(s), not on the exception list", n),
				"read the clock through the profiling module (src/pf.h: pf_now, pf_clk); the list in "+meterExceptions+" only shrinks, it does not take new files"))
		} else if n > maxSites {
			out = append(out, *hwFail(p, "meter",
				xsp("GREW: %d site(s), the list says %d", n, maxSites),
				"remove the new rdtsc/rdpmc/wrmsr site and use the profiling module (src/pf.h)"))
		}
	}
	for _, p := range slices.Sorted(maps.Keys(list)) {
		if _, ok := sites[p]; !ok {
			out = append(out, *hwFail(meterExceptions, "meter",
				xsp("STALE %s: listed with %d site(s), none left", p, list[p]),
				"delete that line from "+meterExceptions))
		}
	}
	return out
}

func checkMeter(ctx xctx, e *Env) (sxFindings, error) {
	files, listText, err := meterLoadSrc(ctx, e, meterExceptions, ".c", ".h", ".asm", ".inc")
	if err != nil {
		return nil, err
	}
	list, bad := parseMeterList(listText)
	return judgeMeter(meterSites(files), list, bad), nil
}
