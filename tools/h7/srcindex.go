package main

import (
	"context"
	"encoding/json"
	"fmt"
	"regexp"
	"sort"
	"strings"
	"sync"
	"unicode/utf8"
)

// The source index of the code map: files, C functions, asm labels, named storage, call edges and lexical
// reads / writes. Ported from git:archive/gate-pre-h7:gate/crates/codemap/src/index.rs (#753, slice S8 of #734) for `h7 map` and the lever
// and reuse checks. Text positions are byte offsets; a blanked character keeps its bytes (one space per byte), so a
// text and its masked copies stay aligned. Names carry the sx prefix so no other slice's helpers collide.
//
// Not ported (nobody in h7 reads them): the flavour conditions, resources, design sections, frame phases, hooks and
// Python definitions. The reads, writes and calls are lexical candidates, exactly as the Rust index computed them.

var sxKW = map[string]bool{"if": true, "for": true, "while": true, "switch": true, "return": true, "sizeof": true, "do": true,
	"else": true, "case": true, "_Static_assert": true, "__attribute__": true}

// sxSym is a C function (kind "func") or an asm label (kind "label").
type sxSym struct {
	Name, Kind, File string
	Line, End        int
	Signature, Body  string
	Exported         bool
	Summary          string
	Visible          int
	Calls            []string // keys of the called symbols
	Reads, Writes    []string // names of the globals touched
}

func (s *sxSym) key() string { return fmt.Sprintf("%s:%d:%s", s.File, s.Line, s.Name) }

// sxGlob is a named storage cell: a C global or array, or an asm data label.
type sxGlob struct {
	Name, File string
	Line       int
	Typ        string
	Dims       []string
	IsStatic   bool
	Size       string
	Local      bool // a function-local static
	Kind       string
	Scalar     int // 0 unknown (C), 1 true, 2 false (asm data)
	Summary    string
	Visible    int
}

func (g *sxGlob) key() string { return fmt.Sprintf("%s:%d:%s", g.File, g.Line, g.Name) }

type sxIndex struct {
	Files       map[string]string
	FileNames   []string // sorted
	Syms        []*sxSym
	Globals     []*sxGlob
	ByName      map[string][]int
	ByKey       map[string]int
	GlobalNames map[string][]int
	Visible     []map[string]bool
	Calls       [][2]string // (caller key, callee key), sorted
}

// ---- text helpers (Python semantics where the Rust index used them) ----

func sxBlank(s string) string {
	b := []byte(s)
	for i, c := range b {
		if c != '\n' {
			b[i] = ' '
		}
	}
	return string(b)
}

var (
	sxCMaskRe   = regexp.MustCompile(`(?s)/\*.*?\*/|//[^\n]*|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'`)
	sxAttrRe    = regexp.MustCompile(`\b__attribute__\s*\(`)
	sxDirRe     = regexp.MustCompile(`^\s*#(if|ifdef|ifndef|elif|else|endif)\b`)
	sxHashRe    = regexp.MustCompile(`^[ \t]*#`)
	sxFuncRe    = regexp.MustCompile(`(?m)(?:^|[;}])[ \t\n]*(?P<type>[A-Za-z_][\w \t*]*?)[ \t*]+(?P<name>[A-Za-z_]\w*)\s*\((?P<args>[^;{}]*?)\)\s*\{`)
	sxStaticRe  = regexp.MustCompile(`\bstatic\s+`)
	sxBraceRe   = regexp.MustCompile(`(?s)\{.*\}`)
	sxTagOnlyRe = regexp.MustCompile(`^(?:struct|enum|union)\s+\w+$`)
	sxDeclRe    = regexp.MustCompile(`(?s)^(?P<type>(?:(?:static|const|volatile|unsigned|signed|long|short)\s+)*(?:struct\s+\w+|enum\s+\w+|\w+))\s+(?P<rest>.+)`)
	sxLhsRe     = regexp.MustCompile(`^(?P<ptr>(?:[\s*]|const\s+)*)(?P<name>[A-Za-z_]\w*)\s*(?P<dims>(?:\[[^\]]*\]\s*)*)$`)
	sxDimRe     = regexp.MustCompile(`\[([^\]]*)\]`)
	sxLabelRe   = regexp.MustCompile(`^\s*([A-Za-z_][\w.]*)\s*:\s*(.*)`)
	sxBareRe    = regexp.MustCompile(`(?i)^(\w+)\s+((?:times\s+.+?\s+)?(?:d[bwdq]|res[bwdq])\s+.+)`)
	sxThunkRe   = regexp.MustCompile(`^GM_THUNK\s+(\w+),\s*(GM_\w+)`)
	sxDataRe    = regexp.MustCompile(`(?i)^(?:(?:times)\s+(.+?)\s+)?(d[bwdq]|res[bwdq])\s+(.+)`)
	sxIncRe     = regexp.MustCompile(`^\s*[#%]include\s+"([^"\n]+)"`)
	sxStMacroRe = regexp.MustCompile(`(?m)^\s*#define\s+(\w+)\s+[^\n]*\bstatic\b`)
	sxMacroUp   = regexp.MustCompile(`\b[A-Z][A-Z_]+\b`)
	sxWordRe    = regexp.MustCompile(`[A-Za-z_]\w*`)
	sxCallRe    = regexp.MustCompile(`\b([A-Za-z_]\w*)\s*\(`)
	sxOccRe     = regexp.MustCompile(`\[(OCC_\w+)`)
	sxAsmCallRe = regexp.MustCompile(`\b(?:call|jmp|j[a-z]{1,3})\s+(?:dword\s+)?\[?(\w+)|FR_KCALL\s+\w+,\s*([^,\n]+),\s*(\w+)`)
	sxAllocRe   = regexp.MustCompile(`(?i)^(?:MmAllocate\w*|ExAllocate\w*|\w*alloc\w*|\w*Create(?:Tex(?:ture)?|RenderTarget|DepthStencilSurface|ImageSurface)\w*)$`)
	sxTailRe    = regexp.MustCompile(`^(?:\s*\[[^\]]*\]|\s*(?:->|\.)\s*\w+)*`)
)

