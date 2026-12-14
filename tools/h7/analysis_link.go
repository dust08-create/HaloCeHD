package main

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"
)

// The analysis link (#752, S6 of #734; port of cmod::analysis, #116, and gc_analysis in git:archive/gate-pre-h7:gate/crates/build): the code of
// one flavour compiled with -ffunction-sections -fdata-sections and with inlining and folding off, then linked with
// --gc-sections --print-gc-sections to list what no root reaches. Never shipped. Roots are every C symbol whose name the
// assembly mentions, bare or as OCC_<x> (the equates are invisible to ld): a global is a `-u x`, a local a KEEP of its
// section in the script. The HAL archive is linked whole, so a function of a HAL object nothing calls is listed too. The
// assembly is read for every flavour, so a symbol only another flavour's %if branch uses stays a root: the list can only
// miss dead code, never name live code.
//
// The same objects feed dupbin (per-function byte hashes) and own (the call edges, from the relocations). One run per
// recipe flavour; the three checks that read it share the result of this process (analysisOf) and the disk cache
// (%LOCALAPPDATA%/h7/analysis, keyed by the tree id of src/, the recipe, the tools and this program).

// analysisNoFold are the compile flags that keep every function whole: no inlining and no IPA cloning, so a function the
// compiler folded into its caller (or cloned as `.part.N`) keeps its own section and a call edge, and is not listed as
// dead; -fno-ipa-icf because identical-code folding would merge two functions into one symbol; the interprocedural
// reference, purity and mod/ref analyses are off too (with inlining off the compiler can see that a small callee writes
// nothing and drop the code after the call: the objects hold every call the source has).
var analysisNoFold = []string{
	"-ffunction-sections", "-fdata-sections",
	"-fno-ipa-reference", "-fno-ipa-pure-const", "-fno-ipa-modref", "-fno-inline", "-fno-inline-functions",
	"-fno-inline-small-functions", "-fno-inline-functions-called-once", "-fno-partial-inlining", "-fno-ipa-sra",
	"-fno-ipa-cp", "-fno-ipa-icf",
}

// analysisCall is a call edge of one translation unit: Caller calls Callee, both names of that unit's objects.
type analysisCall struct{ TU, Caller, Callee string }

// analysisFn is a function an object defines.
type analysisFn struct {
	TU, Name string
	Global   bool
}

// analysisRes is the result of one flavour's analysis link.
type analysisRes struct {
	Flavour string
	GC      []string // sorted symbols whose sections the link discarded
	Defs    []string // sorted symbols the flavour compiles (by name and by section name)
	Hash    []string // sorted `hash bytes name` lines of the function sections
	Calls   []analysisCall
	Funcs   []analysisFn
}

// ---- nm and ld text ----

// nmDef is one defined symbol of an object: name, global, input section.
type nmDef struct {
	Name    string
	Global  bool
	Section string
}

// definedSymbols parses `nm -f sysv` text (`name |value|class|type|size|line|section`): functions, objects and untyped
// labels, not section or file symbols.
func definedSymbols(nm string) []nmDef {
	var out []nmDef
	for _, l := range strings.Split(nm, "\n") {
		f := strings.Split(l, "|")
		if len(f) != 7 {
			continue
		}
		for i := range f {
			f[i] = strings.TrimSpace(f[i])
		}
		name, class, kind, section := f[0], f[2], f[3], f[6]
		if name == "" || strings.HasPrefix(name, ".") || kind == "SECTION" || kind == "FILE" || section == "" || strings.HasPrefix(section, "*") {
			continue
		}
		if c := class[:min(1, len(class))]; c != "" && strings.Contains("TDBRWVtdbrwv", c) {
			out = append(out, nmDef{name, c[0] >= 'A' && c[0] <= 'Z', section})
		}
	}
	return out
}

