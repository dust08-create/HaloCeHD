package main

import (
	"context"
	"fmt"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"
)

// reuse and reuse_asm (#199, #448, check 5a of #56; ported from git:archive/gate-pre-h7:gate/crates/checks/src/integ/reuse.rs, #753): a
// registered pure value is computed once, by its filler, and everything else reads the result.
//
// The registry is docs/modules/pure.tsv (`name<TAB>kind<TAB>field<TAB>filler<TAB>why`, `#` lines and blank lines
// ignored): kind `fn` is a pure function (proj_view) whose only caller may be the filler; kind `in` is a raw input (a
// hex address such as 0x2FC6C0, with or without the u suffix, any padding) that only the filler may spell, and so is
// every #define whose body names one (an alias, followed to a fixpoint). `field` is where the filler stores the result
// (fc_w.pv); its part before the first `.` is the context struct. `filler` is a function. A third kind, `tick`, names
// the roots of the tick path (a function, or a file whose every function is a root; field and filler are `-`): a
// function reachable from a root over the code map's call edges may not name a context struct.
//
// Keys (set baseline tests/integ_reuse_baseline.txt): `call <fn> <path>:<caller>` (a call edge, C or asm, into a
// registered fn from anything but its filler), `raw <token> <path>:<fn or ->` (a registered raw input or an alias of it
// in C or a header outside its filler; `-` is file scope, allowed only in the filler's own file), `tick <struct>
// <path>:<fn>` (a function reachable from a tick root that names the context struct). Reading the struct never exempts
// a recompute. reuse_asm (tests/integ_reuse_asm_baseline.txt) has the `raw` keys of the assembly, in any spelling
// (hex, 0h, $, h suffix, decimal); `-` is a directive or a macro body; the filler is C, so every asm site is a finding.
// A malformed registry, an undefined filler or function, a stale tick root, or an included asm file nobody scans fails
// outright (not baselinable).

const (
	pureTable        = "docs/modules/pure.tsv"
	reuseBaseline    = "tests/integ_reuse_baseline.txt"
	reuseAsmBaseline = "tests/integ_reuse_asm_baseline.txt"
	reuseAsmEntry    = "src/halo720.asm"
	reuseInFloor     = 0x10000 // an `in` row below this is an offset or a constant, not an address
)

func init() {
	registerCheck(&Check{
		ID:     "reuse",
		Short:  "a registered pure value is computed once by its filler: no other call, raw address or tick-path read of the context",
		Rule:   "#199, check 5a of #56",
		Inputs: []string{"src/**", pureTable, reuseBaseline},
		Budget: 20 * time.Second,
		Run:    checkReuse,
	})
	registerCheck(&Check{
		ID:     "reuse_asm",
		Short:  "assembly never spells a registered raw input, in any spelling, outside a baselined site",
		Rule:   "#448, D-arch-129",
		Inputs: []string{"src/**", pureTable, reuseAsmBaseline},
		Budget: 20 * time.Second,
		Run:    checkReuseAsm,
	})
}

type pureRow struct{ name, kind, field, filler string }

// container is the context struct the filler fills (fc_w of fc_w.pv), "" for `-`.
func (r pureRow) container() string {
	if r.field == "-" {
		return ""
	}
	c, _, _ := strings.Cut(r.field, ".")
	return c
}

var (
	reuseTokenRe  = regexp.MustCompile(`\b(?:0[xX][0-9a-fA-F]+[uUlL]*|[A-Za-z_]\w*)\b`)
	reuseDefineRe = regexp.MustCompile(`^\s*#\s*define\s+([A-Za-z_]\w*)(.*)$`)
	reuseCCommRe  = regexp.MustCompile(`(?s)"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|/\*.*?\*/|//[^\n]*`)
)

// reuseMaskComments blanks the comments and keeps the string and character literals: C inline asm spells a registered
// address inside a string, and the check must see it.
func reuseMaskComments(text string) string {
	return reuseCCommRe.ReplaceAllStringFunc(text, func(s string) string {
		if s[0] == '/' {
			return sxBlank(s)
		}
		return s
	})
}

