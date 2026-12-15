package main

import (
	"cmp"
	"regexp"
	"slices"
	"strings"
)

// The reader of C text (#915): one tokenizer, the file-scope definitions of a preprocessed text (reldev #750, own) and the
// function that holds an offset (alloc-dev). The definitions read `gcc -E` output, so every #if is decided and every macro
// expanded. What is left is the grammar of declarations: functions with a body, variables, statics included, and assembly
// labels that open a string literal (a top-level __asm__ block, the PF_THUNK expansion).

type cTok struct {
	id       string // an identifier, "0" for a number or a literal, "#" for a preprocessor line; "" for punctuation
	p        byte
	lit      string // the text of a string literal and of those right after it: "a" "b:" ":\n" are one
	at, line int    // the byte offset and the 0-based line
}

func (t cTok) isP(c byte) bool { return t.id == "" && t.p == c }
func (t cTok) isID() bool      { return t.id != "" }
func (t cTok) isTag() bool     { return t.id == "struct" || t.id == "union" || t.id == "enum" }

// opens reports an opening bracket.
func (t cTok) opens() bool { return t.isP('(') || t.isP('[') || t.isP('{') }

// cLongRe is a token a word or one byte does not cover: a comment, a string or character literal (one left open ends at the
// newline).
var cLongRe = regexp.MustCompile(`(?s)^(?:/\*.*?(?:\*/|\z)|//[^\n]*|"(?:\\.|[^"\\\n])*"?|'(?:\\.|[^'\\\n])*'?)`)

// cTokens reads words and bytes by hand (the 36 views hold 700,000 words) and the long tokens by cLongRe.
func cTokens(s string) (out []cTok) {
	line, bol := 0, true
	for i, j := 0, 0; i < len(s); i = j {
		c := s[i]
		j = i + 1
		t := cTok{p: c, at: i, line: line}
		switch {
		case strings.IndexByte(" \t\n\r\f\v", c) >= 0:
			if c == '\n' {
				line++
				bol = true
			}
			continue
		case isASCIIWord(c):
			for j < len(s) && (isASCIIWord(s[j]) || s[j] == '.' && c <= '9') {
				j++
			}
			if t.id = s[i:j]; c <= '9' {
				t.id = "0"
			}
		case c == '#' && bol:
			l, _, _ := strings.Cut(s[i:], "\n")
			t.id, j = "#", i+len(l)
		case strings.IndexByte(`/"'`, c) >= 0:
			w := cLongRe.FindString(s[i:])
			j = i + max(len(w), 1)
			line += strings.Count(w, "\n")
			if c != '/' {
				t.id = "0"
			} else if w != "" {
				continue
			}
			if n := len(out); c == '"' {
				if t.lit = strings.Trim(w, `"`); n > 0 && out[n-1].lit != "" {
					out[n-1].lit += t.lit
					continue
				}
			}
		}
		bol = false
		out = append(out, t)
	}
	return
}

// cClose is the index of the token that closes the bracket opened at i (len(ts): none does).
func cClose(ts []cTok, i int) int {
	for depth := 0; i < len(ts); i++ {
		if ts[i].opens() {
			depth++
		} else if ts[i].isP(')') || ts[i].isP(']') || ts[i].isP('}') {
			if depth--; depth == 0 {
				break
			}
		}
	}
	return i
}

// cAsmLabelRe is an assembly label of a top-level asm string: a segment between `\n` escapes that is `name:` alone
// ("b42_tick:\n call ..", ".globl f\nf:\n ..", PF_THUNK).
var cAsmLabelRe = regexp.MustCompile(`^[ \t]*([A-Za-z_]\w*):[ \t]*$`)

// cDefMacros define a function or a variable named by their first argument. After gcc -E they are expanded; the row
// stays for a macro that expands to nothing the scanner can read.
var cDefMacros = setOf("PF_THUNK")

var cNotDecl = setOf("__attribute__", "__declspec", "__asm__", "asm", "sizeof", "_Alignas")

func cPos(st []cTok, c byte) int { return slices.IndexFunc(st, func(t cTok) bool { return t.isP(c) }) }

// cDropAttrs drops `__attribute__((..))` and friends with their parentheses.
func cDropAttrs(raw []cTok) (kept []cTok) {
	for i := 0; i < len(raw); i++ {
		if cNotDecl[raw[i].id] && raw[i].id != "sizeof" && i+1 < len(raw) && raw[i+1].isP('(') {
			i = cClose(raw, i+1)
		} else {
			kept = append(kept, raw[i])
		}
	}
	return
}

