package main

import (
	"slices"
	"strings"
)

// The file-scope definitions of a preprocessed C text (reldev #750). A port of c_defs in git:archive/gate-pre-h7:gate/crates/checks/src/reldev.rs,
// minus the conditionals and macros: the text it reads is `gcc -E` output, so every #if is decided and every macro
// expanded (a definition made by a macro is seen, which the Rust scanner could not do). What is left is the grammar of
// declarations: functions with a body, variables, statics included, and assembly labels that open a string literal
// (a top-level __asm__ block, the PF_THUNK expansion).

type cTok struct {
	id string // an identifier, or "0" for a number; "" for punctuation
	p  byte
}

func (t cTok) isP(c byte) bool { return t.id == "" && t.p == c }
func (t cTok) isID() bool      { return t.id != "" }

func cIdStart(c byte) bool { return c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z' || c == '_' }
func cIdChar(c byte) bool  { return cIdStart(c) || c >= '0' && c <= '9' }

// cStrip removes comments, string and character literals (each becomes `0 `) and preprocessor lines (with their
// continuations); newlines stay. An assembly label that opens a string literal ("b42_tick:\n call ..") goes to labels
// with its 0-based line.
func cStrip(src string, labels *[]cLabel) string {
	b := src
	var out strings.Builder
	out.Grow(len(src))
	nl := 0 // newlines written so far
	bol := true
	for i := 0; i < len(b); {
		c := b[i]
		switch {
		case c == '/' && i+1 < len(b) && b[i+1] == '*':
			i += 2
			for i+1 < len(b) && !(b[i] == '*' && b[i+1] == '/') {
				if b[i] == '\n' {
					out.WriteByte('\n')
					nl++
				}
				i++
			}
			i += 2
			out.WriteByte(' ')
		case c == '/' && i+1 < len(b) && b[i+1] == '/':
			for i < len(b) && b[i] != '\n' {
				i++
			}
		case c == '"' || c == '\'':
			lit, next := cScanLit(b, i+1, c)
			i = next
			if c == '"' {
				at := nl
				var held strings.Builder // adjacent literals are one: "a" "b:" ":\n"
				for {
					j := i
					for j < len(b) && (b[j] == ' ' || b[j] == '\t' || b[j] == '\n' || b[j] == '\r') {
						j++
					}
					if j >= len(b) || b[j] != '"' {
						break
					}
					held.WriteString(lit)
					out.WriteString(strings.Repeat("\n", strings.Count(b[i:j], "\n")))
					nl += strings.Count(b[i:j], "\n")
					lit, i = cScanLit(b, j+1, '"')
				}
				held.WriteString(lit)
				cLabelsIn(held.String(), at, labels)
			}
			out.WriteString("0 ")
			bol = false
		case c == '#' && bol:
			for i < len(b) {
				if b[i] == '\n' && (i == 0 || b[i-1] != '\\') {
					break
				}
				if b[i] == '\n' {
					out.WriteByte('\n')
					nl++
				}
				i++
			}
		default:
			out.WriteByte(c)
			if c == '\n' {
				nl++
				bol = true
			} else if c != ' ' && c != '\t' && c != '\r' && c != '\f' && c != '\v' {
				bol = false
			}
			i++
		}
	}
	return out.String()
}

type cLabel struct {
	name string
	line int
}

// cScanLit reads a string or character literal whose body starts at i (after the opening quote): the body, and the
// index after the closing quote. An unterminated literal ends at the newline.
func cScanLit(b string, i int, q byte) (string, int) {
	start := i
	for i < len(b) && b[i] != q && b[i] != '\n' {
		if b[i] == '\\' {
			i += 2
		} else {
			i++
		}
	}
	e := min(i, len(b))
	return b[min(start, e):e], i + 1
}

// cLabelsIn adds the assembly labels of a top-level asm string: a segment between `\n` escapes that is `name:` alone
// ("b42_tick:\n call ..", ".globl f\nf:\n ..", PF_THUNK).
func cLabelsIn(lit string, line int, labels *[]cLabel) {
	for _, seg := range strings.Split(lit, `\n`) {
		seg = strings.Trim(seg, " \t")
		name, ok := strings.CutSuffix(seg, ":")
		if !ok || name == "" || !cIdStart(name[0]) {
			continue
		}
		good := true
		for k := 0; k < len(name); k++ {
			good = good && cIdChar(name[k])
		}
		if good {
			*labels = append(*labels, cLabel{name, line})
		}
	}
}

// cTokens are the tokens of a stripped text and the 0-based line of each.
func cTokens(s string) ([]cTok, []int) {
	var out []cTok
	var lines []int
	line := 0
	for i := 0; i < len(s); {
		c := s[i]
		switch {
		case cIdStart(c):
			st := i
			for i < len(s) && cIdChar(s[i]) {
				i++
			}
			out = append(out, cTok{id: s[st:i]})
			lines = append(lines, line)
		case c >= '0' && c <= '9':
			for i < len(s) && (cIdChar(s[i]) && s[i] != '_' || s[i] == '.') {
				i++
			}
			out = append(out, cTok{id: "0"})
			lines = append(lines, line)
		default:
			if c == '\n' {
				line++
			} else if c != ' ' && c != '\t' && c != '\r' && c != '\f' && c != '\v' {
				out = append(out, cTok{p: c})
				lines = append(lines, line)
			}
			i++
		}
	}
	return out, lines
}

// cDefMacros define a function or a variable named by their first argument. After gcc -E they are expanded; the row
// stays for a macro that expands to nothing the scanner can read.
var cDefMacros = map[string]bool{"PF_THUNK": true}

var cNotDecl = map[string]bool{"__attribute__": true, "__declspec": true, "__asm__": true, "asm": true, "sizeof": true, "_Alignas": true}

func cHasWord(st []cTok, w string) bool { return slices.ContainsFunc(st, func(t cTok) bool { return t.id == w }) }

func cHasP(st []cTok, c byte) bool {
	for _, t := range st {
		if t.isP(c) {
			return true
		}
	}
	return false
}

func cPos(st []cTok, c byte) int {
	for i, t := range st {
		if t.isP(c) {
			return i
		}
	}
	return -1
}

// cDropAttrs drops `__attribute__((..))` and friends with their parentheses.
func cDropAttrs(raw []cTok) []cTok {
	kept := make([]cTok, 0, len(raw))
	for i := 0; i < len(raw); {
		if raw[i].isID() && cNotDecl[raw[i].id] && raw[i].id != "sizeof" && i+1 < len(raw) && raw[i+1].isP('(') {
			depth := 0
			for i < len(raw) {
				switch {
				case raw[i].isP('('):
					depth++
				case raw[i].isP(')'):
					depth--
				}
				i++
				if depth == 0 && i > 0 && raw[i-1].isP(')') {
					break
				}
			}
			continue
		}
		kept = append(kept, raw[i])
		i++
	}
	return kept
}

// cStatementNames adds the names a file-scope statement defines (not extern, not typedef): function definitions
// (body true) and variables.
func cStatementNames(raw []cTok, body bool, out map[string]bool) {
	st := cDropAttrs(raw)
	if cHasWord(st, "extern") || cHasWord(st, "typedef") {
		return
	}
	if len(st) >= 3 && st[0].isID() && cDefMacros[st[0].id] && st[1].isP('(') && st[2].isID() {
		out[st[2].id] = true
		return
	}
	firstParen := cPos(st, '(')
	// `u32 tab[1u + 2u * (N - 1u)];`: a bracket before the first parenthesis makes it an array, not a prototype
	if !body && firstParen >= 0 {
		if b := cPos(st, '['); b >= 0 && b < firstParen {
			firstParen = -1
		}
	}
	hasAssign := cHasP(st, '=')
	// a definition names itself in its last top-level parameter list
	if body {
		depth := 0
		last := firstParen
		for k, t := range st {
			switch {
			case t.isP('('):
				if depth == 0 {
					last = k
				}
				depth++
			case t.isP(')'):
				depth--
			}
		}
		firstParen = last
	}
	if p := firstParen; p >= 0 && (!hasAssign || body) {
		var name string
		fnPtr := p+1 < len(st) && st[p+1].isP('*')
		if fnPtr {
			for _, t := range st[p+1:] {
				if t.isID() {
					name = t.id
					break
				}
			}
		} else {
			for k := p - 1; k >= 0; k-- {
				if st[k].isID() {
					name = st[k].id
					break
				}
			}
		}
		if name != "" && (body && !cNotDecl[name] && !fnPtr || !body && fnPtr) {
			out[name] = true
		}
		return
	}
	// variables: declarators split at top-level commas, name = last identifier before `=` or `[`
	tagged := cHasWord(st, "struct") || cHasWord(st, "union") || cHasWord(st, "enum")
	var cleaned []cTok
	for k := 0; k < len(st); {
		if st[k].id == "struct" || st[k].id == "union" || st[k].id == "enum" {
			if k+1 < len(st) && st[k+1].isID() {
				k += 2
			} else {
				k++
			}
			continue
		}
		cleaned = append(cleaned, st[k])
		k++
	}
	depth := 0
	var cur []cTok
	var decls [][]cTok
	for _, t := range cleaned {
		switch {
		case t.isP('(') || t.isP('[') || t.isP('{'):
			depth++
		case t.isP(')') || t.isP(']') || t.isP('}'):
			depth--
		case t.isP(',') && depth == 0:
			decls = append(decls, cur)
			cur = nil
			continue
		}
		cur = append(cur, t)
	}
	decls = append(decls, cur)
	for n, d := range decls {
		var head []cTok
		depth := 0
	scan:
		for _, t := range d {
			switch {
			case t.isP('=') && depth == 0:
				break scan
			case t.isP('[') || t.isP('(') || t.isP('{'):
				depth++
			case t.isP(']') || t.isP(')') || t.isP('}'):
				depth--
			case depth == 0:
				head = append(head, t)
			}
		}
		// a declarator is types, names and `*` only: `k < n` or `x++` is a statement of a function body
		skip := false
		var idents []string
		for _, t := range head {
			if t.isID() {
				idents = append(idents, t.id)
			} else if t.p != '*' {
				skip = true
			}
		}
		if skip || len(idents) == 0 {
			continue
		}
		if len(idents) >= 2 || n > 0 || tagged {
			out[idents[len(idents)-1]] = true
		}
	}
}

// cDefsAt is the file-scope definitions of one C text: name to the 0-based line its statement starts on (the first one).
func cDefsAt(src string) map[string]int {
	out, _ := cDefsKinds(src)
	return out
}

// cDefsKinds is cDefsAt and the names of it that are function definitions (a body), the rest being variables or labels.
func cDefsKinds(src string) (map[string]int, map[string]bool) {
	fns := map[string]bool{}
	var labels []cLabel
	toks, lines := cTokens(cStrip(src, &labels))
	out := map[string]int{}
	for _, l := range labels {
		out[l.name] = l.line
		fns[l.name] = true // an assembly label of a top-level asm block is code
	}
	var st []cTok
	stLine := 0
	names := func(body bool) {
		found := map[string]bool{}
		cStatementNames(st, body, found)
		for n := range found {
			if body {
				fns[n] = true
			}
			if _, ok := out[n]; !ok {
				out[n] = stLine
			}
		}
	}
	parens := 0
	for i := 0; i < len(toks); i++ {
		if len(st) == 0 {
			stLine = lines[i]
		}
		t := toks[i]
		switch {
		case t.isP(';') && parens == 0:
			names(false)
			st = st[:0]
		case t.isP('{'):
			depth, j := 0, i
			for j < len(toks) {
				if toks[j].isP('{') {
					depth++
				} else if toks[j].isP('}') {
					depth--
					if depth == 0 {
						break
					}
				}
				j++
			}
			noAssign := !cHasP(st, '=')
			// a header is `... (params)` once the attributes are gone: an attribute before a struct body is not one
			kept := cDropAttrs(st)
			isFn := cHasP(kept, '(') && noAssign && len(kept) > 0 && kept[len(kept)-1].isP(')')
			if isFn {
				names(true)
				st = st[:0]
			} else {
				st = append(st, cTok{p: '{'}, cTok{p: '}'})
			}
			i = j
		default:
			switch {
			case t.isP('('):
				parens++
			case t.isP(')'):
				parens--
			}
			st = append(st, t)
		}
	}
	return out, fns
}
