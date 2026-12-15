package main

import (
	"context"
	"fmt"
	"maps"
	"os"
	"regexp"
	"slices"
	"sort"
	"strconv"
	"strings"
	"sync"
)

// devcost (#785, D-proc-236; follows #779, D-arch-259/260): a normal dev build and a playtest build carry no test code
// that costs frame time and that release does not have. The check judges the BUILT code, not the spelling: the linked C
// module (objdump, as `isa`) and the nasm listing of the cave, of release, playtest and dev built from the same tree.
//
//  1. Every function release also has: playtest and dev may not hold more instructions, time-stamp reads (rdtsc, rdpmc,
//     rdmsr, wrmsr, a call of a function that is a bare clock), stores to globals or loops than release, except by a line
//     of tools/h7/data/devcost.tsv. Stores to a global that release does not have, time-stamp reads and loops have no
//     tolerance; instruction counts of C get the small tolerance measured below (inlining differs a little per flavour).
//  2. Every function or asm label that only a dev flavour has and that the per-frame code reaches needs a line. The
//     unit is the entry of such a subtree: its line covers the sums of everything dev-only below it.
//  3. In a function on the hot list, a global that dev reads and release does not (release has a constant there) counts
//     as a read and needs the line too.
//
// Hot is derived, never listed: the asm label at the cave start is what the hook at hook_va calls; everything it reaches
// by call or jump is boot code. Every other asm label is a hook the game calls (per frame, per object, per draw) and a
// root; the C functions the asm names (OCC_x) are reached from them, and so is everything those call or take the
// address of. A function only boot code reaches is cold. Calls that cannot be followed (call *x, a function pointer in
// a data table) are listed in the notes, never skipped silently.
//
// The list (columns in the file header) is shrink-only against the merge base: a new line, or a raised number, needs a
// decision ID that no line of the merge base's file has, so it is new in this diff. A line whose function no longer
// exceeds is stale and fails. What this proves: the author named a decision; it does NOT prove that the owner made it
// (read the ID on the ticket), and a line says what is allowed, not that the cost is small (a console number is the
// proof). Limits: code only (a small loop that runs often hides behind a small count; a loop inside a hot function that
// only dev has is a finding by itself); stores through a pointer in a register are not seen; asm loops are not counted
// (asm gets no tolerance, so a new loop shows as instructions); a function pointer in a data table is not followed.

const devcostList = "tools/h7/data/devcost.tsv"

// The tolerance of C instruction counts (see docs/modules/gate.md for the measurement): the compiler inlines a little
// differently per flavour, so a common function may hold up to max(dcTolAbs, dcTolPct % of release's count) more.
const (
	dcTolAbs = 3
	dcTolPct = 1
)

func init() {
	registerCheck(&Check{
		ID:     "devcost",
		Core:   true,
		Short:  "playtest and dev hold no more instructions, time-stamp reads, global stores or loops than release, nor dev-only code on the hot path, unless the list says so",
		Rule:   "D-proc-236, #785",
		Inputs: []string{"src/**", devcostList},
		Needs:  "build",
		Run:    checkDevcost,
	})
}

// ---- the list ----

type dcRow struct {
	Fn, Flavour string
	M           dcM
	Rest        []string // feeds, ticket, decision ID, reason
	Line        int
}

func (r dcRow) did() string { return r.Rest[2] }

// flavs are the flavours the line is for.
func (r dcRow) flavs() []string {
	if r.Flavour == "both" {
		return []string{"dev", "playtest"}
	}
	return []string{r.Flavour}
}

// dcKey is a function in a flavour; dcIndex finds its line.
type dcKey struct{ fn, flav string }

func dcIndex(rows []dcRow) map[dcKey]dcRow {
	out := map[dcKey]dcRow{}
	for _, r := range rows {
		for _, fl := range r.flavs() {
			out[dcKey{r.Fn, fl}] = r
		}
	}
	return out
}

var dcDID = regexp.MustCompile(`^D-[a-z]+-\d+$`)

// parseDcList reads the list; a line that does not parse is returned as a finding.
func parseDcList(text string) (rows []dcRow, bad []Finding) {
	bad = ledgerRows(text, devcostList, "devcost", "write the line as function, flavour (dev|playtest|both), ins, tsc, gw, gwd, vr, loops, feeds, ticket, decision ID, reason (TAB separated; see the header)", 12, func(f []string, line int) string {
		r := dcRow{Fn: f[0], Flavour: f[1], Rest: f[8:], Line: line}
		ok := r.Fn != "" && slices.Contains([]string{"dev", "playtest", "both"}, r.Flavour)
		for k := range r.M {
			n, err := strconv.Atoi(f[2+k])
			ok = ok && err == nil && n >= 0
			r.M[k] = n
		}
		switch {
		case !ok:
			return "function, flavour or a number is wrong"
		case !dcDID.MatchString(r.did()):
			return "`" + r.did() + "` is not a decision ID (D-xxx-N)"
		case f[8] == "" || f[11] == "":
			return "what it feeds and the reason must be written"
		}
		rows = append(rows, r)
		return ""
	})
	return rows, bad
}

