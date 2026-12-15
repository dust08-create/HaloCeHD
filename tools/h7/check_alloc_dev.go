package main

import (
	"cmp"
	"context"
	"fmt"
	"maps"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"sync"
)

// alloc-dev (#746, S2b of #734; owner D-arch-237, D-proc-232 Q4; design section 1b): every memory allocation that
// exists only in playtest or dev builds goes through the 10 MB dev region (dv_pool_alloc, dv_contig_alloc in
// src/dev/dv_mem.c). The allocator list is data (tools/h7/data/allocators.tsv, seeded from the Rust check
// git:archive/gate-pre-h7:gate/crates/archcheck/src/alloc.rs and its known holes).
//
// A dev-only site is
//   - any allocator token in a file of src/dev/ or src/playtest/ (read as written, comments blanked); and
//   - any allocator token of the preprocessed code of a dev flavour (gcc -E over the recipe's C sources with the
//     flavour's defines; the nasm source resolved the same way) at a file:line that the release view does not have.
//     That catches an #ifdef TELEM block in a shared file, and a macro of a shared header used there.
//
// The only exception is the one region-setup function of allocators.tsv (src/dev/dv_mem.c:dv_kmem), and only for the
// class kernel. No baseline (D-proc-124): the check passes on a clean tree or lists the sites.
//
// Deviation from the design text: the asm is not run through `nasm -E`. NASM's preprocess-only mode stops at
// `%if PT_C_MAX + ... > PT_REGION` of src/playtest/64_playtest.asm ("symbol references not supported in
// preprocess-only mode": the sizes are `equ` symbols). allocAsmView resolves %include, %define, %ifdef, %ifndef,
// %elifdef, %else, %endif itself; any other %if is unknown, so both its branches count as active (a site under it
// can only be taken as shared, never as dev-only: a miss, never a false alarm). Macro bodies are text: a macro that
// holds a slot is a site where it is defined, and a call of the macro is not.

const allocatorsFile = "tools/h7/data/allocators.tsv"

func init() {
	registerCheck(&Check{
		ID:     "alloc-dev",
		Short:  "allocations that exist only in playtest or dev builds go through the dev region (dv_*), not a kernel allocator",
		Rule:   "D-arch-237, D-proc-232 Q4, D-proc-124",
		Inputs: []string{"src/**", allocatorsFile},
		Run:    checkAllocDev,
	})
}

// ---- the allocator list ----

type allocRow struct{ Class, What string }

type allocList struct {
	names, members         map[string]allocRow
	slotVals, ordVals      map[uint64]allocRow
	addrVals               map[uint64]allocRow // stock game functions at a fixed address that allocate (#808)
	ordcalls               map[string]bool
	regionFile, regionFunc string
	regionRows             int
}

func parseAllocators(text string) (*allocList, error) {
	t, err := parseTSV(allocatorsFile, text, []string{"kind", "token", "class", "what"})
	if err != nil {
		return nil, err
	}
	l := &allocList{names: map[string]allocRow{}, members: map[string]allocRow{}, ordcalls: map[string]bool{},
		slotVals: map[uint64]allocRow{}, ordVals: map[uint64]allocRow{}, addrVals: map[uint64]allocRow{}}
	for i, f := range t.rows {
		kind, tok, class := f[0], f[1], f[2]
		row := allocRow{class, f[3]}
		bad := func(m string) error { return fmt.Errorf("%s: row %d (%s %s): %s", allocatorsFile, i+1, kind, tok, m) }
		switch kind {
		case "name", "member", "slot", "ordinal":
			if class != "kernel" && class != "wrapper" && class != "d3d" && class != "heap" {
				return nil, bad("class is kernel, wrapper, d3d or heap")
			}
			if kind == "member" && class == "kernel" {
				return nil, bad("a member (a D3D call by name) is never class kernel")
			}
			if (kind == "slot" || kind == "ordinal") && class != "kernel" {
				return nil, bad("a slot or an ordinal is a kernel allocator")
			}
		case "addr":
			if class != "wrapper" {
				return nil, bad("an address row is a stock game function: class wrapper")
			}
		case "ordcall":
		case "region-setup":
			l.regionRows++
			p, fn, ok := strings.Cut(tok, ":")
			if !ok || p == "" || fn == "" {
				return nil, bad("token is path:function")
			}
			l.regionFile, l.regionFunc = p, fn
			continue
		default:
			return nil, bad("kind is name, member, slot, ordinal, addr, ordcall or region-setup")
		}
		switch kind {
		case "name":
			l.names[tok] = row
		case "member":
			l.members[tok] = row
		case "ordcall":
			l.ordcalls[tok] = true
		case "addr":
			v, ok := allocNumval(tok)
			if !ok {
				return nil, bad("token is not a number")
			}
			l.addrVals[v] = row
		case "slot", "ordinal":
			v, ok := allocNumval(tok)
			if !ok {
				return nil, bad("token is not a number")
			}
			if kind == "slot" {
				l.slotVals[v] = row
			} else {
				l.ordVals[v] = row
			}
		}
	}
	if l.regionRows != 1 {
		return nil, fmt.Errorf("%s: %d region-setup rows, exactly one is allowed (D-arch-237)", allocatorsFile, l.regionRows)
	}
	return l, nil
}