func sxMaskC(text string) string {
	return sxCMaskRe.ReplaceAllStringFunc(text, sxBlank)
}

func sxLastIdx(s string) int {
	if s == "" {
		return 0
	}
	_, w := utf8.DecodeLastRuneInString(s)
	return len(s) - w
}

func sxCloseAt(text string, start int, left, right byte) int {
	depth := 0
	for i := start; i < len(text); i++ {
		switch text[i] {
		case left:
			depth++
		case right:
			depth--
			if depth == 0 {
				return i
			}
		}
	}
	return sxLastIdx(text)
}

func sxAfterChar(text string, i int) int {
	if i >= len(text) {
		return i
	}
	_, w := utf8.DecodeRuneInString(text[i:])
	return i + w
}

// sxSplitArgs is the top-level comma split, each part stripped.
func sxSplitArgs(text string) []string {
	var out []string
	start, depth := 0, 0
	for i := 0; i < len(text); i++ {
		switch text[i] {
		case '(', '[', '{':
			depth++
		case ')', ']', '}':
			depth--
		case ',':
			if depth == 0 {
				out = append(out, pyStrip(text[start:i]))
				start = i + 1
			}
		}
	}
	return append(out, pyStrip(text[start:]))
}

func sxHead(s string, n int) string {
	i := 0
	for k := range s {
		if i == n {
			return s[:k]
		}
		i++
	}
	return s
}

// sxSplitKeep is Python's splitlines(keepends=True).
func sxSplitKeep(s string) []string {
	var out []string
	start := 0
	for i := 0; i < len(s); {
		r, w := utf8.DecodeRuneInString(s[i:])
		switch r {
		case '\n', '\r', '\v', '\f', 0x1c, 0x1d, 0x1e, 0x85, 0x2028, 0x2029:
			end := i + w
			if r == '\r' && end < len(s) && s[end] == '\n' {
				end++
			}
			out = append(out, s[start:end])
			start = end
			i = end
		default:
			i += w
		}
	}
	if start < len(s) {
		out = append(out, s[start:])
	}
	return out
}

func sxSummary(lines []string, line int) string {
	i := line - 2
	stop := max(line-5, -1)
	for i > stop {
		if i < 0 || i >= len(lines) {
			break
		}
		s := pyStrip(lines[i])
		if strings.HasPrefix(s, "/*") || strings.HasPrefix(s, "//") || strings.HasPrefix(s, ";") || strings.HasPrefix(s, "*") {
			s = strings.Trim(s, " ;/*-")
			if utf8.RuneCountInString(s) > 3 {
				return sxHead(s, 160)
			}
		} else if s != "" {
			break
		}
		i--
	}
	return ""
}

func sxLineStarts(text string) []int {
	v := []int{0}
	for i := 0; i < len(text); i++ {
		if text[i] == '\n' {
			v = append(v, i+1)
		}
	}
	return v
}

// sxLineAt is the 1-based line of byte offset p.
func sxLineAt(starts []int, p int) int {
	return sort.Search(len(starts), func(i int) bool { return starts[i] > p })
}

func sxSquash(s string) string { return strings.Join(strings.FieldsFunc(s, pySpace), " ") }

// ---- the C scan ----

type sxCScan struct {
	rel, clean string
	starts     []int
	lines      []string
	globals    []*sxGlob
}

func (c *sxCScan) declaration(decl string, off, end int, local bool) {
	if decl == "" || strings.HasPrefix(decl, "typedef") || strings.HasPrefix(decl, "extern") || strings.HasPrefix(decl, "_Static_assert") {
		return
	}
	decl = pyStrip(sxBraceRe.ReplaceAllString(decl, ""))
	if decl == "" || sxTagOnlyRe.MatchString(decl) {
		return
	}
	parts := sxSplitArgs(decl)
	m := sxDeclRe.FindStringSubmatch(parts[0])
	if m == nil {
		return
	}
	typ, rest := m[sxDeclRe.SubexpIndex("type")], m[sxDeclRe.SubexpIndex("rest")]
	parts[0] = rest
	for _, part := range parts {
		lhs := part
		if i := strings.IndexByte(part, '='); i >= 0 {
			lhs = part[:i]
		}
		lhs = pyStrip(lhs)
		lm := sxLhsRe.FindStringSubmatch(lhs)
		if lm == nil {
			continue
		}
		name := lm[sxLhsRe.SubexpIndex("name")]
		ptr := lm[sxLhsRe.SubexpIndex("ptr")]
		dimsText := lm[sxLhsRe.SubexpIndex("dims")]
		pos := off
		if e := max(end, off); e <= len(c.clean) && off <= len(c.clean) {
			if p := strings.Index(c.clean[off:e], name); p >= 0 {
				pos = p + off
			}
		}
		line := sxLineAt(c.starts, pos)
		var dims []string
		for _, d := range sxDimRe.FindAllStringSubmatch(dimsText, -1) {
			dims = append(dims, d[1])
		}
		var sz []string
		for _, d := range dims {
			sz = append(sz, "("+d+")")
		}
		size := strings.Join(sz, " * ")
		if len(dims) > 0 {
			size += " * sizeof(" + strings.ReplaceAll(typ, "static ", "") + pyStrip(ptr) + ")"
		}
		for _, d := range dims {
			if d == "" {
				size = "sizeof(" + name + ") (inferred array bounds)"
				break
			}
		}
		kind := "global"
		if len(dims) > 0 {
			kind = "array"
		}
		static := false
		for _, w := range strings.FieldsFunc(typ, pySpace) {
			if w == "static" {
				static = true
			}
		}
		c.globals = append(c.globals, &sxGlob{Name: name, File: c.rel, Line: line, Typ: typ, Dims: dims, Kind: kind, IsStatic: static,
			Size: size, Local: local, Summary: sxSummary(c.lines, line)})
	}
}

