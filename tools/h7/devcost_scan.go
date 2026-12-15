package main

import (
	"maps"
	"regexp"
	"slices"
	"sort"
	"strings"
)

// The reading of the built code for `devcost` (#785, D-proc-236): per function of one flavour, how many instructions,
// time-stamp reads, writes to and reads of globals, loops, and what it calls. C comes from objdump over the linked C
// module (occ.elf, the same files `isa` reads), assembly from the nasm listing of the cave (the `Simd` chunks of the
// build: every instruction line of the asm part, flavour resolved, macros expanded, with its address). Nothing here
// judges; check_devcost.go compares the flavours.

// dcFn is one function: a C function of the C module (ID `c:name`), or an asm label with its instructions up to the next
// label (ID `a:label`). Calls and Refs hold such IDs.
type dcFn struct {
	ID    string
	Ins   int            // instructions (padding nops not counted)
	Tsc   int            // rdtsc / rdtscp / rdpmc / rdmsr / wrmsr, and calls of a bare clock (dcFlavour.clocks)
	Loops int            // backward jumps inside the function (C only)
	Ind   int            // indirect calls (call *x): where they go cannot be followed
	Wr    map[string]int // global (data symbol) -> stores to it
	Rd    map[string]int // global -> reads of it
	Calls map[string]int // direct calls and jumps out of the function
	Refs  map[string]int // addresses taken (C functions, asm labels), also the C functions an asm line names (OCC_x)
}

func newDcFn(id string) *dcFn {
	return &dcFn{ID: id, Wr: map[string]int{}, Rd: map[string]int{}, Calls: map[string]int{}, Refs: map[string]int{}}
}

func dcAsm(id string) bool { return strings.HasPrefix(id, "a:") }

// dcID is the ID of a name of the asm: OCC_x is the C function x, any other an asm label.
func dcID(name string) string {
	if x, ok := strings.CutPrefix(name, "OCC_"); ok {
		return "c:" + x
	}
	return "a:" + name
}

// listed is the function as the list names it: the C name, or asm:<label>.
func (f *dcFn) listed() string {
	if dcAsm(f.ID) {
		return "asm:" + f.ID[2:]
	}
	return f.ID[2:]
}

func dcSum(m map[string]int) (n int) {
	for _, c := range m {
		n += c
	}
	return n
}

// add folds the cost of f into g; calls and references by base name, those of g itself left out.
func (g *dcFn) add(f *dcFn) {
	g.Ins += f.Ins
	g.Tsc += f.Tsc
	g.Loops += f.Loops
	g.Ind += f.Ind
	for i, from := range []map[string]int{f.Wr, f.Rd, f.Calls, f.Refs} {
		to := []map[string]int{g.Wr, g.Rd, g.Calls, g.Refs}[i]
		for k, v := range from {
			if i > 1 && strings.Contains(k, ".") {
				k = dcBase(k)
			}
			if k != g.ID {
				to[k] += v
			}
		}
	}
}

// dcFlavour is everything read from one flavour.
type dcFlavour struct {
	Name  string
	Fns   map[string]*dcFn // by ID
	Syms  map[string]bool  // every global name: C data symbols and asm labels (an OCC_x of the asm is the C symbol x)
	Boot  string           // the asm function at the cave start (the hook at hook_va calls it)
	Hooks map[string]bool  // names in the data lines of the asm: the hook table
}

// ---- C ----

// dcCanonAsm renames the globals an asm function reads and writes to the one name of their address (an alias in the C
// module: asm says gov_tsc_us, C says pf_tsc_us).
func dcCanonAsm(fns map[string]*dcFn, alias map[string]string) {
	for _, f := range fns {
		for _, m := range []map[string]int{f.Wr, f.Rd} {
			for k, v := range m {
				if c, ok := alias[k]; ok && c != k {
					m[c] += v
					delete(m, k)
				}
			}
		}
	}
}

// dcDataAt is the data symbol an address lies in.
func dcDataAt(data []fSym, a int64) (string, bool) {
	i := sort.Search(len(data), func(i int) bool { return data[i].VA > a }) - 1
	if i < 0 || a >= data[i].VA+max(data[i].Size, 1) {
		return "", false
	}
	return data[i].Name, true
}

// dcSplitOps splits operands at the commas outside the brackets open and shut (AT&T: parentheses, Intel: square brackets).
func dcSplitOps(ops string, open, shut byte) []string {
	var out []string
	depth, from := 0, 0
	for i := 0; i < len(ops); i++ {
		switch ops[i] {
		case open:
			depth++
		case shut:
			depth--
		case ',':
			if depth == 0 {
				out = append(out, strings.TrimSpace(ops[from:i]))
				from = i + 1
			}
		}
	}
	if s := strings.TrimSpace(ops[from:]); s != "" {
		out = append(out, s)
	}
	return out
}