// hexVal is the value of a hex literal (0x2FC6C0u); ok is false for anything else.
func hexVal(tok string) (uint64, bool) {
	t := strings.TrimPrefix(strings.TrimPrefix(tok, "0x"), "0X")
	if t == tok {
		return 0, false
	}
	v, err := strconv.ParseUint(strings.TrimRight(t, "uUlL"), 16, 64)
	return v, err == nil
}

// parsePure reads pure.tsv; the errors of a malformed table.
func parsePure(text string) ([]pureRow, []string) {
	var out []pureRow
	var bad []string
	for i, line := range strings.Split(text, "\n") {
		if strings.TrimSpace(line) == "" || strings.HasPrefix(line, "#") {
			continue
		}
		f := strings.SplitN(strings.TrimRight(line, "\r"), "\t", 5)
		at := i + 1
		empty := false
		for _, x := range f {
			empty = empty || strings.TrimSpace(x) == ""
		}
		if len(f) != 5 || empty {
			bad = append(bad, fmt.Sprintf("%s:%d: want `name<TAB>kind<TAB>field<TAB>filler<TAB>why`, all five set", pureTable, at))
			continue
		}
		row := pureRow{f[0], f[1], f[2], f[3]}
		v, isHex := hexVal(row.name)
		switch {
		case (row.kind == "fn" || row.kind == "in") && (row.field == "-" || row.filler == "-"):
			bad = append(bad, fmt.Sprintf("%s:%d: a `%s` row needs a field and a filler", pureTable, at, row.kind))
		case row.kind == "in" && !isHex:
			bad = append(bad, fmt.Sprintf("%s:%d: an `in` row names a hex literal, not %s", pureTable, at, row.name))
		case row.kind == "in" && v < reuseInFloor:
			bad = append(bad, fmt.Sprintf("%s:%d: an `in` row names an address; %s is below 0x10000, an offset or a constant that would match everywhere", pureTable, at, row.name))
		case row.kind == "fn" || row.kind == "in" || row.kind == "tick":
		default:
			bad = append(bad, fmt.Sprintf("%s:%d: kind %s is not fn, in or tick", pureTable, at, row.kind))
		}
		for _, o := range out {
			if o.name == row.name && o.kind == row.kind {
				bad = append(bad, fmt.Sprintf("%s:%d: duplicate %s row for %s", pureTable, at, row.kind, row.name))
				break
			}
		}
		out = append(out, row)
	}
	return out, bad
}

type reuseSpan struct {
	a, b int
	name string
}

type reuseSpans map[string][]reuseSpan

func (sp reuseSpans) owner(file string, line int) (string, bool) {
	for _, s := range sp[file] {
		if s.a <= line && line <= s.b {
			return s.name, true
		}
	}
	return "", false
}

func reuseIns(rows []pureRow) map[uint64]pureRow {
	ins := map[uint64]pureRow{}
	for _, r := range rows {
		if r.kind != "in" {
			continue
		}
		if v, ok := hexVal(r.name); ok {
			ins[v] = r
		}
	}
	return ins
}

func reuseFuncs(ix *sxIndex) []*sxSym {
	var out []*sxSym
	for _, s := range ix.Syms {
		if s.Kind == "func" {
			out = append(out, s)
		}
	}
	return out
}

