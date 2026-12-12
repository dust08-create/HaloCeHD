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

// own (#752, S6 of #734; port of git:archive/gate-pre-h7:gate/crates/checks/src/integ/own.rs, #113, D-arch-18 check 1): a call crosses modules only
// into an entry point the owning module declares in docs/modules/entries.toml. Ownership is docs/modules/modules.json
// (module to file globs, Python fnmatch); a file with no owner or two is the `owners` check's finding, not this one's.
//
// The edges are not parsed out of the source text (the Rust twin ran the code map's regular expressions); they come from
// what the compiler made:
//   - C: the PC-relative relocations of the analysis objects (analysis_link.go: one section per function, nothing
//     inlined, so every call the source has is there), caller and callee being functions of the objects. The file of a
//     function is where the gcc -E views of the flavours define it (the line markers of preproc_views.go), so a function
//     of a header or of a file occ.c includes is the file's, not occ.c's.
//   - asm: a scanner over src/**/*.asm and *.inc: a call or jump (or an FR_KCALL's target) inside a global label is an
//     edge to the C function or asm label of that name (OCC_<name> is the C function <name>).
//
// A call A->B:name with A and B different modules and name not in B's entries is a finding `call A->B:name`, judged
// against the shrink-only tests/integ_own_baseline.txt. An entry no file of its module defines is a finding too.
//
// Differences from the Rust twin (all measured, see the ticket): code the three flavours never compile (an #if 0, a
// function nobody includes) has no edges here; a function pointer taken but not called is not a call here, as there;
// calls inside a comment of an asm file are not counted here; `unowned` and `multi` rows are dropped (the `owners`
// check lists every such file).
//
// The asm scanner reads `call|jmp|jcc [near|short|far] [dword] [name` and an FR_KCALL's target, and the invocation of a
// `%macro` whose body calls `%k` or `OCC_%k` is an edge to its k-th argument, from the INVOKING file (HYB_CALL0, T0D_PT,
// CV0_PT, CV0_CALL1 of 40_gpu_timing.asm). What the scanner stays blind to: a call through a register (`call eax`), a
// function installed by address (PATCH_D32 and the like), a macro that builds the callee name by pasting, and a label the
// scanner takes for data. Those edges exist in neither twin. The edges only the macro and near/short reading finds are a
// one-time grandfathered set (#752, authorised by the PM: an old Rust blind spot, not new debt) in
// tests/integ_own_asm_baseline.txt; it shrinks like the other baselines. dupbin and own name functions by their name, so two
// same-named statics of separate translation units are one name (a limit, not a finding).

const (
	ownBaseline    = "tests/integ_own_baseline.txt"
	ownAsmBaseline = "tests/integ_own_asm_baseline.txt"
	ownEntries     = "docs/modules/entries.toml"
	ownModules     = "docs/modules/modules.json"
)

func init() {
	registerCheck(&Check{
		ID:     "own",
		Short:  "a call from one module into another goes through an entry point the owner declares (entries.toml), against a shrink-only baseline",
		Rule:   "D-arch-18 check 1, #113, #752",
		Inputs: []string{"src/**", ownBaseline, ownAsmBaseline, ownEntries, ownModules},
		Budget: 60 * time.Second,
		Run:    checkOwn,
	})
}

