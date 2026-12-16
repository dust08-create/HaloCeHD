package main

import (
	"cmp"
	"context"
	"debug/elf"
	"errors"
	"maps"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"sort"
	"strconv"
	"strings"
	"sync"
)

// cFacts is what one build is made of, read once per flavour and shared by isa and dev-cap (#913, #866
// section 6): the symbol table of the linked C module (debug/elf), its instructions (`objdump -d`, the one tool run), the
// instruction lines of the cave and the nasm map. A check takes a filter of these and never reads the text again.
type cFacts struct {
	Syms []fSym     // the C module's symbols, by address then name
	Ins  []fIns     // the C module's instructions, by address
	Asm  []caveLine // the cave's instruction lines (the build's Simd)
	Map  nasmMap
}

// factsOnce is the facts of one flavour build, read on first use.
type factsOnce struct {
	sync.Once
	f   *cFacts
	err error
}

// fSym is one symbol (Sec is "" for an absolute or undefined one), or one label of the map. Vis: a symbol that is not of
// default visibility (the linker's __start_x/__stop_x) is no function, object or label of the C module.
type fSym struct {
	Name     string
	VA, Size int64
	Type     elf.SymType
	Bind     elf.SymBind
	Sec      string
	Vis      elf.SymVis
}

// fIns is one instruction: Fn is the heading objdump printed above it (Head numbers the headings), Mn and Ops its text
// without prefixes.
type fIns struct {
	VA                     int64
	Head                   int
	Fn, Sec, Text, Mn, Ops string
}

// caveLine is one instruction line of the cave listing: `va<TAB>hex<TAB>source`.
type caveLine struct {
	VA       int64
	Hex, Src string
}

// nasmMap is the map of the cave: Equ the `Value Name` rows (the OCC_x equates, constants), Labels the `Real Virtual Name`
// rows (at the virtual address) in order.
type nasmMap struct {
	Equ    map[string]int64
	Labels []fSym
}

var (
	disHead = regexp.MustCompile(`^[0-9a-f]+ <([^>]+)>:$`)
	objLine = regexp.MustCompile(`^\s*([0-9a-f]+):\t(.*)$`)
)

func hexOf(s string) (int64, bool) {
	v, err := strconv.ParseUint(s, 16, 63)
	return int64(v), err == nil && s != ""
}

