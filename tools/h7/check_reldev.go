package main

import (
	"context"
	"encoding/binary"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"
)

// reldev (#750, S7 of #734; port of git:archive/gate-pre-h7:gate/crates/checks/src/reldev.rs, #445): the release image holds no dev or playtest
// code. Two proofs on the release build, which is built here (the h7 build cache makes it a lookup on a tree that was
// built before):
//
//  1. Symbols. The NASM map of the release build names no symbol that only a dev flavour defines. The dev set is derived
//     from the sources by the compiler's own views, never listed and never read through a preprocessor of ours: `gcc -E`
//     of every C source per flavour with the recipe's defines (the views of check_alloc_dev.go, preproc_views.go), and
//     the nasm source resolved the same way. A name is dev-only when a dev view defines it, or a file of src/dev/ or
//     src/playtest/ does in any view, and no release view defines it outside those folders. C names are `OCC_<name>` in
//     the map, assembly labels and equates are themselves. The dev maps (the playtest and dev builds) are a cross-check:
//     the derived set must find itself in them, or the scanner read nothing and the check FAILs (never a silent pass).
//  2. Kernel imports. The release image's kernel thunk table holds the stock image's ordinals and nothing else, plus the
//     rows of tests/rel_kernel_allow.txt (`ordinal<TAB>why`). A dev network or file import would show here.
//
// Differences from the Rust check, all in favour of the compiler: no hand-made preprocessor, no derived-flag fixpoint
// (a macro defined in a branch is whatever the compiler made of it), a definition made by a macro is seen; no pinned
// residue baseline (D-proc-124: no baselines; the coverage guard stays); the flavours are the recipe's three, not the
// five of the old gate. An asm `%if EXPR` is not decided (both branches count, as in alloc-dev, which fails on one
// outside src/dev and src/playtest), so a dev label under one is read as live: a miss, never a false alarm.
// Limit: a static function the compiler inlined is not in the map; dev strings and assets are not checked.

const reldevAllowFile = "tests/rel_kernel_allow.txt"

// Floors of the cross-check (today's numbers, see the ticket): the dev maps must contain at least this many of the derived
// C names and asm labels, and the scan must know this share of the OCC_ names the dev maps hold and the release map lacks.
const (
	reldevMinSeenC   = 740 // 872 of 1169 derived names are in the dev maps today (#796 moved the test code behind --det-ctr), less 15 %
	reldevMinSeenAsm = 14  // 18 of 228 (most asm dev labels are not map symbols), less 20 %
	reldevMinCover   = 95.0
)

func init() {
	registerCheck(&Check{
		ID:     "reldev",
		Short:  "the release image holds no symbol that only a dev or playtest build defines, and no extra kernel import",
		Rule:   "#445, #750, D-proc-124",
		Inputs: []string{"src/**", reldevAllowFile},
		Needs:  "build", // reads the gate's head builds (#749)
		Budget: 60 * time.Second,
		Run:    checkReldev,
	})
}

// ---- the dev set, from the views ----

type reldevSite struct {
	File string
	Line int
}

func (a reldevSite) less(b reldevSite) bool {
	return a.File < b.File || a.File == b.File && a.Line < b.Line
}

func reldevWhole(file string) bool {
	return strings.HasPrefix(file, "src/dev/") || strings.HasPrefix(file, "src/playtest/")
}

// reldevSet is what the views derive: the names that must not be in a release map, with where a dev view defines each.
type reldevSet struct {
	C     map[string]reldevSite // OCC_<name>
	Asm   map[string]reldevSite
	Known map[string]bool // every C name (OCC_..) some view defines
	Both  []string        // defined at a dev-only site and at a live one (exempt)
}

// reldevAcc gathers the definitions of one kind (C or asm) over the views.
type reldevAcc struct {
	dev      map[string]reldevSite
	live     map[string]bool
	known    map[string]bool
	relSites map[string]map[reldevSite]bool
	devDefs  []struct {
		name string
		at   reldevSite
	}
}

func newReldevAcc() *reldevAcc {
	return &reldevAcc{dev: map[string]reldevSite{}, live: map[string]bool{}, known: map[string]bool{}, relSites: map[string]map[reldevSite]bool{}}
}

