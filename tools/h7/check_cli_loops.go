package main

import (
	"path/filepath"
	"regexp"
	"strings"
)

var (
	reCLI    = regexp.MustCompile(`\bcli\b`)
	reCLIEnd = regexp.MustCompile(`\b(sti|popfd|popfl|iretd|iret|hlt)\b`)
	reAsmLbl = regexp.MustCompile(`^\s*([A-Za-z_.][A-Za-z0-9_.$]*)\s*:`)
	reAsmBr  = regexp.MustCompile(`\b(j[a-z]{1,3}|loop[a-z]{0,2})\s+([A-Za-z_.][A-Za-z0-9_.$]*)`)
	reCLoop  = regexp.MustCompile(`\b(for|while)\s*\(`)
	reCBound = regexp.MustCompile(`(--|-\s*1|<|<=|sizeof|\b0x[0-9a-fA-F]+\b)`)
)

// scanCLILoops checks asm/S and C source text for suspicious unbounded loops
// while IF=0 (between cli and sti/popfd/popfl/iretd/hlt). Returns one-line findings.
func scanCLILoops(path, text string) []string {
	ext := strings.ToLower(filepath.Ext(path))
	isAsm := ext == ".asm" || ext == ".s"
	var out []string
	inCLI, cliLine := false, 0
	labels := map[string]bool{}
	for i, raw := range strings.Split(strings.ReplaceAll(text, "\r\n", "\n"), "\n") {
		lineNo := i + 1
		l := raw
		if isAsm {
			if k := strings.IndexAny(l, ";"); k >= 0 {
				l = l[:k]
			}
			if k := strings.Index(l, "//"); k >= 0 {
				l = l[:k]
			}
		} else if k := strings.Index(l, "//"); k >= 0 {
			l = l[:k]
		}
		if strings.TrimSpace(l) == "" {
			continue
		}
		if reCLI.MatchString(l) {
			inCLI, cliLine = true, lineNo
			labels = map[string]bool{}
			if reCLIEnd.MatchString(l) {
				inCLI = false
			}
			continue
		}
		if !inCLI {
			continue
		}
		if reCLIEnd.MatchString(l) {
			inCLI = false
			continue
		}
		if isAsm {
			if m := reAsmLbl.FindStringSubmatch(l); m != nil {
				labels[m[1]] = true
			}
			if m := reAsmBr.FindStringSubmatch(l); m != nil && labels[m[2]] {
				if strings.Contains(l, "in ") || strings.Contains(l, "inb") || strings.Contains(l, "inw") || m[1] == "jmp" {
					out = append(out, ef("%s:%d: backward branch %s %s inside cli window (cli at line %d)", path, lineNo, m[1], m[2], cliLine).Error())
				}
			}
		} else if reCLoop.MatchString(l) && !reCBound.MatchString(l) {
			out = append(out, ef("%s:%d: potentially unbounded loop inside cli window (cli at line %d)", path, lineNo, cliLine).Error())
		}
	}
	return out
}
