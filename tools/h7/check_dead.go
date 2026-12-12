package main

import (
	"context"
	"fmt"
	"sort"
	"strings"
	"time"
)

// dead (#752, S6 of #734; port of git:archive/gate-pre-h7:gate/crates/checks/src/integ/dead.rs, #120): symbols nothing reaches. The analysis link
// (analysis_link.go: ld --gc-sections with the assembly's names as roots) lists what it discarded per flavour.
//
// A symbol is dead when it is discarded in EVERY flavour that compiles it; one discarded in one flavour but reached in
// another may be flavour-gated, so it is info only. A flavour "compiles" a symbol when it defines it. Findings are keyed
// by name; a compiler-numbered `x.7` is keyed by stem, flavours and count (`x.N@flavours`, ` #k` for the k-th), so a
// renumbering is free and a second dead symbol of the stem is new. A symbol only a tool reads by name is live although
// the link cannot see it: tests/integ_dead_allow.txt lists it as `symbol<TAB>file<TAB>why`; the row is stale (FAIL) when
// the file is gone or no longer names the symbol, or no flavour discards it any more. The rest goes through the
// shrink-only tests/integ_dead_baseline.txt.

const (
	deadBaseline = "tests/integ_dead_baseline.txt"
	deadAllow    = "tests/integ_dead_allow.txt"
)

func init() {
	registerCheck(&Check{
		ID:     "dead",
		Short:  "no function or object that the analysis link (ld --gc-sections) discards in every flavour, against a shrink-only baseline",
		Rule:   "D-arch-18 check 3, #120, #752",
		Inputs: []string{"src/**", deadBaseline, deadAllow},
		Budget: 60 * time.Second,
		Run:    checkDead,
	})
}

type deadAllowRow struct{ File, Why string }

func parseDeadAllow(text string) (map[string]deadAllowRow, error) {
	out := map[string]deadAllowRow{}
	for n, l := range strings.Split(text, "\n") {
		if strings.TrimSpace(l) == "" || strings.HasPrefix(l, "#") {
			continue
		}
		f := strings.Split(l, "\t")
		for i := range f {
			f[i] = strings.TrimSpace(f[i])
		}
		if len(f) != 3 {
			return nil, fmt.Errorf("%s:%d: want `symbol<TAB>file<TAB>why`", deadAllow, n+1)
		}
		if f[0] == "" || f[1] == "" || f[2] == "" {
			return nil, fmt.Errorf("%s:%d: symbol, file and why must all be written", deadAllow, n+1)
		}
		if _, dup := out[f[0]]; dup {
			return nil, fmt.Errorf("%s:%d: %s is listed twice", deadAllow, n+1, f[0])
		}
		out[f[0]] = deadAllowRow{f[1], f[2]}
	}
	return out, nil
}

func hasWord(text, word string) bool {
	id := func(c byte) bool { return isASCIIWord(c) }
	for i := 0; ; {
		j := strings.Index(text[i:], word)
		if j < 0 {
			return false
		}
		j += i
		end := j + len(word)
		if (j == 0 || !id(text[j-1])) && (end >= len(text) || !id(text[end])) {
			return true
		}
		i = j + 1
	}
}

// deadStale are the allow rows that no longer hold.
func deadStale(ctx context.Context, t *fileTree, allow map[string]deadAllowRow, listed map[string]bool) []Finding {
	var out []Finding
	syms := make([]string, 0, len(allow))
	for s := range allow {
		syms = append(syms, s)
	}
	sort.Strings(syms)
	bad := func(msg, fix string) { out = append(out, Finding{File: deadAllow, Rule: "dead", Msg: msg, Fix: fix}) }
	for _, sym := range syms {
		file := allow[sym].File
		parts := strings.Split(file, "/")
		inside := !strings.HasPrefix(file, "/") && !strings.Contains(file, ":") && !hasDotDot(parts)
		switch {
		case !inside:
			bad(sym+": "+file+" is not a path inside the tree", "write the reader as a path relative to the repository")
		case !t.set[file]:
			bad(sym+": cannot read "+file, "delete the row")
		default:
			txt, err := t.Text(ctx, file)
			switch {
			case err != nil:
				bad(sym+": cannot read "+file+" ("+err.Error()+")", "delete the row")
			case !hasWord(txt, sym):
				bad(sym+": "+file+" no longer names it", "delete the row")
			case !listed[sym]:
				bad(sym+" is not discarded by any analysis link now", "delete the row")
			}
		}
	}
	return out
}