// reuseRawSites adds the raw-input findings: every spelling of a registered token or of an alias outside the filler.
func reuseRawSites(ix *sxIndex, funcs []*sxSym, rows []pureRow, out map[string]string) {
	ins := reuseIns(rows)
	if len(ins) == 0 {
		return
	}
	spans := reuseSpans{}
	for _, s := range funcs {
		spans[s.File] = append(spans[s.File], reuseSpan{s.Line, s.End, s.Name})
	}
	type ftext struct {
		path  string
		lines []string
	}
	var text []ftext
	for _, p := range ix.FileNames {
		if strings.HasSuffix(p, ".c") || strings.HasSuffix(p, ".h") {
			text = append(text, ftext{p, strings.Split(reuseMaskComments(ix.Files[p]), "\n")})
		}
	}
	alias := map[string]uint64{}
	valueOf := func(tok string) (uint64, bool) {
		if v, ok := hexVal(tok); ok {
			if _, in := ins[v]; in {
				return v, true
			}
		}
		v, ok := alias[tok]
		return v, ok
	}
	type def struct{ name, body string }
	var defs []def
	for _, f := range text {
		for _, l := range f.lines {
			if c := reuseDefineRe.FindStringSubmatch(l); c != nil {
				defs = append(defs, def{c[1], c[2]})
			}
		}
	}
	for grew := true; grew; {
		grew = false
		for _, d := range defs {
			if _, ok := alias[d.name]; ok {
				continue
			}
			for _, m := range reuseTokenRe.FindAllString(d.body, -1) {
				if v, ok := valueOf(m); ok {
					alias[d.name] = v
					grew = true
					break
				}
			}
		}
	}
	for _, f := range text {
		for i, l := range f.lines {
			for _, m := range reuseTokenRe.FindAllString(l, -1) {
				v, ok := valueOf(m)
				if !ok {
					continue
				}
				r := ins[v]
				who, has := spans.owner(f.path, i+1)
				allowed := false
				if has {
					allowed = who == r.filler
				} else {
					for _, s := range funcs {
						if s.Name == r.filler && s.File == f.path {
							allowed = true
							break
						}
					}
				}
				if !allowed {
					w := who
					if !has {
						w = "-"
					}
					out[fmt.Sprintf("raw %s %s:%s", r.name, f.path, w)] = fmt.Sprintf(
						"spells %s (%s) as %s; only %s may, the rest reads %s", r.name, r.field, m, r.filler, r.field)
				}
			}
		}
	}
}

// reuseTickReads adds the tick-path findings: a function reachable from a tick root that names a context struct.
func reuseTickReads(ix *sxIndex, rows []pureRow, out map[string]string) {
	type root struct {
		i    int
		name string
	}
	var roots []root
	for i, s := range ix.Syms {
		for _, r := range rows {
			if r.kind == "tick" && (r.name == s.Name || r.name == s.File) {
				roots = append(roots, root{i, r.name})
				break
			}
		}
	}
	adj := map[int][]int{}
	for _, c := range ix.Calls {
		ci, ok1 := ix.ByKey[c[0]]
		ti, ok2 := ix.ByKey[c[1]]
		if ok1 && ok2 {
			adj[ci] = append(adj[ci], ti)
		}
	}
	from := map[int]string{}
	var queue []int
	for _, r := range roots {
		if _, seen := from[r.i]; !seen {
			queue = append(queue, r.i)
		}
		from[r.i] = r.name
	}
	for len(queue) > 0 {
		i := queue[0]
		queue = queue[1:]
		for _, t := range adj[i] {
			if _, seen := from[t]; !seen {
				from[t] = from[i]
				queue = append(queue, t)
			}
		}
	}
	structSet := map[string]bool{}
	fillers := map[string]bool{}
	for _, r := range rows {
		if c := r.container(); c != "" {
			structSet[c] = true
		}
		if r.kind != "tick" {
			fillers[r.filler] = true
		}
	}
	structs := sortedStrKeys(structSet)
	res := make([]*regexp.Regexp, len(structs))
	for i, st := range structs {
		res[i] = regexp.MustCompile(`\b` + regexp.QuoteMeta(st) + `\b`)
	}
	idx := make([]int, 0, len(from))
	for i := range from {
		idx = append(idx, i)
	}
	sort.Ints(idx)
	for _, i := range idx {
		s := ix.Syms[i]
		if s.Kind != "func" || fillers[s.Name] {
			continue
		}
		for k, st := range structs {
			if res[k].MatchString(s.Body) {
				out[fmt.Sprintf("tick %s %s:%s", st, s.File, s.Name)] = fmt.Sprintf(
					"%s names %s and is reachable from the tick root %s; the context is filled per render window, not per tick", s.Name, st, from[i])
			}
		}
	}
}