// add records the definitions of one view. defs: name to the origin that defines it.
func (a *reldevAcc) add(devView bool, defs map[string]reldevSite) {
	for n, s := range defs {
		a.known[n] = true
		switch {
		case reldevWhole(s.File) || devView:
			if old, ok := a.dev[n]; !ok || s.less(old) {
				a.dev[n] = s
			}
			a.devDefs = append(a.devDefs, struct {
				name string
				at   reldevSite
			}{n, s})
		default:
			a.live[n] = true
		}
		if !devView && !reldevWhole(s.File) {
			if a.relSites[n] == nil {
				a.relSites[n] = map[reldevSite]bool{}
			}
			a.relSites[n][s] = true
		}
	}
}

// only is the dev-only names (dev minus live) and the names defined at a dev-only site and a live one.
func (a *reldevAcc) only() (map[string]reldevSite, []string) {
	out := map[string]reldevSite{}
	for n, s := range a.dev {
		if !a.live[n] {
			out[n] = s
		}
	}
	both := map[string]bool{}
	for _, d := range a.devDefs {
		if a.live[d.name] && !a.relSites[d.name][d.at] {
			both[d.name] = true
		}
	}
	var b []string
	for n := range both {
		b = append(b, n)
	}
	sort.Strings(b)
	return out, b
}

// reldevLabels are the labels and equates a resolved asm view defines, with their origins (see label_of in reldev.rs).
func reldevLabels(v *allocView) map[string]reldevSite {
	out := map[string]reldevSite{}
	for i, line := range strings.Split(string(v.Text), "\n") {
		if i >= len(v.Origins) {
			break
		}
		code := strings.TrimSpace(allocCutAsmComment(line))
		if strings.HasPrefix(code, "%") {
			continue
		}
		if n := reldevLabelOf(code); n != "" {
			o := v.Origins[i]
			s := reldevSite{o.File, o.Line}
			if old, ok := out[n]; !ok || s.less(old) {
				out[n] = s
			}
		}
	}
	return out
}

func reldevAlnum(c byte) bool {
	return c >= '0' && c <= '9' || c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z'
}

// reldevLabelOf is `name:` or `name equ|db|dw|dd|dq|resX`: the defined name (no local `.x`, no macro-local `%%x`), or "".
func reldevLabelOf(line string) string {
	end := -1
	for i := 0; i < len(line); i++ {
		c := line[i]
		if !(reldevAlnum(c) || c == '_' || c == '$' || c == '#' || c == '@' || c == '~' || c == '?') {
			end = i
			break
		}
	}
	if end <= 0 {
		return ""
	}
	name, rest := line[:end], line[end:]
	if name[0] >= '0' && name[0] <= '9' {
		return ""
	}
	restT := strings.TrimLeft(rest, " \t\r\n\f\v")
	ok := rest[0] == ':'
	for _, k := range []string{"equ", "db", "dw", "dd", "dq", "resb", "resw", "resd", "resq"} {
		if len(restT) >= len(k) && strings.EqualFold(restT[:len(k)], k) && (len(restT) == len(k) || !(reldevAlnum(restT[len(k)]) || restT[len(k)] == '_')) {
			ok = true
		}
	}
	for _, k := range []string{"db", "dw", "dd", "dq", "equ"} {
		if strings.EqualFold(name, k) {
			return ""
		}
	}
	if ok && (rest[0] == ':' || rest[0] == ' ' || rest[0] == '\t' || rest[0] == '\r' || rest[0] == '\f' || rest[0] == '\v') {
		return name
	}
	return ""
}

