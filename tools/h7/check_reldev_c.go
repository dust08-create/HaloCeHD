package main

import (
	"cmp"
	"regexp"
	"strings"
)

// The reader of C text (#915): one tokenizer, the file-scope definitions of a preprocessed text and the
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
