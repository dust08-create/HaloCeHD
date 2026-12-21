package main

import (
	"cmp"
	"context"
	"encoding/json"
	"fmt"
	"maps"
	"path"
	"regexp"
	"slices"
	"strings"
	"unicode/utf8"
)

// The source index of the code map: files, C functions, asm labels, named storage, call edges and lexical
// reads / writes. Ported from git:archive/gate-pre-h7:gate/crates/codemap/src/index.rs (#753, slice S8 of #734) for `h7 map`.
// Text positions are byte offsets; a blanked character keeps its bytes (one space per byte), so a
// text and its masked copies stay aligned. Names carry the sx prefix so no other slice's helpers collide.
//
// Not ported (nobody in h7 reads them): the flavour conditions, resources, design sections, frame phases, hooks and
// Python definitions. The reads, writes and calls are lexical candidates, exactly as the Rust index computed them.

// Token-budget aliases (tools/code): the sx prefix keeps them collision-free, as with the rest of this file.
type (
	sxStrs     = []string
	sxInts     = []int
	sxSet      = map[string]bool
	sxStrMap   = map[string]string
	sxIntMap   = map[string]int
	sxSyms     = []*sxSym
	sxGlobs    = []*sxGlob
	sxMods     = []sxModule
	sxKnobs    = []sxKnob
	sxFindings = []Finding
	mapAddrs   = []mapAddr
	mapDescs   = map[string]mapDesc
	sxAddrMap  = map[string]mapAddrs
	xctx       = context.Context
)

var (
	sxRe        = regexp.MustCompile
	sxJoin      = strings.Join
	sxContains  = strings.Contains
	sxCut       = strings.Cut
	sxHasSuffix = strings.HasSuffix
	xef         = fmt.Errorf
	xsp         = fmt.Sprintf
	xfp         = fmt.Fprintf
	xtr         = strings.TrimSpace
	xlo         = strings.ToLower
)

func sxOr[T comparable](v ...T) T { return cmp.Or(v...) }

var sxKW = setOf("if", "for", "while", "switch", "return", "sizeof", "do", "else", "case", "_Static_assert", "__attribute__")

// sxSym is a C function (kind "func") or an asm label (kind "label").
type sxSym struct {
	Name, Kind, File string
	Line             int
	Signature, Body  string
	Exported         bool
	Summary          string
	Visible          int
	Calls            sxStrs // keys of the called symbols
}

func (s *sxSym) key() string { return xsp("%s:%d:%s", s.File, s.Line, s.Name) }

// sxGlob is a named storage cell: a C global or array, or an asm data label.
type sxGlob struct {
	Name, File string
	Line       int
	Typ        string
	Array      bool
	IsStatic   bool
	Local      bool // a function-local static
	Summary    string
}

type sxIndex struct {
	Files     sxStrMap
	FileNames sxStrs // sorted
	Syms      sxSyms
	Globals   sxGlobs
	ByName    map[string]sxInts
	ByKey     sxIntMap
	Visible   []sxSet
	Calls     [][2]string // (caller key, callee key), sorted
}

var hp = strings.HasPrefix

func sxHasWord(s, w string) bool {
	return slices.Contains(strings.FieldsFunc(s, pySpace), w)
}

// ---- text helpers (Python semantics where the Rust index used them) ----

func sxBlank(s string) string {
	b := []byte(s)
	sxBlankRange(b, 0, len(b))
	return string(b)
}

