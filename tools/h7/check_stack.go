package main

import (
	"context"
	"fmt"
	"regexp"
	"sort"
	"strings"
	"time"
)

// stack (task 044a, issue #44 rule 2b; ported from git:archive/gate-pre-h7:gate/crates/archcheck/src/stack.rs): an asm routine reserves at
// most 4096 bytes of stack. Every `sub esp, X`, `add esp, -X` and `lea esp, [esp-X]` in src asm (.asm, .inc;
// comments and strings blanked) is read; X is a constant expression of literals (decimal, 0x hex, NASM h suffix)
// and + - * << >> & | and parentheses, with Python's literal rules. A reservation above the cap fails, and so does an
// operand that is not a constant, unless tests/stack_baseline.txt lists `path:function reason` (function = the
// nearest asm label, '<top>' before any). A baseline line that matches no offender is not a failure.

const (
	stackMax      = 4096
	stackBaseline = "tests/stack_baseline.txt"
)

func init() {
	registerCheck(&Check{
		ID:     "stack",
		Short:  "an asm routine reserves at most 4096 bytes of stack",
		Rule:   "#44 rule 2b (task 044a)",
		Inputs: []string{"src/**/*.asm", "src/**/*.inc", stackBaseline},
		Budget: 5 * time.Second,
		Run:    checkStack,
	})
}

var (
	stackSizePrefix = regexp.MustCompile(`(?i)^(?:dword|word|byte|qword|near|short)\s+`)
	stackHSuffix    = regexp.MustCompile(`\b([0-9][0-9A-Fa-f]*)[hH]\b`)
	stackCharset    = regexp.MustCompile(`^[0-9A-Fa-fxX+\-*()<>&| \t]+$`)
	stackReserve    = []struct {
		kind string
		re   *regexp.Regexp
	}{
		{"sub", regexp.MustCompile(`(?mi)\bsub\s+esp\s*,\s*(.*?)\s*$`)},
		{"add", regexp.MustCompile(`(?mi)\badd\s+esp\s*,\s*(.*?)\s*$`)},
		{"lea", regexp.MustCompile(`(?mi)\blea\s+esp\s*,\s*\[\s*esp\s*-\s*(.*?)\s*\]`)},
	}
)

// stackSite is one stack instruction.
type stackSite struct {
	Path  string
	Line  int
	Func  string
	N     int64
	Const bool // N is a constant byte count
	Text  string
}

// stripCode blanks comments and string/char literals to spaces (newlines kept, so offsets map to lines). asm
// comments run from ; to the end of the line; C comments are /* */ and //.
func stripCode(text string, asm bool) string {
	t := []byte(text)
	n := len(t)
	out := make([]byte, 0, n)
	blank := func(b []byte) {
		for _, c := range b {
			if c == '\n' {
				out = append(out, '\n')
			} else {
				out = append(out, ' ')
			}
		}
	}
	for i := 0; i < n; {
		c := t[i]
		if !asm && c == '/' && i+1 < n && t[i+1] == '*' {
			j := strings.Index(text[i+2:], "*/")
			end := n
			if j >= 0 {
				end = i + 2 + j + 2
			}
			blank(t[i:end])
			i = end
			continue
		}
		if (!asm && c == '/' && i+1 < n && t[i+1] == '/') || (asm && c == ';') {
			j := i
			for j < n && t[j] != '\n' {
				j++
			}
			blank(t[i:j])
			i = j
			continue
		}
		if c == '"' || c == '\'' {
			j := i + 1
			for j < n && t[j] != c && t[j] != '\n' {
				if !asm && t[j] == '\\' {
					j += 2
				} else {
					j++
				}
			}
			if j > n {
				j = n
			}
			end := j
			if j < n && t[j] == c {
				end = j + 1
			}
			out = append(out, c)
			for k := 0; k < j-i-1; k++ {
				out = append(out, ' ')
			}
			if end > j {
				out = append(out, c)
			}
			i = end
			continue
		}
		out = append(out, c)
		i++
	}
	return string(out)
}

type asmLabel struct {
	At   int
	Name string
}