func sxBlankRange(s []byte, a, b int) {
	for i := a; i < b; i++ {
		if s[i] != '\n' {
			s[i] = ' '
		}
	}
}

func sxCScanFile(rel, text string) ([]*sxSym, []*sxGlob) {
	cleanB := []byte(sxMaskC(text))
	clean := string(cleanB)
	attrs := sxAttrRe.FindAllStringIndex(clean, -1)
	for i := len(attrs) - 1; i >= 0; i-- {
		st := attrs[i][0]
		p := strings.IndexByte(clean[st:], '(')
		if p < 0 {
			continue
		}
		opening := p + st
		end := sxAfterChar(clean, sxCloseAt(clean, opening, '(', ')'))
		sxBlankRange(cleanB, st, end)
		clean = string(cleanB)
	}
	cleanLines := sxSplitKeep(clean)
	syntaxLines := make([]string, 0, len(cleanLines))
	continuation := false
	for _, line := range cleanLines {
		directive := continuation || sxHashRe.MatchString(line)
		if directive {
			syntaxLines = append(syntaxLines, strings.Repeat(" ", len(line)))
		} else {
			syntaxLines = append(syntaxLines, line)
		}
		continuation = directive && strings.HasSuffix(strings.TrimRightFunc(line, pySpace), "\\")
	}
	syntax := strings.Join(syntaxLines, "")
	lines := pySplitLines(text)
	starts := sxLineStarts(text)
	depth := 0
	depths := make([]int32, 0, len(syntax))
	type branch struct {
		base    int
		endings []int
	}
	var branches []branch
	for li, original := range cleanLines {
		if d := sxDirRe.FindStringSubmatch(original); d != nil {
			switch d[1] {
			case "if", "ifdef", "ifndef":
				branches = append(branches, branch{base: depth})
			case "else", "elif":
				if len(branches) > 0 {
					top := &branches[len(branches)-1]
					top.endings = append(top.endings, depth)
					depth = top.base
				}
			case "endif":
				if len(branches) > 0 {
					top := branches[len(branches)-1]
					branches = branches[:len(branches)-1]
					m := depth
					for _, e := range top.endings {
						m = max(m, e)
					}
					depth = m
				}
			}
		}
		line := syntaxLines[li]
		for i := 0; i < len(line); i++ {
			depths = append(depths, int32(depth))
			switch line[i] {
			case '{':
				depth++
			case '}':
				depth--
			}
		}
	}
	var funcs []*sxSym
	type span struct{ a, b int }
	var spans []span
	ti, ni := sxFuncRe.SubexpIndex("type"), sxFuncRe.SubexpIndex("name")
	for _, m := range sxFuncRe.FindAllStringSubmatchIndex(syntax, -1) {
		a := m[2*ti]
		b := m[1] - 1
		name := syntax[m[2*ni]:m[2*ni+1]]
		if depths[a] != 0 || sxKW[name] {
			continue
		}
		end := -1
		for i := b + 1; i < len(syntax); i++ {
			if syntax[i] == '}' && depths[i] == 1 {
				end = i
				break
			}
		}
		if end < 0 {
			end = sxLastIdx(syntax)
		}
		line := sxLineAt(starts, a)
		e1 := sxAfterChar(syntax, end)
		exported := true
		for _, w := range strings.FieldsFunc(syntax[m[2*ti]:m[2*ti+1]], pySpace) {
			if w == "static" {
				exported = false
			}
		}
		funcs = append(funcs, &sxSym{Name: name, Kind: "func", File: rel, Line: line, End: sxLineAt(starts, end),
			Signature: sxSquash(text[a:b]), Body: clean[b:e1], Exported: exported, Summary: sxSummary(lines, line)})
		spans = append(spans, span{a, e1})
	}
	scan := &sxCScan{rel: rel, clean: clean, starts: starts, lines: lines}
	outside := []byte(syntax)
	for _, sp := range spans {
		sxBlankRange(outside, sp.a, sp.b)
		seg := syntax[sp.a:sp.b]
		for _, m := range sxStaticRe.FindAllStringIndex(seg, -1) {
			off := sp.a + m[0]
			if p := strings.IndexByte(syntax[off:sp.b], ';'); p >= 0 {
				e := p + off
				scan.declaration(syntax[off:e], off, e, true)
			}
		}
	}
	start, d := 0, 0
	for i := 0; i < len(outside); i++ {
		c := outside[i]
		switch c {
		case '{':
			d++
		case '}':
			d--
		}
		if c != ';' || d != 0 {
			continue
		}
		seg := string(outside[start:i])
		decl := pyStrip(seg)
		off := start + len(seg) - len(strings.TrimLeftFunc(seg, pySpace))
		start = i + 1
		scan.declaration(decl, off, i, false)
	}
	return funcs, scan.globals
}

