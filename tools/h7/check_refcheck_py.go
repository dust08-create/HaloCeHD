package main

import (
	"regexp"
	"strings"
	"unicode"
)

// The Python half of refcheck (#742 S5). Python stays only in files that already exist, but refcheck still has to
// read them: prose (comments and strings) is where a file name is a claim, and a few calls name fixture files a
// test writes itself. prosePy ports the Rust twin's COMMENT/STRING token walk; pyFixturePaths reads the
// fixture-writing calls with regular expressions where the Rust twin used a full parse (see the ticket for the
// parity difference).

type pyStop int

const (
	stopEnd pyStop = iota
	stopBrace
	stopColon
	stopBang
)

var pyPrefixes = map[string]bool{"r": true, "u": true, "b": true, "br": true, "rb": true, "f": true, "fr": true, "rf": true}

type pyProse struct {
	c    []rune
	keep []bool
}

func (p *pyProse) at(i int) rune {
	if i >= 0 && i < len(p.c) {
		return p.c[i]
	}
	return 0
}

func (p *pyProse) mark(a, b int) {
	for k := a; k < b; k++ {
		p.keep[k] = true
	}
}

// code reads code from i; in a replacement field it stops at a depth-0 }, : or ! (not !=).
func (p *pyProse) code(i int, field bool) (int, pyStop, error) {
	n := len(p.c)
	depth := 0
	for i < n {
		ch := p.c[i]
		switch {
		case ch == '#':
			j := i
			for j < n && p.c[j] != '\n' {
				j++
			}
			p.mark(i, j)
			i = j
			continue
		case ch == '\\' && p.at(i+1) == '\n':
			i += 2
			continue
		case ch == '\'' || ch == '"':
			e, err := p.str(i, i, "")
			if err != nil {
				return 0, 0, err
			}
			i = e
			continue
		case ch == '_' || unicode.IsLetter(ch):
			k := i
			for k < n && (p.c[k] == '_' || unicode.IsLetter(p.c[k]) || unicode.IsDigit(p.c[k])) {
				k++
			}
			w := strings.ToLower(string(p.c[i:k]))
			if (p.at(k) == '\'' || p.at(k) == '"') && k < n && pyPrefixes[w] {
				e, err := p.str(i, k, w)
				if err != nil {
					return 0, 0, err
				}
				i = e
			} else {
				i = k
			}
			continue
		case ch >= '0' && ch <= '9':
			k := i
			for k < n && (p.c[k] == '_' || p.c[k] == '.' || unicode.IsLetter(p.c[k]) || unicode.IsDigit(p.c[k])) {
				k++
			}
			i = k
			continue
		case ch == '(' || ch == '[' || ch == '{':
			depth++
		case ch == '}' && field && depth == 0:
			return i, stopBrace, nil
		case ch == ')' || ch == ']' || ch == '}':
			depth--
		case ch == ':' && field && depth == 0:
			return i, stopColon, nil
		case ch == '!' && field && depth == 0 && p.at(i+1) != '=':
			return i, stopBang, nil
		}
		i++
	}
	if field {
		return 0, 0, errTokErr
	}
	return n, stopEnd, nil
}

var errTokErr = &tokErr{}

type tokErr struct{}

func (*tokErr) Error() string { return "tokenizer error" }

func (p *pyProse) closes(j int, quote rune, triple bool) (int, bool) {
	if p.c[j] != quote {
		return 0, false
	}
	if !triple {
		return j + 1, true
	}
	if p.at(j+1) == quote && p.at(j+2) == quote {
		return j + 3, true
	}
	return 0, false
}

// str reads a string literal (prefix at start, quote at q) and returns its end.
func (p *pyProse) str(start, q int, prefix string) (int, error) {
	quote := p.c[q]
	triple := p.at(q+1) == quote && p.at(q+2) == quote
	raw := strings.Contains(prefix, "r")
	fmtS := strings.Contains(prefix, "f")
	j := q + 1
	if triple {
		j = q + 3
	}
	n := len(p.c)
	for {
		if j >= n {
			return 0, errTokErr
		}
		ch := p.c[j]
		if ch == '\\' {
			if fmtS && !raw && p.at(j+1) == 'N' && p.at(j+2) == '{' {
				close := -1
				for k := j; k < n; k++ {
					if p.c[k] == '}' {
						close = k - j
						break
					}
				}
				if close < 0 {
					return 0, errTokErr
				}
				j += close + 1
			} else {
				j += 2
			}
			continue
		}
		if ch == '\n' && !triple {
			return 0, errTokErr
		}
		if e, ok := p.closes(j, quote, triple); ok {
			if !fmtS {
				p.mark(start, e)
			}
			return e, nil
		}
		if fmtS && ch == '{' {
			if p.at(j+1) == '{' {
				j += 2
			} else {
				e, err := p.field(j+1, quote, triple)
				if err != nil {
					return 0, err
				}
				j = e
			}
			continue
		}
		j++
	}
}