// asmLabels finds `^([A-Za-z_]\w*)\s*:` (multi-line) in stripped text.
func asmLabels(t string) []asmLabel {
	var out []asmLabel
	n := len(t)
	for i := 0; i < n; {
		bol := i == 0 || t[i-1] == '\n'
		if bol && (t[i] == '_' || (t[i] >= 'a' && t[i] <= 'z') || (t[i] >= 'A' && t[i] <= 'Z')) {
			j := i + 1
			for j < n && isASCIIWord(t[j]) {
				j++
			}
			k := j
			for k < n && (t[k] == ' ' || t[k] == '\t' || t[k] == '\n' || t[k] == '\v' || t[k] == '\f' || t[k] == '\r') {
				k++
			}
			if k < n && t[k] == ':' {
				out = append(out, asmLabel{i, t[i:j]})
				i = k + 1
				continue
			}
		}
		i++
	}
	return out
}

func labelAt(ls []asmLabel, p int) string {
	name := "<top>"
	for _, l := range ls {
		if l.At > p {
			break
		}
		name = l.Name
	}
	return name
}

// --- Python-literal constant expressions (the former check parsed them with ast) ---

type tokKind int

const (
	tkInt tokKind = iota
	tkNotInt
	tkOp
)

type stackTok struct {
	k  tokKind
	v  int64
	op string
}

func isDig(c byte, radix int) bool {
	switch {
	case c >= '0' && c <= '9':
		return int(c-'0') < radix
	case c >= 'a' && c <= 'f':
		return radix == 16
	case c >= 'A' && c <= 'F':
		return radix == 16
	}
	return false
}

func parseRadix(s string, radix int) (int64, bool) {
	var v int64
	for i := 0; i < len(s); i++ {
		d := int64(s[i])
		switch {
		case d >= '0' && d <= '9':
			d -= '0'
		case d >= 'a' && d <= 'f':
			d = d - 'a' + 10
		default:
			d = d - 'A' + 10
		}
		if v > (1<<63-1-d)/int64(radix) {
			return 0, false
		}
		v = v*int64(radix) + d
	}
	return v, true
}

// stackTokenize is Python's tokenizer on the operand charset; ok is false on a syntax error.
func stackTokenize(t string) ([]stackTok, bool) {
	n := len(t)
	ident := func(k int) bool { return k < n && isASCIIWord(t[k]) }
	var out []stackTok
	for i := 0; i < n; {
		ch := t[i]
		switch {
		case ch == ' ' || ch == '\t':
			i++
		case ch >= '0' && ch <= '9':
			s := i
			if ch == '0' && i+1 < n && (t[i+1] == 'x' || t[i+1] == 'X' || t[i+1] == 'b' || t[i+1] == 'B') {
				radix := 2
				if t[i+1] == 'x' || t[i+1] == 'X' {
					radix = 16
				}
				i += 2
				ds := i
				for i < n && isDig(t[i], radix) {
					i++
				}
				if i == ds || ident(i) {
					return nil, false
				}
				if v, ok := parseRadix(t[ds:i], radix); ok {
					out = append(out, stackTok{k: tkInt, v: v})
				} else {
					out = append(out, stackTok{k: tkNotInt})
				}
				continue
			}
			for i < n && t[i] >= '0' && t[i] <= '9' {
				i++
			}
			if i < n && (t[i] == 'e' || t[i] == 'E') {
				k := i + 1
				if k < n && (t[k] == '+' || t[k] == '-') {
					k++
				}
				ds := k
				for k < n && t[k] >= '0' && t[k] <= '9' {
					k++
				}
				if k == ds || ident(k) {
					return nil, false
				}
				i = k
				out = append(out, stackTok{k: tkNotInt})
				continue
			}
			if ident(i) {
				return nil, false
			}
			digits := t[s:i]
			if digits[0] == '0' && strings.Trim(digits, "0") != "" {
				return nil, false
			}
			if v, ok := parseRadix(digits, 10); ok {
				out = append(out, stackTok{k: tkInt, v: v})
			} else {
				out = append(out, stackTok{k: tkNotInt})
			}
		case ch == '_' || (ch >= 'a' && ch <= 'z') || (ch >= 'A' && ch <= 'Z'):
			for ident(i) {
				i++
			}
			out = append(out, stackTok{k: tkNotInt})
		default:
			op := ""
			if i+1 < n {
				switch t[i : i+2] {
				case "<<":
					op = "<<"
				case ">>":
					op = ">>"
				case "**":
					op = "**"
				case "<>":
					return nil, false
				}
			}
			if op == "" {
				switch ch {
				case '+', '-', '*', '(', ')', '<', '>', '&', '|':
					op = string(ch)
				default:
					return nil, false
				}
			}
			i += len(op)
			out = append(out, stackTok{k: tkOp, op: op})
		}
	}
	return out, true
}