// ---- the asm scan ----

func sxAsmScanFile(rel, text string) ([]*sxSym, []*sxGlob) {
	lines := pySplitLines(text)
	type lab struct {
		name  string
		line  int
		thunk bool
	}
	var labels []lab
	var globals []*sxGlob
	var pending *struct {
		name string
		line int
	}
	current := -1
	name := ""
	for i, raw := range lines {
		code := raw
		if p := strings.IndexByte(code, ';'); p >= 0 {
			code = code[:p]
		}
		code = pyStrip(code)
		m := sxLabelRe.FindStringSubmatch(code)
		if m == nil {
			m = sxBareRe.FindStringSubmatch(code)
		}
		var rest string
		switch {
		case m != nil:
			name = m[1]
			rest = m[2]
			pending = &struct {
				name string
				line int
			}{name, i + 1}
			current = -1
			labels = append(labels, lab{name, i + 1, false})
		case sxThunkRe.MatchString(code):
			t := sxThunkRe.FindStringSubmatch(code)
			labels = append(labels, lab{t[1], i + 1, true})
			pending = nil
			current = -1
			continue
		case pending != nil && code != "" && !strings.HasPrefix(code, "ALIGN") && !strings.HasPrefix(code, "%"):
			name = pending.name
			rest = code
		case current >= 0 && sxDataRe.MatchString(code):
			rest = code
		default:
			continue
		}
		if d := sxDataRe.FindStringSubmatch(rest); d != nil {
			count, hasCount := d[1], d[1] != ""
			directive, value := d[2], d[3]
			lower := strings.ToLower(directive)
			unit := 8
			switch lower[len(lower)-1] {
			case 'b':
				unit = 1
			case 'w':
				unit = 2
			case 'd':
				unit = 4
			}
			var n string
			if strings.HasPrefix(lower, "res") {
				n = value
			} else {
				n = fmt.Sprint(len(sxSplitArgs(value)))
			}
			if lower == "db" && strings.ContainsAny(value, `"'`) {
				n = "bytes(" + value + ")"
			}
			c := "1"
			if hasCount {
				c = count
			}
			size := fmt.Sprintf("(%s) * (%s) * %d bytes", c, n, unit)
			if current >= 0 {
				g := globals[current]
				g.Size += " + " + size
				g.Scalar = 2
			} else {
				ln := i + 1
				if pending != nil {
					ln = pending.line
				}
				dim := n
				if hasCount {
					dim = count
				}
				sc := 2
				if !hasCount && n == "1" {
					sc = 1
				}
				globals = append(globals, &sxGlob{Name: name, File: rel, Line: ln, Typ: directive, Dims: []string{dim}, Size: size,
					Kind: "asm data", Scalar: sc, Summary: sxSummary(lines, ln)})
				current = len(globals) - 1
			}
			pending = nil
		} else if pyStrip(rest) != "" {
			pending = nil
			current = -1
		}
	}
	dataNames := map[string]bool{}
	for _, g := range globals {
		dataNames[g.Name] = true
	}
	var funcs []*sxSym
	for j, l := range labels {
		if dataNames[l.name] {
			continue
		}
		end := len(lines)
		if j+1 < len(labels) {
			end = labels[j+1].line - 1
		}
		if l.thunk {
			end = l.line
		}
		lo, hi := l.line-1, max(end, l.line-1)
		var body []string
		if lo <= len(lines) {
			hi = min(hi, len(lines))
			for _, s := range lines[lo:hi] {
				if p := strings.IndexByte(s, ';'); p >= 0 {
					s = s[:p]
				}
				body = append(body, s)
			}
		}
		funcs = append(funcs, &sxSym{Name: l.name, Kind: "label", File: rel, Line: l.line, End: end, Signature: l.name + ":",
			Body: strings.Join(body, "\n"), Exported: true, Summary: sxSummary(lines, l.line)})
	}
	return funcs, globals
}

// ---- paths ----

func sxNormPath(p string) string {
	abs := strings.HasPrefix(p, "/")
	var parts []string
	for _, c := range strings.Split(p, "/") {
		switch c {
		case "", ".":
		case "..":
			if len(parts) > 0 && parts[len(parts)-1] != ".." {
				parts = parts[:len(parts)-1]
			} else if !abs {
				parts = append(parts, "..")
			}
		default:
			parts = append(parts, c)
		}
	}
	s := strings.Join(parts, "/")
	switch {
	case abs:
		return "/" + s
	case s == "":
		return "."
	}
	return s
}

func sxParent(rel string) string {
	if i := strings.LastIndexByte(rel, '/'); i >= 0 {
		return rel[:i]
	}
	return ""
}

func sxJoin(parent, name string) string {
	if strings.HasPrefix(name, "/") || parent == "" {
		return name
	}
	return parent + "/" + name
}