// cStatementNames gives add the names a file-scope statement defines (not extern, not typedef): function definitions
// (body true) and variables.
func cStatementNames(st []cTok, body bool, add func(string)) {
	st = cDropAttrs(st)
	if slices.ContainsFunc(st, func(t cTok) bool { return t.id == "extern" || t.id == "typedef" }) {
		return
	}
	if len(st) >= 3 && cDefMacros[st[0].id] && st[1].isP('(') && st[2].isID() {
		add(st[2].id)
		return
	}
	p := cPos(st, '(')
	// `u32 tab[1u + 2u * (N - 1u)];`: a bracket before the first parenthesis makes it an array, not a prototype
	if b := cPos(st, '['); !body && b >= 0 && b < p {
		p = -1
	}
	// a definition names itself in its last top-level parameter list
	for k := 0; body && k < len(st); k++ {
		if st[k].isP('(') {
			p, k = k, cClose(st, k)
		}
	}
	if p >= 0 && (body || cPos(st, '=') < 0) {
		name := ""
		fnPtr := p+1 < len(st) && st[p+1].isP('*')
		if fnPtr {
			for _, t := range st[p+1:] {
				name = cmp.Or(name, t.id)
			}
		} else {
			for _, t := range st[:p] {
				name = cmp.Or(t.id, name)
			}
		}
		if name != "" && body != fnPtr && !(body && cNotDecl[name]) {
			add(name)
		}
		return
	}
	// variables: declarators split at top-level commas; a name is the last identifier before `=` or `[`. A declarator is
	// types, names and `*` only: `k < n` or `x++` is a statement of a function body
	tagged := slices.ContainsFunc(st, cTok.isTag)
	var ids []string
	first, bad, value := true, false, false
	end := func() {
		if n := len(ids); !bad && (n >= 2 || n == 1 && (tagged || !first)) {
			add(ids[n-1])
		}
		ids, first, bad, value = nil, false, false, false
	}
	for k := 0; k < len(st); k++ {
		switch t := st[k]; {
		case t.opens():
			k = cClose(st, k)
		case t.isP(','):
			end()
		case t.isP('='):
			value = true
		case value || t.isP('*'):
		case t.isTag():
			if k+1 < len(st) && st[k+1].isID() {
				k++
			}
		case t.isID():
			ids = append(ids, t.id)
		default:
			bad = true
		}
	}
	end()
}

// cDef is where a name is defined, and whether it is a function (or a label, which is code) and not a variable.
type cDef struct {
	allocOrigin
	fn bool
}

// cDefs is the file-scope definitions of one C text: name to the 0-based line its statement starts on (the first one).
func cDefs(src string) map[string]cDef {
	toks := cTokens(src)
	out := map[string]cDef{}
	for _, t := range toks {
		if t.lit == "" {
			continue
		}
		for _, seg := range strings.Split(t.lit, `\n`) {
			if m := cAsmLabelRe.FindStringSubmatch(seg); m != nil {
				out[m[1]] = cDef{allocOrigin{"", t.line}, true}
			}
		}
	}
	var st []cTok
	names := func(body bool) {
		cStatementNames(st, body, func(n string) {
			d, ok := out[n]
			if !ok {
				d.Line = st[0].line
			}
			d.fn = d.fn || body
			out[n] = d
		})
		st = nil
	}
	parens := 0
	for i := 0; i < len(toks); i++ {
		t := toks[i]
		switch {
		case t.id == "#":
		case t.isP(';') && parens == 0:
			names(false)
		case t.isP('{'):
			i = cClose(toks, i)
			// a header is `... (params)` once the attributes are gone: an attribute before a struct body is not one
			kept := cDropAttrs(st)
			if cPos(st, '=') < 0 && cPos(kept, '(') >= 0 && kept[len(kept)-1].isP(')') {
				names(true)
			} else {
				st = append(st, t, cTok{p: '}'})
			}
		default:
			if t.isP('(') {
				parens++
			} else if t.isP(')') {
				parens--
			}
			st = append(st, t)
		}
	}
	return out
}

// cFuncLabels are the functions of a C text as labelAt reads them. From its header to its closing brace a position belongs
// to the function; a prototype, a statement and a preprocessor line at file scope belong to "<top>".
func cFuncLabels(s string) (out []asmLabel) {
	var head []int // the labels of the statement at file scope, named when its body opens
	depth, name, prev, fresh := 0, "", "", true
	mark := func(at int) { out = append(out, asmLabel{at, "<top>"}) }
	for _, t := range cTokens(s) {
		switch {
		case depth > 0 && t.isP('{'):
			depth++
		case t.isP('}') || depth == 0 && t.isP(';'):
			if depth = max(depth-1, 0); depth == 0 {
				head, name, prev, fresh = nil, "", "", true
			}
		case depth > 0:
		case t.id == "#":
			mark(t.at)
			fresh = true
		default:
			if fresh {
				head = append(head, len(out))
				mark(t.at)
				fresh = false
			}
			if t.isP('(') && prev != "0" && !allocCWords[prev] && !allocIntRe.MatchString(prev) {
				name = cmp.Or(name, prev)
			} else if t.isP('{') {
				for _, i := range head {
					out[i].Name = cmp.Or(name, "<top>")
				}
				depth = 1
			}
			prev = t.id
		}
	}
	return
}