// gcCounts is how many discarded sections name each symbol (`ld --print-gc-sections` text).
func gcCounts(ld string) map[string]int {
	out := map[string]int{}
	for _, l := range strings.Split(ld, "\n") {
		_, r, ok := strings.Cut(l, "removing unused section '")
		if !ok {
			continue
		}
		s, _, ok := strings.Cut(r, "'")
		if !ok {
			continue
		}
		if n := sectionSymbol(s); n != "" {
			out[n]++
		}
	}
	return out
}

// cloneKept reports whether a compiler clone of x (`x.part.N`, `x.isra.N`, `x.constprop.N`, `x.cold`) is linked: the
// wrapper x was discarded but the code is reached through its clone, so x is not dead (a safety net: the analysis
// objects are built with cloning off, so this should not fire).
func cloneKept(x string, compiled []string, gc map[string]bool) bool {
	p := x + "."
	i := sort.SearchStrings(compiled, p)
	for ; i < len(compiled) && strings.HasPrefix(compiled[i], p); i++ {
		c := compiled[i]
		r := c[len(p):]
		if (strings.HasPrefix(r, "part.") || strings.HasPrefix(r, "isra.") || strings.HasPrefix(r, "constprop.") || r == "cold") && !gc[c] {
			return true
		}
	}
	return false
}

