package main

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"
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
		Short:  "playtest and dev hold no more instructions, time-stamp reads, global stores or loops than release, nor dev-only code on the hot path, unless the list says so",
		Rule:   "D-proc-236, #785",
		Inputs: []string{"src/**", devcostList},
		Needs:  "build",
		Budget: 40 * time.Second,
		Run:    checkDevcost,
	})
}

// ---- the list ----

type dcRow struct {
	Fn, Flavour       string
	Ins, Tsc, Gw, Gwd int
	Vr, Loops         int
	Feeds, Ticket     string
	DID, Why          string
	Line              int
}

var dcDID = regexp.MustCompile(`^D-[a-z]+-\d+$`)

// parseDcList reads the list; a line that does not parse is returned as a finding.
func parseDcList(text string) (rows []dcRow, bad []Finding) {
	for i, line := range strings.Split(normNL(text), "\n") {
		if strings.TrimSpace(line) == "" || strings.HasPrefix(line, "#") {
			continue
		}
		f := strings.Split(line, "\t")
		fail := func(why string) {
			bad = append(bad, Finding{File: devcostList, Line: i + 1, Rule: "devcost", Msg: why + ": " + line,
				Fix: "write the line as function, flavour (dev|playtest|both), ins, tsc, gw, gwd, vr, loops, feeds, ticket, decision ID, reason (TAB separated; see the header)"})
		}
		if len(f) != 12 {
			fail(fmt.Sprintf("%d column(s), want 12", len(f)))
			continue
		}
		r := dcRow{Fn: f[0], Flavour: f[1], Feeds: f[8], Ticket: f[9], DID: f[10], Why: f[11], Line: i + 1}
		ok := r.Fn != "" && (r.Flavour == "dev" || r.Flavour == "playtest" || r.Flavour == "both")
		for k, p := range []*int{&r.Ins, &r.Tsc, &r.Gw, &r.Gwd, &r.Vr, &r.Loops} {
			n, err := strconv.Atoi(f[2+k])
			if err != nil || n < 0 {
				ok = false
			}
			*p = n
		}
		switch {
		case !ok:
			fail("function, flavour or a number is wrong")
		case !dcDID.MatchString(r.DID):
			fail("`" + r.DID + "` is not a decision ID (D-xxx-N)")
		case r.Feeds == "" || r.Why == "":
			fail("what it feeds and the reason must be written")
		default:
			rows = append(rows, r)
		}
	}
	return rows, bad
}

// ---- the graph and the hot list ----

func (fl *dcFlavour) node(id string) *dcFn {
	if x, ok := strings.CutPrefix(id, "c:"); ok {
		return fl.C[x]
	}
	return fl.Asm[strings.TrimPrefix(id, "a:")]
}

// edges are the nodes a function reaches: calls, jumps, addresses taken.
func (fl *dcFlavour) edges(id string) []string {
	f := fl.node(id)
	if f == nil {
		return nil
	}
	var out []string
	if f.Asm {
		for t := range f.Calls {
			if x, ok := strings.CutPrefix(t, "c:"); ok {
				if fl.C[x] != nil {
					out = append(out, t)
				}
			} else if fl.Asm[t] != nil {
				out = append(out, "a:"+t)
			}
		}
		for t := range f.Refs {
			if x, ok := strings.CutPrefix(t, "c:"); ok {
				if fl.C[x] != nil {
					out = append(out, t)
				}
			} else if fl.Asm[t] != nil {
				out = append(out, "a:"+t)
			}
		}
	} else {
		for t := range f.Calls {
			if fl.C[t] != nil {
				out = append(out, "c:"+t)
			}
		}
		for t := range f.Refs {
			if fl.C[t] != nil {
				out = append(out, "c:"+t)
			}
		}
	}
	sort.Strings(out)
	return out
}

func (fl *dcFlavour) reach(from []string, follow func(string) bool) map[string]bool {
	seen := map[string]bool{}
	st := append([]string(nil), from...)
	for len(st) > 0 {
		n := st[len(st)-1]
		st = st[:len(st)-1]
		if seen[n] {
			continue
		}
		seen[n] = true
		for _, t := range fl.edges(n) {
			if !seen[t] && (follow == nil || follow(t)) {
				st = append(st, t)
			}
		}
	}
	return seen
}