// ---- building ----

// sxBuild indexes the files (path to text, newline-normalised); only src/ paths outside a gen directory count.
func sxBuild(files map[string]string) *sxIndex {
	ix := &sxIndex{Files: map[string]string{}, ByName: map[string][]int{}, ByKey: map[string]int{}, GlobalNames: map[string][]int{}}
	for p, t := range files {
		if strings.HasPrefix(p, "src/") && !hasComponent(p, "gen") {
			ix.Files[p] = t
			ix.FileNames = append(ix.FileNames, p)
		}
	}
	sort.Strings(ix.FileNames)
	for _, rel := range ix.FileNames {
		text := ix.Files[rel]
		fname := rel[strings.LastIndexByte(rel, '/')+1:]
		ext := ""
		if i := strings.LastIndexByte(strings.TrimLeft(fname, "."), '.'); i >= 0 {
			ext = strings.TrimLeft(fname, ".")[i+1:]
		}
		var f []*sxSym
		var g []*sxGlob
		switch ext {
		case "c", "h":
			f, g = sxCScanFile(rel, text)
		case "asm":
			f, g = sxAsmScanFile(rel, text)
		}
		ix.Syms = append(ix.Syms, f...)
		ix.Globals = append(ix.Globals, g...)
	}
	ix.link()
	return ix
}

func (ix *sxIndex) link() {
	includes := map[string]map[string]bool{}
	add := func(a, b string) {
		if includes[a] == nil {
			includes[a] = map[string]bool{}
		}
		includes[a][b] = true
	}
	for _, rel := range ix.FileNames {
		for _, line := range pySplitLines(ix.Files[rel]) {
			m := sxIncRe.FindStringSubmatch(line)
			if m == nil {
				continue
			}
			target := sxNormPath(sxJoin(sxParent(rel), m[1]))
			if _, ok := ix.Files[target]; ok {
				add(rel, target)
				add(target, rel)
			}
		}
	}
	staticMacros := map[string]bool{}
	for _, rel := range ix.FileNames {
		for _, c := range sxStMacroRe.FindAllStringSubmatch(ix.Files[rel], -1) {
			staticMacros[c[1]] = true
		}
	}
	closureID := map[string]int{}
	closure := func(file string) int {
		if id, ok := closureID[file]; ok {
			return id
		}
		seen := map[string]bool{}
		todo := []string{file}
		for len(todo) > 0 {
			rel := todo[len(todo)-1]
			todo = todo[:len(todo)-1]
			if seen[rel] {
				continue
			}
			seen[rel] = true
			for n := range includes[rel] {
				if !seen[n] {
					todo = append(todo, n)
				}
			}
		}
		ix.Visible = append(ix.Visible, seen)
		closureID[file] = len(ix.Visible) - 1
		return len(ix.Visible) - 1
	}
	for _, s := range ix.Syms {
		s.Visible = closure(s.File)
		if s.Signature != "" {
			head := s.Signature
			if i := strings.IndexByte(head, '('); i >= 0 {
				head = head[:i]
			}
			for _, m := range sxMacroUp.FindAllString(head, -1) {
				if staticMacros[m] {
					s.Exported = false
				}
			}
		}
	}
	for _, g := range ix.Globals {
		g.Visible = closure(g.File)
	}
	for i, s := range ix.Syms {
		ix.ByName[s.Name] = append(ix.ByName[s.Name], i)
		ix.ByKey[s.key()] = i
	}
	for i, g := range ix.Globals {
		ix.GlobalNames[g.Name] = append(ix.GlobalNames[g.Name], i)
	}
	globalSet := ix.GlobalNames
	calls := map[[2]string]bool{}
	for si, s := range ix.Syms {
		asm := s.Kind == "label"
		names := map[string]bool{}
		if asm {
			for _, c := range sxAsmCalls(s.Body) {
				names[c.name] = true
			}
		} else {
			for _, c := range sxCallRe.FindAllStringSubmatch(s.Body, -1) {
				names[c[1]] = true
			}
		}
		sorted := make([]string, 0, len(names))
		for n := range names {
			sorted = append(sorted, n)
		}
		sort.Strings(sorted)
		for _, name := range sorted {
			if sxKW[name] {
				continue
			}
			for _, ti := range ix.resolveSym(name, s.File) {
				if ti != si {
					calls[[2]string{s.key(), ix.Syms[ti].key()}] = true
					s.Calls = append(s.Calls, ix.Syms[ti].key())
				}
			}
		}
		candSet := map[string]bool{}
		for _, w := range sxWordRe.FindAllString(s.Body, -1) {
			if _, ok := globalSet[w]; ok {
				candSet[w] = true
			}
		}
		cands := make([]string, 0, len(candSet))
		for w := range candSet {
			cands = append(cands, w)
		}
		sort.Strings(cands)
		for _, name := range cands {
			read, write := sxAccesses(s.Body, name, asm)
			address := asm && !read && !write
			if address {
				continue
			}
			for _, gi := range ix.resolveGlob(name, s.File) {
				g := ix.Globals[gi]
				if g.Local && !(g.File == s.File && s.Line <= g.Line && g.Line <= s.End) {
					continue
				}
				if read {
					s.Reads = append(s.Reads, g.Name)
				}
				if write {
					s.Writes = append(s.Writes, g.Name)
				}
			}
		}
		if asm {
			occ := map[string]bool{}
			for _, c := range sxOccRe.FindAllStringSubmatch(s.Body, -1) {
				occ[c[1]] = true
			}
			var names []string
			for n := range occ {
				names = append(names, n)
			}
			sort.Strings(names)
			for _, name := range names {
				read, write := sxAccesses(s.Body, name, true)
				for range ix.resolveGlob(name, s.File) {
					if read {
						s.Reads = append(s.Reads, name[4:])
					}
					if write {
						s.Writes = append(s.Writes, name[4:])
					}
				}
			}
		}
	}
	for c := range calls {
		ix.Calls = append(ix.Calls, c)
	}
	sort.Slice(ix.Calls, func(i, j int) bool {
		if ix.Calls[i][0] != ix.Calls[j][0] {
			return ix.Calls[i][0] < ix.Calls[j][0]
		}
		return ix.Calls[i][1] < ix.Calls[j][1]
	})
}

