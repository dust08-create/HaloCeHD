package main

import (
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
)

// What a build leaves for the gate's image checks (#749): the dependency files of gcc and nasm (-MD: every file the
// build opened, for the folders check) and the asm lines that touch an mm or xmm register (nasm -l, for the isa check).
// Both are text, small, and stored in the build cache next to the xbe.

// parseDepFile reads one make-style dependency file ("target: dep dep \" lines) and returns the dependencies as
// sorted, unique lines relative to root with forward slashes. A missing file is nil (nasm writes none for a build that
// opens nothing else).
func parseDepFile(root, path string) []byte {
	b, err := os.ReadFile(path)
	if err != nil {
		return nil
	}
	return depLines(root, string(b))
}

func depLines(root, text string) []byte {
	text = strings.ReplaceAll(text, "\r\n", "\n")
	text = strings.ReplaceAll(text, "\\\n", " ")
	var deps []string
	for _, rule := range strings.Split(text, "\n") {
		// the target ends at the first ": " (a drive letter's colon is followed by a slash)
		_, rest, ok := strings.Cut(rule, ": ")
		if !ok {
			continue
		}
		for _, f := range splitDeps(rest) {
			deps = append(deps, relTo(root, f))
		}
	}
	return joinDeps(nil, []byte(strings.Join(deps, "\n")))
}

// splitDeps splits on spaces; a backslash-escaped space belongs to the name.
func splitDeps(s string) []string {
	var out []string
	var cur strings.Builder
	flush := func() {
		if cur.Len() > 0 {
			out = append(out, cur.String())
			cur.Reset()
		}
	}
	for i := 0; i < len(s); i++ {
		switch {
		case s[i] == '\\' && i+1 < len(s) && s[i+1] == ' ':
			cur.WriteByte(' ')
			i++
		case s[i] == ' ' || s[i] == '\t':
			flush()
		default:
			cur.WriteByte(s[i])
		}
	}
	flush()
	return out
}

// relTo is p relative to root, slash form (the compare ignores case: a Windows path may differ in case only).
func relTo(root, p string) string {
	p = strings.ReplaceAll(p, "\\", "/")
	r := strings.TrimRight(strings.ReplaceAll(root, "\\", "/"), "/") + "/"
	if len(p) > len(r) && strings.EqualFold(p[:len(r)], r) {
		p = p[len(r):]
	}
	for strings.HasPrefix(p, "./") {
		p = p[2:]
	}
	return p
}

// joinDeps merges two dependency lists into sorted, unique lines.
func joinDeps(a, b []byte) []byte {
	set := map[string]bool{}
	for _, l := range strings.Split(string(a)+"\n"+string(b), "\n") {
		if l = strings.TrimSpace(l); l != "" {
			set[l] = true
		}
	}
	out := make([]string, 0, len(set))
	for l := range set {
		out = append(out, l)
	}
	sort.Strings(out)
	if len(out) == 0 {
		return nil
	}
	return []byte(strings.Join(out, "\n") + "\n")
}

// cDeps merges every *.d file gcc wrote into the C module's build directory.
func cDeps(root, gdir string) []byte {
	fs, _ := filepath.Glob(filepath.Join(gdir, "*.d"))
	var all []byte
	for _, f := range fs {
		all = joinDeps(all, parseDepFile(root, f))
	}
	return all
}

var lstLine = regexp.MustCompile(`^\s*\d+\s+([0-9A-F]{8})\s+([0-9A-F]+)\s+(.*)$`)
var simdOperand = regexp.MustCompile(`(?i)\b(xmm\d|mm\d)\b`)

// simdLines keeps the lines of a nasm listing that name an mm or xmm register: "<va hex>\t<code hex>\t<source>". The
// code bytes are what nasm emitted for the line; the isa check decodes them (the same selection as the retired
// tools/check_isa.py, so the two read the same lines).
func simdLines(lst string, org int64) []byte {
	var b strings.Builder
	for _, l := range strings.Split(strings.ReplaceAll(lst, "\r\n", "\n"), "\n") {
		m := lstLine.FindStringSubmatch(l)
		if m == nil {
			continue
		}
		code, _, _ := strings.Cut(m[3], ";") // a register named in a comment is not an instruction
		if !simdOperand.MatchString(code) {
			continue
		}
		off, err := strconv.ParseInt(m[1], 16, 64)
		if err != nil {
			continue
		}
		b.WriteString(hexs(org+off) + "\t" + m[2] + "\t" + strings.TrimSpace(m[3]) + "\n")
	}
	if b.Len() == 0 {
		return nil
	}
	return []byte(b.String())
}
