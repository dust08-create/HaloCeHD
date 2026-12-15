package main

import (
	"maps"
	"regexp"
	"slices"
	"sort"
	"strconv"
	"strings"
)

// The reading of the built code for `devcost` (#785, D-proc-236): per function of one flavour, how many instructions,
// time-stamp reads, writes to and reads of globals, loops, and what it calls. C comes from objdump over the linked C
// module (occ.elf, the same files `isa` reads), assembly from the nasm listing of the cave (the `Simd` chunks of the
// build: every instruction line of the asm part, flavour resolved, macros expanded, with its address). Nothing here
// judges; check_devcost.go compares the flavours.

// dcFn is one function (a C function of the C module, or an asm label with its instructions up to the next label).
type dcFn struct {
	Name  string
	Asm   bool
	Size  int
	Ins   int            // instructions (padding nops not counted)
	Tsc   int            // rdtsc / rdtscp / rdpmc / rdmsr / wrmsr
	Loops int            // backward jumps inside the function (C only)
	Ind   int            // indirect calls (call *x): where they go cannot be followed
	Wr    map[string]int // global (data symbol) -> stores to it
	Rd    map[string]int // global -> reads of it
	Calls map[string]int // direct calls and jumps out of the function (C names, asm labels)
	Refs  map[string]int // addresses taken (C functions, asm labels), also the C functions an asm line names (OCC_x)
}

func newDcFn(name string, asm bool, size int) *dcFn {
	return &dcFn{Name: name, Asm: asm, Size: size, Wr: map[string]int{}, Rd: map[string]int{}, Calls: map[string]int{}, Refs: map[string]int{}}
}

func (f *dcFn) writes() (n int) {
	for _, c := range f.Wr {
		n += c
	}
	return n
}

// dcFlavour is everything read from one flavour.
type dcFlavour struct {
	Name  string
	C     map[string]*dcFn
	Asm   map[string]*dcFn
	Syms  map[string]bool // every global name: C data symbols and asm labels (an OCC_x of the asm is the C symbol x)
	Boot  string          // the asm function at the cave start (the hook at hook_va calls it)
	Hooks map[string]bool // names in the data lines of the asm: the hook table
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

var dcMemDisp = regexp.MustCompile(`^(?:%[a-z]s:)?(-?0x[0-9a-f]+)?(\(.*\))?$`)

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
	if op == "" || op[0] == '$' || op[0] == '*' || op[0] == '%' && !strings.Contains(op, ":") {
		return 0, false
	}
	m := dcMemDisp.FindStringSubmatch(op)
	if m == nil || m[1] == "" || strings.HasPrefix(m[1], "-") {
		return 0, false
	}
	v, err := strconv.ParseInt(m[1][2:], 16, 64)
	return v, err == nil
}

// dcNoWrite are the mnemonics whose last operand is a memory operand that is only read (or no access at all).
func dcNoWrite(mn string, nops int) bool {
	for _, p := range []string{"cmp", "test", "push", "call", "jmp", "lea", "prefetch", "ucomis", "comis", "fld", "fcom", "fucom", "fadd", "fsub",
		"fmul", "fdiv", "fiadd", "fisub", "fimul", "fidiv", "ficom", "fild", "ldmxcsr", "fxrstor", "bound", "verr", "verw", "lgdt", "lidt", "invlpg", "bt"} {
		if strings.HasPrefix(mn, p) {
			if p == "bt" && (mn == "btc" || mn == "bts" || mn == "btr" || strings.HasPrefix(mn, "btc") || strings.HasPrefix(mn, "bts") || strings.HasPrefix(mn, "btr")) {
				return false
			}
			return true
		}
	}
	if mn[0] == 'j' {
		return true
	}
	if nops == 1 {
		for _, p := range []string{"mul", "imul", "div", "idiv"} {
			if strings.HasPrefix(mn, p) {
				return true
			}
		}
	}
	return false
}

func dcNop(mn, ops string) bool {
	switch {
	case strings.HasPrefix(mn, "nop"), mn == "xchg" && ops == "%ax,%ax", mn == "fnop":
		return true
	case mn == "lea" && strings.HasPrefix(ops, "0x0(") && strings.HasSuffix(ops, ")"+","+ops[strings.LastIndex(ops, ",")+1:]):
		return true
	case mn == "mov" && (ops == "%esi,%esi" || ops == "%edi,%edi"):
		return true
	}
	return false
}

func dcIsTsc(mn string) bool {
	return mn == "rdtsc" || mn == "rdtscp" || mn == "rdpmc" || mn == "rdmsr" || mn == "wrmsr"
}