// hot is every node the per-frame hooks reach, and the boot closure that is left out of the roots.
func (fl *dcFlavour) hot() (hot, boot map[string]bool) {
	boot = map[string]bool{}
	if fl.Boot != "" {
		st := []string{fl.Boot}
		for len(st) > 0 {
			n := st[len(st)-1]
			st = st[:len(st)-1]
			if boot[n] {
				continue
			}
			boot[n] = true
			if f := fl.Asm[n]; f != nil {
				for t := range f.Calls {
					if fl.Asm[t] != nil {
						st = append(st, t)
					}
				}
			}
		}
	}
	var roots []string
	for n := range fl.Asm {
		if !boot[n] {
			roots = append(roots, "a:"+n)
		}
	}
	// the hook table: the names the data lines of the asm (PATCH, PATCH_D32, dd) hold are the places the game jumps to
	for n := range fl.Hooks {
		if x, ok := strings.CutPrefix(n, "OCC_"); ok {
			if fl.C[x] != nil {
				roots = append(roots, "c:"+x)
			}
		} else if fl.Asm[n] != nil {
			roots = append(roots, "a:"+n)
		}
	}
	// what boot code only takes the address of is a hook it installs: the game calls it later
	for n := range boot {
		if f := fl.Asm[n]; f != nil {
			for t := range f.Refs {
				if x, ok := strings.CutPrefix(t, "c:"); ok && fl.C[x] != nil {
					roots = append(roots, t)
				} else if !ok && fl.Asm[t] != nil {
					roots = append(roots, "a:"+t)
				}
			}
		}
	}
	return fl.reach(roots, nil), boot
}

// clockFns are the C functions that are a bare clock: they read the time-stamp counter in a body of at most 12
// instructions (pf_now, a thunk of it); a call of one is a time-stamp read of the caller.
func (fl *dcFlavour) clockFns() map[string]bool {
	out := map[string]bool{}
	for n, f := range fl.C {
		if f.Tsc > 0 && f.Ins <= 12 {
			out[n] = true
		}
	}
	return out
}

func (fl *dcFlavour) tsc(f *dcFn, clock map[string]bool) int {
	n := f.Tsc
	if f.Asm {
		for t, c := range f.Calls {
			if x, ok := strings.CutPrefix(t, "c:"); ok && clock[x] {
				n += c
			}
		}
		return n
	}
	for t, c := range f.Calls {
		if clock[t] {
			n += c
		}
	}
	return n
}

// ---- the metrics ----

type dcM struct{ Ins, Tsc, Gw, Gwd, Vr, Loops int }

func (m dcM) zero() bool { return m == dcM{} }

func (m dcM) String() string {
	var p []string
	for _, x := range []struct {
		n int
		s string
	}{{m.Ins, "instruction(s)"}, {m.Tsc, "time-stamp read(s)"}, {m.Gw, "global store(s)"}, {m.Gwd, "store(s) to a dev-only global"}, {m.Vr, "read(s) of a variable release has as a constant"}, {m.Loops, "loop(s)"}} {
		if x.n > 0 {
			p = append(p, fmt.Sprintf("+%d %s", x.n, x.s))
		}
	}
	return strings.Join(p, ", ")
}

func (m dcM) allText() string {
	return fmt.Sprintf("ins %d, tsc %d, gw %d, gwd %d, vr %d, loops %d", m.Ins, m.Tsc, m.Gw, m.Gwd, m.Vr, m.Loops)
}

func (m dcM) add(o dcM) dcM {
	return dcM{m.Ins + o.Ins, m.Tsc + o.Tsc, m.Gw + o.Gw, m.Gwd + o.Gwd, m.Vr + o.Vr, m.Loops + o.Loops}
}

func dcPos(n int) int { return max(n, 0) }

// dcEff is a function's cost with what the compiler inlined into it counted: the same code costs the same however it
// was inlined, so a callee one flavour inlined and the other did not (a call in one flavour's list and not in the
// other's) is added to the side that did not inline it.
type dcEff struct {
	Ins, Tsc, Loops int
	Wr, Rd          map[string]int
}

func (e *dcEff) addFn(fl *dcFlavour, clock map[string]bool, f *dcFn) {
	e.Ins += f.Ins
	e.Tsc += fl.tsc(f, clock)
	e.Loops += f.Loops
	for s, c := range f.Wr {
		e.Wr[s] += c
	}
	for s, c := range f.Rd {
		e.Rd[s] += c
	}
}