// reuseFindings returns the findings (key to reason) and the registry errors.
func reuseFindings(ix *sxIndex, rows []pureRow) (map[string]string, []string) {
	out := map[string]string{}
	var bad []string
	funcs := reuseFuncs(ix)
	defined := func(n string) bool {
		for _, s := range funcs {
			if s.Name == n {
				return true
			}
		}
		return false
	}
	for _, r := range rows {
		if r.kind != "tick" && !defined(r.filler) {
			bad = append(bad, fmt.Sprintf("%s: %s: filler %s is not a C function of the tree", pureTable, r.name, r.filler))
		}
		if r.kind == "fn" && !defined(r.name) {
			bad = append(bad, fmt.Sprintf("%s: %s is not a C function of the tree", pureTable, r.name))
		}
		if r.kind == "tick" {
			found := false
			for _, s := range ix.Syms {
				if s.Name == r.name || s.File == r.name {
					found = true
					break
				}
			}
			if !found {
				bad = append(bad, fmt.Sprintf("%s: tick root %s is neither a function nor a file of the tree", pureTable, r.name))
			}
		}
	}
	if len(bad) > 0 {
		return out, bad
	}
	for _, c := range ix.Calls {
		ci, ok1 := ix.ByKey[c[0]]
		ti, ok2 := ix.ByKey[c[1]]
		if !ok1 || !ok2 {
			continue
		}
		caller, target := ix.Syms[ci], ix.Syms[ti]
		for _, r := range rows {
			if r.kind == "fn" && r.name == target.Name && caller.Name != r.filler {
				out[fmt.Sprintf("call %s %s:%s", r.name, caller.File, caller.Name)] = fmt.Sprintf(
					"%s calls %s, whose value %s the filler %s computes once", caller.Name, r.name, r.field, r.filler)
			}
		}
	}
	reuseRawSites(ix, funcs, rows, out)
	reuseTickReads(ix, rows, out)
	return out, bad
}

// reuseRun computes the findings of a tree (key to reason) for the C half or the asm half. hard is non-nil when the
// check fails outright (a malformed registry, an undefined filler, an unscanned include); skip is true when the
// registry has no rows.
func reuseRun(ctx context.Context, t *fileTree, rule string, asm bool, getIx func() (*sxIndex, error)) (cur map[string]string, hard []Finding, skip bool, err error) {
	text := ""
	if t.set[pureTable] {
		if text, err = t.Text(ctx, pureTable); err != nil {
			return
		}
	}
	rows, bad := parsePure(text)
	if len(bad) > 0 {
		return nil, failFindings(pureTable, rule, bad, "repair pure.tsv"), false, nil
	}
	if len(rows) == 0 {
		return nil, nil, true, nil
	}
	ix, err := getIx()
	if err != nil {
		return nil, nil, false, err
	}
	if asm {
		cur = map[string]string{}
		if bad := reuseAsmSites(ix, rows, cur); len(bad) > 0 {
			return nil, failFindings(reuseAsmEntry, rule, bad, "index the included file or drop the include"), false, nil
		}
		return cur, nil, false, nil
	}
	cur, bad = reuseFindings(ix, rows)
	if len(bad) > 0 {
		return nil, failFindings(pureTable, rule, bad, "repair pure.tsv: name an existing filler and function"), false, nil
	}
	return cur, nil, false, nil
}

func checkReuse(ctx context.Context, e *Env) ([]Finding, error) {
	t, err := treeOf(ctx, e)
	if err != nil {
		return nil, err
	}
	cur, hard, skip, err := reuseRun(ctx, t, "reuse", false, func() (*sxIndex, error) { return sxOf(ctx, e) })
	if err != nil || skip || hard != nil {
		return hard, err
	}
	return setBaselineFor(ctx, e, t, reuseBaseline, "reuse", cur)
}

// ---- the asm half ----

var (
	asmWordRe    = regexp.MustCompile(`[A-Za-z0-9_$@.?#~]+`)
	asmDefRes    = []*regexp.Regexp{regexp.MustCompile(`(?i)^\s*%(?:i?x?define|i?assign)\s+([A-Za-z_.$?@][\w.$@#~?]*)(.*)$`), regexp.MustCompile(`(?i)^\s*([A-Za-z_.$?@][\w.$@#~?]*)\s*:?\s+equ\s+(.*)$`)}
	asmMacroRe   = regexp.MustCompile(`(?i)^\s*%i?r?macro\b`)
	asmEndMacro  = regexp.MustCompile(`(?i)^\s*%endmacro\b`)
	asmIncludeRe = regexp.MustCompile(`(?mi)^[ \t]*%[ \t]*include[ \t]+(?:"([^"\n]+)"|'([^'\n]+)')`)
	asmMaskRe    = regexp.MustCompile(`;[^\n]*|"[^"\n]*"|'[^'\n]*'|` + "`[^`\\n]*`")
)