// reldevDerive compiles every view and derives the dev set.
func reldevDerive(ctx context.Context, t *fileTree, root, cc string) (*reldevSet, error) {
	r, err := LoadRecipe(filepath.Join(root, "src", "recipe"))
	if err != nil {
		return nil, fmt.Errorf("src/recipe does not load: %w", err)
	}
	defs, err := allocViewDefs(r)
	if err != nil {
		return nil, err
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
		dev  bool
		defs map[string]reldevSite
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
			at := cDefsAt(string(v.Text))
			m := make(map[string]reldevSite, len(at))
			for n, line := range at {
				if line >= 0 && line < len(v.Origins) {
					m["OCC_"+n] = reldevSite{v.Origins[line].File, v.Origins[line].Line}
				}
			}
			results[i] = res{dev: j.def.Dev, defs: m}
		}()
	}
	wg.Wait()
	c, a := newReldevAcc(), newReldevAcc()
	for _, rs := range results {
		if rs.err != nil {
			return nil, rs.err
		}
		c.add(rs.dev, rs.defs)
	}
	if t.set["src/halo720.asm"] {
		for _, d := range defs {
			v, err := allocAsmView(ctx, t, "src/halo720.asm", d.ASM, d.Name+" asm")
			if err != nil {
				return nil, err
			}
			a.add(d.Dev, reldevLabels(v))
		}
	}
	set := &reldevSet{Known: c.known}
	var cb, ab []string
	set.C, cb = c.only()
	set.Asm, ab = a.only()
	set.Both = append(cb, ab...)
	return set, nil
}

// ---- the map and the image ----

// reldevMapNames are the symbol names of a NASM map (`Value  Name` rows, value 8 hex digits).
func reldevMapNames(text string) map[string]bool {
	out := map[string]bool{}
	for _, l := range strings.Split(text, "\n") {
		f := strings.Fields(l)
		if len(f) != 2 || len(f[0]) != 8 {
			continue
		}
		if _, err := strconv.ParseUint(f[0], 16, 32); err == nil {
			out[f[1]] = true
		}
	}
	return out
}

func reldevU32(d []byte, o int) (uint32, bool) {
	if o < 0 || o+4 > len(d) {
		return 0, false
	}
	return binary.LittleEndian.Uint32(d[o:]), true
}

// reldevImports are the kernel import ordinals of an XBE image: the thunk table at the (XOR-decoded) kernel thunk address
// of the header, one 0x80000000|ordinal word each until the zero word.
func reldevImports(d []byte) (map[uint32]bool, error) {
	if len(d) < 4 || string(d[:4]) != "XBEH" {
		return nil, fmt.Errorf("not an XBE (no XBEH magic)")
	}
	var bad bool
	rd := func(o int) uint32 {
		v, ok := reldevU32(d, o)
		bad = bad || !ok
		return v
	}
	base, nsec, shdr, thunk := rd(0x104), rd(0x11C), rd(0x120), rd(0x158)
	if bad {
		return nil, fmt.Errorf("truncated XBE header")
	}
	if shdr < base {
		return nil, fmt.Errorf("section headers below the base address")
	}
	sh := int(shdr - base)
	type sec struct{ va, vs, raw uint32 }
	var secs []sec
	for i := 0; i < int(nsec); i++ {
		s := sec{rd(sh + 56*i + 4), rd(sh + 56*i + 8), rd(sh + 56*i + 12)}
		if bad {
			return nil, fmt.Errorf("truncated XBE header")
		}
		secs = append(secs, s)
	}
	for _, key := range []uint32{0x5B6D40B6, 0xEFB1F152} { // retail then debug key: the decoded address must fall inside a section
		va := thunk ^ key
		var f *sec
		for i := range secs {
			if va >= secs[i].va && va-secs[i].va < secs[i].vs {
				f = &secs[i]
				break
			}
		}
		if f == nil {
			continue
		}
		off := int(f.raw) + int(va-f.va)
		out := map[uint32]bool{}
		for {
			w, ok := reldevU32(d, off)
			if !ok {
				return nil, fmt.Errorf("kernel thunk table runs off the image")
			}
			if w == 0 {
				return out, nil
			}
			out[w&0x7FFFFFFF] = true
			off += 4
			if len(out) > 4096 {
				return nil, fmt.Errorf("kernel thunk table has no end")
			}
		}
	}
	return nil, fmt.Errorf("kernel thunk address decodes outside every section (neither retail nor debug key)")
}