func (e *dcEff) writes() (n int) {
	for _, c := range e.Wr {
		n += c
	}
	return n
}

// dcCredit adds to e the cost of the functions `from` (and, two levels down, what they call that the other side does not),
// when both flavours have them: a function the other flavour may have inlined.
func dcCredit(fl *dcFlavour, clock map[string]bool, e *dcEff, from []string, otherCalls map[string]int, otherHas map[string]*dcFn) {
	seen := map[string]bool{}
	st := append([]string(nil), from...)
	for depth := 0; depth < 2 && len(st) > 0; depth++ {
		var next []string
		for _, g := range st {
			if seen[g] {
				continue
			}
			seen[g] = true
			gf := fl.C[g]
			if gf == nil || otherHas[g] == nil {
				continue // not a function both flavours have: a real call, not an inlining
			}
			e.addFn(fl, clock, gf)
			for h := range gf.Calls {
				if otherCalls[h] == 0 {
					next = append(next, h)
				}
			}
		}
		st = next
	}
}

// dcEffective is the cost of f in fl, compared with the same function of `of` (the other flavour).
func dcEffective(fl, of *dcFlavour, clock map[string]bool, f, g *dcFn) *dcEff {
	e := &dcEff{Wr: map[string]int{}, Rd: map[string]int{}}
	e.addFn(fl, clock, f)
	if f.Asm || g == nil {
		return e
	}
	var from []string
	for c := range f.Calls {
		if g.Calls[c] == 0 {
			from = append(from, c) // this side calls it and the other does not: the other inlined it (or never ran it)
		}
	}
	sort.Strings(from)
	dcCredit(fl, clock, e, from, g.Calls, of.C)
	return e
}

// dcMeasure is f's excess over rel (nil: over nothing, f is the whole cost). rl is release (its set of globals).
func dcMeasure(fl, rl *dcFlavour, clockF, clockR map[string]bool, f, rel *dcFn, hot bool) dcM {
	var m dcM
	ef := dcEffective(fl, rl, clockF, f, rel)
	var er *dcEff
	if rel != nil {
		er = dcEffective(rl, fl, clockR, rel, f)
	} else {
		er = &dcEff{Wr: map[string]int{}, Rd: map[string]int{}}
	}
	m.Ins = dcPos(ef.Ins - er.Ins)
	m.Tsc = dcPos(ef.Tsc - er.Tsc)
	m.Gw = dcPos(ef.writes() - er.writes())
	m.Loops = dcPos(ef.Loops - er.Loops)
	for s, c := range ef.Wr {
		if !rl.Syms[s] {
			m.Gwd += c
		}
	}
	if hot {
		for s, c := range ef.Rd {
			m.Vr += dcPos(c - er.Rd[s])
		}
	}
	if rel != nil && !f.Asm {
		tol := max(dcTolAbs, er.Ins*dcTolPct/100)
		if m.Ins <= tol {
			m.Ins = 0
		}
	}
	return m
}

// dcItem is one thing that needs a line: a function (common: the excess over release; dev-only: the subtree below an entry).
type dcItem struct {
	Fn   string // as the list names it: the C name, or asm:<label>
	Flav string
	M    dcM
	Only bool // exists in no release build: an entry of a dev-only subtree
	Subs int
}

