package main

import (
	"fmt"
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

// A nasm listing line is "<line> <addr8> <bytes> <source>": the bytes follow the address after exactly one space, a line
// without bytes (a label, an equ) has blanks there. lstAddr matches every line that has an address.
var lstLine = regexp.MustCompile(`^\s*\d+ ([0-9A-F]{8}) ([0-9A-F\[\]()\-]+)(?:\s+(.*))?$`)
var lstAddr = regexp.MustCompile(`^\s*\d+ ([0-9A-F]{8})\b`)
var lstMacro = regexp.MustCompile(`^<\d+>\s*`)
var lstLabel = regexp.MustCompile(`^[%A-Za-z_.$?@][%\w.$#@~?]*:\s*`)

// asmDataWord: the directives whose bytes are data, not instructions.
var asmDataWord = map[string]bool{"db": true, "dw": true, "dd": true, "dq": true, "dt": true, "do": true, "dy": true, "dz": true,
	"times": true, "resb": true, "resw": true, "resd": true, "resq": true, "incbin": true, "align": true, "alignb": true}

// lstContinuation: a listing line with bytes and no source text carries the rest of the line above it (nasm cuts the
// bytes of a long instruction at 18 hex digits and ends them with "-").
func lstContinuation(src string) bool {
	return strings.TrimSpace(lstMacro.ReplaceAllString(strings.TrimSpace(src), "")) == ""
}

// asmIsData says whether a listing source text (macro marker and label dropped) is a data directive.
func asmIsData(src string) bool {
	src, _, _ = strings.Cut(src, ";")
	src = lstMacro.ReplaceAllString(strings.TrimSpace(src), "")
	src = lstLabel.ReplaceAllString(src, "")
	w := strings.Fields(strings.ToLower(src))
	return len(w) > 0 && asmDataWord[w[0]]
}

// asmCodeChunks is every instruction line of a nasm listing with the bytes nasm emitted for it, from the cave's own
// bytes (a listing cuts long lines): "<va hex>\t<code hex>\t<source>". A line's bytes run from its address to the next
// address of the listing, never past end (the asm part ends at asm_end). Data directives are left out; everything else
// the asm part holds is judged by the isa check, whatever registers its source names (a %define can hide xmm0).
func asmCodeChunks(lst string, cave []byte, org, end int64) []byte {
	lines := strings.Split(strings.ReplaceAll(lst, "\r\n", "\n"), "\n")
	var b strings.Builder
	for i, l := range lines {
		m := lstLine.FindStringSubmatch(l)
		if m == nil || asmIsData(m[3]) || lstContinuation(m[3]) {
			continue
		}
		off, err := strconv.ParseInt(m[1], 16, 64)
		if err != nil {
			continue
		}
		stop := end
		for _, n := range lines[i+1:] {
			if nm := lstLine.FindStringSubmatch(n); nm != nil && lstContinuation(nm[3]) {
				continue // the rest of the bytes of this instruction, not a new line
			}
			if a := lstAddr.FindStringSubmatch(n); a != nil {
				if v, err := strconv.ParseInt(a[1], 16, 64); err == nil && v > off {
					stop = min(stop, v)
					break
				}
			}
		}
		if stop > int64(len(cave)) {
			stop = int64(len(cave))
		}
		if off >= stop {
			continue
		}
		fmt.Fprintf(&b, "%x\t%X\t%s\n", org+off, cave[off:stop], strings.TrimSpace(m[3]))
	}
	if b.Len() == 0 {
		return nil
	}
	return []byte(b.String())
}