// reldevAllow parses the allowance rows: ordinal to why.
func reldevAllow(text string) (map[uint32]string, error) {
	out := map[uint32]string{}
	for n, l := range strings.Split(text, "\n") {
		l = strings.TrimRight(l, "\r")
		if strings.TrimSpace(l) == "" || strings.HasPrefix(l, "#") {
			continue
		}
		o, why, ok := strings.Cut(l, "\t")
		if !ok {
			return nil, fmt.Errorf("%s:%d: want `ordinal<TAB>why`", reldevAllowFile, n+1)
		}
		ord, err := strconv.ParseUint(strings.TrimSpace(o), 10, 32)
		if err != nil {
			return nil, fmt.Errorf("%s:%d: `%s` is not a decimal ordinal", reldevAllowFile, n+1, strings.TrimSpace(o))
		}
		if strings.TrimSpace(why) == "" {
			return nil, fmt.Errorf("%s:%d: the why must be written", reldevAllowFile, n+1)
		}
		if _, dup := out[uint32(ord)]; dup {
			return nil, fmt.Errorf("%s:%d: ordinal %d is listed twice", reldevAllowFile, n+1, ord)
		}
		out[uint32(ord)] = strings.TrimSpace(why)
	}
	return out, nil
}

func sortedU32(m map[uint32]bool) []uint32 {
	var s []uint32
	for k := range m {
		s = append(s, k)
	}
	sort.Slice(s, func(i, j int) bool { return s[i] < s[j] })
	return s
}

// ---- the judgement ----

// reldevIn is what the judgement reads: the derived set, the release map, the dev maps, the images, the allowance.
type reldevIn struct {
	set     *reldevSet
	relMap  string
	devMaps []string
	xbe     []byte
	stock   []byte
	allow   string // "" when the file is absent
	minC    int
	minAsm  int
	guard   []Finding // the allow list grew or is a new unlisted file (shrinkGuard)
}

type reldevOut struct {
	findings []Finding
	info     []string
}