var (
	sxCMaskRe   = sxRe(`(?s)/\*.*?\*/|//[^\n]*|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'`)
	sxAttrRe    = sxRe(`\b__attribute__\s*\(`)
	sxDirRe     = sxRe(`^\s*#(if|ifdef|ifndef|elif|else|endif)\b`)
	sxHashRe    = sxRe(`^[ \t]*#`)
	sxFuncRe    = sxRe(`(?m)(?:^|[;}])[ \t\n]*(?P<type>[A-Za-z_][\w \t*]*?)[ \t*]+(?P<name>[A-Za-z_]\w*)\s*\((?P<args>[^;{}]*?)\)\s*\{`)
	sxStaticRe  = sxRe(`\bstatic\s+`)
	sxBraceRe   = sxRe(`(?s)\{.*\}`)
	sxTagOnlyRe = sxRe(`^(?:struct|enum|union)\s+\w+$`)
	sxDeclRe    = sxRe(`(?s)^(?P<type>(?:(?:static|const|volatile|unsigned|signed|long|short)\s+)*(?:struct\s+\w+|enum\s+\w+|\w+))\s+(?P<rest>.+)`)
	sxLhsRe     = sxRe(`^(?:[\s*]|const\s+)*([A-Za-z_]\w*)\s*((?:\[[^\]]*\]\s*)*)$`)
	sxLabelRe   = sxRe(`^\s*([A-Za-z_][\w.]*)\s*:\s*(.*)`)
	sxBareRe    = sxRe(`(?i)^(\w+)\s+((?:times\s+.+?\s+)?(?:d[bwdq]|res[bwdq])\s+.+)`)
	sxThunkRe   = sxRe(`^GM_THUNK\s+(\w+),\s*(GM_\w+)`)
	sxDataRe    = sxRe(`(?i)^(?:(?:times)\s+(.+?)\s+)?(d[bwdq]|res[bwdq])\s+(.+)`)
	sxIncRe     = sxRe(`^\s*[#%]include\s+"([^"\n]+)"`)
	sxStMacroRe = sxRe(`(?m)^\s*#define\s+(\w+)\s+[^\n]*\bstatic\b`)
	sxMacroUp   = sxRe(`\b[A-Z][A-Z_]+\b`)
	sxWordRe    = sxRe(`[A-Za-z_]\w*`)
	sxCallRe    = sxRe(`\b([A-Za-z_]\w*)\s*\(`)
	sxAsmCallRe = sxRe(`\b(?:call|jmp|j[a-z]{1,3})\s+(?:dword\s+)?\[?(\w+)|FR_KCALL\s+\w+,\s*([^,\n]+),\s*(\w+)`)
	sxAllocRe   = sxRe(`(?i)^(?:MmAllocate\w*|ExAllocate\w*|\w*alloc\w*|\w*Create(?:Tex(?:ture)?|RenderTarget|DepthStencilSurface|ImageSurface)\w*)$`)
)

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
func sxSplitArgs(text string) sxStrs {
	var out sxStrs
	start, depth := 0, 0
	for i := range len(text) {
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
	for k := range s {
		if n == 0 {
			return s[:k]
		}
		n--
	}
	return s
}

// sxSplitKeep is Python's splitlines(keepends=True).
func sxSplitKeep(s string) sxStrs {
	var out sxStrs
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
		return append(out, s[start:])
	}
	return out
}