// dcItems compares one flavour with release.
func dcItems(fl, rl *dcFlavour) (items []dcItem, hotN, hotAsm int) {
	clockF, clockR := fl.clockFns(), rl.clockFns()
	hot, _ := fl.hot()
	for n := range hot {
		if strings.HasPrefix(n, "a:") {
			hotAsm++
		} else {
			hotN++
		}
	}
	// common functions
	cm := func(id string, f *dcFn, rel *dcFn) {
		m := dcMeasure(fl, rl, clockF, clockR, f, rel, hot[id])
		if !m.zero() {
			name := f.Name
			if f.Asm {
				name = "asm:" + name
			}
			items = append(items, dcItem{Fn: name, Flav: fl.Name, M: m})
		}
	}
	for n, f := range fl.C {
		if r := rl.C[n]; r != nil {
			cm("c:"+n, f, r)
		}
	}
	for n, f := range fl.Asm {
		if r := rl.Asm[n]; r != nil {
			cm("a:"+n, f, r)
		}
	}
	// dev-only entries on the hot path
	only := func(id string) bool {
		f := fl.node(id)
		return f != nil && (f.Asm && rl.Asm[f.Name] == nil || !f.Asm && rl.C[f.Name] == nil)
	}
	incoming := map[string][]string{}
	for n := range hot {
		for _, t := range fl.edges(n) {
			incoming[t] = append(incoming[t], n)
		}
	}
	var ids []string
	for n := range hot {
		if only(n) {
			ids = append(ids, n)
		}
	}
	sort.Strings(ids)
	for _, n := range ids {
		entry := len(incoming[n]) == 0
		for _, c := range incoming[n] {
			if !only(c) {
				entry = true
			}
		}
		if !entry {
			continue
		}
		sub := fl.reach([]string{n}, func(t string) bool { return hot[t] && only(t) })
		var m dcM
		for s := range sub {
			f := fl.node(s)
			m = m.add(dcMeasure(fl, rl, clockF, clockR, f, nil, true))
		}
		f := fl.node(n)
		name := f.Name
		if f.Asm {
			name = "asm:" + name
		}
		items = append(items, dcItem{Fn: name, Flav: fl.Name, M: m, Only: true, Subs: len(sub)})
	}
	sort.Slice(items, func(i, j int) bool { return items[i].Fn < items[j].Fn })
	return items, hotN, hotAsm
}

// ---- the judgement ----

type dcIn struct {
	items []dcItem
	list  []dcRow
	bad   []Finding
	base  []dcRow // the merge base's list; nil with baseHas false: none
	hasBs bool
}

const devcostFix = "put the code behind --det-ctr (DET_WORK / DET_ONLY in src/pf.h), or delete it; if it must stay in a normal dev build because an overlay, telem, xbx or a debug view reads it, add a line to " + devcostList + " with the decision ID of the owner"