// stackEval is a recursive-descent reader of Python's expression grammar restricted to the operand charset: ints,
// unary + -, binary + - * << >> & |; anything else (names, floats, comparisons, **, a shift outside 0..32, a
// result above 2**40 in magnitude) is not a constant.
type stackEval struct {
	t []stackTok
	p int
}

func (e *stackEval) eat(op string) bool {
	if e.p < len(e.t) && e.t[e.p].k == tkOp && e.t[e.p].op == op {
		e.p++
		return true
	}
	return false
}

func absI(v int64) int64 {
	if v < 0 {
		return -v
	}
	return v
}

func stackBin(op string, a, b int64) (int64, bool) {
	const lim = int64(1) << 62
	var v int64
	switch op {
	case "+", "-", "*":
		if absI(a) > lim || absI(b) > lim {
			return 0, false
		}
		switch op {
		case "+":
			v = a + b
		case "-":
			v = a - b
		default:
			if a != 0 && absI(b) > (int64(1)<<40)/absI(a) {
				return 0, false
			}
			v = a * b
		}
	case "&":
		v = a & b
	case "|":
		v = a | b
	default:
		if b < 0 || b > 32 {
			return 0, false
		}
		if op == "<<" {
			if absI(a) > (int64(1)<<40)>>uint(b) {
				return 0, false
			}
			v = a << uint(b)
		} else {
			v = a >> uint(b)
		}
	}
	if absI(v) > int64(1)<<40 {
		return 0, false
	}
	return v, true
}

func (e *stackEval) comparison() (int64, bool) {
	v, ok := e.level(0)
	if !ok {
		return 0, false
	}
	if e.eat("<") || e.eat(">") {
		e.level(0)
		return 0, false
	}
	return v, true
}

var stackLevels = [][]string{{"|"}, {"&"}, {"<<", ">>"}, {"+", "-"}, {"*"}}

func (e *stackEval) level(l int) (int64, bool) {
	if l == len(stackLevels) {
		return e.factor()
	}
	v, ok := e.level(l + 1)
	if !ok {
		return 0, false
	}
outer:
	for {
		for _, op := range stackLevels[l] {
			if e.eat(op) {
				r, ok := e.level(l + 1)
				if !ok {
					return 0, false
				}
				if v, ok = stackBin(op, v, r); !ok {
					return 0, false
				}
				continue outer
			}
		}
		return v, true
	}
}

func (e *stackEval) factor() (int64, bool) {
	if e.eat("-") {
		v, ok := e.factor()
		return -v, ok
	}
	if e.eat("+") {
		return e.factor()
	}
	v, ok := e.atom()
	if !ok {
		return 0, false
	}
	if e.eat("**") {
		e.factor()
		return 0, false
	}
	return v, true
}

func (e *stackEval) atom() (int64, bool) {
	if e.p >= len(e.t) {
		return 0, false
	}
	t := e.t[e.p]
	switch {
	case t.k == tkInt:
		e.p++
		return t.v, true
	case t.k == tkOp && t.op == "(":
		e.p++
		v, ok := e.comparison()
		if !ok || !e.eat(")") {
			return 0, false
		}
		return v, true
	}
	return 0, false
}

// stackLiteral is the int a constant operand spells (size prefix allowed); ok is false when it is not a constant.
func stackLiteral(text string) (int64, bool) {
	t := stackSizePrefix.ReplaceAllString(pyStrip(text), "")
	t = stackHSuffix.ReplaceAllString(t, "0x${1}")
	if t == "" || !stackCharset.MatchString(t) {
		return 0, false
	}
	toks, ok := stackTokenize(t)
	if !ok {
		return 0, false
	}
	e := &stackEval{t: toks}
	v, ok := e.comparison()
	if !ok || e.p != len(toks) {
		return 0, false
	}
	return v, true
}