// dcScanC reads the instructions of the C module against its symbols; alias is codeAndData's (every data name).
func dcScanC(cf *cFacts) (fns map[string]*dcFn, alias map[string]string) {
	fsyms, data, alias := cf.codeAndData()
	type rng struct {
		va, end int64
		f       *dcFn
	}
	var rs []rng
	byVA := map[int64][]string{}
	fns = map[string]*dcFn{}
	seen := map[int64]*dcFn{}
	for _, s := range fsyms {
		byVA[s.VA] = append(byVA[s.VA], s.Name)
		if f := seen[s.VA]; f != nil {
			fns[s.Name] = f // an alias of the same code
			continue
		}
		f := newDcFn(s.Name, false, int(s.Size))
		seen[s.VA] = f
		fns[s.Name] = f
		rs = append(rs, rng{s.VA, s.VA + s.Size, f})
	}
	k := 0
	for _, in := range cf.Ins {
		addr, mn, ops := in.VA, in.Mn, in.Ops
		for k > 0 && rs[k-1].va > addr {
			k--
		}
		for k < len(rs) && rs[k].end <= addr {
			k++
		}
		if k >= len(rs) || addr < rs[k].va {
			continue
		}
		f := rs[k].f
		if mn == "" || dcNop(mn, ops) {
			continue
		}
		f.Ins++
		if dcIsTsc(mn) {
			f.Tsc++
		}
		args := dcSplitOps(ops, '(', ')')
		isCall, isJmp := mn == "call", mn == "jmp" || (mn[0] == 'j' && mn != "jmp") || strings.HasPrefix(mn, "loop")
		if (isCall || isJmp) && len(args) == 1 {
			t := args[0]
			if strings.HasPrefix(t, "*") {
				if isCall {
					f.Ind++
				}
				if a, ok := dcMemAddr(t[1:]); ok {
					if n, ok := dcDataAt(data, a); ok {
						f.Rd[n]++
					}
				}
				continue
			}
			fld := strings.Fields(t)
			if len(fld) == 0 {
				continue
			}
			ta, err := strconv.ParseInt(fld[0], 16, 64)
			if err != nil {
				continue
			}
			inside := ta >= rs[k].va && ta < rs[k].end
			if inside {
				if ta <= addr && !isCall {
					f.Loops++
				}
				continue
			}
			if names := byVA[ta]; len(names) > 0 {
				f.Calls[names[0]]++
			} else if len(fld) > 1 {
				f.Calls[strings.Trim(strings.SplitN(fld[1], "+", 2)[0], "<>")]++
			}
			continue
		}
		for i, a := range args {
			if strings.HasPrefix(a, "$0x") && !strings.HasPrefix(a, "$0x-") {
				if v, err := strconv.ParseInt(a[3:], 16, 64); err == nil {
					if names := byVA[v]; len(names) > 0 && v >= 0x1000 {
						f.Refs[names[0]]++
					}
				}
			}
			a2, ok := dcMemAddr(a)
			if !ok || mn == "lea" {
				continue
			}
			n, ok := dcDataAt(data, a2)
			if !ok {
				continue
			}
			if i == len(args)-1 && !dcNoWrite(mn, len(args)) {
				f.Wr[n]++
			} else {
				f.Rd[n]++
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
)

var dcAsmSkip = map[string]bool{"dword": true, "word": true, "byte": true, "qword": true, "tword": true, "oword": true, "near": true, "short": true, "far": true,
	"ptr": true, "eax": true, "ebx": true, "ecx": true, "edx": true, "esi": true, "edi": true, "ebp": true, "esp": true, "ax": true, "bx": true, "cx": true,
	"dx": true, "si": true, "di": true, "bp": true, "sp": true, "al": true, "ah": true, "bl": true, "bh": true, "cl": true, "ch": true, "dl": true, "dh": true,
	"cs": true, "ds": true, "es": true, "fs": true, "gs": true, "ss": true, "st0": true, "st1": true, "to": true, "strict": true, "nosplit": true, "rel": true, "abs": true,
	"cr0": true, "cr2": true, "cr3": true, "cr4": true}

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
		fn := fns[label]
		if fn == nil {
			fn = newDcFn(label, true, 0)
			fns[label] = fn
		}
		if va < minVA {
			minVA, boot = va, label
		}
		if src == "" {
			return
		}
		w := strings.Fields(src)
		for len(w) > 1 && (w[0] == "lock" || w[0] == "rep" || w[0] == "repe" || w[0] == "repne" || w[0] == "repz" || w[0] == "repnz" || w[0] == "o16" || w[0] == "a16") {
			w = w[1:]
		}
		mn := strings.ToLower(w[0])
		rest := strings.TrimSpace(src[strings.Index(src, w[0])+len(w[0]):])
		fn.Ins++
		if dcIsTsc(mn) {
			fn.Tsc++
		}
		args := dcSplitOps(rest, '[', ']')
		idents := func(op string) []string {
			var out []string
			for _, id := range dcAsmIdent.FindAllString(op, -1) {
				if !dcAsmSkip[strings.ToLower(id)] {
					out = append(out, id)
				}
			}
			return out
		}
		isCall, isJmp := mn == "call", mn == "jmp" || mn[0] == 'j' || mn == "loop"
		if (isCall || isJmp) && len(args) == 1 {
			ids := idents(args[0])
			target := ""
			if len(ids) == 1 && !strings.Contains(args[0], "[") {
				target = ids[0]
			}
			if target == "" {
				if isCall {
					fn.Ind++
				}
				for _, id := range ids {
					fn.Rd[strings.TrimPrefix(id, "OCC_")]++
				}
				return
			}
			if x, ok := strings.CutPrefix(target, "OCC_"); ok {
				fn.Calls["c:"+x]++
			} else if labelSet[target] && target != fn.Name {
				fn.Calls[target]++
			}
			return
		}
		for i, a := range args {
			inBr := strings.Contains(a, "[")
			for _, id := range idents(a) {
				x, isC := strings.CutPrefix(id, "OCC_")
				_, equ := cf.Map.Equ[id]
				switch {
				case inBr && (isC || labelSet[id] || equ):
					if i == 0 && !dcAsmNoWrite(mn, len(args)) {
						fn.Wr[x]++
					} else {
						fn.Rd[x]++
					}
				case !inBr && isC:
					fn.Refs["c:"+x]++
				case !inBr && labelSet[id] && id != fn.Name:
					fn.Refs[id]++
				}
			}
		}
	})
	return fns, labelSet, boot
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

func dcAsmNoWrite(mn string, nops int) bool {
	for _, p := range []string{"cmp", "test", "push", "lea", "prefetch", "ucomis", "comis", "fld", "fcom", "fucom", "fadd", "fsub", "fmul", "fdiv", "fild", "fiadd", "fisub", "fimul", "fidiv", "bt", "ldmxcsr", "lgdt", "lidt", "invlpg", "out"} {
		if strings.HasPrefix(mn, p) {
			return !(p == "bt" && len(mn) == 3 && mn != "bt")
		}
	}
	if nops == 1 {
		for _, p := range []string{"mul", "imul", "div", "idiv"} {
			if mn == p {
				return true
			}
		}
	}
	return false
}

var dcClone = regexp.MustCompile(`(\.(constprop|isra|part|cold|lto_priv)(\.\d+)?)+$`)

// dcBase is a function name without the suffixes gcc gives a clone (foo.constprop.0, foo.isra.0, foo.part.0, foo.cold):
// a clone exists in one flavour and not in the other by the inlining of the day, so a function and its clones are one.
func dcBase(n string) string { return dcClone.ReplaceAllString(n, "") }

// dcMerge folds the clones of every function into it, by base name (the metrics add up; the call and reference names are
// base names too).
func dcMerge(in map[string]*dcFn) map[string]*dcFn {
	out := map[string]*dcFn{}
	done := map[*dcFn]*dcFn{}
	names := slices.Sorted(maps.Keys(in))
	for _, n := range names {
		f := in[n]
		if done[f] != nil {
			continue // an alias of code already folded in
		}
		b := dcBase(n)
		g := out[b]
		if g == nil {
			g = newDcFn(b, f.Asm, 0)
			out[b] = g
		}
		done[f] = g
		g.Size += f.Size
		g.Ins += f.Ins
		g.Tsc += f.Tsc
		g.Loops += f.Loops
		g.Ind += f.Ind
		for _, p := range []struct{ to, from map[string]int }{{g.Wr, f.Wr}, {g.Rd, f.Rd}} {
			for k, v := range p.from {
				p.to[k] += v
			}
		}
		for k, v := range f.Calls {
			if kb := dcBase(k); kb != b {
				g.Calls[kb] += v
			}
		}
		for k, v := range f.Refs {
			if kb := dcBase(k); kb != b {
				g.Refs[kb] += v
			}
		}
	}
	// aliases (two names of one address) keep their own name
	for n, f := range in {
		if _, ok := out[n]; !ok && dcBase(n) == n && done[f] != nil {
			out[n] = done[f]
		}
	}
	return out
}