// ---- the graph and the hot list ----

// edges are the nodes a function reaches: calls, jumps, addresses taken.
func (fl *dcFlavour) edges(id string) (out []string) {
	if f := fl.Fns[id]; f != nil {
		for _, m := range []map[string]int{f.Calls, f.Refs} {
			for t := range m {
				if fl.Fns[t] != nil {
					out = append(out, t)
				}
			}
		}
	}
	return out
}

// reach is the closure of from over the edges n -> t that follow lets through.
func (fl *dcFlavour) reach(from []string, follow func(n, t string) bool) map[string]bool {
	seen := map[string]bool{}
	for len(from) > 0 {
		n := from[len(from)-1]
		from = from[:len(from)-1]
		if seen[n] {
			continue
		}
		seen[n] = true
		for _, t := range fl.edges(n) {
			if follow(n, t) {
				from = append(from, t)
			}
		}
	}
	return seen
}

// hot is every node the per-frame hooks reach, and the boot closure that is left out of the roots.
func (fl *dcFlavour) hot() (hot, boot map[string]bool) {
	boot = fl.reach([]string{fl.Boot}, func(n, t string) bool { return dcAsm(t) && fl.Fns[n].Calls[t] > 0 })
	var roots []string
	for id := range fl.Fns {
		if dcAsm(id) && !boot[id] {
			roots = append(roots, id)
		}
	}
	// the hook table: the names the data lines of the asm (PATCH, PATCH_D32, dd) hold are the places the game jumps to
	for n := range fl.Hooks {
		if id := dcID(n); fl.Fns[id] != nil {
			roots = append(roots, id)
		}
	}
	// what boot code only takes the address of is a hook it installs: the game calls it later
	for n := range boot {
		for _, t := range fl.edges(n) {
			if fl.Fns[n].Refs[t] > 0 {
				roots = append(roots, t)
			}
		}
	}
	return fl.reach(roots, func(string, string) bool { return true }), boot
}

// clocks are the C functions that are a bare clock: they read the time-stamp counter in a body of at most 12
// instructions (pf_now, a thunk of it). A call of one becomes a time-stamp read of the caller.
func (fl *dcFlavour) clocks() map[string]bool {
	out := map[string]bool{}
	for id, f := range fl.Fns {
		if !dcAsm(id) && f.Tsc > 0 && f.Ins <= 12 {
			out[id] = true
		}
	}
	done := map[*dcFn]bool{} // a function may have two names
	for _, f := range fl.Fns {
		for t, c := range f.Calls {
			if out[t] && !done[f] {
				f.Tsc += c
			}
		}
		done[f] = true
	}
	return out
}

// ---- the metrics ----

// dcM are the numbers of a line, in the order of its columns.
type dcM [6]int

const (
	mIns   = iota
	mTsc   // time-stamp reads
	mGw    // global stores
	mGwd   // stores to a dev-only global
	mVr    // reads of a variable release has as a constant
	mLoops // loops
)

var dcWords = [6]string{"instruction(s)", "time-stamp read(s)", "global store(s)", "store(s) to a dev-only global", "read(s) of a variable release has as a constant", "loop(s)"}

func (m dcM) String() string {
	var p []string
	for i, n := range m {
		if n > 0 {
			p = append(p, fmt.Sprintf("+%d %s", n, dcWords[i]))
		}
	}
	return strings.Join(p, ", ")
}

const dcAll = "ins %d, tsc %d, gw %d, gwd %d, vr %d, loops %d"

func (m dcM) format(f string) string { return fmt.Sprintf(f, m[0], m[1], m[2], m[3], m[4], m[5]) }

func (m dcM) add(o dcM) dcM {
	for i := range m {
		m[i] += o[i]
	}
	return m
}

// over is what m holds more than o, number by number. tol: less the compiler noise in the instruction count.
func (m dcM) over(o dcM, tol bool) dcM {
	for i := range m {
		m[i] = max(m[i]-o[i], 0)
	}
	if tol && m[mIns] <= max(dcTolAbs, o[mIns]*dcTolPct/100) {
		m[mIns] = 0
	}
	return m
}