// parseEntries reads entries.toml: `module = ["symbol", ...]`, a list may span lines, `#` starts a comment.
func parseEntries(text string) (map[string][]string, error) {
	out := map[string][]string{}
	var key string
	var buf strings.Builder
	depth := 0
	flush := func(line int) error {
		body := buf.String()
		i := strings.IndexByte(body, '[')
		j := strings.LastIndexByte(body, ']')
		if i < 0 || j < i {
			return fmt.Errorf("%s:%d: expected `module = [\"symbol\", ...]`", ownEntries, line)
		}
		var syms []string
		rest := body[i+1 : j]
		for {
			a := strings.IndexByte(rest, '"')
			if a < 0 {
				break
			}
			b := strings.IndexByte(rest[a+1:], '"')
			if b < 0 {
				return fmt.Errorf("%s:%d: unterminated string", ownEntries, line)
			}
			syms = append(syms, rest[a+1:a+1+b])
			rest = rest[a+b+2:]
		}
		if _, dup := out[key]; dup {
			return fmt.Errorf("%s:%d: module %s is listed twice", ownEntries, line, key)
		}
		out[key] = syms
		return nil
	}
	for n, raw := range strings.Split(text, "\n") {
		line := raw
		// cut a comment outside strings
		inStr := false
		for k := 0; k < len(line); k++ {
			if line[k] == '"' {
				inStr = !inStr
			} else if line[k] == '#' && !inStr {
				line = line[:k]
				break
			}
		}
		if depth == 0 {
			l := strings.TrimSpace(line)
			if l == "" {
				continue
			}
			k, v, ok := strings.Cut(l, "=")
			k, v = strings.TrimSpace(k), strings.TrimSpace(v)
			if !ok || k == "" || !strings.HasPrefix(v, "[") {
				return nil, fmt.Errorf("%s:%d: expected `module = [\"symbol\", ...]`", ownEntries, n+1)
			}
			key = k
			buf.Reset()
			line = v
		}
		buf.WriteString(line + "\n")
		inStr = false
		for k := 0; k < len(line); k++ {
			switch c := line[k]; {
			case c == '"':
				inStr = !inStr
			case inStr:
			case c == '[':
				depth++
			case c == ']':
				depth--
			}
		}
		if depth == 0 {
			if err := flush(n + 1); err != nil {
				return nil, err
			}
		}
	}
	if depth != 0 {
		return nil, fmt.Errorf("%s: unbalanced [ ] (a list is not closed)", ownEntries)
	}
	return out, nil
}

// ---- where a C function is defined: the gcc -E views ----

// ownCFiles is, per translation unit, the file that defines each name (the first definition of the views of every
// flavour and variant set).
func ownCFiles(ctx context.Context, t *fileTree, root, cc string) (all, fns map[string]map[string]string, err error) {
	r, err := LoadRecipe(filepath.Join(root, "src", "recipe"))
	if err != nil {
		return nil, nil, fmt.Errorf("src/recipe does not load: %w", err)
	}
	defs, err := allocViewDefs(r)
	if err != nil {
		return nil, nil, err
	}
	flags := r.cflags(cc, "-O2", nil, "")
	type job struct {
		def allocViewDef
		src string
	}
	var jobs []job
	for _, d := range defs {
		for _, s := range r.Sources {
			if t.set[s.Path] {
				jobs = append(jobs, job{d, s.Path})
			}
		}
	}
	type res struct {
		m, f map[string]string
		err  error
	}
	results := make([]res, len(jobs))
	var wg sync.WaitGroup
	sem := make(chan struct{}, 8)
	for i, j := range jobs {
		wg.Add(1)
		go func() {
			defer wg.Done()
			sem <- struct{}{}
			defer func() { <-sem }()
			v, err := allocCompile(ctx, root, cc, flags, j.def, j.src)
			if err != nil {
				results[i] = res{err: err}
				return
			}
			at, isFn := cDefsKinds(string(v.Text))
			m, f := make(map[string]string, len(at)), map[string]string{}
			for n, line := range at {
				if line >= 0 && line < len(v.Origins) {
					m[n] = v.Origins[line].File
					if isFn[n] {
						f[n] = m[n]
					}
				}
			}
			results[i] = res{m: m, f: f}
		}()
	}
	wg.Wait()
	all, fns = map[string]map[string]string{}, map[string]map[string]string{}
	merge := func(dst map[string]map[string]string, tu string, src map[string]string) {
		if dst[tu] == nil {
			dst[tu] = map[string]string{}
		}
		for n, f := range src {
			if old, ok := dst[tu][n]; !ok || f < old {
				dst[tu][n] = f
			}
		}
	}
	for i, rs := range results {
		if rs.err != nil {
			return nil, nil, rs.err
		}
		merge(all, jobs[i].src, rs.m)
		merge(fns, jobs[i].src, rs.f)
	}
	return all, fns, nil
}

// ---- the asm scanner ----

var (
	ownAsmCallOld = regexp.MustCompile(`\b(?:call|jmp|j[a-z]{1,3})\s+(?:dword\s+)?\[?(\w+)`)
	ownAsmCall    = regexp.MustCompile(`\b(?:call|jmp|j[a-z]{1,3})\s+(?:(?:near|short|far)\s+)?(?:dword\s+)?\[?(\w+)`)
	ownMacroHead  = regexp.MustCompile(`^\s*%macro\s+(\w+)`)
	ownMacroArg   = regexp.MustCompile(`\b(?:call|jmp|j[a-z]{1,3})\s+(?:(?:near|short|far)\s+)?(?:dword\s+)?\[?(?:OCC_)?%(\d+)`)
	ownMacroUse   = regexp.MustCompile(`^\s*(?:[A-Za-z_@$?][A-Za-z0-9_@$?#~]*:)?\s*([A-Za-z_]\w*)\s+(.*)$`)
	ownAsmKcall   = regexp.MustCompile(`\bFR_KCALL\s+\w+,\s*([^,\n]+),\s*(\w+)`)
)

