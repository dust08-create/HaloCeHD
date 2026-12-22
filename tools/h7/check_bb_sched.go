package main

import (
	"cmp"
	"maps"
	"slices"
	"strconv"
	"strings"
)

// bb-sched (#1153, backbone.md, scheduler.md): static scheduler DAG & registry
// scanner modeled on check_meter.go. Enforces:
//   - reg: central sched_pass_t definitions live in src/sched.c (or shrink-only list)
//   - dag: static dependency acyclicity across declared pass dependencies
//   - group: atomic_group members agree on can_defer (casters/receivers never split)
//   - alias: aliased memory regions shared across passes require an ordering barrier
//   - orphan: declared sched_pass_t symbols never passed to sched_pass_register()

const bbSchedExceptions = "tools/h7/data/sched_exceptions.tsv"

type bbSchedKey struct{ path, class string }

type bbPassDecl struct {
	name, file, group, canDefer, alias string
	deps                               []string
	barrier                            bool
}

var (
	bbSchedModule  = setOf("src/sched.c", "src/sched_contract.h")
	bbSchedClasses = setOf("reg", "dag", "group", "alias", "orphan")
	bbSchedHdrRe   = sxRe(`\bsched_pass_t\s+([A-Za-z_][A-Za-z0-9_]*)\s*=\s*\{`)
	bbSchedPassDef = sxRe(`\bsched_pass_t\s+[A-Za-z_][A-Za-z0-9_]*\b`)
	bbSchedDepsRe  = sxRe(`\.\s*deps\s*=\s*\{([^}]*)\}`)
	bbSchedRegCall = sxRe(`\bsched_pass_register\s*\(\s*&?\s*([A-Za-z_][A-Za-z0-9_]*)`)
	bbSchedBarRe   = sxRe(`\b(barrier|SCHED_BARRIER|mem_barrier|sched_barrier)\b`)
	bbSchedFieldRe = sxRe(`\.\s*(atomic_group|can_defer|alias_region)\s*=\s*([^,}\s]+)`)
)

func init() {
	registerCheck(&Check{
		ID:     "bb-sched",
		Short:  "scheduler DAG acyclicity, central sched_pass_t registry, atomic_group can_defer, alias barriers, and orphan passes",
		Rule:   "#1153, backbone.md, scheduler.md",
		Inputs: sxStrs{"src/**/*.c", "src/**/*.h", bbSchedExceptions},
		Run:    checkBBSched,
	})
}

func bbSchedParseDecls(rel, masked string) []bbPassDecl {
	var out []bbPassDecl
	for _, m := range bbSchedHdrRe.FindAllStringSubmatchIndex(masked, -1) {
		start, depth, end := m[1]-1, 0, -1
		for i := start; i < len(masked) && end < 0; i++ {
			if masked[i] == '{' {
				depth++
			} else if masked[i] == '}' {
				depth--
				if depth == 0 {
					end = i
				}
			}
		}
		if end < 0 {
			continue
		}
		body := masked[start+1 : end]
		d := bbPassDecl{name: masked[m[2]:m[3]], file: rel, barrier: bbSchedBarRe.MatchString(body)}
		for _, f := range bbSchedFieldRe.FindAllStringSubmatch(body, -1) {
			switch f[1] {
			case "atomic_group":
				d.group = f[2]
			case "can_defer":
				d.canDefer = f[2]
			case "alias_region":
				d.alias = f[2]
			}
		}
		if dm := bbSchedDepsRe.FindStringSubmatch(body); dm != nil {
			for _, tok := range strings.Split(dm[1], ",") {
				if tok = xtr(tok); tok != "" && tok != "0" && tok != "NULL" {
					d.deps = append(d.deps, tok)
				}
			}
		}
		out = append(out, d)
	}
	return out
}

func bbSchedCycles(adj map[string]sxStrs) int {
	state, count := sxIntMap{}, 0
	var dfs func(string)
	dfs = func(u string) {
		state[u] = 1
		for _, v := range adj[u] {
			if state[v] == 1 {
				count++
			} else if state[v] == 0 {
				dfs(v)
			}
		}
		state[u] = 2
	}
	for _, u := range slices.Sorted(maps.Keys(adj)) {
		if state[u] == 0 {
			dfs(u)
		}
	}
	return count
}

func bbSchedReach(adj map[string]sxStrs, src, dst string) bool {
	seen, stack := sxSet{}, sxStrs{src}
	for len(stack) > 0 {
		u := stack[len(stack)-1]
		stack = stack[:len(stack)-1]
		for _, v := range adj[u] {
			if v == dst {
				return true
			}
			if !seen[v] {
				seen[v] = true
				stack = append(stack, v)
			}
		}
	}
	return false
}

