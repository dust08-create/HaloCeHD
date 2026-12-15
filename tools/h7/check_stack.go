package main

import (
	"context"
	"fmt"
	"regexp"
	"slices"
	"sort"
	"strconv"
	"strings"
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

// stripCode blanks comments and string/char literals to spaces (newlines kept, so offsets map to lines); the quotes stay. asm
// comments run from ; to the end of the line; C comments are /* */ and //, and a backslash escapes inside a literal.
func stripCode(text string, asm bool) string {
	re := stackStripC
	if asm {
		re = stackStripAsm
	}
	return re.ReplaceAllStringFunc(text, func(s string) string {
		if c := s[0]; c != '"' && c != '\'' {
			return sxBlank(s)
		}
		if n := len(s); n > 1 && s[n-1] == s[0] {
			return s[:1] + sxBlank(s[1:n-1]) + s[n-1:]
		}
		return s[:1] + sxBlank(s[1:])
	})
}

var (
	stackStripC   = regexp.MustCompile(`(?s)/\*.*?(?:\*/|\z)|//[^\n]*|"(?:\\.|[^"\\\n])*"?|'(?:\\.|[^'\\\n])*'?`)
	stackStripAsm = regexp.MustCompile(`;[^\n]*|"[^"\n]*"?|'[^'\n]*'?`)
)

type asmLabel struct {
	At   int
	Name string
}

// asmLabels finds `^([A-Za-z_]\w*)\s*:` (multi-line) in stripped text.
func asmLabels(t string) []asmLabel {
	var out []asmLabel
	for _, m := range regexp.MustCompile(`(?m)^([A-Za-z_]\w*)\s*:`).FindAllStringSubmatchIndex(t, -1) {
		out = append(out, asmLabel{m[0], t[m[2]:m[3]]})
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

// --- constant operands: ints, unary + -, binary + - * << >> & | and parentheses; anything else (a name, a float, **, a
// comparison, a number with a letter or underscore stuck to it, a leading zero, a shift outside 0..32, a result above
// 2**40 in magnitude) is not a constant ---

var stackTokRe = regexp.MustCompile(`^(?:0[xX][0-9A-Fa-f]+|0[bB][01]+|[0-9]+|<<|>>|[-+*()&|])`)

var stackLevels = [][]string{{"|"}, {"&"}, {"<<", ">>"}, {"+", "-"}, {"*"}}

// stackTokens splits an operand into numbers and operators; ok is false on anything else.
func stackTokens(t string) (out []string, ok bool) {
	for s := strings.TrimLeft(t, " \t"); s != ""; s = strings.TrimLeft(s, " \t") {
		m := stackTokRe.FindString(s)
		if m == "" || m[0] >= '0' && m[0] <= '9' && len(s) > len(m) && isASCIIWord(s[len(m)]) || len(m) > 1 && m[0] == '0' && m[1] >= '0' && m[1] <= '9' && strings.Trim(m, "0") != "" {
			return nil, false
		}
		out, s = append(out, m), s[len(m):]
	}
	return out, true
}

type stackP struct {
	t []string
	i int
}

func (p *stackP) bin(l int) (int64, bool) {
	if l == len(stackLevels) {
		return p.unary()
	}
	v, ok := p.bin(l + 1)
	for ok && p.i < len(p.t) && slices.Contains(stackLevels[l], p.t[p.i]) {
		op, r := p.t[p.i], int64(0)
		p.i++
		if r, ok = p.bin(l + 1); ok {
			v, ok = stackBin(op, v, r)
		}
	}
	return v, ok
}

func (p *stackP) unary() (int64, bool) {
	if p.i >= len(p.t) {
		return 0, false
	}
	s := p.t[p.i]
	p.i++
	switch s {
	case "-":
		v, ok := p.unary()
		return -v, ok
	case "+":
		return p.unary()
	case "(":
		v, ok := p.bin(0)
		if ok = ok && p.i < len(p.t) && p.t[p.i] == ")"; ok {
			p.i++
		}
		return v, ok
	}
	v, err := strconv.ParseInt(s, 0, 64)
	return v, err == nil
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

// stackLiteral is the int a constant operand spells (size prefix allowed); ok is false when it is not a constant.
func stackLiteral(text string) (int64, bool) {
	t := stackSizePrefix.ReplaceAllString(pyStrip(text), "")
	t = stackHSuffix.ReplaceAllString(t, "0x${1}")
	if t == "" || !stackCharset.MatchString(t) {
		return 0, false
	}
	toks, ok := stackTokens(t)
	if !ok {
		return 0, false
	}
	p := &stackP{t: toks}
	v, ok := p.bin(0)
	return v, ok && p.i == len(toks)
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