// dcEffective is the cost of f in fl, compared with the same function g of `of` (the other flavour), with what the compiler
// inlined into it counted: the same code costs the same however it was inlined, so a callee the other flavour may have
// inlined (a call in this side's list and not in the other's, of a function both have; two levels down) is added to it.
func dcEffective(fl, of *dcFlavour, f, g *dcFn) *dcFn {
	e := newDcFn("")
	e.add(f)
	if dcAsm(f.ID) || g == nil {
		return e
	}
	seen := map[string]bool{}
	st := []*dcFn{f}
	for range 2 {
		var next []*dcFn
		for _, p := range st {
			for c := range p.Calls {
				if g.Calls[c] == 0 && !seen[c] && fl.Fns[c] != nil && of.Fns[c] != nil {
					seen[c] = true
					e.add(fl.Fns[c])
					next = append(next, fl.Fns[c])
				}
			}
		}
		st = next
	}
	return e
}

// dcMeasure is f's excess over rel (nil: over nothing, f is the whole cost). rl is release (its set of globals).
func dcMeasure(fl, rl *dcFlavour, f, rel *dcFn, hot bool) dcM {
	ef, er := dcEffective(fl, rl, f, rel), newDcFn("")
	if rel != nil {
		er = dcEffective(rl, fl, rel, f)
	}
	cost := func(e *dcFn) dcM { return dcM{mIns: e.Ins, mTsc: e.Tsc, mGw: dcSum(e.Wr), mLoops: e.Loops} }
	m := cost(ef).over(cost(er), rel != nil && !dcAsm(f.ID))
	for s, c := range ef.Wr {
		if !rl.Syms[s] {
			m[mGwd] += c
		}
	}
	if hot {
		for s, c := range ef.Rd {
			m[mVr] += max(c-er.Rd[s], 0)
		}
	}
	return m
}

// dcItem is one thing that needs a line: a function (common: the excess over release; dev-only: the subtree below an entry).
type dcItem struct {
	Fn   string // as the list names it: the C name, or asm:<label>
	Flav string
	M    dcM
	Subs int // an entry of a dev-only subtree (it exists in no release build): its size; 0 for a common function
}

// dcItems compares one flavour with release; hot is its hot list.
func dcItems(fl, rl *dcFlavour) (items []dcItem, hot map[string]bool) {
	hot, _ = fl.hot()
	for id, f := range fl.Fns {
		if r := rl.Fns[id]; r != nil {
			if m := dcMeasure(fl, rl, f, r, hot[id]); m != (dcM{}) {
				items = append(items, dcItem{Fn: f.listed(), Flav: fl.Name, M: m})
			}
		}
	}
	// dev-only entries on the hot path: nothing calls it, or code release has does
	only := func(id string) bool { return rl.Fns[fl.Fns[id].ID] == nil }
	called, live := map[string]bool{}, map[string]bool{}
	for n := range hot {
		for _, t := range fl.edges(n) {
			called[t] = true
			live[t] = live[t] || !only(n)
		}
	}
	for n := range hot {
		if !only(n) || called[n] && !live[n] {
			continue
		}
		sub := fl.reach([]string{n}, func(_, t string) bool { return hot[t] && only(t) })
		it := dcItem{Fn: fl.Fns[n].listed(), Flav: fl.Name, Subs: len(sub)}
		for s := range sub {
			it.M = it.M.add(dcMeasure(fl, rl, fl.Fns[s], nil, true))
		}
		items = append(items, it)
	}
	sort.Slice(items, func(i, j int) bool { return items[i].Fn < items[j].Fn })
	return items, hot
}

// ---- the judgement ----

type dcIn struct {
	items []dcItem
	list  []dcRow
	bad   []Finding
	base  []dcRow // the merge base's list; nil with hasBs false: none
	hasBs bool
}

const devcostFix = "put the code behind --det-ctr (DET_WORK / DET_ONLY in src/pf.h), or delete it; if it must stay in a normal dev build because an overlay, telem, xbx or a debug view reads it, add a line to " + devcostList + " with the decision ID of the owner"