func reldevJudge(in reldevIn) reldevOut {
	var o reldevOut
	o.findings = append(o.findings, in.guard...)
	fail := func(file string, line int, msg, fix string) {
		o.findings = append(o.findings, Finding{File: file, Line: line, Rule: "reldev", Msg: msg, Fix: fix})
	}
	rel := reldevMapNames(in.relMap)
	if len(rel) < 100 {
		fail("", 0, fmt.Sprintf("the release map holds only %d symbol(s): not a NASM map of a release build", len(rel)), "check the release build")
		return o
	}
	set := in.set
	all := map[string]reldevSite{}
	for n, s := range set.C {
		all[n] = s
	}
	for n, s := range set.Asm {
		all[n] = s
	}
	// the derived set must find itself in the dev maps, by part and to a floor, or the scanners read too little
	seenC, seenA := map[string]bool{}, map[string]bool{}
	devOcc := map[string]bool{}
	for _, mt := range in.devMaps {
		names := reldevMapNames(mt)
		for n := range names {
			if strings.HasPrefix(n, "OCC_") && !rel[n] {
				devOcc[n] = true
			}
			if _, ok := set.C[n]; ok {
				seenC[n] = true
			}
			if _, ok := set.Asm[n]; ok {
				seenA[n] = true
			}
		}
	}
	nC, nA := len(set.C), len(set.Asm)
	if len(in.devMaps) == 0 {
		fail("", 0, "no dev map: the derived dev set cannot be cross-checked against a dev build", "build the playtest and dev flavours")
	}
	if nC == 0 || nA == 0 {
		fail("", 0, fmt.Sprintf("the source scan derived %d C name(s) and %d asm label(s): it reads nothing", nC, nA), "check the views (gcc -E per flavour)")
	}
	if len(in.devMaps) > 0 && (len(seenC) < in.minC || len(seenA) < in.minAsm) {
		fail("", 0, fmt.Sprintf("the dev maps hold %d of %d derived C name(s) (floor %d) and %d of %d asm label(s) (floor %d): the source scan reads too little",
			len(seenC), nC, in.minC, len(seenA), nA, in.minAsm), "check the views (gcc -E per flavour)")
	}
	// coverage: the C names the dev maps hold and the release map lacks must be (almost all) names some view defined
	var missed []string
	for n := range devOcc {
		if !set.Known[n] {
			missed = append(missed, n)
		}
	}
	sort.Strings(missed)
	derived := 0
	for n := range devOcc {
		if _, ok := set.C[n]; ok {
			derived++
		}
	}
	cover := 100.0
	if len(devOcc) > 0 {
		cover = 100 * float64(len(devOcc)-len(missed)) / float64(len(devOcc))
	}
	if cover < reldevMinCover {
		fail("", 0, fmt.Sprintf("the C scan knows %.1f %% of the %d OCC_ name(s) the dev maps hold and the release map lacks (floor %.0f %%); unknown %d: %s",
			cover, len(devOcc), reldevMinCover, len(missed), strings.Join(missed[:min(len(missed), 300)], " ")), "check the views (gcc -E per flavour)")
	}
	for n := range set.C {
		switch n[4:] {
		case "if", "else", "for", "while", "do", "switch", "case", "return", "break", "continue", "goto", "sizeof", "int", "char", "void",
			"short", "long", "float", "double", "signed", "unsigned", "struct", "union", "enum":
			fail("", 0, n+" is a C keyword, not a definition: the source scan read a statement fragment as a name", "fix the C definition scanner (check_reldev_c.go)")
		}
	}
	// the leaks: the derived dev set found in the release map, sorted
	var leaked []string
	for n := range all {
		if rel[n] {
			leaked = append(leaked, n)
		}
	}
	sort.Strings(leaked)
	for _, n := range leaked {
		s := all[n]
		fail(s.File, s.Line, fmt.Sprintf("dev symbol %s is in the release link map (defined in src/dev, src/playtest or a dev flavour's view only)", n),
			"guard the definition with the dev flavour's define, or move it into src/dev")
	}
	// kernel imports
	var nrel, nstock int
	imp := func() error {
		relI, err := reldevImports(in.xbe)
		if err != nil {
			return fmt.Errorf("the release image: %w", err)
		}
		stockI, err := reldevImports(in.stock)
		if err != nil {
			return fmt.Errorf("the stock image: %w", err)
		}
		al, err := reldevAllow(in.allow)
		if err != nil {
			return err
		}
		nrel, nstock = len(relI), len(stockI)
		for _, ord := range sortedU32(relI) {
			if !stockI[ord] {
				if _, ok := al[ord]; !ok {
					fail(reldevAllowFile, 0, fmt.Sprintf("kernel import ordinal %d is in the release image but not in the stock image", ord),
						"remove the import, or list it in "+reldevAllowFile+" with a reason")
				}
			}
		}
		var ords []uint32
		for ord := range al {
			ords = append(ords, ord)
		}
		sort.Slice(ords, func(i, j int) bool { return ords[i] < ords[j] })
		for _, ord := range ords {
			if !relI[ord] || stockI[ord] {
				fail(reldevAllowFile, 0, fmt.Sprintf("ordinal %d is not an extra import of the release image now", ord), "delete the row")
			}
		}
		return nil
	}
	if err := imp(); err != nil {
		fail("", 0, "kernel imports: "+err.Error(), "fix the image or the allowance file")
	}
	if len(o.findings) == 0 {
		o.info = append(o.info, fmt.Sprintf("reldev: release map holds none of %d dev symbol(s) (%d C, %d asm; %d + %d seen in %d dev map(s)); %d kernel import(s), stock %d",
			len(all), nC, nA, len(seenC), len(seenA), len(in.devMaps), nrel, nstock))
		o.info = append(o.info, fmt.Sprintf("  coverage: the scan knows %.1f %% of the %d OCC_ name(s) in the dev maps and not in release (%d unknown); %d are derived dev-only; unknown: %s",
			cover, len(devOcc), len(missed), derived, strings.Join(missed[:min(len(missed), 40)], " ")))
	}
	if len(set.Both) > 0 {
		o.info = append(o.info, fmt.Sprintf("  info: %d name(s) defined at a dev-only site and a live one (exempt): %s", len(set.Both), strings.Join(set.Both, " ")))
	}
	return o
}

// ---- the check ----

type reldevBuilt struct {
	flavour string
	dev     bool
	xbe     []byte
	m       string
}