// asmVal is the value of an assembler number in any spelling nasm takes (0x, 0h prefix, $+digit, digit-led ..h,
// decimal; underscores allowed); ok is false for an identifier, an octal or a binary literal.
func asmVal(tok string) (uint64, bool) {
	t := strings.ReplaceAll(tok, "_", "")
	hex := func(s string) (uint64, bool) {
		if s == "" {
			return 0, false
		}
		for i := 0; i < len(s); i++ {
			c := s[i]
			if !(c >= '0' && c <= '9' || c >= 'a' && c <= 'f' || c >= 'A' && c <= 'F') {
				return 0, false
			}
		}
		v, err := strconv.ParseUint(s, 16, 64)
		return v, err == nil
	}
	if t == "" {
		return 0, false
	}
	if r := strings.TrimPrefix(strings.TrimPrefix(t, "0x"), "0X"); r != t {
		return hex(r)
	}
	if strings.HasPrefix(t, "$") {
		r := t[1:]
		if r == "" || r[0] < '0' || r[0] > '9' {
			return 0, false
		}
		return hex(r)
	}
	if t[0] < '0' || t[0] > '9' {
		return 0, false
	}
	if r := strings.TrimPrefix(strings.TrimPrefix(t, "0h"), "0H"); r != t {
		if v, ok := hex(r); ok {
			return v, true
		}
	}
	if strings.HasSuffix(t, "h") || strings.HasSuffix(t, "H") {
		return hex(t[:len(t)-1])
	}
	v, err := strconv.ParseUint(t, 10, 64)
	return v, err == nil
}

type reuseAsmLine struct {
	at   int
	text string
}

// asmLogical is the logical lines of an assembler file: masked, a `\` at the end of a line joins the next.
func asmLogical(text string) []reuseAsmLine {
	m := asmMaskRe.ReplaceAllStringFunc(text, sxBlank)
	var out []reuseAsmLine
	var cur *reuseAsmLine
	for i, l := range strings.Split(m, "\n") {
		t := strings.TrimRightFunc(l, pySpace)
		body, cont := strings.CutSuffix(t, "\\")
		if cur != nil {
			cur.text += " " + body
		} else {
			cur = &reuseAsmLine{i + 1, body}
		}
		if !cont {
			out = append(out, *cur)
			cur = nil
		}
	}
	if cur != nil {
		out = append(out, *cur)
	}
	return out
}

// asmClosure walks the %include closure of the entry (every branch of every %ifdef); the files it reaches go to
// reached, the includes the index does not hold are errors. gen/ is generated and skipped.
func asmClosure(ix *sxIndex, reached map[string]bool) []string {
	if _, ok := ix.Files[reuseAsmEntry]; !ok {
		return []string{reuseAsmEntry + " is not in the code map index: the assembler entry must be scanned"}
	}
	var bad []string
	queue := []string{reuseAsmEntry}
	reached[reuseAsmEntry] = true
	for len(queue) > 0 {
		file := queue[0]
		queue = queue[1:]
		for _, c := range asmIncludeRe.FindAllStringSubmatch(ix.Files[file], -1) {
			t := c[1]
			if t == "" {
				t = c[2]
			}
			if hasComponent(t, "gen") {
				continue
			}
			dir := ""
			if i := strings.LastIndexByte(file, '/'); i >= 0 {
				dir = file[:i]
			}
			var found string
			for _, p := range []string{"src/" + t, dir + "/" + t} {
				if _, ok := ix.Files[p]; ok {
					found = p
					break
				}
			}
			if found == "" {
				bad = append(bad, fmt.Sprintf("%s: %%include \"%s\" is not in the code map index, so the addresses in it go unscanned (index it or drop the include)", file, t))
			} else if !reached[found] {
				reached[found] = true
				queue = append(queue, found)
			}
		}
	}
	return bad
}