func (ix *sxIndex) resolveIn(name, file string, cands map[string][]int, info func(i int) (string, int, bool)) []int {
	c := cands[name]
	occ := strings.HasPrefix(name, "OCC_")
	if len(c) == 0 && occ {
		c = cands[name[4:]]
	}
	var local []int
	for _, i := range c {
		if f, _, _ := info(i); f == file {
			local = append(local, i)
		}
	}
	if len(local) > 0 {
		return local
	}
	var out []int
	for _, i := range c {
		_, vis, static := info(i)
		if occ || file == "" || (vis < len(ix.Visible) && ix.Visible[vis][file]) || !static {
			out = append(out, i)
		}
	}
	return out
}

func (ix *sxIndex) resolveSym(name, file string) []int {
	return ix.resolveIn(name, file, ix.ByName, func(i int) (string, int, bool) {
		s := ix.Syms[i]
		return s.File, s.Visible, !s.Exported
	})
}

func (ix *sxIndex) resolveGlob(name, file string) []int {
	return ix.resolveIn(name, file, ix.GlobalNames, func(i int) (string, int, bool) {
		g := ix.Globals[i]
		return g.File, g.Visible, g.IsStatic
	})
}

type sxAsmCall struct {
	name       string
	start, end int
}

// sxAsmCalls lists the callee names of an asm body.
func sxAsmCalls(body string) []sxAsmCall {
	var out []sxAsmCall
	for _, m := range sxAsmCallRe.FindAllStringSubmatchIndex(body, -1) {
		var name string
		if m[2] >= 0 {
			name = body[m[2]:m[3]]
		} else {
			orig := pyStrip(body[m[4]:m[5]])
			if sxAllocRe.MatchString(orig) {
				name = orig
			} else {
				name = body[m[6]:m[7]]
			}
		}
		out = append(out, sxAsmCall{name, m[0], m[1]})
	}
	return out
}

// ---- lexical accesses ----

func sxBoundary(s string, i int) bool {
	before, after := false, false
	if i > 0 {
		r, _ := utf8.DecodeLastRuneInString(s[:i])
		before = pyWord(r)
	}
	if i < len(s) {
		r, _ := utf8.DecodeRuneInString(s[i:])
		after = pyWord(r)
	}
	return before != after
}

// sxFindWords is the byte offsets of \bNAME\b (NAME literal) in s.
func sxFindWords(s, name string) []int {
	var out []int
	if name == "" {
		return out
	}
	from := 0
	for from <= len(s) {
		p := strings.Index(s[from:], name)
		if p < 0 {
			break
		}
		at := from + p
		if sxBoundary(s, at) && sxBoundary(s, at+len(name)) {
			out = append(out, at)
			from = at + len(name)
		} else {
			_, w := utf8.DecodeRuneInString(s[at:])
			from = at + max(w, 1)
		}
	}
	return out
}

var sxAsmDest = map[string]bool{"mov": true, "movzx": true, "movsx": true, "add": true, "sub": true, "and": true, "or": true, "xor": true,
	"inc": true, "dec": true, "not": true, "neg": true, "xchg": true, "xadd": true, "pop": true, "setz": true, "setnz": true}

func sxAccesses(body, name string, asm bool) (read, write bool) {
	if asm {
		for _, line := range pySplitLines(body) {
			if !strings.Contains(line, name) {
				continue
			}
			t := pyStrip(line)
			sp := strings.IndexFunc(t, pySpace)
			if sp < 0 {
				continue
			}
			op := t[:sp]
			args := strings.TrimLeftFunc(t[sp:], pySpace)
			if op == "lea" {
				continue
			}
			for j, operand := range sxSplitArgs(args) {
				if !sxOperandHas(operand, name) {
					continue
				}
				dest := j == 0 && sxAsmDest[op]
				write = write || dest
				read = read || !dest || !(op == "mov" || op == "pop" || op == "setz" || op == "setnz")
			}
		}
		return
	}
	for _, st := range sxFindWords(body, name) {
		en := st + len(name)
		b0 := st
		for k := 0; k < 3 && b0 > 0; k++ {
			_, w := utf8.DecodeLastRuneInString(body[:b0])
			b0 -= w
		}
		before := strings.TrimRightFunc(body[b0:st], pySpace)
		after := body[en:]
		tail := after
		if loc := sxTailRe.FindStringIndex(after); loc != nil {
			tail = after[loc[1]:]
		}
		assign := sxAssignOp(tail)
		change := strings.HasSuffix(before, "++") || strings.HasSuffix(before, "--")
		addr := strings.HasSuffix(before, "&")
		callArg := strings.HasSuffix(before, "(") || strings.HasSuffix(before, ",")
		write = write || assign != "" || change || addr || callArg
		read = read || assign != "=" || change || addr
	}
	return
}