// allocNumval is the value of a C / nasm numeric spelling: 0x1D6728, 1D6728h, 1926952. C suffixes u and l are dropped by the caller.
func allocNumval(s string) (uint64, bool) {
	var v uint64
	var err error
	switch {
	case len(s) > 2 && (s[:2] == "0x" || s[:2] == "0X"):
		v, err = strconv.ParseUint(strings.ReplaceAll(s[2:], "_", ""), 16, 64)
	case len(s) > 1 && (s[len(s)-1] == 'h' || s[len(s)-1] == 'H') && s[0] >= '0' && s[0] <= '9':
		v, err = strconv.ParseUint(strings.ReplaceAll(s[:len(s)-1], "_", ""), 16, 64)
	default:
		if s == "" || strings.Trim(s, "0123456789_") != "" {
			return 0, false
		}
		v, err = strconv.ParseUint(strings.ReplaceAll(s, "_", ""), 10, 64)
	}
	return v, err == nil
}

// ---- finding the sites in a text ----

type allocHit struct {
	Off  int
	Kind string // name member slot slot-call ordinal
	Tok  string
	Row  allocRow
}

var (
	allocWordRe = regexp.MustCompile(`\w+`)
	allocArgRe  = regexp.MustCompile(`^[ \t\n]*\([ \t]*(\w+)[ \t]*\)`) // the one word in parentheses after an ordinal call's name
)

// hits finds the allocator tokens in stripped text.
func (l *allocList) hits(t string, asm bool) (out []allocHit) {
	for _, m := range allocWordRe.FindAllStringIndex(t, -1) {
		i, j := m[0], m[1]
		tok := t[i:j]
		add := func(kind, tok string, r allocRow) { out = append(out, allocHit{i, kind, tok, r}) }
		if tok[0] <= '9' {
			s := tok
			if !asm {
				s = strings.TrimRight(s, "uUlL")
			}
			if v, ok := allocNumval(s); ok && (i == 0 || t[i-1] != '.') && (j == len(t) || t[j] != '.') {
				if r, ok := l.slotVals[v]; ok {
					add("slot", tok, r)
				} else if r, ok := l.slotVals[v>>8]; ok && v&0xFF == 0x15 {
					add("slot-call", tok, r)
				}
			}
			continue
		}
		r, ok := l.names[tok]
		if !ok {
			r, ok = l.names[strings.TrimPrefix(tok, "ptr_")]
		}
		if ok {
			add("name", tok, r)
		}
		if strings.Contains(tok, "Create") {
			for m, r := range l.members {
				if tok == m || strings.HasSuffix(tok, "_"+m) {
					add("member", tok, r)
					break
				}
			}
		}
		if l.ordcalls[tok] {
			if a := allocArgRe.FindStringSubmatch(t[j:]); a != nil {
				if v, ok := allocNumval(strings.TrimRight(a[1], "uUlL")); ok {
					if r, ok := l.ordVals[v]; ok {
						add("ordinal", tok+"("+a[1]+")", r)
					}
				}
			}
		}
	}
	return
}

// ---- the enclosing function ----

