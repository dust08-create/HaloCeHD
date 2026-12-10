package main

import (
	"context"
	"fmt"
	"os"
	"path"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"
)

// alloc-dev (#746, S2b of #734; owner D-arch-237, D-proc-232 Q4; design section 1b): every memory allocation that
// exists only in playtest or dev builds goes through the 10 MB dev region (dv_pool_alloc, dv_contig_alloc in
// src/dev/dv_mem.c). The allocator list is data (tools/h7/data/allocators.tsv, seeded from the Rust check
// gate/crates/archcheck/src/alloc.rs and its known holes).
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
		Budget: 15 * time.Second,
		Run:    checkAllocDev,
	})
}

// ---- the allocator list ----

type allocRow struct{ Class, What string }

type allocList struct {
	names, members, slots, ordinals map[string]allocRow
	slotVals, ordVals               map[uint64]allocRow
	ordcalls                        map[string]bool
	regionFile, regionFunc          string
	regionRows                      int
}

func parseAllocators(text string) (*allocList, error) {
	t, err := parseTSV(allocatorsFile, text, []string{"kind", "token", "class", "what"})
	if err != nil {
		return nil, err
	}
	l := &allocList{names: map[string]allocRow{}, members: map[string]allocRow{}, ordcalls: map[string]bool{},
		slotVals: map[uint64]allocRow{}, ordVals: map[uint64]allocRow{}}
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
			return nil, bad("kind is name, member, slot, ordinal, ordcall or region-setup")
		}
		switch kind {
		case "name":
			l.names[tok] = row
		case "member":
			l.members[tok] = row
		case "ordcall":
			l.ordcalls[tok] = true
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

func isWordB(c byte) bool { return isASCIIWord(c) }

// allocStrip blanks comments and the inside of string and char literals, keeping newlines, so offsets stay lines.
func allocStrip(src string, asm bool) []byte {
	t := []byte(src)
	out := make([]byte, len(t))
	copy(out, t)
	blank := func(a, b int) {
		for k := a; k < b && k < len(out); k++ {
			if out[k] != '\n' {
				out[k] = ' '
			}
		}
	}
	for i := 0; i < len(t); {
		c := t[i]
		switch {
		case !asm && c == '/' && i+1 < len(t) && t[i+1] == '*':
			j := strings.Index(string(t[i+2:]), "*/")
			end := len(t)
			if j >= 0 {
				end = i + 2 + j + 2
			}
			blank(i, end)
			i = end
		case !asm && c == '/' && i+1 < len(t) && t[i+1] == '/', asm && c == ';':
			j := i
			for j < len(t) && t[j] != '\n' {
				j++
			}
			blank(i, j)
			i = j
		case c == '"' || c == '\'':
			j := i + 1
			for j < len(t) && t[j] != c && t[j] != '\n' {
				if !asm && t[j] == '\\' {
					j++
				}
				j++
			}
			if j > len(t) {
				j = len(t)
			}
			blank(i+1, j)
			if j < len(t) && t[j] == c {
				j++
			}
			i = j
		default:
			i++
		}
	}
	return out
}

// allocHits finds the allocator tokens in stripped text.
func (l *allocList) hits(t []byte, asm bool) []allocHit {
	var out []allocHit
	n := len(t)
	for i := 0; i < n; {
		c := t[i]
		if !isWordB(c) {
			i++
			continue
		}
		j := i
		for j < n && isWordB(t[j]) {
			j++
		}
		tok := string(t[i:j])
		if c >= '0' && c <= '9' {
			prevDot := i > 0 && t[i-1] == '.'
			nextDot := j < n && t[j] == '.'
			if !prevDot && !nextDot {
				s := tok
				if !asm {
					s = strings.TrimRight(s, "uUlL")
				}
				if v, ok := allocNumval(s); ok {
					if r, ok := l.slotVals[v]; ok {
						out = append(out, allocHit{i, "slot", tok, r})
					} else if r, ok := l.slotVals[v>>8]; ok && v&0xFF == 0x15 {
						out = append(out, allocHit{i, "slot-call", tok, r})
					}
				}
			}
			i = j
			continue
		}
		if r, ok := l.names[tok]; ok {
			out = append(out, allocHit{i, "name", tok, r})
		} else if strings.HasPrefix(tok, "ptr_") {
			if r, ok := l.names[tok[4:]]; ok {
				out = append(out, allocHit{i, "name", tok, r})
			}
		}
		if len(l.members) > 0 && strings.Contains(tok, "Create") {
			for m, r := range l.members {
				if tok == m || strings.HasSuffix(tok, "_"+m) {
					out = append(out, allocHit{i, "member", tok, r})
					break
				}
			}
		}
		if l.ordcalls[tok] {
			k := j
			for k < n && (t[k] == ' ' || t[k] == '\t' || t[k] == '\n') {
				k++
			}
			if k < n && t[k] == '(' {
				a := k + 1
				for a < n && (t[a] == ' ' || t[a] == '\t') {
					a++
				}
				e := a
				for e < n && isWordB(t[e]) {
					e++
				}
				z := e
				for z < n && (t[z] == ' ' || t[z] == '\t') {
					z++
				}
				if e > a && z < n && t[z] == ')' {
					if v, ok := allocNumval(strings.TrimRight(string(t[a:e]), "uUlL")); ok {
						if r, ok := l.ordVals[v]; ok {
							out = append(out, allocHit{i, "ordinal", tok + "(" + string(t[a:e]) + ")", r})
						}
					}
				}
			}
		}
		i = j
	}
	sort.SliceStable(out, func(a, b int) bool { return out[a].Off < out[b].Off })
	return out
}

// ---- the enclosing function ----

var (
	allocCKeywords = map[string]bool{"if": true, "while": true, "for": true, "switch": true, "sizeof": true, "return": true, "__attribute__": true, "defined": true,
		"__asm__": true, "asm": true, "__typeof__": true, "typeof": true, "__alignof__": true, "_Alignof": true, "__extension__": true}
	allocCTypes = map[string]bool{"void": true, "int": true, "char": true, "float": true, "double": true, "long": true, "short": true,
		"unsigned": true, "signed": true, "struct": true, "const": true, "static": true, "inline": true}
)

func allocIsCType(s string) bool {
	if len(s) > 1 && (s[0] == 'u' || s[0] == 's') && strings.Trim(s[1:], "0123456789") == "" {
		return true
	}
	return allocCTypes[s]
}

// allocFuncName is the first `name(` of a function header that is not a keyword or a type.
func allocFuncName(p []byte) string {
	n := len(p)
	for i := 0; i < n; {
		if (p[i] >= 'a' && p[i] <= 'z' || p[i] >= 'A' && p[i] <= 'Z' || p[i] == '_') && (i == 0 || !isWordB(p[i-1])) {
			j := i + 1
			for j < n && isWordB(p[j]) {
				j++
			}
			k := j
			for k < n && (p[k] == ' ' || p[k] == '\t' || p[k] == '\n') {
				k++
			}
			if k < n && p[k] == '(' {
				if name := string(p[i:j]); !allocCKeywords[name] && !allocIsCType(name) {
					return name
				}
			}
			i = j
			continue
		}
		i++
	}
	return ""
}

// allocCFuncs maps each offset to the innermost enclosing C function ("<top>" at file scope). A position in a header
// before its '{' belongs to that function; in a prototype (ended by ';') to "<top>"; a preprocessor line at file
// scope to "<top>" (its text is not part of any header).
func allocCFuncs(t []byte, offs []int) map[int]string {
	res := map[int]string{}
	k := 0
	depth := 0
	name := "<top>"
	var pend []byte
	var pendPos []int
	directive := false
	bol := true
	for i := 0; i <= len(t); i++ {
		for k < len(offs) && offs[k] == i {
			switch {
			case depth > 0:
				res[i] = name
			case directive:
				res[i] = "<top>"
			default:
				pendPos = append(pendPos, i)
			}
			k++
		}
		if i == len(t) {
			break
		}
		ch := t[i]
		if bol && ch != ' ' && ch != '\t' && ch != '\n' {
			directive = ch == '#'
			bol = false
		}
		if ch == '\n' {
			bol = true
			directive = false
			if depth == 0 {
				pend = append(pend, ' ')
			}
			continue
		}
		if directive {
			continue
		}
		switch {
		case ch == '{':
			if depth == 0 {
				fn := allocFuncName(pend)
				if fn == "" {
					fn = "<top>"
				}
				for _, p := range pendPos {
					res[p] = fn
				}
				pendPos, pend, name = nil, nil, fn
			}
			depth++
		case ch == '}':
			if depth > 0 {
				depth--
			}
			if depth == 0 {
				name, pend, pendPos = "<top>", nil, nil
			}
		case depth == 0:
			if ch == ';' {
				for _, p := range pendPos {
					res[p] = "<top>"
				}
				pend, pendPos = nil, nil
			} else {
				pend = append(pend, ch)
			}
		}
	}
	for _, p := range pendPos {
		res[p] = "<top>"
	}
	return res
}

// allocLabels is the nearest preceding asm label for an offset ("<top>" before any): `^name:` at the start of a line.
func allocAsmFuncs(t []byte, offs []int) map[int]string {
	type lab struct {
		at   int
		name string
	}
	var labs []lab
	for i := 0; i < len(t); i++ {
		if (i == 0 || t[i-1] == '\n') && (t[i] >= 'a' && t[i] <= 'z' || t[i] >= 'A' && t[i] <= 'Z' || t[i] == '_') {
			j := i + 1
			for j < len(t) && isWordB(t[j]) {
				j++
			}
			k := j
			for k < len(t) && (t[k] == ' ' || t[k] == '\t') {
				k++
			}
			if k < len(t) && t[k] == ':' {
				labs = append(labs, lab{i, string(t[i:j])})
			}
		}
	}
	res := map[int]string{}
	for _, o := range offs {
		name := "<top>"
		for _, l := range labs {
			if l.at > o {
				break
			}
			name = l.name
		}
		res[o] = name
	}
	return res
}

// ---- views: text plus where each line came from ----

type allocOrigin struct {
	File string
	Line int
}

type allocView struct {
	Name    string
	Text    []byte
	Origins []allocOrigin // one per line of Text
	Asm     bool
	Unknown []allocOrigin // asm: active %if lines this resolver cannot decide (outside src/dev and src/playtest they are findings)
}

type allocSiteKey struct {
	File string
	Line int
	Kind string
	Tok  string
}

type allocSite struct {
	allocSiteKey
	Func string
	Row  allocRow
	Raw  bool // found in a file of src/dev or src/playtest read as written
}

// sites lists the allocator sites of a view, with the first origin that names each.
func (l *allocList) sites(v *allocView) []allocSite {
	t := allocStrip(string(v.Text), v.Asm)
	hs := l.hits(t, v.Asm)
	if len(hs) == 0 {
		return nil
	}
	offs := make([]int, len(hs))
	for i, h := range hs {
		offs[i] = h.Off
	}
	var fn map[int]string
	if v.Asm {
		fn = allocAsmFuncs(t, offs)
	} else {
		fn = allocCFuncs(t, offs)
	}
	// line of an offset: count newlines up to it (hits are sorted)
	var out []allocSite
	line, at := 0, 0
	for _, h := range hs {
		for ; at < h.Off; at++ {
			if t[at] == '\n' {
				line++
			}
		}
		if line >= len(v.Origins) {
			continue
		}
		o := v.Origins[line]
		out = append(out, allocSite{allocSiteKey: allocSiteKey{o.File, o.Line, h.Kind, h.Tok}, Func: fn[h.Off], Row: h.Row})
	}
	return out
}

// allocFlatten turns the output of `gcc -E` (line markers `# N "file" flags`) into one text of the lines that come
// from src/, each with its file and line. Markers are dropped.
func allocFlatten(name, cpp string) *allocView {
	v := &allocView{Name: name}
	var sb strings.Builder
	file, line := "", 0
	keep := false
	for _, l := range strings.Split(strings.ReplaceAll(cpp, "\r\n", "\n"), "\n") {
		if strings.HasPrefix(l, "# ") && len(l) > 2 && l[2] >= '0' && l[2] <= '9' {
			f := strings.Fields(l)
			if q := strings.Index(l, `"`); q > 0 && len(f) >= 3 {
				if e := strings.LastIndex(l, `"`); e > q {
					file = path.Clean(strings.ReplaceAll(l[q+1:e], `\`, "/"))
					line, _ = strconv.Atoi(f[1])
					keep = strings.HasPrefix(file, "src/")
				}
			}
			continue
		}
		if keep {
			sb.WriteString(l)
			sb.WriteByte('\n')
			v.Origins = append(v.Origins, allocOrigin{file, line})
		}
		line++
	}
	v.Text = []byte(sb.String())
	return v
}

// allocCutAsmComment cuts a nasm line at the first ';' outside quotes.
func allocCutAsmComment(s string) string {
	var q byte
	for i := 0; i < len(s); i++ {
		switch c := s[i]; {
		case q != 0:
			if c == q {
				q = 0
			}
		case c == '"' || c == '\'':
			q = c
		case c == ';':
			return s[:i]
		}
	}
	return s
}

// allocAsmView resolves the nasm source from entry the way the preprocessor does for the conditionals that matter here
// (see the header comment). defs are the %define names of the flavour.
func allocAsmView(ctx context.Context, t *fileTree, entry string, defs map[string]bool, name string) (*allocView, error) {
	v := &allocView{Name: name, Asm: true}
	var sb strings.Builder
	d := map[string]bool{}
	for k := range defs {
		d[k] = true
	}
	type cond struct{ parent, taken, active, unknown bool }
	var walk func(file string, depth int) error
	walk = func(file string, depth int) error {
		if depth > 16 {
			return fmt.Errorf("%s: %%include nested more than 16 deep", file)
		}
		body, err := t.Text(ctx, file)
		if err != nil {
			return err
		}
		var st []cond
		active := func() bool { return len(st) == 0 || st[len(st)-1].active }
		inMacro := false
		for i, raw := range strings.Split(body, "\n") {
			line := i + 1
			s := strings.TrimSpace(raw)
			s = strings.TrimSpace(allocCutAsmComment(s))
			if strings.HasPrefix(s, "%") {
				f := strings.Fields(s)
				dir := strings.ToLower(f[0])
				arg := ""
				if len(f) > 1 {
					arg = f[1]
				}
				switch dir {
				case "%ifdef", "%ifndef":
					p := active()
					in := d[arg]
					if dir == "%ifndef" {
						in = !in
					}
					st = append(st, cond{parent: p, taken: in, active: p && in})
				case "%elifdef", "%elifndef":
					if len(st) > 0 {
						c := &st[len(st)-1]
						in := d[arg]
						if dir == "%elifndef" {
							in = !in
						}
						c.active = c.parent && !c.taken && in || c.unknown && c.parent
						c.taken = c.taken || in
					}
				case "%else":
					if len(st) > 0 {
						c := &st[len(st)-1]
						c.active = c.parent && (!c.taken || c.unknown)
						c.taken = true
					}
				case "%endif":
					if len(st) > 0 {
						st = st[:len(st)-1]
					}
				case "%macro":
					inMacro = true
				case "%endmacro":
					inMacro = false
				case "%include":
					if active() && len(f) > 1 {
						inc := strings.Trim(strings.Join(f[1:], " "), `"'`)
						target := path.Join("src", inc)
						if !t.set[target] {
							target = path.Join(path.Dir(file), inc)
						}
						switch {
						case t.set[target]:
							if err := walk(target, depth+1); err != nil {
								return err
							}
						case !strings.HasPrefix(inc, "gen/"): // gen/ is the build's generated include dir
							return fmt.Errorf("%s:%d: %%include %q does not resolve to a file of src/: the dev asm view would silently miss it", file, line, inc)
						}
					}
				case "%define", "%xdefine", "%assign":
					if active() && !inMacro && arg != "" {
						if p := strings.IndexByte(arg, '('); p > 0 {
							arg = arg[:p]
						}
						d[arg] = true
					}
				case "%undef":
					if active() {
						delete(d, arg)
					}
				default:
					if strings.HasPrefix(dir, "%if") { // %if, %ifidn, %ifnum ...: not decided here, both branches count
						p := active()
						if p && !inMacro && !strings.HasPrefix(file, "src/dev/") && !strings.HasPrefix(file, "src/playtest/") {
							v.Unknown = append(v.Unknown, allocOrigin{file, line})
						}
						st = append(st, cond{parent: p, taken: false, active: p, unknown: true})
					} else if strings.HasPrefix(dir, "%elif") && len(st) > 0 {
						c := &st[len(st)-1]
						c.active = c.parent
					}
				}
				// a define line is kept when active: `%define KIMP_EXALLOCATEPOOL 0x1D66A0` is a site
				if active() && (dir == "%define" || dir == "%xdefine" || dir == "%assign") {
					sb.WriteString(raw)
					sb.WriteByte('\n')
					v.Origins = append(v.Origins, allocOrigin{file, line})
				}
				continue
			}
			if active() {
				sb.WriteString(raw)
				sb.WriteByte('\n')
				v.Origins = append(v.Origins, allocOrigin{file, line})
			}
		}
		return nil
	}
	if err := walk(entry, 0); err != nil {
		return nil, err
	}
	v.Text = []byte(sb.String())
	return v, nil
}

// ---- the check ----

type allocViewDef struct {
	Name    string
	Flavour string
	Defines []string
	ASM     map[string]bool
	Dev     bool
}

// allocViewDefs: every flavour of the recipe, plain and with the variants on (owner-test, dbg-stats, the rating
// build's first lever). A flavour is a dev flavour when it is not the first row of flavours.tsv (the release).
func allocViewDefs(r *Recipe) ([]allocViewDef, error) {
	getenv := func(k string) string {
		for _, v := range r.Variants {
			if v.Env == k && len(v.Values) > 0 {
				return v.Values[0]
			}
		}
		return ""
	}
	var out []allocViewDef
	for i, f := range r.Flavours {
		for _, on := range []bool{false, true} {
			// the release takes --dbg-stats (PFDBG is in release builds, so it is not dev-only) but never --owner-test (an #error there)
			fl, set, err := r.switches(infoArgs{flavour: f.Name, ownerTest: on && i > 0, dbgStats: on})
			if err != nil {
				return nil, err
			}
			d := allocViewDef{Name: f.Name, Flavour: f.Name, Defines: r.cDefines(fl, set, getenv), ASM: map[string]bool{}, Dev: i > 0}
			if on {
				d.Name += "+variants"
			}
			for _, l := range strings.Split(r.asmDefines(fl, set, getenv), "\n") {
				if g := strings.Fields(l); len(g) >= 2 && g[0] == "%define" {
					d.ASM[g[1]] = true
				}
			}
			out = append(out, d)
		}
	}
	return out, nil
}

// allocCompile runs `cc -E` over one source with the view's defines.
func allocCompile(ctx context.Context, root, cc string, flags []string, def allocViewDef, src string) (*allocView, error) {
	args := []string{"-E"}
	args = append(args, flags...)
	for _, d := range def.Defines {
		args = append(args, "-D"+d)
	}
	args = append(args, "-I", "src", src)
	so, se, err := runCmd(ctx, root, nil, cc, args...)
	if err != nil {
		if ctx.Err() != nil {
			return nil, ctx.Err()
		}
		return nil, fmt.Errorf("%s -E %s (%s): %v: %s", cc, src, def.Name, err, strings.TrimSpace(firstLines(string(se), 6)))
	}
	return allocFlatten(def.Name+" "+src, string(so)), nil
}

func firstLines(s string, n int) string {
	l := strings.Split(s, "\n")
	if len(l) > n {
		l = l[:n]
	}
	return strings.Join(l, " | ")
}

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
	type job struct {
		def allocViewDef
		src string // "" = the asm entry
	}
	var jobs []job
	for _, d := range defs {
		for _, s := range r.Sources {
			if t.set[s.Path] {
				jobs = append(jobs, job{d, s.Path})
			}
		}
		if t.set["src/halo720.asm"] {
			jobs = append(jobs, job{d, ""})
		}
	}
	type res struct {
		def   allocViewDef
		sites []allocSite
		unk   []allocOrigin
		err   error
	}
	results := make([]res, len(jobs))
	// the asm views are in-process and cheap: a broken include stops the run before any compiler starts
	for i, j := range jobs {
		if j.src != "" {
			continue
		}
		v, err := allocAsmView(ctx, t, "src/halo720.asm", j.def.ASM, j.def.Name+" asm")
		if err != nil {
			return nil, err
		}
		results[i] = res{def: j.def, sites: l.sites(v), unk: v.Unknown}
	}
	var wg sync.WaitGroup
	sem := make(chan struct{}, 8)
	for i, j := range jobs {
		if j.src == "" {
			continue
		}
		wg.Add(1)
		go func(i int, j job) {
			defer wg.Done()
			sem <- struct{}{}
			defer func() { <-sem }()
			v, err := allocCompile(ctx, root, cc, flags, j.def, j.src)
			if err != nil {
				results[i] = res{err: err}
				return
			}
			results[i] = res{def: j.def, sites: l.sites(v), unk: v.Unknown}
		}(i, j)
	}
	wg.Wait()
	release := map[allocSiteKey]bool{}
	dev := map[allocSiteKey]allocSite{}
	unknown := map[allocOrigin]bool{}
	for _, rs := range results {
		if rs.err != nil {
			return nil, rs.err
		}
		for _, u := range rs.unk {
			unknown[u] = true
		}
		for _, s := range rs.sites {
			if rs.def.Dev {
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
	var keys []allocSiteKey
	for k := range all {
		keys = append(keys, k)
	}
	sort.Slice(keys, func(a, b int) bool {
		if keys[a].File != keys[b].File {
			return keys[a].File < keys[b].File
		}
		if keys[a].Line != keys[b].Line {
			return keys[a].Line < keys[b].Line
		}
		return keys[a].Tok < keys[b].Tok
	})
	var out []Finding
	var unk []allocOrigin
	for u := range unknown {
		unk = append(unk, u)
	}
	sort.Slice(unk, func(a, b int) bool {
		if unk[a].File != unk[b].File {
			return unk[a].File < unk[b].File
		}
		return unk[a].Line < unk[b].Line
	})
	for _, u := range unk {
		out = append(out, Finding{File: u.File, Line: u.Line, Rule: "alloc-dev",
			Msg: "an %if the check cannot decide outside src/dev and src/playtest: a dev-only allocation under it would be missed",
			Fix: "use %ifdef / %ifndef / %else on a flavour define here, or move the condition into a %define"})
	}
	regionHeld := 0
	for _, k := range keys {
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