// newFacts parses the text parts: the disassembly, the cave listing and the map.
func newFacts(syms []fSym, dis, simd, mapText string) *cFacts {
	f := &cFacts{Syms: syms, Map: nasmMap{Equ: map[string]int64{}}}
	sec, fn, head := "", "", 0
	for _, l := range strings.Split(normNL(dis), "\n") {
		if s, ok := strings.CutPrefix(l, "Disassembly of section "); ok {
			sec = strings.TrimSuffix(strings.TrimSpace(s), ":")
		} else if m := disHead.FindStringSubmatch(l); m != nil {
			fn, head = m[1], head+1
		} else if m := objLine.FindStringSubmatch(l); m != nil {
			a, _ := hexOf(m[1])
			t := strings.TrimSpace(m[2])
			mn, ops := isaSplit(t)
			f.Ins = append(f.Ins, fIns{a, head, fn, sec, t, mn, ops})
		}
	}
	slices.SortStableFunc(f.Ins, func(a, b fIns) int { return cmp.Compare(a.VA, b.VA) })
	for _, l := range strings.Split(simd, "\n") {
		if p := strings.SplitN(l, "\t", 3); len(p) == 3 {
			if va, ok := hexOf(p[0]); ok {
				f.Asm = append(f.Asm, caveLine{va, p[1], p[2]})
			}
		}
	}
	for _, l := range strings.Split(normNL(mapText), "\n") {
		w := strings.Fields(l)
		if len(w) < 2 || len(w) > 3 {
			continue
		}
		v, ok := hexOf(w[0])
		if va, ok2 := hexOf(w[1]); ok && len(w) == 2 && len(w[0]) == 8 {
			f.Map.Equ[w[1]] = v
		} else if ok && ok2 && len(w) == 3 {
			f.Map.Labels = append(f.Map.Labels, fSym{Name: w[2], VA: va})
		}
	}
	return f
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

var dcMemDisp = regexp.MustCompile(`^(?:%[a-z]s:)?0x([0-9a-f]+)(?:\(.*\))?$`)

// dcMemAddr is the displacement of a memory operand (an absolute address, or an array base with an index), ok false
// for a register, an immediate or a stack/pointer access with a small or negative displacement.
func dcMemAddr(op string) (int64, bool) {
	if m := dcMemDisp.FindStringSubmatch(op); m != nil {
		return hexOf(m[1])
	}
	return 0, false
}

// fBr is a call or jump of one operand (jcc and loop jump too). Direct: At the target, Name what objdump printed of it
// (`se_kalloc`, `f+0x10`). Ind (`*x`, through memory or a register): At the address it reads when it has one (Mem), Slot
// when that address is the whole operand (`*0x1d6728`, a kernel import slot).
type fBr struct {
	Call, Ind, Mem, Slot bool
	At                   int64
	Name                 string
}

// branch decodes in as a call or jump, the walkers' one reading of them; ok false for any other
// instruction; At is -1 for a direct one whose target does not read as an address.
func (in fIns) branch() (b fBr, ok bool) {
	args := dcSplitOps(in.Ops, '(', ')')
	if in.Mn == "" || len(args) != 1 || in.Mn != "call" && in.Mn[0] != 'j' && !strings.HasPrefix(in.Mn, "loop") {
		return b, false
	}
	b.Call = in.Mn == "call"
	if t, ind := strings.CutPrefix(args[0], "*"); ind {
		b.Ind = true
		b.At, b.Mem = dcMemAddr(t)
		b.Slot = b.Mem && !strings.ContainsAny(t, "(:")
		return b, true
	}
	f := append(strings.Fields(args[0]), "", "")
	if a, ok := hexOf(f[0]); ok {
		b.At, b.Name = a, strings.Trim(f[1], "<>")
	} else {
		b.At = -1
	}
	return b, true
}

// asmEnd is the end of the asm part: the map's label asm_end.
func (m nasmMap) asmEnd() (int64, bool) {
	for _, l := range m.Labels {
		if l.Name == "asm_end" {
			return l.VA, true
		}
	}
	return 0, false
}

func asmEnd(mapText string) (int64, bool) { return newFacts(nil, "", "", mapText).Map.asmEnd() }

// elfSyms reads the symbol table of the linked C module.
func elfSyms(b []byte) ([]fSym, error) {
	o, err := openElf(b)
	if err != nil {
		return nil, err
	}
	out := make([]fSym, 0, len(o.syms))
	for _, s := range o.syms {
		sec := ""
		if s.Section > elf.SHN_UNDEF && s.Section < elf.SHN_LORESERVE && int(s.Section) < len(o.f.Sections) {
			sec = o.f.Sections[s.Section].Name
		}
		out = append(out, fSym{s.Name, int64(s.Value), int64(s.Size), elf.ST_TYPE(s.Info), elf.ST_BIND(s.Info), sec, elf.ST_VISIBILITY(s.Other)})
	}
	return sortSyms(out), nil
}

func sortSyms(s []fSym) []fSym {
	slices.SortStableFunc(s, func(a, b fSym) int { return cmp.Or(cmp.Compare(a.VA, b.VA), strings.Compare(a.Name, b.Name)) })
	return s
}

// of are the instructions inside s.
func (f *cFacts) of(s fSym) []fIns {
	at := func(va int64) int { return sort.Search(len(f.Ins), func(i int) bool { return f.Ins[i].VA >= va }) }
	return f.Ins[at(s.VA):at(s.VA+s.Size)]
}

// funcs are the function symbols of section sec (the C module is one section, .all).
func (f *cFacts) funcs(sec string) (out []fSym) {
	for _, s := range f.Syms {
		if s.Type == elf.STT_FUNC && s.Sec == sec && s.Vis == 0 {
			out = append(out, s)
		}
	}
	return out
}

// names are the symbol names nm prints (no file or section symbol) and the map's equates (OCC_x is the C symbol x).
func (f *cFacts) names() []string {
	seen := map[string]bool{}
	for _, s := range f.Syms {
		if s.Name != "" && s.Type != elf.STT_FILE && s.Type != elf.STT_SECTION {
			seen[s.Name] = true
		}
	}
	for n := range f.Map.Equ {
		seen[strings.TrimPrefix(n, "OCC_")] = true
	}
	return slices.Sorted(maps.Keys(seen))
}

// dcStaticN is the number gcc appends to a function-local static (counter.12).
var dcStaticN = regexp.MustCompile(`\.\d+$`)

// code and data are the walkers' view of the symbols, any section. code: the functions, and the labels of a global asm block
// of the C module (no type, no size: one runs to the next symbol of any kind; one at a function's address is a name of it).
// data: the objects, a function-local static without its .N (N differs per flavour), two names of one address folded into
// the first by name (alias maps every name to it: gov_tsc_us = pf_tsc_us must win in every flavour alike).
func (f *cFacts) codeAndData() (code, data []fSym, alias map[string]string) {
	var labels []fSym
	var all []int64
	fnAt := map[int64]bool{}
	for _, s := range f.Syms {
		switch {
		case s.Vis != 0:
			continue
		case s.Type == elf.STT_FUNC:
			code, fnAt[s.VA] = append(code, s), true
		case s.Type == elf.STT_OBJECT:
			s.Name = dcStaticN.ReplaceAllString(s.Name, "")
			data = append(data, s)
		case s.Type == elf.STT_NOTYPE && s.Bind != elf.STB_WEAK && s.Size == 0 && s.Sec != "":
			labels = append(labels, s)
		default:
			continue
		}
		all = append(all, s.VA)
	}
	slices.Sort(all)
	for _, l := range labels {
		if i := sort.Search(len(all), func(i int) bool { return all[i] > l.VA }); !fnAt[l.VA] && i < len(all) {
			l.Size = all[i] - l.VA
			code = append(code, l)
		}
	}
	alias = map[string]string{}
	var uniq []fSym
	for _, d := range sortSyms(data) {
		if n := len(uniq); n > 0 && uniq[n-1].VA == d.VA {
			uniq[n-1].Size = max(uniq[n-1].Size, d.Size)
			alias[d.Name] = uniq[n-1].Name
			continue
		}
		alias[d.Name] = d.Name
		uniq = append(uniq, d)
	}
	return sortSyms(code), uniq, alias
}

// facts reads fb once: the symbols of its .elf natively, its disassembly with the build's own objdump.
func (fb *flavBuild) facts(ctx context.Context) (*cFacts, error) {
	fb.cf.Do(func() { fb.cf.f, fb.cf.err = readFacts(ctx, fb) })
	return fb.cf.f, fb.cf.err
}

func readFacts(ctx context.Context, fb *flavBuild) (*cFacts, error) {
	if len(fb.A.Elf) == 0 {
		return nil, errors.New("the build left no linked C module (cache entry without elf; rebuild with --no-cache)")
	}
	syms, err := elfSyms(fb.A.Elf)
	if err != nil {
		return nil, err
	}
	dir, err := os.MkdirTemp("", "h7-facts-")
	if err != nil {
		return nil, err
	}
	defer os.RemoveAll(dir)
	elfPath := filepath.ToSlash(filepath.Join(dir, "occ.elf"))
	if err := os.WriteFile(elfPath, fb.A.Elf, 0o644); err != nil {
		return nil, err
	}
	dis, err := runTool(ctx, "", fb.sp.tc.prog("objdump"), "-d", "--no-show-raw-insn", elfPath)
	if err != nil {
		return nil, err
	}
	return newFacts(syms, dis, string(fb.A.Simd), string(fb.A.Map)), nil
}