// allocCWords and allocIntRe are the keywords and types that are no function name before a parenthesis.
var (
	allocCWords = setOf("if", "while", "for", "switch", "sizeof", "return", "__attribute__", "defined",
		"__asm__", "asm", "__typeof__", "typeof", "__alignof__", "_Alignof", "__extension__",
		"void", "int", "char", "float", "double", "long", "short", "unsigned", "signed", "struct", "const", "static", "inline")
	allocIntRe = regexp.MustCompile(`^[us][0-9]+$`)
)

type allocSiteKey struct {
	allocOrigin
	Kind, Tok string
}

type allocSite struct {
	allocSiteKey
	Func string
	Row  allocRow
	Raw  bool // found in a file of src/dev or src/playtest read as written
}

// sites lists the allocator sites of a view, with the first origin that names each.
func (l *allocList) sites(v *allocView) []allocSite {
	t := stripCode(string(v.Text), v.Asm)
	hs := l.hits(t, v.Asm)
	if len(hs) == 0 {
		return nil
	}
	funcs := cFuncLabels
	if v.Asm {
		funcs = asmLabels
	}
	labels := funcs(t)
	var out []allocSite
	for _, h := range hs {
		if line := lineOf(t, h.Off); line <= len(v.Origins) {
			out = append(out, allocSite{allocSiteKey: allocSiteKey{v.Origins[line-1], h.Kind, h.Tok}, Func: labelAt(labels, h.Off), Row: h.Row})
		}
	}
	return out
}

// ---- the check ----

// allocScan is the whole judgement over a tree and a compiler: findings, and how many sites the region-setup function holds.
func allocScan(ctx context.Context, t *fileTree, root, cc string) ([]Finding, error) {
	bad := func(file, msg, fix string) []Finding {
		return []Finding{{File: file, Rule: "alloc-dev", Msg: msg, Fix: fix}}
	}
	if !t.set[allocatorsFile] {
		return bad(allocatorsFile, "the allocator list is missing", "restore tools/h7/data/allocators.tsv"), nil
	}
	text, err := t.Text(ctx, allocatorsFile)
	if err != nil {
		return nil, err
	}
	l, err := parseAllocators(text)
	if err != nil {
		return bad(allocatorsFile, err.Error(), "fix the row"), nil
	}
	r, err := LoadRecipe(filepath.Join(root, "src", "recipe"))
	if err != nil {
		return bad("src/recipe", "the recipe does not load: "+err.Error(), "fix src/recipe"), nil
	}
	defs, err := allocViewDefs(r)
	if err != nil {
		return bad("src/recipe", err.Error(), "fix src/recipe"), nil
	}
	flags := r.cflags(cc, "-O2", nil, "")

	// 1. the preprocessed views, in parallel
	jobs := allocJobs(t, r, defs, true)
	type res struct {
		sites []allocSite
		unk   []allocOrigin
	}
	results, err := allocPar(jobs, func(j allocJob) (res, error) {
		var (
			v   *allocView
			err error
		)
		if j.src == "" {
			v, err = allocAsmView(ctx, t, "src/halo720.asm", j.def.ASM, j.def.Name+" asm")
		} else {
			v, err = allocCompile(ctx, root, cc, flags, j.def, j.src)
		}
		if err != nil {
			return res{}, err
		}
		return res{l.sites(v), v.Unknown}, nil
	})
	if err != nil {
		return nil, err
	}
	release := map[allocSiteKey]bool{}
	dev := map[allocSiteKey]allocSite{}
	unknown := map[allocOrigin]bool{}
	for i, rs := range results {
		for _, u := range rs.unk {
			unknown[u] = true
		}
		for _, s := range rs.sites {
			if jobs[i].def.Dev {
				if _, ok := dev[s.allocSiteKey]; !ok {
					dev[s.allocSiteKey] = s
				}
			} else {
				release[s.allocSiteKey] = true
			}
		}
	}
	all := map[allocSiteKey]allocSite{}
	for k, s := range dev {
		if !release[k] {
			all[k] = s
		}
	}

	// 2. the files of src/dev and src/playtest, as written
	var raw []string
	for _, p := range t.Under("src", ".c", ".h", ".asm", ".inc") {
		if strings.HasPrefix(p, "src/dev/") || strings.HasPrefix(p, "src/playtest/") {
			raw = append(raw, p)
		}
	}
	if err := t.Prefetch(ctx, raw); err != nil {
		return nil, err
	}
	for _, p := range raw {
		body, _ := t.Text(ctx, p)
		v := &allocView{Name: p, Text: []byte(body), Asm: strings.HasSuffix(p, ".asm") || strings.HasSuffix(p, ".inc")}
		for i := 0; i <= strings.Count(body, "\n"); i++ {
			v.Origins = append(v.Origins, allocOrigin{p, i + 1})
		}
		for _, s := range l.sites(v) {
			s.Raw = true
			if _, ok := all[s.allocSiteKey]; !ok || !all[s.allocSiteKey].Raw {
				all[s.allocSiteKey] = s
			}
		}
	}

	// 3. judge
	var out []Finding
	for _, u := range slices.SortedFunc(maps.Keys(unknown), allocOrigin.compare) {
		out = append(out, Finding{File: u.File, Line: u.Line, Rule: "alloc-dev",
			Msg: "an %if the check cannot decide outside src/dev and src/playtest: a dev-only allocation under it would be missed",
			Fix: "use %ifdef / %ifndef / %else on a flavour define here, or move the condition into a %define"})
	}
	regionHeld := 0
	for _, k := range slices.SortedFunc(maps.Keys(all), func(a, b allocSiteKey) int {
		return cmp.Or(a.compare(b.allocOrigin), cmp.Compare(a.Tok, b.Tok))
	}) {
		s := all[k]
		if s.Row.Class == "kernel" && k.File == l.regionFile && s.Func == l.regionFunc {
			regionHeld++
			continue
		}
		where := "a dev-only site"
		if !s.Raw {
			where = "a site only the dev flavours compile"
		}
		out = append(out, Finding{File: k.File, Line: k.Line, Rule: "alloc-dev",
			Msg: fmt.Sprintf("%s `%s` (%s, class %s) in %s at %s", k.Kind, k.Tok, s.Row.What, s.Row.Class, s.Func, where),
			Fix: "take the memory from the dev region: dv_pool_alloc(n) or dv_contig_alloc(n, lo, hi, align, prot) (src/helpers.h, src/dev/dv_mem.c), and dv_contig_free when it is given back; a kernel allocator is named only in " + l.regionFile + ":" + l.regionFunc})
	}
	if regionHeld == 0 {
		out = append(out, Finding{File: allocatorsFile, Rule: "alloc-dev",
			Msg: fmt.Sprintf("the region-setup function %s:%s holds no kernel allocator", l.regionFile, l.regionFunc),
			Fix: "name the function that calls ExAllocatePool / MmAllocateContiguousMemoryEx in the region-setup row, or restore the call there"})
	}
	return out, nil
}