// reuseAsmSites adds every spelling of a registered raw input, or of an alias of one, in assembly; the returned errors
// fail outright (a file the build includes that nobody scans).
func reuseAsmSites(ix *sxIndex, rows []pureRow, out map[string]string) []string {
	reached := map[string]bool{}
	if bad := asmClosure(ix, reached); len(bad) > 0 {
		return bad
	}
	ins := reuseIns(rows)
	if len(ins) == 0 {
		return nil
	}
	type afile struct {
		path  string
		lines []reuseAsmLine
	}
	var files []afile
	for _, p := range ix.FileNames {
		if strings.HasSuffix(p, ".asm") || reached[p] {
			files = append(files, afile{p, asmLogical(ix.Files[p])})
		}
	}
	alias := map[string]uint64{}
	val := func(tok string) (uint64, bool) {
		if v, ok := asmVal(tok); ok {
			if _, in := ins[v]; in {
				return v, true
			}
		}
		v, ok := alias[tok]
		return v, ok
	}
	defOf := func(l string) (string, string, bool) {
		for _, re := range asmDefRes {
			if c := re.FindStringSubmatch(l); c != nil {
				return c[1], c[2], true
			}
		}
		return "", "", false
	}
	type def struct{ name, body string }
	var defs []def
	for _, f := range files {
		for _, l := range f.lines {
			if n, b, ok := defOf(l.text); ok {
				defs = append(defs, def{n, b})
			}
		}
	}
	for grew := true; grew; {
		grew = false
		for _, d := range defs {
			if _, ok := alias[d.name]; ok {
				continue
			}
			for _, m := range asmWordRe.FindAllString(d.body, -1) {
				if v, ok := val(m); ok {
					alias[d.name] = v
					grew = true
					break
				}
			}
		}
	}
	spans := reuseSpans{}
	for _, s := range ix.Syms {
		if s.Kind == "label" {
			spans[s.File] = append(spans[s.File], reuseSpan{s.Line, s.End, s.Name})
		}
	}
	type dataAt struct {
		line int
		name string
	}
	datas := map[string][]dataAt{}
	for _, g := range ix.Globals {
		if g.Kind == "asm data" {
			datas[g.File] = append(datas[g.File], dataAt{g.Line, g.Name})
		}
	}
	for _, f := range files {
		inMacro := false
		for _, l := range f.lines {
			directive := inMacro || strings.HasPrefix(strings.TrimLeftFunc(l.text, pySpace), "%") || asmDefRes[1].MatchString(l.text)
			if asmMacroRe.MatchString(l.text) {
				inMacro = true
			} else if asmEndMacro.MatchString(l.text) {
				inMacro = false
			}
			for _, m := range asmWordRe.FindAllString(l.text, -1) {
				v, ok := val(m)
				if !ok {
					continue
				}
				r := ins[v]
				who := "-"
				if !directive {
					if n, ok := spans.owner(f.path, l.at); ok {
						who = n
					} else {
						best, bl := "", -1
						for _, d := range datas[f.path] {
							if d.line <= l.at && d.line >= bl {
								best, bl = d.name, d.line
							}
						}
						if bl >= 0 {
							who = best
						}
					}
				}
				key := fmt.Sprintf("raw %s %s:%s", r.name, f.path, who)
				if _, dup := out[key]; !dup {
					out[key] = fmt.Sprintf("spells %s (%s) as %s in assembly; the filler %s is C: take the value from %s through the hook's C entry, or move the code to C",
						r.name, r.field, m, r.filler, r.field)
				}
			}
		}
	}
	return nil
}

func checkReuseAsm(ctx context.Context, e *Env) ([]Finding, error) {
	t, err := treeOf(ctx, e)
	if err != nil {
		return nil, err
	}
	cur, hard, skip, err := reuseRun(ctx, t, "reuse_asm", true, func() (*sxIndex, error) { return sxOf(ctx, e) })
	if err != nil || skip || hard != nil {
		return hard, err
	}
	return setBaselineFor(ctx, e, t, reuseAsmBaseline, "reuse_asm", cur)
}