func sxSummary(lines sxStrs, line int) string {
	i := line - 2
	stop := max(line-5, -1)
	for i > stop {
		if i < 0 || i >= len(lines) {
			break
		}
		s := pyStrip(lines[i])
		if hp(s, "/*") || hp(s, "//") || hp(s, ";") || hp(s, "*") {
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

func sxLineStarts(text string) sxInts {
	v := sxInts{0}
	for i := range len(text) {
		if text[i] == '\n' {
			v = append(v, i+1)
		}
	}
	return v
}

// sxLineAt is the 1-based line of byte offset p.
func sxLineAt(starts sxInts, p int) int {
	i, _ := slices.BinarySearch(starts, p+1)
	return i
}

func sxSquash(s string) string { return sxJoin(strings.FieldsFunc(s, pySpace), " ") }

// ---- the C scan ----

type sxCScan struct {
	rel, clean string
	starts     sxInts
	lines      sxStrs
	globals    sxGlobs
}

func (c *sxCScan) declaration(decl string, off, end int, local bool) {
	if decl == "" || hp(decl, "typedef") || hp(decl, "extern") || hp(decl, "_Static_assert") {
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
		lhs, _, _ := sxCut(part, "=")
		lhs = pyStrip(lhs)
		lm := sxLhsRe.FindStringSubmatch(lhs)
		if lm == nil {
			continue
		}
		name, dimsText := lm[1], lm[2]
		pos := off
		if e := max(end, off); e <= len(c.clean) && off <= len(c.clean) {
			if p := strings.Index(c.clean[off:e], name); p >= 0 {
				pos = p + off
			}
		}
		line := sxLineAt(c.starts, pos)
		c.globals = append(c.globals, &sxGlob{name, c.rel, line, typ, dimsText != "", sxHasWord(typ, "static"),
			local, sxSummary(c.lines, line)})
	}
}

func sxBlankRange(s []byte, a, b int) {
	for i := a; i < b; i++ {
		if s[i] != '\n' {
			s[i] = ' '
		}
	}
}

func sxCScanFile(rel, text string) (sxSyms, sxGlobs) {
	cleanB := []byte(sxCMaskRe.ReplaceAllStringFunc(text, sxBlank))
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
	syntaxLines := make(sxStrs, 0, len(cleanLines))
	continuation := false
	for _, line := range cleanLines {
		directive := continuation || sxHashRe.MatchString(line)
		sl := line
		if directive {
			sl = strings.Repeat(" ", len(line))
		}
		syntaxLines = append(syntaxLines, sl)
		continuation = directive && sxHasSuffix(strings.TrimRightFunc(line, pySpace), "\\")
	}
	syntax := sxJoin(syntaxLines, "")
	lines := pySplitLines(text)
	starts := sxLineStarts(text)
	depth := 0
	depths := make([]int32, 0, len(syntax))
	type branch struct {
		base    int
		endings sxInts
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
					for _, e := range top.endings {
						depth = max(depth, e)
					}
				}
			}
		}
		line := syntaxLines[li]
		for i := range len(line) {
			depths = append(depths, int32(depth))
			switch line[i] {
			case '{':
				depth++
			case '}':
				depth--
			}
		}
	}
	var funcs sxSyms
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
		funcs = append(funcs, &sxSym{name, "func", rel, line, sxSquash(text[a:b]), clean[b:e1],
			!sxHasWord(syntax[m[2*ti]:m[2*ti+1]], "static"), sxSummary(lines, line), 0, nil})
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
	for i := range len(outside) {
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

func sxAsmScanFile(rel, text string) (sxSyms, sxGlobs) {
	lines := pySplitLines(text)
	type lab struct {
		name  string
		line  int
		thunk bool
	}
	var labels []lab
	var globals sxGlobs
	pendingLine, current, name := 0, -1, ""
	for i, raw := range lines {
		code, _, _ := sxCut(raw, ";")
		code = pyStrip(code)
		m := sxLabelRe.FindStringSubmatch(code)
		if m == nil {
			m = sxBareRe.FindStringSubmatch(code)
		}
		var rest string
		var t sxStrs
		switch {
		case m != nil:
			name, rest, pendingLine, current = m[1], m[2], i+1, -1
			labels = append(labels, lab{name, i + 1, false})
		case func() bool { t = sxThunkRe.FindStringSubmatch(code); return t != nil }():
			labels = append(labels, lab{t[1], i + 1, true})
			pendingLine, current = 0, -1
			continue
		case pendingLine > 0 && code != "" && !hp(code, "ALIGN") && !hp(code, "%"):
			rest = code
		case current >= 0 && sxDataRe.MatchString(code):
			rest = code
		default:
			continue
		}
		if d := sxDataRe.FindStringSubmatch(rest); d != nil {
			directive, value := d[2], d[3]
			lower := strings.ToLower(directive)
			arr := d[1] != "" || (lower == "db" && strings.ContainsAny(value, `"'`))
			if hp(lower, "res") {
				arr = arr || value != "1"
			} else {
				arr = arr || len(sxSplitArgs(value)) != 1
			}
			if current >= 0 {
				globals[current].Array = true
			} else {
				ln := sxOr(pendingLine, i+1)
				globals = append(globals, &sxGlob{name, rel, ln, directive, arr, false, false, sxSummary(lines, ln)})
				current = len(globals) - 1
			}
			pendingLine = 0
		} else if pyStrip(rest) != "" {
			pendingLine, current = 0, -1
		}
	}
	dataNames := sxSet{}
	for _, g := range globals {
		dataNames[g.Name] = true
	}
	var funcs sxSyms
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
		var body sxStrs
		if lo <= len(lines) {
			hi = min(hi, len(lines))
			for _, s := range lines[lo:hi] {
				s, _, _ = sxCut(s, ";")
				body = append(body, s)
			}
		}
		funcs = append(funcs, &sxSym{l.name, "label", rel, l.line, l.name + ":", sxJoin(body, "\n"), true,
			sxSummary(lines, l.line), 0, nil})
	}
	return funcs, globals
}

// ---- building ----

// sxBuild indexes the files (path to text, newline-normalised); only src/ paths outside a gen directory count.
func sxBuild(files sxStrMap) *sxIndex {
	ix := &sxIndex{Files: sxStrMap{}, ByName: map[string]sxInts{}, ByKey: sxIntMap{}}
	for p, t := range files {
		if hp(p, "src/") && !hasComponent(p, "gen") {
			ix.Files[p] = t
			ix.FileNames = append(ix.FileNames, p)
		}
	}
	slices.Sort(ix.FileNames)
	for _, rel := range ix.FileNames {
		text := ix.Files[rel]
		ext := strings.TrimPrefix(path.Ext(strings.TrimLeft(path.Base(rel), ".")), ".")
		var f sxSyms
		var g sxGlobs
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
	includes := map[string]sxSet{}
	add := func(a, b string) {
		if includes[a] == nil {
			includes[a] = sxSet{}
		}
		includes[a][b] = true
	}
	for _, rel := range ix.FileNames {
		for _, line := range pySplitLines(ix.Files[rel]) {
			m := sxIncRe.FindStringSubmatch(line)
			if m == nil {
				continue
			}
			target := path.Join(path.Dir(rel), m[1])
			if hp(m[1], "/") {
				target = path.Clean(m[1])
			}
			if _, ok := ix.Files[target]; ok {
				add(rel, target)
				add(target, rel)
			}
		}
	}
	staticMacros := sxSet{}
	for _, rel := range ix.FileNames {
		for _, c := range sxStMacroRe.FindAllStringSubmatch(ix.Files[rel], -1) {
			staticMacros[c[1]] = true
		}
	}
	closureID := sxIntMap{}
	closure := func(file string) int {
		if id, ok := closureID[file]; ok {
			return id
		}
		seen := sxSet{}
		todo := sxStrs{file}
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
	for i, s := range ix.Syms {
		s.Visible = closure(s.File)
		if s.Signature != "" {
			head, _, _ := sxCut(s.Signature, "(")
			for _, m := range sxMacroUp.FindAllString(head, -1) {
				if staticMacros[m] {
					s.Exported = false
				}
			}
		}
		ix.ByName[s.Name] = append(ix.ByName[s.Name], i)
		ix.ByKey[s.key()] = i
	}
	calls := map[[2]string]bool{}
	for si, s := range ix.Syms {
		asm := s.Kind == "label"
		names := sxSet{}
		if asm {
			for _, name := range sxAsmCalls(s.Body) {
				names[name] = true
			}
		} else {
			for _, c := range sxCallRe.FindAllStringSubmatch(s.Body, -1) {
				names[c[1]] = true
			}
		}
		for _, name := range slices.Sorted(maps.Keys(names)) {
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
	}
	ix.Calls = slices.Collect(maps.Keys(calls))
	slices.SortFunc(ix.Calls, func(a, b [2]string) int { return sxOr(cmp.Compare(a[0], b[0]), cmp.Compare(a[1], b[1])) })
}

func (ix *sxIndex) resolveSym(name, file string) sxInts {
	c := ix.ByName[name]
	occ := hp(name, "OCC_")
	if len(c) == 0 && occ {
		c = ix.ByName[name[4:]]
	}
	var local sxInts
	for _, i := range c {
		if ix.Syms[i].File == file {
			local = append(local, i)
		}
	}
	if len(local) > 0 {
		return local
	}
	var out sxInts
	for _, i := range c {
		s := ix.Syms[i]
		if occ || file == "" || (s.Visible < len(ix.Visible) && ix.Visible[s.Visible][file]) || s.Exported {
			out = append(out, i)
		}
	}
	return out
}

// sxAsmCalls lists the callee names of an asm body.
func sxAsmCalls(body string) sxStrs {
	var out sxStrs
	for _, m := range sxAsmCallRe.FindAllStringSubmatchIndex(body, -1) {
		if m[2] >= 0 {
			out = append(out, body[m[2]:m[3]])
			continue
		}
		orig := pyStrip(body[m[4]:m[5]])
		if sxAllocRe.MatchString(orig) {
			out = append(out, orig)
		} else {
			out = append(out, body[m[6]:m[7]])
		}
	}
	return out
}

// ---- modules.json and knobs ----

type sxModule struct {
	Name  string
	Globs sxStrs
}

// sxParseModules reads docs/modules/modules.json keeping the key order (the first module with a matching glob owns a path).
func sxParseModules(text string) (sxMods, error) {
	dec := json.NewDecoder(strings.NewReader(text))
	tok, err := dec.Token()
	if err != nil {
		return nil, err
	}
	if d, ok := tok.(json.Delim); !ok || d != '{' {
		return nil, ef("modules.json is not an object")
	}
	var out sxMods
	for dec.More() {
		k, err := dec.Token()
		if err != nil {
			return nil, err
		}
		var globs sxStrs
		if err := dec.Decode(&globs); err != nil {
			return nil, ef("modules.json: %v: %v", k, err)
		}
		out = append(out, sxModule{k.(string), globs})
	}
	return out, nil
}

// sxOwners are the modules with a glob matching the path, in file order.
func sxOwners(path string, mods sxMods) (own sxStrs) {
	for _, m := range mods {
		if slices.ContainsFunc(m.Globs, func(g string) bool { return fnmatch(path, g) }) {
			own = append(own, m.Name)
		}
	}
	return
}

// sxOwner is the first module with a glob matching the path ("" for none).
func sxOwner(path string, mods sxMods) string {
	return append(sxOwners(path, mods), "")[0]
}

type sxKnob struct {
	Name, Value, File string
	Line              int
	Module            string
	Gates             string
}

var sxExplicit = setOf("nmx_on", "obi_on", "ip_on", "ip_lazy_n", "seam_src", "g_occ_on",
	"g_gov_en", "seam_mbat", "seam_mbud", "seam_arkb", "seam_pkb")

var sxExcluded = setOf("lsc_cone_e", "g_force_plain", "m64_on", "gov_res_steps", "gov_res_maxH", "gcs_rest",
	"gcs_room", "g_cap_state", "st_sm_adv", "g_pt_loading", "fx_ini_status", "set_texfilt", "set_fps",
	"set_vsync", "cv0_held", "gocc_cva", "hyb_bva", "occ_vcount", "dch_hit", "dch_miss", "se_abud",
	"se_dc1", "se_dc2", "sls_bad", "sls_ph", "sls_v", "sem_c", "gov_gpu_lim", "gcs_lever",
	"gov_unr_n", "arena_act", "arena_app", "gov_shd_lv", "gov_hy_us", "g_ini_loaded", "g_tl_bin",
	"g_seam_on", "g_seam_menu")

var (
	sxGateRe     = sxRe(`\b(?:if|cmp|test|ifdef|ifndef)\b`)
	sxExplicitRe = sxRe(`(?i)knob|poke|A/B|default|toggle|option|override|tuning|enabled|[01]\s*[=:]?\s*(?:off|on)|0\s*=|1\s*=`)
	sxSuffixRe   = sxRe(`_(?:st|stat|bytes|count|fail|peak|cur|last|gen|cyc|sum|ptr|base|end|va|lv|us)$`)
	sxNoteRe     = sxRe(`/\*(.*?)(?:\*/|$)|//(.*)`)
	sxNoteHintRe = sxRe(`(?i)KNOB|poke|A/B|toggle`)
	sxShdRe      = sxRe(`^#define (SHD_RCV_SCIS|SHD_RCV_SKIP|SHD_BLUR_MAX_PX)\s+(\w+)`)
)

// sxControls lists the knobs of the code map: a named global that the source says is a switch or a setting and that
// some gate (`if`, `cmp`, `test`, `ifdef`) names. Ported from codemap::shape::controls.
func sxControls(ix *sxIndex, mods sxMods) sxKnobs {
	uses := sxStrMap{}
	for _, file := range ix.FileNames {
		for _, text := range pySplitLines(ix.Files[file]) {
			if !sxGateRe.MatchString(text) {
				continue
			}
			t := sxHead(pyStrip(text), 180)
			for _, n := range sxWordRe.FindAllString(text, -1) {
				if uses[n] == "" {
					uses[n] = t
				}
			}
		}
	}
	var rows sxKnobs
	byFile := map[string]sxStrs{}
	seen := sxSet{}
	for _, g := range ix.Globals {
		if g.Local || g.Array || sxExcluded[g.Name] || seen[g.Name] {
			continue
		}
		fl, ok := byFile[g.File]
		if !ok {
			fl = pySplitLines(ix.Files[g.File])
			byFile[g.File] = fl
		}
		text := ""
		if i := g.Line - 1; i >= 0 && i < len(fl) {
			text = fl[i]
		}
		var note, code string
		if sxHasSuffix(g.File, ".asm") {
			code, note, _ = sxCut(text, ";")
			note = pyStrip(note)
		} else if m := sxNoteRe.FindStringSubmatchIndex(text); m != nil {
			for k := 2; k <= 4; k += 2 {
				if m[k] >= 0 {
					note = pyStrip(text[m[k]:m[k+1]])
				}
			}
			code = text[:m[0]]
		} else {
			code = text
		}
		setting := hp(g.Name, "set_")
		if !setting && !sxExplicitRe.MatchString(note) && !sxExplicit[g.Name] {
			continue
		}
		if sxSuffixRe.MatchString(g.Name) || sxHasWord(g.Typ, "const") {
			continue
		}
		value := "0 (C zero initialization)"
		pat := sxRe(`\b` + regexp.QuoteMeta(g.Name) + `\s*(?::\s*d[bwdq]\s+([^;]+)|=\s*([^;,]+))`)
		if m := pat.FindStringSubmatch(code); m != nil {
			value = sxOr(m[1], m[2], "0")
		}
		firstGate := sxOr(uses[g.Name], uses["OCC_"+g.Name])
		if firstGate == "" && !setting && !sxExplicit[g.Name] && !sxNoteHintRe.MatchString(note) {
			continue
		}
		seen[g.Name] = true
		gate := sxOr(note, firstGate, "gate not derived")
		rows = append(rows, sxKnob{g.Name, pyStrip(value), g.File, g.Line, sxOwner(g.File, mods), gate})
	}
	if text, ok := ix.Files["src/features/shadows.c"]; ok {
		for i, l := range pySplitLines(text) {
			if m := sxShdRe.FindStringSubmatch(l); m != nil {
				rows = append(rows, sxKnob{m[1], m[2], "src/features/shadows.c", i + 1, "shadows", sxOr(uses[m[1]], "padded window-pixel larger side threshold")})
			}
		}
	}
	slices.SortStableFunc(rows, func(a, b sxKnob) int {
		return sxOr(cmp.Compare(a.Module, b.Module), cmp.Compare(a.File, b.File), cmp.Compare(a.Line, b.Line), cmp.Compare(a.Name, b.Name))
	})
	return rows
}