// sxAssignOp is `re.match(r'\s*(\+\+|--|(?:<<|>>|[+*/%&|^\-])?=(?!=))', tail)[1]`, "" for no match. Note "" is also
// what a missing match means for the callers (assign is None).
func sxAssignOp(tail string) string {
	t := strings.TrimLeftFunc(tail, pySpace)
	if strings.HasPrefix(t, "++") || strings.HasPrefix(t, "--") {
		return t[:2]
	}
	n := 0
	if strings.HasPrefix(t, "<<") || strings.HasPrefix(t, ">>") {
		n = 2
	} else if t != "" && strings.IndexByte("+*/%&|^-", t[0]) >= 0 {
		n = 1
	}
	if strings.HasPrefix(t[n:], "=") {
		if strings.HasPrefix(t[n+1:], "=") {
			return ""
		}
		return t[:n+1]
	}
	return ""
}

func sxOperandHas(operand, name string) bool {
	for _, st := range sxFindWords(operand, name) {
		pre := operand[:st]
		o, c := strings.LastIndexByte(pre, '['), strings.LastIndexByte(pre, ']')
		opened := o >= 0 && (c < 0 || o > c)
		if opened && strings.Contains(operand[st+len(name):], "]") {
			return true
		}
	}
	return false
}

// ---- modules.json and knobs ----

type sxModule struct {
	Name  string
	Globs []string
}

// sxParseModules reads docs/modules/modules.json keeping the key order (the first module with a matching glob owns a path).
func sxParseModules(text string) ([]sxModule, error) {
	dec := json.NewDecoder(strings.NewReader(text))
	tok, err := dec.Token()
	if err != nil {
		return nil, err
	}
	if d, ok := tok.(json.Delim); !ok || d != '{' {
		return nil, fmt.Errorf("modules.json is not an object")
	}
	var out []sxModule
	for dec.More() {
		k, err := dec.Token()
		if err != nil {
			return nil, err
		}
		var globs []string
		if err := dec.Decode(&globs); err != nil {
			return nil, fmt.Errorf("modules.json: %v: %v", k, err)
		}
		out = append(out, sxModule{k.(string), globs})
	}
	return out, nil
}

// sxOwner is the first module with a glob matching the path ("" for none).
func sxOwner(path string, mods []sxModule) string {
	for _, m := range mods {
		for _, g := range m.Globs {
			if fnmatch(path, g) {
				return m.Name
			}
		}
	}
	return ""
}

type sxUse struct {
	File string
	Line int
	Text string
}

type sxKnob struct {
	Name, Value, File string
	Line              int
	Module            string
	Gates             string
	Uses              []sxUse
}

var sxExplicit = map[string]bool{"nmx_on": true, "obi_on": true, "ip_on": true, "ip_lazy_n": true, "seam_src": true, "g_occ_on": true,
	"g_gov_en": true, "seam_mbat": true, "seam_mbud": true, "seam_arkb": true, "seam_pkb": true}

var sxExcluded = map[string]bool{"lsc_cone_e": true, "g_force_plain": true, "m64_on": true, "gov_res_steps": true, "gov_res_maxH": true, "gcs_rest": true,
	"gcs_room": true, "g_cap_state": true, "st_sm_adv": true, "g_pt_loading": true, "fx_ini_status": true, "set_texfilt": true, "set_fps": true,
	"set_vsync": true, "cv0_held": true, "gocc_cva": true, "hyb_bva": true, "occ_vcount": true, "dch_hit": true, "dch_miss": true, "se_abud": true,
	"se_dc1": true, "se_dc2": true, "sls_bad": true, "sls_ph": true, "sls_v": true, "sem_c": true, "gov_gpu_lim": true, "gcs_lever": true,
	"gov_unr_n": true, "arena_act": true, "arena_app": true, "gov_shd_lv": true, "gov_hy_us": true, "g_ini_loaded": true, "g_tl_bin": true,
	"g_seam_on": true, "g_seam_menu": true}

var (
	sxGateRe     = regexp.MustCompile(`\b(?:if|cmp|test|ifdef|ifndef)\b`)
	sxExplicitRe = regexp.MustCompile(`(?i)knob|poke|A/B|default|toggle|option|override|tuning|enabled|[01]\s*[=:]?\s*(?:off|on)|0\s*=|1\s*=`)
	sxSuffixRe   = regexp.MustCompile(`_(?:st|stat|bytes|count|fail|peak|cur|last|gen|cyc|sum|ptr|base|end|va|lv|us)$`)
	sxNoteRe     = regexp.MustCompile(`/\*(.*?)\*/|/\*(.*)|//(.*)`)
	sxNoteHintRe = regexp.MustCompile(`(?i)KNOB|poke|A/B|toggle`)
	sxShdRe      = regexp.MustCompile(`^#define (SHD_RCV_SCIS|SHD_RCV_SKIP|SHD_BLUR_MAX_PX)\s+(\w+)`)
)