func hasDotDot(parts []string) bool {
	for _, p := range parts {
		if p == ".." {
			return true
		}
	}
	return false
}

// deadClassify: dead = symbol to the flavours naming it (every flavour that compiles it discards it); gated = discarded in
// some flavour that compiles it but reached in another that compiles it.
func deadClassify(rs []*analysisRes) (dead map[string][]string, gated map[string]bool) {
	dead, gated = map[string][]string{}, map[string]bool{}
	gc := make([]map[string]bool, len(rs))
	defs := make([]map[string]bool, len(rs))
	listed := map[string]bool{}
	for i, r := range rs {
		gc[i], defs[i] = map[string]bool{}, map[string]bool{}
		for _, s := range r.GC {
			gc[i][s] = true
			listed[s] = true
		}
		for _, s := range r.Defs {
			defs[i][s] = true
		}
	}
	for s := range listed {
		compiles, named := 0, []string(nil)
		for i, r := range rs {
			if defs[i][s] || gc[i][s] {
				compiles++
			}
			if gc[i][s] {
				named = append(named, r.Flavour)
			}
		}
		sort.Strings(named)
		if len(named) == compiles {
			dead[s] = named
		} else {
			gated[s] = true
		}
	}
	return dead, gated
}

// deadStem is the symbol without the compiler's `.N` counter: GCC numbers a file-local static (`pm0.7`) in the order it
// emits them, so unrelated code moves the number (#251).
func deadStem(sym string) (string, bool) {
	i := strings.LastIndexByte(sym, '.')
	if i <= 0 || i == len(sym)-1 || strings.Trim(sym[i+1:], "0123456789") != "" {
		return "", false
	}
	return sym[:i], true
}

// deadKeyed is the baseline rows of the dead symbols.
func deadKeyed(dead map[string][]string) map[string]setFinding {
	names := make([]string, 0, len(dead))
	for s := range dead {
		names = append(names, s)
	}
	sort.Strings(names)
	seen := map[string]int{}
	out := map[string]setFinding{}
	for _, s := range names {
		fl := strings.Join(dead[s], ",")
		why := "unreached in " + fl
		key := s
		if st, ok := deadStem(s); ok {
			base := st + ".N@" + fl
			seen[base]++
			key = base
			if seen[base] > 1 {
				key = fmt.Sprintf("%s #%d", base, seen[base])
			}
		}
		out[key] = setFinding{Why: why}
	}
	return out
}

func checkDead(ctx context.Context, e *Env) ([]Finding, error) {
	t, err := treeOf(ctx, e)
	if err != nil {
		return nil, err
	}
	rs, err := analysisOf(ctx, e)
	if err != nil {
		return nil, err
	}
	allow := map[string]deadAllowRow{}
	if t.set[deadAllow] {
		txt, err := t.Text(ctx, deadAllow)
		if err != nil {
			return nil, err
		}
		if g, err := shrinkGuard(ctx, e, "dead", deadAllow, txt, true); err != nil {
			return nil, err
		} else if len(g) > 0 {
			return g, nil
		}
		if allow, err = parseDeadAllow(txt); err != nil {
			return []Finding{{File: deadAllow, Rule: "dead", Msg: err.Error(), Fix: "write rows as symbol<TAB>file<TAB>why"}}, nil
		}
	}
	dead, _ := deadClassify(rs)
	listed := map[string]bool{}
	for _, r := range rs {
		for _, s := range r.GC {
			listed[s] = true
		}
	}
	if bad := deadStale(ctx, t, allow, listed); len(bad) > 0 {
		return bad, nil
	}
	for s := range dead {
		if _, ok := allow[s]; ok {
			delete(dead, s)
		}
	}
	return runSetBaseline(ctx, e, t, "dead", deadBaseline, deadKeyed(dead),
		"no linked code or assembly reaches it: delete the symbol, or move it to the host tool that reads it (a tool-read symbol goes in "+deadAllow+")")
}