// asmRefs is every identifier the assembly under <root>/src mentions (*.asm, *.inc; comments cut at `;`; src/gen
// skipped), plus x for each OCC_x: the roots of the link. A bare name counts because a macro argument reaches the symbol
// through OCC_%N. An over-approximation by design: it can miss dead code, never name code the assembly reaches.
func asmRefs(root string) (map[string]bool, error) {
	out := map[string]bool{}
	var walk func(dir string) error
	walk = func(dir string) error {
		ents, err := os.ReadDir(dir)
		if err != nil {
			return err
		}
		for _, e := range ents {
			p := filepath.Join(dir, e.Name())
			switch {
			case e.IsDir():
				if e.Name() != "gen" {
					if err := walk(p); err != nil {
						return err
					}
				}
			case strings.HasSuffix(e.Name(), ".asm") || strings.HasSuffix(e.Name(), ".inc"):
				b, err := os.ReadFile(p)
				if err != nil {
					return err
				}
				for _, line := range strings.Split(string(b), "\n") {
					code, _, _ := strings.Cut(line, ";")
					for _, w := range strings.FieldsFunc(code, func(c rune) bool {
						return !(c == '_' || c >= '0' && c <= '9' || c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z')
					}) {
						out[w] = true
						if x, ok := strings.CutPrefix(w, "OCC_"); ok && x != "" {
							out[x] = true
						}
					}
				}
			}
		}
		return nil
	}
	return out, walk(filepath.Join(root, "src"))
}

// ---- the link ----

// analysisJob is one flavour to analyse.
type analysisJob struct {
	sp *spec
}

func (j analysisJob) run(ctx context.Context) (*analysisRes, error) {
	sp := j.sp
	r, tc := sp.r, sp.tc
	gdir, err := os.MkdirTemp("", "h7-an-")
	if err != nil {
		return nil, err
	}
	defer os.RemoveAll(gdir)
	gdir = filepath.ToSlash(gdir)
	cextra := append(append([]string{}, tc.cextra...), analysisNoFold...)
	cflags := r.cflags(tc.cc, tc.copt, cextra, "")
	defs := make([]string, len(sp.defines))
	for i, d := range sp.defines {
		defs[i] = "-D" + d
	}
	jn := func(n string) string { return gdir + "/" + n }
	occO := jn("occ.o")
	occ := append([]string{tc.cc}, cflags...)
	occ = append(occ, defs...)
	occ = append(occ, "-I", gdir, "-c", sp.root+"/"+r.occSource(), "-o", occO)

	layers := r.layerSources()
	objs := make([]string, len(layers))
	tus := map[string]string{occO: r.occSource()}
	cmds := [][]string{occ}
	for i, s := range layers {
		stem := strings.ReplaceAll(s.Path, "/", "_")
		objs[i] = jn(stem[:len(stem)-2] + ".o")
		tus[objs[i]] = s.Path
		cmds = append(cmds, append(r.layerFlags(tc.cc, cflags, s, sp.defines, sp.root), "-c", sp.root+"/"+s.Path, "-o", objs[i]))
	}
	errs := make([]error, len(cmds))
	var wg sync.WaitGroup
	cctx, cancel := context.WithCancel(ctx)
	defer cancel()
	for i, c := range cmds {
		wg.Add(1)
		go func() {
			defer wg.Done()
			analysisSem <- struct{}{}
			defer func() { <-analysisSem }()
			if _, errs[i] = runTool(cctx, "", c...); errs[i] != nil {
				cancel()
			}
		}()
	}
	wg.Wait()
	if err := firstError(ctx, errs); err != nil {
		return nil, toolHint(err)
	}
	lib := jn("libhal.a")
	ar := []string{tc.prog("ar"), "rcs", lib}
	var feats []string
	for i, s := range layers {
		if s.Role == "hal" {
			ar = append(ar, objs[i])
		} else {
			feats = append(feats, objs[i])
		}
	}
	if _, err := runTool(ctx, "", ar...); err != nil {
		return nil, err
	}
	nmArgs := append([]string{tc.prog("nm"), "-f", "sysv", "--defined-only", occO, lib}, feats...)
	nm, err := runTool(ctx, "", nmArgs...)
	if err != nil {
		return nil, err
	}
	defsyms := definedSymbols(nm)
	refs, err := asmRefs(sp.root)
	if err != nil {
		return nil, err
	}
	globals, keep := map[string]bool{}, map[string]bool{}
	for _, d := range defsyms {
		if refs[d.Name] {
			if d.Global {
				globals[d.Name] = true
			} else {
				keep[d.Section] = true
			}
		}
	}
	var kept strings.Builder
	for _, s := range sortedSet(keep) {
		fmt.Fprintf(&kept, "KEEP(*(%s)) ", s)
	}
	va := r.Image.Org + r.occOff(sp.defines)
	script := fmt.Sprintf("SECTIONS { . = 0x%x; .all : { %s*(.text*) *(.rodata*) *(.data*) *(.bss*) *(COMMON) } /DISCARD/ : { *(.comment) *(.note*) *(.eh_frame*) } }\n", va, kept.String())
	if err := os.WriteFile(jn("occ.ld"), []byte(script), 0o644); err != nil {
		return nil, err
	}
	// the -u list of a flavour is long: a response file keeps the command line under the Windows limit
	rsp := []string{"-m", "elf_i386", "--gc-sections", "--print-gc-sections"}
	rsp = append(rsp, tc.ldextra...)
	for _, g := range sortedSet(globals) {
		rsp = append(rsp, "-u", g)
	}
	rsp = append(rsp, "-T", jn("occ.ld"), "-o", jn("occ.elf"), occO)
	rsp = append(rsp, feats...)
	rsp = append(rsp, "--whole-archive", lib, "--no-whole-archive")
	if err := os.WriteFile(jn("link.rsp"), []byte(strings.Join(rsp, "\n")+"\n"), 0o644); err != nil {
		return nil, err
	}
	so, se, err := runCmd(ctx, "", nil, tc.prog("ld"), "@"+jn("link.rsp"))
	if err != nil {
		if ctx.Err() != nil {
			return nil, ctxCause(ctx)
		}
		return nil, fmt.Errorf("analysis link of %s failed: %v: %s", sp.fl.Name, err, strings.TrimSpace(text(se)+text(so)))
	}
	ldText := text(se) + "\n" + text(so)

	compiledSet := map[string]bool{}
	copies := map[string]int{}
	for _, d := range defsyms {
		compiledSet[d.Name] = true
		if s := sectionSymbol(d.Section); s != "" {
			compiledSet[s] = true
			copies[s]++
		}
	}
	compiled := sortedSet(compiledSet)
	// a name several objects define (a `static inline` helper of a header, compiled into each user with inlining off) is
	// dead only when every copy was discarded: one live copy keeps the name out of the list
	gcSet := map[string]bool{}
	for s, n := range gcCounts(ldText) {
		if n >= copies[s] {
			gcSet[s] = true
		}
	}
	var gc []string
	for s := range gcSet {
		if !cloneKept(s, compiled, gcSet) {
			gc = append(gc, s)
		}
	}
	sort.Strings(gc)

	res := &analysisRes{Flavour: sp.fl.Name, GC: gc, Defs: compiled}
	var hashes []string
	objFiles := append([]string{occO}, objs...)
	for _, of := range objFiles {
		b, err := os.ReadFile(of)
		if err != nil {
			return nil, err
		}
		o, err := openElf(b)
		if err != nil {
			return nil, fmt.Errorf("%s: %v", tus[of], err)
		}
		hs, err := o.fnHashes()
		if err != nil {
			return nil, fmt.Errorf("%s: %v", tus[of], err)
		}
		for _, h := range hs {
			hashes = append(hashes, h[0]+" "+h[1]+" "+h[2])
		}
		calls, funcs, err := o.callsAndFuncs()
		if err != nil {
			return nil, fmt.Errorf("%s: %v", tus[of], err)
		}
		for _, c := range calls {
			res.Calls = append(res.Calls, analysisCall{tus[of], c.Caller, c.Callee})
		}
		for _, f := range funcs {
			res.Funcs = append(res.Funcs, analysisFn{tus[of], f.Name, f.Global})
		}
	}
	res.Hash = uniq(hashes)
	return res, nil
}

func sortedSet(m map[string]bool) []string {
	out := make([]string, 0, len(m))
	for k := range m {
		out = append(out, k)
	}
	sort.Strings(out)
	return out
}

// analysisSem bounds the compiler processes of all flavours at once.
var analysisSem = make(chan struct{}, max(2, runtime.NumCPU()))

// ---- the cache and the shared run ----

const analysisKeep = 24

func analysisCacheDir() string {
	c := openCache()
	if c == nil {
		return ""
	}
	return filepath.Join(filepath.Dir(c.dir), "analysis")
}

func (j analysisJob) key(treeID string, tv *toolVersions) string {
	sp := j.sp
	lines := []string{
		"analysis v1", fmt.Sprint("h7 cache ", cacheVersion), "src " + treeID, "recipe " + sp.r.SHA,
		"gcc " + tv.gcc, "ld " + tv.ld, "bins " + tv.bins,
		"cc " + sp.tc.cc, "copt " + sp.tc.copt, "cextra " + strings.Join(sp.tc.cextra, " "), "ldextra " + strings.Join(sp.tc.ldextra, " "),
		"flavour " + sp.fl.Name, "defines " + strings.Join(sp.defines, ","),
	}
	return sha256hex([]byte(strings.Join(lines, "\n")))[:32]
}

func analysisCacheGet(dir, key string) *analysisRes {
	if dir == "" {
		return nil
	}
	b, err := os.ReadFile(filepath.Join(dir, key+".json"))
	if err != nil {
		return nil
	}
	var r analysisRes
	if json.Unmarshal(b, &r) != nil || r.Flavour == "" {
		return nil
	}
	now := time.Now()
	os.Chtimes(filepath.Join(dir, key+".json"), now, now)
	return &r
}

func analysisCachePut(dir, key string, r *analysisRes) {
	if dir == "" || os.MkdirAll(dir, 0o755) != nil {
		return
	}
	b, err := json.Marshal(r)
	if err != nil {
		return
	}
	tmp, err := os.CreateTemp(dir, "put-*")
	if err != nil {
		return
	}
	_, werr := tmp.Write(b)
	tmp.Close()
	if werr != nil || os.Rename(tmp.Name(), filepath.Join(dir, key+".json")) != nil {
		os.Remove(tmp.Name())
		return
	}
	ents, err := os.ReadDir(dir)
	if err != nil {
		return
	}
	type ent struct {
		name string
		t    time.Time
	}
	var all []ent
	for _, e := range ents {
		if st, err := e.Info(); err == nil && strings.HasSuffix(e.Name(), ".json") {
			all = append(all, ent{e.Name(), st.ModTime()})
		}
	}
	sort.Slice(all, func(i, k int) bool { return all[i].t.After(all[k].t) })
	for i := analysisKeep; i < len(all); i++ {
		os.Remove(filepath.Join(dir, all[i].name))
	}
}

// analysisLink runs (or takes from the cache) the analysis link of every flavour of the recipe, in parallel.
func analysisLink(ctx context.Context, root string, dirty bool) ([]*analysisRes, error) {
	a := &buildArgs{root: root, dirty: dirty}
	root, r, err := resolveRoot(a)
	if err != nil {
		return nil, err
	}
	jobs := make([]analysisJob, len(r.Flavours))
	for i := range r.Flavours {
		f := &r.Flavours[i]
		ba := &buildArgs{root: root, flavour: f.Name, dirty: dirty}
		sp, err := resolve(ba, r, root, f.Name, r.flavourTag("an", f, false, false, false))
		if err != nil {
			return nil, err
		}
		jobs[i] = analysisJob{sp}
	}
	g := jobs[0].sp.snapshot(ctx)
	tv, err := jobs[0].sp.toolVersions(ctx)
	if err != nil {
		return nil, err
	}
	dir := ""
	if g.why == "" && !g.untrackedSrc && g.treeID != "" {
		dir = analysisCacheDir()
	}
	out := make([]*analysisRes, len(jobs))
	errs := make([]error, len(jobs))
	var wg sync.WaitGroup
	cctx, cancel := context.WithCancel(ctx)
	defer cancel()
	for i, j := range jobs {
		wg.Add(1)
		go func() {
			defer wg.Done()
			key := j.key(g.treeID, tv)
			if res := analysisCacheGet(dir, key); res != nil {
				out[i] = res
				return
			}
			res, err := j.run(cctx)
			if err != nil {
				errs[i] = fmt.Errorf("analysis %s: %w", j.sp.fl.Name, err)
				cancel()
				return
			}
			analysisCachePut(dir, key, res)
			out[i] = res
		}()
	}
	wg.Wait()
	if err := firstError(ctx, errs); err != nil {
		return nil, err
	}
	return out, nil
}

type analysisOnce struct {
	once sync.Once
	res  []*analysisRes
	err  error
}

var analysisMemo sync.Map // *Env -> *analysisOnce

// analysisOf is the analysis of the tree e judges, computed once per Env however many checks ask.
func analysisOf(ctx context.Context, e *Env) ([]*analysisRes, error) {
	v, _ := analysisMemo.LoadOrStore(e, &analysisOnce{})
	o := v.(*analysisOnce)
	o.once.Do(func() { o.res, o.err = analysisLink(ctx, e.Root, e.Mode == ModeCheck) })
	return o.res, o.err
}

// analysisByName finds one flavour's result.
func analysisByName(rs []*analysisRes, name string) *analysisRes {
	for _, r := range rs {
		if r.Flavour == name {
			return r
		}
	}
	return nil
}

func itoa(n int) string { return strconv.Itoa(n) }

// toolHint adds the fix to an error that says a tool was not found (a checkout outside the project folder has no
// toolchain/bin above it).
func toolHint(err error) error {
	if err == nil {
		return nil
	}
	m := strings.ToLower(err.Error())
	if strings.Contains(m, "executable file not found") || strings.Contains(m, "cannot find the file") || strings.Contains(m, "file does not exist") {
		return fmt.Errorf("%w\nthe cross tools were not found: set H720_TOOLCHAIN=<project>/toolchain/bin (the folder holding i686-elf-gcc.exe)", err)
	}
	return err
}