func checkAllocDev(ctx context.Context, e *Env) ([]Finding, error) {
	t, err := treeOf(ctx, e)
	if err != nil {
		return nil, err
	}
	cc := toolCC(os.LookupEnv)
	return allocScan(ctx, t, e.Root, cc)
}

// allocJob is one view of the allocator scans with one source.
type allocJob struct {
	def allocViewDef
	src string // "" = the asm entry
}

// allocJobs is every (view, C source of t) pair, and each view's asm entry when asm is set.
func allocJobs(t *fileTree, r *Recipe, defs []allocViewDef, asm bool) (jobs []allocJob) {
	for _, d := range defs {
		for _, s := range r.Sources {
			if t.set[s.Path] {
				jobs = append(jobs, allocJob{d, s.Path})
			}
		}
		if asm && t.set["src/halo720.asm"] {
			jobs = append(jobs, allocJob{d, ""})
		}
	}
	return
}

// allocPar runs run over the jobs, eight at a time: the results in job order, and the first error.
func allocPar[T any](jobs []allocJob, run func(allocJob) (T, error)) ([]T, error) {
	out, errs := make([]T, len(jobs)), make([]error, len(jobs))
	var wg sync.WaitGroup
	sem := make(chan struct{}, 8)
	for i, j := range jobs {
		wg.Add(1)
		go func() {
			defer wg.Done()
			sem <- struct{}{}
			defer func() { <-sem }()
			out[i], errs[i] = run(j)
		}()
	}
	wg.Wait()
	return out, cmp.Or(errs...)
}