// reldevBuild builds each flavour of the recipe (the h7 build, its cache) into a temporary directory.
func reldevBuild(ctx context.Context, e *Env) ([]reldevBuilt, error) {
	if st := e.stage.Load(); st != nil { // the gate's build stage (#749) built the head already: no second build
		out := make([]reldevBuilt, len(st.Head))
		for i, fb := range st.Head {
			if fb.A == nil {
				return nil, fmt.Errorf("build %s: the build stage has no image (%v)", fb.Name, fb.Err)
			}
			out[i] = reldevBuilt{flavour: fb.Name, dev: i > 0, xbe: fb.A.Xbe, m: string(fb.A.Map)}
		}
		return out, nil
	}
	a := &buildArgs{root: e.Root, dirty: e.Mode == ModeCheck}
	root, r, err := resolveRoot(a)
	if err != nil {
		return nil, err
	}
	tmp, err := os.MkdirTemp("", "h7-reldev-")
	if err != nil {
		return nil, err
	}
	defer os.RemoveAll(tmp)
	out := make([]reldevBuilt, len(r.Flavours))
	errs := make([]error, len(r.Flavours))
	var wg sync.WaitGroup
	cctx, cancel := context.WithCancel(ctx)
	defer cancel()
	for i := range r.Flavours {
		f := &r.Flavours[i]
		wg.Add(1)
		go func() {
			defer wg.Done()
			tag := r.flavourTag("rd", f, false, false, false)
			ba := &buildArgs{root: root, flavour: f.Name, tag: tag, out: filepath.ToSlash(filepath.Join(tmp, tag+".xbe")), dirty: a.dirty, force: true, noMap: true}
			sp, err := resolve(ba, r, root, f.Name, tag)
			if err == nil {
				err = sp.buildOne(cctx, ba, io.Discard)
			}
			if err != nil {
				errs[i] = fmt.Errorf("build %s: %w", f.Name, err)
				cancel()
				return
			}
			xbe, err1 := os.ReadFile(filepath.Join(tmp, tag+".xbe"))
			mp, err2 := os.ReadFile(filepath.Join(tmp, tag+".map"))
			if err1 != nil || err2 != nil {
				errs[i] = fmt.Errorf("build %s: outputs unreadable: %v %v", f.Name, err1, err2)
				return
			}
			out[i] = reldevBuilt{flavour: f.Name, dev: i > 0, xbe: xbe, m: string(mp)}
		}()
	}
	wg.Wait()
	for _, err := range errs {
		if err != nil && !strings.Contains(err.Error(), "context canceled") {
			return nil, err
		}
	}
	for _, err := range errs {
		if err != nil {
			return nil, err
		}
	}
	return out, nil
}

func checkReldev(ctx context.Context, e *Env) ([]Finding, error) {
	o, err := reldevRun(ctx, e)
	return o.findings, err
}

// reldevRun derives the dev set, builds the flavours and judges.
func reldevRun(ctx context.Context, e *Env) (reldevOut, error) {
	t, err := treeOf(ctx, e)
	if err != nil {
		return reldevOut{}, err
	}
	cc := toolCC(os.LookupEnv)
	var (
		set    *reldevSet
		built  []reldevBuilt
		e1, e2 error
		wg     sync.WaitGroup
	)
	wg.Add(2)
	go func() { defer wg.Done(); set, e1 = reldevDerive(ctx, t, e.Root, cc) }()
	go func() { defer wg.Done(); built, e2 = reldevBuild(ctx, e) }()
	wg.Wait()
	if e1 != nil {
		return reldevOut{}, e1
	}
	if e2 != nil {
		return reldevOut{}, e2
	}
	stock, err := os.ReadFile(stockXBEPath(e.Root))
	if err != nil {
		return reldevOut{}, err
	}
	in := reldevIn{set: set, stock: stock, minC: reldevMinSeenC, minAsm: reldevMinSeenAsm}
	for _, b := range built {
		if b.dev {
			in.devMaps = append(in.devMaps, b.m)
		} else {
			in.relMap, in.xbe = b.m, b.xbe
		}
	}
	if t.set[reldevAllowFile] {
		if in.allow, err = t.Text(ctx, reldevAllowFile); err != nil {
			return reldevOut{}, err
		}
		if g, err := shrinkGuard(ctx, e, "reldev", reldevAllowFile, in.allow, true); err != nil {
			return reldevOut{}, err
		} else {
			in.guard = g
		}
	}
	return reldevJudge(in), nil
}