// ownAsmFile is what one asm source holds: its global labels and the callees of each.
type ownAsmFile struct {
	labels []string
	calls  map[string]map[string]bool // label -> callee names
}

// ownMacro is a %macro whose body calls an argument (args: the 1-based numbers) or a fixed name.
type ownMacro struct {
	args  map[int]bool
	fixed map[string]bool
}

// collectOwnMacros adds the %macro definitions of one asm source to into.
func collectOwnMacros(text string, into map[string]*ownMacro) {
	var cur *ownMacro
	for _, line := range strings.Split(text, "\n") {
		code, _, _ := strings.Cut(line, ";")
		if m := ownMacroHead.FindStringSubmatch(code); m != nil {
			cur = &ownMacro{args: map[int]bool{}, fixed: map[string]bool{}}
			into[m[1]] = cur
			continue
		}
		if strings.HasPrefix(strings.TrimSpace(code), "%endmacro") {
			cur = nil
			continue
		}
		if cur == nil {
			continue
		}
		for _, m := range ownMacroArg.FindAllStringSubmatch(code, -1) {
			if k, err := strconv.Atoi(m[1]); err == nil {
				cur.args[k] = true
			}
		}
		for _, m := range ownAsmCall.FindAllStringSubmatch(code, -1) {
			if m[1] != "OCC_" {
				cur.fixed[m[1]] = true
			}
		}
	}
}

// scanOwnAsm reads one asm source. legacy is the reading the Rust twin had (no near/short/far, no macro invocations).
func scanOwnAsm(text string, macros map[string]*ownMacro, legacy bool) ownAsmFile {
	f := ownAsmFile{calls: map[string]map[string]bool{}}
	cur := ""
	callRe := ownAsmCall
	if legacy {
		callRe = ownAsmCallOld
	}
	inMacro := false
	lines := strings.Split(text, "\n")
	for i, line := range lines {
		code, _, _ := strings.Cut(line, ";")
		if ownMacroHead.MatchString(code) {
			inMacro = true
		} else if strings.HasPrefix(strings.TrimSpace(code), "%endmacro") {
			inMacro = false
		}
		if m := asmLabelRe.FindStringSubmatch(code); m != nil {
			cur = m[1]
			if !asmDataLabel(lines, i, code[len(m[0]):]) {
				f.labels = append(f.labels, cur)
			}
		}
		if cur == "" {
			continue
		}
		add := func(n string) {
			if f.calls[cur] == nil {
				f.calls[cur] = map[string]bool{}
			}
			f.calls[cur][n] = true
		}
		for _, m := range callRe.FindAllStringSubmatch(code, -1) {
			add(m[1])
		}
		if !legacy && !inMacro {
			if m := ownMacroUse.FindStringSubmatch(code); m != nil && macros[m[1]] != nil {
				mac := macros[m[1]]
				parts := strings.Split(m[2], ",")
				for k := range mac.args {
					if k >= 1 && k <= len(parts) {
						if a := strings.TrimSpace(parts[k-1]); ownIdent.MatchString(a) {
							add(a)
						}
					}
				}
				for n := range mac.fixed {
					add(n)
				}
			}
		}
		for _, m := range ownAsmKcall.FindAllStringSubmatch(code, -1) {
			add(m[2])
		}
	}
	return f
}

var ownIdent = regexp.MustCompile(`^\w+$`)

var ownAsmData = regexp.MustCompile(`(?i)^\s*(?:d[bwdqt]|res[bwdqt]|equ|times|incbin)\b`)

// asmDataLabel reports whether the label on line i names data: a data directive follows it on the line (rest) or opens the
// next line that holds code. A call through [ptr_X] of such a label is an indirect call of a pointer, not a call of the label.
func asmDataLabel(lines []string, i int, rest string) bool {
	if strings.TrimSpace(rest) != "" {
		return ownAsmData.MatchString(rest)
	}
	for _, l := range lines[i+1:] {
		c, _, _ := strings.Cut(l, ";")
		if strings.TrimSpace(c) != "" {
			return ownAsmData.MatchString(c)
		}
	}
	return false
}