// sxControls lists the knobs of the code map: a named global that the source says is a switch or a setting and that
// some gate (`if`, `cmp`, `test`, `ifdef`) names. Ported from codemap::shape::controls.
func sxControls(ix *sxIndex, mods []sxModule) []sxKnob {
	uses := map[string][]sxUse{}
	for _, file := range ix.FileNames {
		for i, text := range pySplitLines(ix.Files[file]) {
			if !sxGateRe.MatchString(text) {
				continue
			}
			names := map[string]bool{}
			for _, w := range sxWordRe.FindAllString(text, -1) {
				names[w] = true
			}
			t := sxHead(pyStrip(text), 180)
			for n := range names {
				uses[n] = append(uses[n], sxUse{file, i + 1, t})
			}
		}
	}
	var rows []sxKnob
	byFile := map[string][]string{}
	seen := map[string]bool{}
	for _, g := range ix.Globals {
		if g.Local || (len(g.Dims) > 0 && g.Scalar != 1) {
			continue
		}
		if sxExcluded[g.Name] || seen[g.Name] {
			continue
		}
		fl, ok := byFile[g.File]
		if !ok {
			fl = pySplitLines(ix.Files[g.File])
			byFile[g.File] = fl
		}
		text := ""
		if g.Line-1 >= 0 && g.Line-1 < len(fl) {
			text = fl[g.Line-1]
		}
		var note, code string
		if strings.HasSuffix(g.File, ".asm") {
			if p := strings.IndexByte(text, ';'); p >= 0 {
				note, code = pyStrip(text[p+1:]), text[:p]
			} else {
				code = text
			}
		} else if m := sxNoteRe.FindStringSubmatchIndex(text); m != nil {
			n := ""
			for k := 1; k <= 3; k++ {
				if m[2*k] >= 0 {
					n = text[m[2*k]:m[2*k+1]]
					break
				}
			}
			note, code = pyStrip(n), text[:m[0]]
		} else {
			code = text
		}
		setting := strings.HasPrefix(g.Name, "set_")
		explicit := sxExplicitRe.MatchString(note) || sxExplicit[g.Name]
		if !setting && !explicit {
			continue
		}
		if sxSuffixRe.MatchString(g.Name) {
			continue
		}
		isConst := false
		for _, w := range strings.FieldsFunc(g.Typ, pySpace) {
			if w == "const" {
				isConst = true
			}
		}
		if isConst {
			continue
		}
		value := "0 (C zero initialization)"
		pat := regexp.MustCompile(`\b` + regexp.QuoteMeta(g.Name) + `\s*(?::\s*d[bwdq]\s+([^;]+)|=\s*([^;,]+))`)
		if m := pat.FindStringSubmatch(code); m != nil {
			value = m[1]
			if value == "" {
				value = m[2]
			}
			if value == "" {
				value = "0"
			}
		}
		gates := append(append([]sxUse{}, uses[g.Name]...), uses["OCC_"+g.Name]...)
		if len(gates) == 0 && !setting && !sxExplicit[g.Name] && !sxNoteHintRe.MatchString(note) {
			continue
		}
		seen[g.Name] = true
		gate := note
		if note == "" {
			gate = "gate not derived"
			if len(gates) > 0 {
				gate = gates[0].Text
			}
		}
		rows = append(rows, sxKnob{Name: g.Name, Value: pyStrip(value), File: g.File, Line: g.Line, Module: sxOwner(g.File, mods), Gates: gate, Uses: gates})
	}
	if text, ok := ix.Files["src/features/shadows.c"]; ok {
		for i, l := range pySplitLines(text) {
			m := sxShdRe.FindStringSubmatch(l)
			if m == nil {
				continue
			}
			used := uses[m[1]]
			gate := "padded window-pixel larger side threshold"
			if len(used) > 0 {
				gate = used[0].Text
			}
			rows = append(rows, sxKnob{Name: m[1], Value: m[2], File: "src/features/shadows.c", Line: i + 1, Module: "shadows", Gates: gate, Uses: used})
		}
	}
	sort.SliceStable(rows, func(i, j int) bool {
		a, b := rows[i], rows[j]
		if a.Module != b.Module {
			return a.Module < b.Module
		}
		if a.File != b.File {
			return a.File < b.File
		}
		if a.Line != b.Line {
			return a.Line < b.Line
		}
		return a.Name < b.Name
	})
	return rows
}

// ---- the index of a run, shared by the checks ----

type sxOnce struct {
	once sync.Once
	ix   *sxIndex
	err  error
}

var sxCache sync.Map // *Env -> *sxOnce

// sxOf indexes src/ of the tree once per run; lever, reuse and reuse_asm share it.
func sxOf(ctx context.Context, e *Env) (*sxIndex, error) {
	v, _ := sxCache.LoadOrStore(e, &sxOnce{})
	o := v.(*sxOnce)
	o.once.Do(func() {
		t, err := treeOf(ctx, e)
		if err != nil {
			o.err = err
			return
		}
		o.ix, o.err = sxFromTree(ctx, t)
	})
	return o.ix, o.err
}

func sxFromTree(ctx context.Context, t *fileTree) (*sxIndex, error) {
	paths := t.Under("src", "")
	if err := t.Prefetch(ctx, paths); err != nil {
		return nil, err
	}
	files := make(map[string]string, len(paths))
	for _, p := range paths {
		s, err := t.Text(ctx, p)
		if err != nil {
			return nil, err
		}
		files[p] = s
	}
	return sxBuild(files), nil
}