func judgeDevcost(in dcIn) []Finding {
	out := slices.Clone(in.bad)
	at := func(r dcRow, fix, format string, a ...any) {
		out = append(out, Finding{File: devcostList, Line: r.Line, Rule: "devcost", Msg: fmt.Sprintf("%s (%s)", r.Fn, r.Flavour) + fmt.Sprintf(format, a...), Fix: fix})
	}
	allowed := dcIndex(in.list)
	have := map[dcKey]dcM{}
	for _, it := range in.items {
		k := dcKey{it.Fn, it.Flav}
		have[k] = it.M
		kind := "holds"
		if it.Subs > 0 {
			kind = fmt.Sprintf("is dev-only code the per-frame path reaches (with %d dev-only function(s) below it) and holds", it.Subs)
		}
		f := Finding{Rule: "devcost", Msg: fmt.Sprintf("%s: %s %s %s over release", it.Flav, it.Fn, kind, it.M), Fix: devcostFix}
		if row, ok := allowed[k]; ok {
			if it.M.over(row.M, true) == (dcM{}) { // the same compiler noise as against release
				continue
			}
			f.File, f.Line = devcostList, row.Line
			f.Msg += fmt.Sprintf("; its line allows %s (%s)", row.M.format(dcAll), row.Rest[0])
		}
		out = append(out, f)
	}
	for _, r := range in.list {
		used := false
		var mx dcM // the most any flavour of the line measures
		for _, fl := range r.flavs() {
			m, ok := have[dcKey{r.Fn, fl}]
			used = used || ok
			mx = mx.add(m.over(mx, false))
		}
		if !used {
			out = append(out, Finding{File: devcostList, Line: r.Line, Rule: "devcost", Msg: fmt.Sprintf("STALE: %s (%s) has no excess over release any more", r.Fn, r.Flavour),
				Fix: "delete that line from " + devcostList})
		} else if r.M.over(mx, true) != (dcM{}) {
			// a line never keeps headroom: what it allows above what is measured (past the tolerance) could hide new cost later
			at(r, "replace the line in "+devcostList+" with: "+r.Fn+"\t"+r.Flavour+mx.format("\t%d\t%d\t%d\t%d\t%d\t%d\t")+strings.Join(r.Rest, "\t"),
				": the line allows %s but only %s is measured; old headroom could hide new cost", r.M.format(dcAll), mx.format(dcAll))
		}
	}
	// the decision rule against the merge base
	if in.hasBs {
		old := dcIndex(in.base)
		dids, inList := map[string]bool{}, map[string]bool{}
		for _, r := range in.list {
			inList[r.Fn] = true
		}
		// a rename: a line of the base whose function has no line any more, with numbers at least as big and the same decision
		var gone []dcRow
		for _, r := range in.base {
			dids[r.did()] = true
			if !inList[r.Fn] {
				gone = append(gone, r)
			}
		}
		for _, r := range in.list {
			why := ""
			for _, fl := range r.flavs() {
				o, ok := old[dcKey{r.Fn, fl}]
				switch {
				case why != "":
				case !ok:
					why = "a new line"
				case r.M.over(o.M, false) != dcM{}:
					why = "a raised number"
				}
			}
			if why == "a new line" {
				if i := slices.IndexFunc(gone, func(g dcRow) bool {
					return g.did() == r.did() && g.Flavour == r.Flavour && r.M.over(g.M, false) == dcM{}
				}); i >= 0 {
					why = "" // the old line moved to a new function name: nothing is raised
					gone = slices.Delete(gone, i, i+1)
				}
			}
			if why != "" && dids[r.did()] {
				at(r, "a new line or a raised number needs the ID of a decision the owner made for it; or remove the new cost",
					" is %s, and its decision %s is already on a line of the merge base: it is not new in this diff", why, r.did())
			}
		}
	}
	sort.SliceStable(out, func(i, j int) bool { return out[i].Msg < out[j].Msg })
	return out
}

// ---- the check ----