// ---- the edges ----

type ownEdge struct{ From, To, Name string }

// ownGraph is the call edges between files (caller file, callee file, callee name) and the functions each file defines.
type ownGraph struct {
	edges   map[ownEdge]bool
	defined map[string]map[string]bool // name -> files defining a function or label of that name
}

// buildOwnGraph joins the analysis objects, the views and the asm scan.
func buildOwnGraph(rs []*analysisRes, cfiles, cfns map[string]map[string]string, asm map[string]ownAsmFile) *ownGraph {
	g := &ownGraph{edges: map[ownEdge]bool{}, defined: map[string]map[string]bool{}}
	funcs := map[string]map[string]bool{} // the functions and labels an asm call can reach
	def := func(name, file string) {
		if g.defined[name] == nil {
			g.defined[name] = map[string]bool{}
		}
		g.defined[name][file] = true
	}
	fn := func(name, file string) {
		if funcs[name] == nil {
			funcs[name] = map[string]bool{}
		}
		funcs[name][file] = true
	}
	local := map[string]map[string]bool{} // TU -> function names it defines
	global := map[string]map[string]bool{}
	for _, r := range rs {
		for _, f := range r.Funcs {
			file := cfiles[f.TU][f.Name]
			if file == "" {
				continue
			}
			def(f.Name, file)
			fn(f.Name, file)
			if local[f.TU] == nil {
				local[f.TU] = map[string]bool{}
			}
			local[f.TU][f.Name] = true
			if f.Global {
				if global[f.Name] == nil {
					global[f.Name] = map[string]bool{}
				}
				global[f.Name][file] = true
			}
		}
	}
	// a definition the objects do not hold (an always_inline helper of a header) is still defined: the views know it
	for _, names := range cfiles {
		for n, f := range names {
			def(n, f)
		}
	}
	// a function only some build variant compiles (an owner-test helper) is a callee of the assembly all the same
	for _, names := range cfns {
		for n, f := range names {
			fn(n, f)
		}
	}
	for path, af := range asm {
		for _, l := range af.labels {
			def(l, path)
			fn(l, path)
		}
	}
	for _, r := range rs {
		for _, c := range r.Calls {
			from := cfiles[c.TU][c.Caller]
			if from == "" {
				continue
			}
			var to []string
			if local[c.TU][c.Callee] {
				to = []string{cfiles[c.TU][c.Callee]}
			} else {
				to = sortedSet(global[c.Callee])
			}
			for _, f := range to {
				if f != "" && f != from {
					g.edges[ownEdge{from, f, c.Callee}] = true
				}
			}
		}
	}
	for path, af := range asm {
		for lbl, callees := range af.calls {
			_ = lbl
			for name := range callees {
				files := funcs[name]
				if len(files) == 0 {
					if x, ok := strings.CutPrefix(name, "OCC_"); ok {
						name, files = x, funcs[x]
					}
				}
				for f := range files {
					if f != path {
						g.edges[ownEdge{path, f, name}] = true
					}
				}
			}
		}
	}
	return g
}

// ownFindings judges the edges against the modules and the entries.
func ownFindings(g *ownGraph, mods []ownerModule, entries map[string][]string) (map[string]setFinding, []Finding) {
	owner := func(file string) string {
		var own []string
		for _, m := range mods {
			for _, gl := range m.Globs {
				if fnmatch(file, gl) {
					own = append(own, m.Name)
					break
				}
			}
		}
		if len(own) == 1 {
			return own[0]
		}
		return ""
	}
	declared := map[string]map[string]bool{}
	for m, syms := range entries {
		declared[m] = map[string]bool{}
		for _, s := range syms {
			declared[m][s] = true
		}
	}
	out := map[string]setFinding{}
	var edges []ownEdge
	for e := range g.edges {
		edges = append(edges, e)
	}
	sort.Slice(edges, func(i, j int) bool {
		a, b := edges[i], edges[j]
		if a.Name != b.Name {
			return a.Name < b.Name
		}
		if a.From != b.From {
			return a.From < b.From
		}
		return a.To < b.To
	})
	for _, e := range edges {
		a, b := owner(e.From), owner(e.To)
		if a == "" || b == "" || a == b || declared[b][e.Name] {
			continue
		}
		key := fmt.Sprintf("call %s->%s:%s", a, b, e.Name)
		if _, ok := out[key]; !ok {
			out[key] = setFinding{Why: fmt.Sprintf("%s calls %s's undeclared %s, %s -> %s", a, b, e.Name, e.From, e.To), File: e.From}
		}
	}
	var bad []Finding
	var ms []string
	for m := range entries {
		ms = append(ms, m)
	}
	sort.Strings(ms)
	for _, m := range ms {
		known := false
		for _, mod := range mods {
			known = known || mod.Name == m
		}
		if !known {
			bad = append(bad, Finding{File: ownEntries, Rule: "own", Msg: m + " is not a module of " + ownModules,
				Fix: "rename the entry list to an existing module, or add the module to " + ownModules})
			continue
		}
		for _, name := range entries[m] {
			ok := false
			for f := range g.defined[name] {
				ok = ok || owner(f) == m
			}
			if !ok {
				bad = append(bad, Finding{File: ownEntries, Rule: "own", Msg: fmt.Sprintf("%s declares %s, which no file of %s defines", m, name, m),
					Fix: "delete " + name + " from the " + m + " list of " + ownEntries + ", or define it in a file of " + m})
			}
		}
	}
	return out, bad
}