func judgeDevcost(in dcIn) []Finding {
	out := append([]Finding(nil), in.bad...)
	type key struct{ fn, flav string }
	allowed := map[key]dcRow{}
	for _, r := range in.list {
		for _, fl := range []string{"dev", "playtest"} {
			if r.Flavour == fl || r.Flavour == "both" {
				allowed[key{r.Fn, fl}] = r
			}
		}
	}
	have := map[key]dcItem{}
	for _, it := range in.items {
		have[key{it.Fn, it.Flav}] = it
	}
	for _, it := range in.items {
		row, ok := allowed[key{it.Fn, it.Flav}]
		kind := "holds"
		if it.Only {
			kind = fmt.Sprintf("is dev-only code the per-frame path reaches (with %d dev-only function(s) below it) and holds", it.Subs)
		}
		if !ok {
			out = append(out, Finding{Rule: "devcost", Msg: fmt.Sprintf("%s: %s %s %s over release", it.Flav, it.Fn, kind, it.M), Fix: devcostFix})
			continue
		}
		over := dcM{dcPos(it.M.Ins - row.Ins), dcPos(it.M.Tsc - row.Tsc), dcPos(it.M.Gw - row.Gw), dcPos(it.M.Gwd - row.Gwd), dcPos(it.M.Vr - row.Vr), dcPos(it.M.Loops - row.Loops)}
		if over.Ins <= max(dcTolAbs, row.Ins*dcTolPct/100) { // the same compiler noise as against release
			over.Ins = 0
		}
		if !over.zero() {
			out = append(out, Finding{File: devcostList, Line: row.Line, Rule: "devcost", Msg: fmt.Sprintf("%s: %s %s %s over release; its line allows ins %d, tsc %d, gw %d, gwd %d, vr %d, loops %d (%s)",
				it.Flav, it.Fn, kind, it.M, row.Ins, row.Tsc, row.Gw, row.Gwd, row.Vr, row.Loops, row.Feeds), Fix: devcostFix})
		}
	}
	for _, r := range in.list {
		used := false
		var mx dcM // the most any flavour of the line measures
		for _, fl := range []string{"dev", "playtest"} {
			if r.Flavour == fl || r.Flavour == "both" {
				it, ok := have[key{r.Fn, fl}]
				used = used || ok
				if ok {
					mx = dcM{max(mx.Ins, it.M.Ins), max(mx.Tsc, it.M.Tsc), max(mx.Gw, it.M.Gw), max(mx.Gwd, it.M.Gwd), max(mx.Vr, it.M.Vr), max(mx.Loops, it.M.Loops)}
				}
			}
		}
		if !used {
			out = append(out, Finding{File: devcostList, Line: r.Line, Rule: "devcost", Msg: fmt.Sprintf("STALE: %s (%s) has no excess over release any more", r.Fn, r.Flavour),
				Fix: "delete that line from " + devcostList})
			continue
		}
		// a line never keeps headroom: what it allows above what is measured (past the tolerance) could hide new cost later
		if r.Ins > mx.Ins+max(dcTolAbs, mx.Ins*dcTolPct/100) || r.Tsc > mx.Tsc || r.Gw > mx.Gw || r.Gwd > mx.Gwd || r.Vr > mx.Vr || r.Loops > mx.Loops {
			nl := fmt.Sprintf("%s\t%s\t%d\t%d\t%d\t%d\t%d\t%d\t%s\t%s\t%s\t%s", r.Fn, r.Flavour, mx.Ins, mx.Tsc, mx.Gw, mx.Gwd, mx.Vr, mx.Loops, r.Feeds, r.Ticket, r.DID, r.Why)
			out = append(out, Finding{File: devcostList, Line: r.Line, Rule: "devcost", Msg: fmt.Sprintf("%s (%s): the line allows ins %d, tsc %d, gw %d, gwd %d, vr %d, loops %d but only %s is measured; old headroom could hide new cost",
				r.Fn, r.Flavour, r.Ins, r.Tsc, r.Gw, r.Gwd, r.Vr, r.Loops, mx.allText()),
				Fix: "replace the line in " + devcostList + " with: " + nl})
		}
	}
	// the decision rule against the merge base
	if in.hasBs {
		old := map[key]dcRow{}
		dids := map[string]bool{}
		for _, r := range in.base {
			dids[r.DID] = true
			for _, fl := range []string{"dev", "playtest"} {
				if r.Flavour == fl || r.Flavour == "both" {
					old[key{r.Fn, fl}] = r
				}
			}
		}
		// a rename: a line of the base whose function has no line any more, with numbers at least as big and the same decision
		gone := []dcRow{}
		inList := map[string]bool{}
		for _, r := range in.list {
			inList[r.Fn] = true
		}
		for _, r := range in.base {
			if !inList[r.Fn] {
				gone = append(gone, r)
			}
		}
		for _, r := range in.list {
			why := ""
			for _, fl := range []string{"dev", "playtest"} {
				if r.Flavour != fl && r.Flavour != "both" {
					continue
				}
				o, ok := old[key{r.Fn, fl}]
				switch {
				case !ok:
					why = "a new line"
				case r.Ins > o.Ins || r.Tsc > o.Tsc || r.Gw > o.Gw || r.Gwd > o.Gwd || r.Vr > o.Vr || r.Loops > o.Loops:
					why = "a raised number"
				}
				if why != "" {
					break
				}
			}
			if why == "a new line" {
				for i, g := range gone {
					if g.DID == r.DID && g.Flavour == r.Flavour && r.Ins <= g.Ins && r.Tsc <= g.Tsc && r.Gw <= g.Gw && r.Gwd <= g.Gwd && r.Vr <= g.Vr && r.Loops <= g.Loops {
						why = "" // the old line moved to a new function name: nothing is raised
						gone = append(gone[:i:i], gone[i+1:]...)
						break
					}
				}
			}
			if why != "" && dids[r.DID] {
				out = append(out, Finding{File: devcostList, Line: r.Line, Rule: "devcost", Msg: fmt.Sprintf("%s (%s) is %s, and its decision %s is already on a line of the merge base: it is not new in this diff", r.Fn, r.Flavour, why, r.DID),
					Fix: "a new line or a raised number needs the ID of a decision the owner made for it; or remove the new cost"})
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
	var flavs []*dcFlavour
	var wg sync.WaitGroup
	errs := make([]error, len(st.Head))
	flavs = make([]*dcFlavour, len(st.Head))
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
	for _, fl := range flavs {
		fl.Hooks = hooks
	}
	rel := flavs[0]
	var items []dcItem
	for _, fl := range flavs[1:] {
		its, hn, ha := dcItems(fl, rel)
		items = append(items, its...)
		if dead := dcWriteOnly(fl, rel); len(dead) > 0 {
			e.Note("devcost", "%s: %d dev-only global(s) are written and never read by any code (information, no failure; an address taken with lea is not seen): %s",
				fl.Name, len(dead), strings.Join(dead, " "))
		}
		e.Note("devcost", "%s: %d hot C function(s), %d hot asm label(s); %d line(s) of excess over release; %d call(s) cannot be followed (indirect) in hot code: %s",
			fl.Name, hn, ha, len(its), dcIndirect(fl), dcIndirectNames(fl))
	}
	in := dcIn{items: items}
	if p := os.Getenv("H7_DEVCOST_EMIT"); p != "" {
		var b strings.Builder
		for _, it := range items {
			fmt.Fprintf(&b, "%s\t%s\t%d\t%d\t%d\t%d\t%d\t%d\t%v\t%d\n", it.Fn, it.Flav, it.M.Ins, it.M.Tsc, it.M.Gw, it.M.Gwd, it.M.Vr, it.M.Loops, it.Only, it.Subs)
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
	if bt, ok, err := mergeBaseText(ctx, e, devcostList); err != nil {
		return nil, err
	} else if ok {
		in.hasBs = true
		in.base, _ = parseDcList(bt)
	}
	return judgeDevcost(in), nil
}

// dcWriteOnly lists the globals that release does not have, that some code of fl writes and no code reads.
func dcWriteOnly(fl, rl *dcFlavour) []string {
	wr, rd := map[string]bool{}, map[string]bool{}
	for _, m := range []map[string]*dcFn{fl.C, fl.Asm} {
		for _, f := range m {
			for s := range f.Wr {
				wr[s] = true
			}
			for s := range f.Rd {
				rd[s] = true
			}
		}
	}
	var out []string
	for s := range wr {
		if !rd[s] && !rl.Syms[s] {
			out = append(out, s)
		}
	}
	sort.Strings(out)
	return out
}

func dcIndirect(fl *dcFlavour) int {
	hot, _ := fl.hot()
	n := 0
	for id := range hot {
		if f := fl.node(id); f != nil {
			n += f.Ind
		}
	}
	return n
}

func dcIndirectNames(fl *dcFlavour) string {
	hot, _ := fl.hot()
	var ns []string
	for id := range hot {
		if f := fl.node(id); f != nil && f.Ind > 0 {
			ns = append(ns, f.Name)
		}
	}
	sort.Strings(ns)
	if len(ns) > 12 {
		ns = append(ns[:12], fmt.Sprintf("... %d more", len(ns)-12))
	}
	return strings.Join(ns, " ")
}

// dcRead reads one flavour of the stage: the C module (objdump), the asm (the listing chunks and the map).
func dcRead(ctx context.Context, st *buildStage, fb *flavBuild) (*dcFlavour, error) {
	a := fb.A
	if len(a.Elf) == 0 || len(a.Simd) == 0 {
		return nil, fmt.Errorf("the build left no linked C module or asm lines (cache entry without them)")
	}
	dir, err := os.MkdirTemp("", "h7-devcost-")
	if err != nil {
		return nil, err
	}
	defer os.RemoveAll(dir)
	elf := filepath.ToSlash(filepath.Join(dir, "occ.elf"))
	if err := os.WriteFile(elf, a.Elf, 0o644); err != nil {
		return nil, err
	}
	od := fb.sp.tc.prog("objdump")
	var symtab, dis string
	var e1, e2 error
	var wg sync.WaitGroup
	wg.Add(2)
	go func() { defer wg.Done(); symtab, e1 = runTool(ctx, "", od, "-t", elf) }()
	go func() { defer wg.Done(); dis, e2 = runTool(ctx, "", od, "-d", "--no-show-raw-insn", elf) }()
	wg.Wait()
	if e1 != nil || e2 != nil {
		return nil, fmt.Errorf("objdump: %v %v", e1, e2)
	}
	fl := &dcFlavour{Name: fb.Name}
	fl.C, fl.Syms = dcScanC(dis, symtab)
	end, ok := asmEnd(string(a.Map))
	if !ok {
		return nil, fmt.Errorf("the map has no asm_end")
	}
	var labels map[string]bool
	fl.Asm, labels, fl.Boot = dcScanAsm(string(a.Simd), string(a.Map), st.Recipe.Image.Org, end)
	_, _, alias := dcSymtab(symtab)
	dcCanonAsm(fl.Asm, alias)
	for n := range labels {
		fl.Syms[n] = true
	}
	if len(fl.C) < 100 || len(fl.Asm) < 50 || fl.Boot == "" {
		return nil, fmt.Errorf("the scan read %d C function(s) and %d asm label(s): too little", len(fl.C), len(fl.Asm))
	}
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