func (p *pyProse) field(i int, quote rune, triple bool) (int, error) {
	k, stop, err := p.code(i, true)
	if err != nil {
		return 0, err
	}
	switch stop {
	case stopBrace:
		return k + 1, nil
	case stopColon:
		return p.spec(k+1, quote, triple)
	case stopBang:
		switch p.at(k + 2) {
		case ':':
			return p.spec(k+3, quote, triple)
		case '}':
			return k + 3, nil
		}
	}
	return 0, errTokErr
}

func (p *pyProse) spec(j int, quote rune, triple bool) (int, error) {
	n := len(p.c)
	for j < n {
		ch := p.c[j]
		switch {
		case ch == '{':
			e, err := p.field(j+1, quote, triple)
			if err != nil {
				return 0, err
			}
			j = e
			continue
		case ch == '}':
			return j + 1, nil
		case ch == '\\':
			j += 2
			continue
		case ch == '\n' && !triple:
			return 0, errTokErr
		}
		if _, ok := p.closes(j, quote, triple); ok {
			return 0, errTokErr
		}
		j++
	}
	return 0, errTokErr
}

// prosePy keeps only the comments and strings of Python source, everything else blanked (one space per byte,
// newlines kept). A tokenizer error keeps what came before it.
func prosePy(text string) string {
	c := []rune(text)
	p := &pyProse{c: c, keep: make([]bool, len(c))}
	p.code(0, false)
	var sb strings.Builder
	for i, ch := range c {
		if p.keep[i] || ch == '\n' {
			sb.WriteRune(ch)
		} else {
			sb.WriteString(strings.Repeat(" ", len(string(ch))))
		}
	}
	return sb.String()
}

var (
	pyPutRe1   = regexp.MustCompile(`\.(put|write|task)\(\s*(?:[rRuU])?'([^'\\\n]*(?:\\.[^'\\\n]*)*)'`)
	pyPutRe2   = regexp.MustCompile(`\.(put|write|task)\(\s*(?:[rRuU])?"([^"\\\n]*(?:\\.[^"\\\n]*)*)"`)
	pyWriteRe  = regexp.MustCompile(`[)\]]\.(?:write_text|write_bytes|mkdir)\(`)
	pyStrLit   = regexp.MustCompile(`(?:^|[^\w])(?:[rRuU])?(?:'([^'\\\n]*(?:\\.[^'\\\n]*)*)'|"([^"\\\n]*(?:\\.[^"\\\n]*)*)")`)
	pyFixtures = regexp.MustCompile(`\bREFCHECK_FIXTURES\s*=\s*([{\[(])`)
)

// pyFixturePaths lists the literal destinations of fixture-writing calls (x.put('a'), x.write('a'), x.task('a'),
// (root / 'a').write_text(...), write_bytes, mkdir) and the plain strings of REFCHECK_FIXTURES = {...}.
func pyFixturePaths(text string) map[string]bool {
	out := map[string]bool{}
	for _, re := range []*regexp.Regexp{pyPutRe1, pyPutRe2} {
		for _, m := range re.FindAllStringSubmatch(text, -1) {
			if m[1] != "task" && strings.Contains(m[2], "\\n") {
				continue
			}
			out[m[2]] = true
		}
	}
	for _, m := range pyWriteRe.FindAllStringIndex(text, -1) {
		closeAt := m[0]
		open := matchBack(text, closeAt)
		if open < 0 {
			continue
		}
		for _, s := range pyStrings(text[open:closeAt]) {
			out[s] = true
		}
	}
	for _, m := range pyFixtures.FindAllStringSubmatchIndex(text, -1) {
		open := m[2]
		closeAt := matchFwd(text, open)
		if closeAt < 0 {
			continue
		}
		ok := true
		var vals []string
		for _, seg := range strings.Split(text[open+1:closeAt], ",") {
			if strings.TrimSpace(seg) == "" {
				continue
			}
			ss := pyStrings(seg)
			if len(ss) == 0 || strings.TrimSpace(pyStrLit.ReplaceAllString(seg, "")) != "" {
				ok = false
				break
			}
			vals = append(vals, strings.Join(ss, ""))
		}
		if ok {
			for _, v := range vals {
				out[v] = true
			}
		}
	}
	return out
}

func pyStrings(s string) []string {
	var out []string
	for _, m := range pyStrLit.FindAllStringSubmatch(s, -1) {
		if m[1] != "" {
			out = append(out, m[1])
		} else if m[2] != "" {
			out = append(out, m[2])
		}
	}
	return out
}

// matchBack finds the opener of the bracket at closeAt; -1 when it is not found.
func matchBack(s string, closeAt int) int {
	depth := 0
	for i := closeAt; i >= 0; i-- {
		switch s[i] {
		case ')', ']', '}':
			depth++
		case '(', '[', '{':
			depth--
			if depth == 0 {
				return i
			}
		}
	}
	return -1
}

func matchFwd(s string, open int) int {
	depth := 0
	for i := open; i < len(s); i++ {
		switch s[i] {
		case '(', '[', '{':
			depth++
		case ')', ']', '}':
			depth--
			if depth == 0 {
				return i
			}
		}
	}
	return -1
}