func checkOwn(ctx context.Context, e *Env) ([]Finding, error) {
	t, err := treeOf(ctx, e)
	if err != nil {
		return nil, err
	}
	for _, p := range []string{ownModules, ownEntries} {
		if !t.set[p] {
			return []Finding{{File: p, Rule: "own", Msg: "file is missing", Fix: "restore " + p + " from main"}}, nil
		}
	}
	mtxt, err := t.Text(ctx, ownModules)
	if err != nil {
		return nil, err
	}
	etxt, err := t.Text(ctx, ownEntries)
	if err != nil {
		return nil, err
	}
	mods, err := parseModules(mtxt)
	if err != nil {
		return []Finding{{File: ownModules, Rule: "own", Msg: "unreadable: " + err.Error(), Fix: "make it a JSON object of module name to a list of glob strings"}}, nil
	}
	entries, err := parseEntries(etxt)
	if err != nil {
		return []Finding{{File: ownEntries, Rule: "own", Msg: err.Error(), Fix: `write each line as module = ["symbol", ...]`}}, nil
	}
	var (
		rs           []*analysisRes
		cfiles, cfns map[string]map[string]string
		e1, e2       error
		wg           sync.WaitGroup
	)
	wg.Add(2)
	go func() { defer wg.Done(); rs, e1 = analysisOf(ctx, e) }()
	go func() { defer wg.Done(); cfiles, cfns, e2 = ownCFiles(ctx, t, e.Root, toolCC(os.LookupEnv)) }()
	wg.Wait()
	if e1 != nil {
		return nil, e1
	}
	if e2 != nil {
		return nil, e2
	}
	paths := t.Under("src", ".asm", ".inc")
	if err := t.Prefetch(ctx, paths); err != nil {
		return nil, err
	}
	texts := map[string]string{}
	macros := map[string]*ownMacro{}
	for _, p := range paths {
		txt, err := t.Text(ctx, p)
		if err != nil {
			return nil, err
		}
		texts[p] = txt
		collectOwnMacros(txt, macros)
	}
	asmFull, asmOld := map[string]ownAsmFile{}, map[string]ownAsmFile{}
	for p, txt := range texts {
		asmFull[p] = scanOwnAsm(txt, macros, false)
		asmOld[p] = scanOwnAsm(txt, nil, true)
	}
	full, bad := ownFindings(buildOwnGraph(rs, cfiles, cfns, asmFull), mods, entries)
	if len(bad) > 0 {
		return bad, nil
	}
	old, _ := ownFindings(buildOwnGraph(rs, cfiles, cfns, asmOld), mods, entries)
	// what only the macro and near/short reading finds is judged against its own, one-time baseline
	extra := map[string]setFinding{}
	for k, v := range full {
		if _, ok := old[k]; !ok {
			extra[k] = v
		}
	}
	fix := "declare the callee in " + ownEntries + " under its module, or move the call behind an entry point"
	a, err := runSetBaseline(ctx, e, t, "own", ownBaseline, old, fix)
	if err != nil {
		return nil, err
	}
	b, err := runSetBaseline(ctx, e, t, "own", ownAsmBaseline, extra, fix)
	if err != nil {
		return nil, err
	}
	return append(a, b...), nil
}