// stackReservation is the bytes one stack instruction reserves.
func stackReservation(kind, operand string) (int64, bool) {
	v, ok := stackLiteral(operand)
	if !ok {
		return 0, false
	}
	if kind == "add" {
		if v < 0 {
			return -v, true
		}
		return 0, true
	}
	if v < 0 {
		return 0, true
	}
	return v, true
}

// stackSites lists every stack instruction of the given asm files, in file, kind, position order.
func stackSites(ctx context.Context, t *fileTree, files []string) ([]stackSite, error) {
	if err := t.Prefetch(ctx, files); err != nil {
		return nil, err
	}
	var out []stackSite
	for _, rel := range files {
		src, err := t.Text(ctx, rel)
		if err != nil {
			return nil, err
		}
		text := stripCode(src, true)
		labels := asmLabels(text)
		for _, r := range stackReserve {
			for _, m := range r.re.FindAllStringSubmatchIndex(text, -1) {
				op := text[m[2]:m[3]]
				n, ok := stackReservation(r.kind, op)
				out = append(out, stackSite{Path: rel, Line: lineOf(text, m[0]), Func: labelAt(labels, m[0]), N: n, Const: ok, Text: r.kind + " " + op})
			}
		}
	}
	return out, nil
}

// pathFuncAllow is a `path:function reason` allowlist (stack_baseline.txt): key to reason, plus the bad lines.
type pathFuncAllow struct {
	Allow map[string]string
	Bad   []badLine
}

type badLine struct {
	No   int
	Text string
}

func parsePathFuncAllow(text string) pathFuncAllow {
	out := pathFuncAllow{Allow: map[string]string{}}
	for i, line := range strings.Split(text, "\n") {
		s := pyStrip(line)
		if s == "" || strings.HasPrefix(s, "#") {
			continue
		}
		key, reason, _ := strings.Cut(s, " ")
		reason = pyStrip(reason)
		if !strings.Contains(key, ":") || reason == "" {
			out.Bad = append(out.Bad, badLine{i + 1, s})
		} else {
			out.Allow[key] = reason
		}
	}
	return out
}

// judgeStack returns the findings for the sites against the baseline text.
func judgeStack(sites []stackSite, baseline string) []Finding {
	al := parsePathFuncAllow(baseline)
	var out []Finding
	for _, b := range al.Bad {
		out = append(out, Finding{File: stackBaseline, Line: b.No, Rule: "stack",
			Msg: "needs `path:function reason`: " + b.Text, Fix: "write the line as `path:function reason`, or delete it"})
	}
	var offenders []stackSite
	for _, s := range sites {
		if s.Const && s.N <= stackMax {
			continue
		}
		offenders = append(offenders, s)
	}
	sort.SliceStable(offenders, func(i, j int) bool {
		if offenders[i].Path != offenders[j].Path {
			return offenders[i].Path < offenders[j].Path
		}
		return offenders[i].Line < offenders[j].Line
	})
	for _, s := range offenders {
		if _, ok := al.Allow[s.Path+":"+s.Func]; ok {
			continue
		}
		fix := fmt.Sprintf("move the locals to a static buffer, or allowlist `%s:%s <reason>` in %s", s.Path, s.Func, stackBaseline)
		msg := fmt.Sprintf("in %s: stack operand is not a constant (%s)", s.Func, s.Text)
		if s.Const {
			msg = fmt.Sprintf("in %s: stack reservation of %d bytes (%s), limit %d", s.Func, s.N, s.Text, stackMax)
		}
		out = append(out, Finding{File: s.Path, Line: s.Line, Rule: "stack", Msg: msg, Fix: fix})
	}
	return out
}

func checkStack(ctx context.Context, e *Env) ([]Finding, error) {
	t, err := treeOf(ctx, e)
	if err != nil {
		return nil, err
	}
	sites, err := stackSites(ctx, t, t.Under("src", ".asm", ".inc"))
	if err != nil {
		return nil, err
	}
	base := ""
	if t.set[stackBaseline] {
		if base, err = t.Text(ctx, stackBaseline); err != nil {
			return nil, err
		}
	}
	fs, err := shrinkGuard(ctx, e, "stack", stackBaseline, base, t.set[stackBaseline])
	if err != nil {
		return nil, err
	}
	return append(fs, judgeStack(sites, base)...), nil
}