// dcMemAddr is the displacement of a memory operand (an absolute address, or an array base with an index), ok false
// for a register, an immediate or a stack/pointer access with a small or negative displacement.
func dcMemAddr(op string) (int64, bool) {
	if m := dcMemDisp.FindStringSubmatch(op); m != nil {
		return hexOf(m[1])
	}
	return 0, false
}

var (
	dcMemDisp = regexp.MustCompile(`^(?:%[a-z]s:)?0x([0-9a-f]+)(?:\(.*\))?$`)
	dcImm     = regexp.MustCompile(`^\$0x([0-9a-f]+)$`)
	dcNop     = regexp.MustCompile(`^(?:nop|fnop |xchg %ax,%ax$|lea 0x0\(.*\),[^,]*$|mov (?:%esi,%esi|%edi,%edi)$)`)
	dcTsc     = regexp.MustCompile(`^(?:rdtscp?|rdpmc|rdmsr|wrmsr)$`)
	// the mnemonics (AT&T and Intel) whose memory operand is only read, or no access at all; the second those of one operand
	dcReads  = regexp.MustCompile(`^(?:cmp|test|push|call|j|lea|prefetch|u?comis|fld|fu?com|fi?add|fi?sub|fi?mul|fi?div|ficom|fild|ldmxcsr|fxrstor|bound|ver[rw]|l[gi]dt|invlpg|out|bt(?:$|[^crs]))`)
	dcReads1 = regexp.MustCompile(`^i?(?:mul|div)`)
)

func dcNoWrite(mn string, nops int) bool {
	return dcReads.MatchString(mn) || nops == 1 && dcReads1.MatchString(mn)
}

// dcScanC reads the instructions of the C module against its symbols; alias is codeAndData's (every data name).
func dcScanC(cf *cFacts) (fns map[string]*dcFn, alias map[string]string) {
	code, data, alias := cf.codeAndData()
	fns = map[string]*dcFn{}
	at := map[int64]*dcFn{}
	for _, s := range code { // a second name of one address is an alias of the same code
		if at[s.VA] == nil {
			at[s.VA] = newDcFn("c:" + s.Name)
		}
		fns["c:"+s.Name] = at[s.VA]
	}
	for _, s := range code {
		f := at[s.VA]
		if f.ID != "c:"+s.Name {
			continue
		}
		for _, in := range cf.of(s) {
			if in.Mn == "" || dcNop.MatchString(in.Mn+" "+in.Ops) {
				continue
			}
			f.Ins++
			if dcTsc.MatchString(in.Mn) {
				f.Tsc++
			}
			if b, ok := in.branch(); ok {
				switch to := at[b.At]; {
				case b.Ind:
					if b.Call {
						f.Ind++
					}
					if n, ok := dcDataAt(data, b.At); ok && b.Mem {
						f.Rd[n]++
					}
				case b.At < 0:
				case b.At >= s.VA && b.At < s.VA+s.Size:
					if b.At <= in.VA && !b.Call {
						f.Loops++
					}
				case to != nil:
					f.Calls[to.ID]++
				case b.Name != "":
					f.Calls["c:"+strings.SplitN(b.Name, "+", 2)[0]]++
				}
				continue
			}
			args := dcSplitOps(in.Ops, '(', ')')
			for i, a := range args {
				if m := dcImm.FindStringSubmatch(a); m != nil {
					if v, _ := hexOf(m[1]); v >= 0x1000 && at[v] != nil {
						f.Refs[at[v].ID]++
					}
				}
				v, ok := dcMemAddr(a)
				n, ok2 := dcDataAt(data, v)
				switch {
				case !ok || !ok2 || in.Mn == "lea":
				case i == len(args)-1 && !dcNoWrite(in.Mn, len(args)):
					f.Wr[n]++
				default:
					f.Rd[n]++
				}
			}
		}
	}
	return dcMerge(fns), alias
}

// ---- asm ----

var (
	dcAsmMarker = regexp.MustCompile(`^(?:<\d+>\s*)+`)
	dcAsmLabel  = regexp.MustCompile(`^[A-Za-z_@$?.][A-Za-z0-9_@$?#~.]*:\s*`)
	dcAsmIdent  = regexp.MustCompile(`[A-Za-z_@$?][A-Za-z0-9_@$?#~]*`)
	dcAsmPrefix = regexp.MustCompile(`^(?:(?:lock|rep|repn?[ez]|[oa]16)\s+)+`)
	// the words of an operand that are no symbol: sizes, registers, keywords of nasm
	dcAsmSkip = regexp.MustCompile(`(?i)^(?:[dqto]?word|byte|near|short|far|ptr|e?[abcd]x|e?[sd]i|e?[bs]p|[abcd][lh]|[cdefgs]s|st[01]|to|strict|nosplit|rel|abs|cr[0234])$`)
)