func checkDevcost(ctx context.Context, e *Env) ([]Finding, error) {
	st, err := needStage(e)
	if err != nil {
		return nil, err
	}
	t, err := treeOf(ctx, e)
	if err != nil {
		return nil, err
	}
	var wg sync.WaitGroup
	errs := make([]error, len(st.Head))
	flavs := make([]*dcFlavour, len(st.Head))
	for i, fb := range st.Head {
		if fb.A == nil {
			return nil, fmt.Errorf("%s: the build stage has no image (%v)", fb.Name, fb.Err)
		}
		wg.Add(1)
		go func() {
			defer wg.Done()
			flavs[i], errs[i] = dcRead(ctx, st, fb)
		}()
	}
	wg.Wait()
	for i, err := range errs {
		if err != nil {
			return nil, fmt.Errorf("%s: %v", st.Head[i].Name, err)
		}
	}
	hooks, err := dcHooks(ctx, t)
	if err != nil {
		return nil, err
	}
	rel := flavs[0]
	var in dcIn
	for _, fl := range flavs[1:] {
		fl.Hooks = hooks
		its, hot := dcItems(fl, rel)
		in.items = append(in.items, its...)
		if dead := dcWriteOnly(fl, rel); len(dead) > 0 {
			e.Note("devcost", "%s: %d dev-only global(s) are written and never read by any code (information, no failure; an address taken with lea is not seen): %s",
				fl.Name, len(dead), strings.Join(dead, " "))
		}
		asm, ind := 0, 0
		var ns []string // the hot functions with indirect calls
		for id := range hot {
			if dcAsm(id) {
				asm++
			}
			if f := fl.Fns[id]; f.Ind > 0 {
				ind += f.Ind
				ns = append(ns, f.ID[2:])
			}
		}
		sort.Strings(ns)
		if len(ns) > 12 {
			ns = append(ns[:12], fmt.Sprintf("... %d more", len(ns)-12))
		}
		e.Note("devcost", "%s: %d hot C function(s), %d hot asm label(s); %d line(s) of excess over release; %d call(s) cannot be followed (indirect) in hot code: %s",
			fl.Name, len(hot)-asm, asm, len(its), ind, strings.Join(ns, " "))
	}
	if p := os.Getenv("H7_DEVCOST_EMIT"); p != "" {
		var b strings.Builder
		for _, it := range in.items {
			fmt.Fprintf(&b, "%s\t%s\t%s\t%v\t%d\n", it.Fn, it.Flav, it.M.format("%d\t%d\t%d\t%d\t%d\t%d"), it.Subs > 0, it.Subs)
		}
		os.WriteFile(p, []byte(b.String()), 0o644)
	}
	listText := ""
	if t.set[devcostList] {
		if listText, err = t.Text(ctx, devcostList); err != nil {
			return nil, err
		}
	}
	in.list, in.bad = parseDcList(listText)
	bt, ok, err := mergeBaseText(ctx, e, devcostList)
	if err != nil {
		return nil, err
	}
	in.hasBs = ok
	in.base, _ = parseDcList(bt)
	return judgeDevcost(in), nil
}

// dcWriteOnly lists the globals that release does not have, that some code of fl writes and no code reads.
func dcWriteOnly(fl, rl *dcFlavour) []string {
	all := newDcFn("")
	for _, f := range fl.Fns {
		all.add(f)
	}
	return slices.DeleteFunc(slices.Sorted(maps.Keys(all.Wr)), func(s string) bool { return all.Rd[s] > 0 || rl.Syms[s] })
}

// dcRead reads one flavour of the stage: the C module (objdump), the asm (the listing chunks and the map).
func dcRead(ctx context.Context, st *buildStage, fb *flavBuild) (*dcFlavour, error) {
	if len(fb.A.Simd) == 0 {
		return nil, fmt.Errorf("the build left no asm lines (cache entry without them)")
	}
	cf, err := fb.facts(ctx)
	if err != nil {
		return nil, err
	}
	end, ok := cf.Map.asmEnd()
	if !ok {
		return nil, fmt.Errorf("the map has no asm_end")
	}
	c, alias := dcScanC(cf)
	asm, labels, boot := dcScanAsm(cf, st.Recipe.Image.Org, end)
	dcCanonAsm(asm, alias)
	if len(c) < 100 || len(asm) < 50 || boot == "" {
		return nil, fmt.Errorf("the scan read %d C function(s) and %d asm label(s): too little", len(c), len(asm))
	}
	for n := range alias {
		labels[n] = true
	}
	maps.Copy(c, asm)
	fl := &dcFlavour{Name: fb.Name, Fns: c, Syms: labels, Boot: boot}
	fl.clocks()
	return fl, nil
}

var dcDataLine = regexp.MustCompile(`^\s*(?:[A-Za-z_@$?.][\w@$?#~.]*:)?\s*(?:PATCH\w*|d[dwb])\b(.*)$`)

// dcHooks are the names the data lines (PATCH, PATCH_D32, dd, dw, db) of the asm sources hold: OCC_x for a C function,
// a plain name for an asm label. The listing of a build leaves data lines out, so the table is read from the sources
// (every flavour's lines: a name that a flavour does not have is ignored there).
func dcHooks(ctx context.Context, t *fileTree) (map[string]bool, error) {
	paths := t.Under("src", ".asm", ".inc")
	if err := t.Prefetch(ctx, paths); err != nil {
		return nil, err
	}
	out := map[string]bool{}
	for _, p := range paths {
		txt, err := t.Text(ctx, p)
		if err != nil {
			return nil, err
		}
		for _, l := range strings.Split(txt, "\n") {
			l, _, _ = strings.Cut(l, ";")
			if m := dcDataLine.FindStringSubmatch(l); m != nil {
				for _, id := range dcAsmIdent.FindAllString(m[1], -1) {
					out[id] = true
				}
			}
		}
	}
	return out, nil
}