func bbSchedSites(files sxStrMap) map[bbSchedKey]int {
	counts := map[bbSchedKey]int{}
	var decls []bbPassDecl
	registered := sxSet{}
	for _, rel := range slices.Sorted(maps.Keys(files)) {
		masked := bbMemMaskC(files[rel])
		if !bbSchedModule[rel] {
			if n := len(bbSchedPassDef.FindAllStringIndex(masked, -1)); n > 0 {
				counts[bbSchedKey{rel, "reg"}] += n
			}
		}
		decls = append(decls, bbSchedParseDecls(rel, masked)...)
		for _, m := range bbSchedRegCall.FindAllStringSubmatch(masked, -1) {
			registered[m[1]] = true
		}
	}
	adj := map[string]sxStrs{}
	groups := map[string][]bbPassDecl{}
	aliases := map[string][]bbPassDecl{}
	for _, d := range decls {
		adj[d.name] = append(adj[d.name], d.deps...)
		if d.group != "" && d.group != "0" && d.group != "SCHED_GROUP_NONE" {
			groups[d.group] = append(groups[d.group], d)
		}
		if d.alias != "" && d.alias != "0" && d.alias != "NULL" {
			aliases[d.alias] = append(aliases[d.alias], d)
		}
		if !registered[d.name] && !bbSchedModule[d.file] {
			counts[bbSchedKey{d.file, "orphan"}]++
		}
	}
	if n := bbSchedCycles(adj); n > 0 {
		counts[bbSchedKey{"src/sched.c", "dag"}] = n
	}
	for _, g := range slices.Sorted(maps.Keys(groups)) {
		ms := groups[g]
		for _, m := range ms[1:] {
			if m.canDefer != ms[0].canDefer {
				counts[bbSchedKey{m.file, "group"}]++
			}
		}
	}
	for _, a := range slices.Sorted(maps.Keys(aliases)) {
		ms := aliases[a]
		for i := 0; i < len(ms); i++ {
			for j := i + 1; j < len(ms); j++ {
				p1, p2 := ms[i], ms[j]
				if p1.barrier || p2.barrier || bbSchedReach(adj, p1.name, p2.name) || bbSchedReach(adj, p2.name, p1.name) {
					continue
				}
				counts[bbSchedKey{p2.file, "alias"}]++
			}
		}
	}
	return counts
}

func parseBBSchedList(text string) (map[bbSchedKey]int, sxFindings) {
	list := map[bbSchedKey]int{}
	var bad sxFindings
	for _, ln := range dataLines(text, xtr, false) {
		f := strings.Split(ln.text, "\t")
		n, err := 0, error(nil)
		if len(f) == 3 {
			n, err = strconv.Atoi(xtr(f[2]))
		}
		if len(f) != 3 || err != nil || n < 0 || !bbSchedClasses[f[1]] {
			fnd := *hwFail(bbSchedExceptions, "bb-sched", "not `path<TAB>reg|dag|group|alias|orphan<TAB>sites`: "+ln.text, "write path, TAB, class, TAB, count")
			fnd.Line = ln.no
			bad = append(bad, fnd)
			continue
		}
		list[bbSchedKey{f[0], f[1]}] = n
	}
	return list, bad
}

func bbSchedCmp(a, b bbSchedKey) int { return cmp.Or(strings.Compare(a.path, b.path), strings.Compare(a.class, b.class)) }

func judgeBBSched(sites, list map[bbSchedKey]int, bad sxFindings) sxFindings {
	out := append(sxFindings(nil), bad...)
	for _, k := range slices.SortedFunc(maps.Keys(sites), bbSchedCmp) {
		if maxSites, ok := list[k]; !ok {
			out = append(out, *hwFail(k.path, "bb-sched", xsp("NEW: %d %s violation(s), not on %s", sites[k], k.class, bbSchedExceptions), "register passes in src/sched.c, keep DAG acyclic, align atomic_group can_defer, add alias barriers"))
		} else if sites[k] > maxSites {
			out = append(out, *hwFail(k.path, "bb-sched", xsp("GREW: %d %s violation(s), list says %d", sites[k], k.class, maxSites), "remove new scheduler violation; "+bbSchedExceptions+" only shrinks"))
		}
	}
	for _, k := range slices.SortedFunc(maps.Keys(list), bbSchedCmp) {
		if _, ok := sites[k]; !ok {
			out = append(out, *hwFail(bbSchedExceptions, "bb-sched", xsp("STALE %s %s: listed with %d site(s), none left", k.path, k.class, list[k]), "delete that line from "+bbSchedExceptions))
		}
	}
	return out
}

func checkBBSched(ctx xctx, e *Env) (sxFindings, error) {
	files, listText, _, err := bbLoadSrc(ctx, e, bbSchedExceptions, "", ".c", ".h")
	if err != nil {
		return nil, err
	}
	list, bad := parseBBSchedList(listText)
	return judgeBBSched(bbSchedSites(files), list, bad), nil
}