// asmLabels are the labels of the asm part [org, end) by address; a local label (`x.y`) belongs to its function.
func (m nasmMap) asmLabels(org, end int64) (out []fSym) {
	for _, l := range m.Labels {
		if l.VA >= org && l.VA < end && !strings.Contains(l.Name, ".") {
			out = append(out, l)
		}
	}
	return sortSyms(out)
}

// dcScanAsm reads the cave's instruction lines against the labels of the map.
func dcScanAsm(cf *cFacts, org, end int64) (fns map[string]*dcFn, labelSet map[string]bool, boot string) {
	labels := cf.Map.asmLabels(org, end)
	labelSet = map[string]bool{}
	for _, l := range labels {
		labelSet[l.Name] = true
	}
	fns = map[string]*dcFn{}
	minVA := int64(1 << 40)
	dcWalkAsm(cf.Asm, labels, func(label string, va int64, _, src string) {
		id := "a:" + label
		fn := fns[id]
		if fn == nil {
			fn = newDcFn(id)
			fns[id] = fn
		}
		if va < minVA {
			minVA, boot = va, id
		}
		if src == "" {
			return
		}
		src = dcAsmPrefix.ReplaceAllString(src, "")
		mn := strings.ToLower(strings.Fields(src)[0])
		fn.Ins++
		if dcTsc.MatchString(mn) {
			fn.Tsc++
		}
		args := dcSplitOps(src[len(mn):], '[', ']')
		jump := len(args) == 1 && (mn == "call" || mn[0] == 'j' || mn == "loop")
		if jump && mn == "call" && (strings.Contains(args[0], "[") || len(dcIdents(args[0])) != 1) {
			fn.Ind++
		}
		for i, a := range args {
			ids := dcIdents(a)
			mem := strings.Contains(a, "[")
			for _, n := range ids {
				x, isC := strings.CutPrefix(n, "OCC_")
				_, equ := cf.Map.Equ[n]
				to := dcID(n)
				known := isC || labelSet[n] && to != id
				switch {
				case jump && (mem || len(ids) > 1):
					fn.Rd[x]++
				case jump && known:
					fn.Calls[to]++
				case jump:
				case mem && (isC || labelSet[n] || equ):
					if i == 0 && !dcNoWrite(mn, len(args)) {
						fn.Wr[x]++
					} else {
						fn.Rd[x]++
					}
				case !mem && known:
					fn.Refs[to]++
				}
			}
		}
	})
	return fns, labelSet, boot
}

// dcIdents are the symbols an operand names.
func dcIdents(op string) []string {
	return slices.DeleteFunc(dcAsmIdent.FindAllString(op, -1), dcAsmSkip.MatchString)
}

// dcWalkAsm calls visit for every line of the cave listing (simd: `va<TAB>hex<TAB>source`) with the asm label of labels that holds
// it and the source without its line marker, label and comment.
func dcWalkAsm(lines []caveLine, labels []fSym, visit func(label string, va int64, hex, src string)) {
	for _, l := range lines {
		i := sort.Search(len(labels), func(i int) bool { return labels[i].VA > l.VA }) - 1
		if i < 0 {
			continue
		}
		src, _, _ := strings.Cut(dcAsmMarker.ReplaceAllString(strings.TrimSpace(l.Src), ""), ";")
		visit(labels[i].Name, l.VA, strings.TrimSpace(l.Hex), strings.TrimSpace(dcAsmLabel.ReplaceAllString(src, "")))
	}
}

var dcClone = regexp.MustCompile(`(\.(constprop|isra|part|cold|lto_priv)(\.\d+)?)+$`)

// dcBase is a function name without the suffixes gcc gives a clone (foo.constprop.0, foo.isra.0, foo.part.0, foo.cold):
// a clone exists in one flavour and not in the other by the inlining of the day, so a function and its clones are one.
func dcBase(n string) string { return dcClone.ReplaceAllString(n, "") }

// dcMerge folds the clones of every function into it, by base name (the metrics add up).
func dcMerge(in map[string]*dcFn) map[string]*dcFn {
	out := map[string]*dcFn{}
	done := map[*dcFn]*dcFn{}
	for _, n := range slices.Sorted(maps.Keys(in)) {
		f := in[n]
		if done[f] != nil {
			continue // an alias of code already folded in
		}
		b := dcBase(n)
		if out[b] == nil {
			out[b] = newDcFn(b)
		}
		done[f] = out[b]
		out[b].add(f)
	}
	// aliases (two names of one address) keep their own name
	for n, f := range in {
		if out[n] == nil && dcBase(n) == n {
			out[n] = done[f]
		}
	}
	return out
}
