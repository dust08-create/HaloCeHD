package main

import (
	"context"
	"fmt"
	"path/filepath"
	"regexp"
	"strings"
)

var (
	reCLI        = regexp.MustCompile(`\bcli\b`)
	reCLIEnd     = regexp.MustCompile(`\b(sti|popfd|popfl|iretd|iret|hlt)\b`)
	reAsmLbl     = regexp.MustCompile(`^\s*([A-Za-z_.][A-Za-z0-9_.$]*)\s*:`)
	reAsmBr      = regexp.MustCompile(`\b(j[a-z]{1,3}|loop[a-z]{0,2})\s+([A-Za-z_.][A-Za-z0-9_.$]*)`)
	reAsmCounter = regexp.MustCompile(`\b(mov\s+e?cx\s*,\s*(?:0x[0-9a-fA-F]+|\d+))\b`)
	reCLoop      = regexp.MustCompile(`\b(for|while)\s*\(`)
	reCInf       = regexp.MustCompile(`\bwhile\s*\(\s*(?:1|true)\s*\)|\bfor\s*\(\s*;\s*;\s*\)`)
	reCMaskHex   = regexp.MustCompile(`[&|]\s*0x[0-9a-fA-F]+\b`)
	reCBound     = regexp.MustCompile(`(--|-\s*1|<|<=|sizeof)`)
)

// cliLoopAllow lists pre-existing known-safe cli sites (shrink-only).
var cliLoopAllow = map[string]bool{
	"src/kern.c:110":                                  true, // terminal cli; hlt
	"src/kern.c:263":                                  true, // noreturn handoff into rl_kexec
	"src/dev/swap_hw.c:182":                           true, // hw_irq_off helper
	"src/ui_inject.c:343":                             true, // ui_wp_off; hook popfd restores IF
	"oxos/kernel/src/arch/quick_reboot.S:7":           true, // noreturn quick-reboot entry
	"oxos/kernel/src/core/bugcheck.cpp:26":            true, // noreturn KeBugCheckEx
	"oxos/kernel/src/core/exceptions.cpp:269":         true, // exception epilogue before iret
	"oxos/kernel/src/core/interrupts.cpp:46":          true, // exit contract: interrupts disabled on entry and exit
	"oxos/kernel/src/core/interrupts.cpp:298":         true, // exit contract: interrupts disabled on entry and exit
	"oxos/kernel/src/core/startup.cpp:232":            true, // terminal cli; halt loop
	"oxos/kernel/src/titles/kernel_from_disk.cpp:329": true, // noreturn handoff into disk-kernel trampoline
	"oxos/kernel/src/titles/title_tracer.cpp:32":      true, // bounded 128-slot scan closed by popfl
}

func init() {
	registerCheck(&Check{
		ID:    "cli-loops",
		Short: "no unbounded loops or unclosed windows inside cli",
		Rule:  "#763",
		Core:  true,
		Inputs: []string{
			"src/**/*.c", "src/**/*.cpp", "src/**/*.h", "src/**/*.asm", "src/**/*.S",
			"oxos/kernel/src/**/*.c", "oxos/kernel/src/**/*.cpp", "oxos/kernel/src/**/*.h", "oxos/kernel/src/**/*.asm", "oxos/kernel/src/**/*.S",
		},
		Run: checkCLILoops,
	})
}

func checkCLILoops(ctx context.Context, e *Env) ([]Finding, error) {
	paths, err := gatePaths(ctx, e)
	if err != nil {
		return nil, err
	}
	bodies, err := e.ReadMany(ctx, paths)
	if err != nil {
		return nil, err
	}
	var out []Finding
	for i, p := range paths {
		ext := strings.ToLower(filepath.Ext(p))
		switch ext {
		case ".c", ".cpp", ".h", ".asm", ".s":
		default:
			continue
		}
		if !strings.HasPrefix(filepath.ToSlash(p), "src/") && !strings.HasPrefix(filepath.ToSlash(p), "oxos/kernel/src/") {
			continue
		}
		b := bodies[i]
		if len(b) == 0 {
			continue
		}
		for _, msg := range scanCLILoops(p, string(b)) {
			out = append(out, Finding{
				File: p,
				Rule: "#763",
				Msg:  msg,
				Fix:  "bound the loop with a finite limit (or add // cli-bounded: / ; cli-bounded: with justification) and close cli with sti/popfd/popfl/iretd/iret/hlt",
			})
		}
	}
	return out, nil
}

// scanCLILoops checks asm/S and C/C++ source text for suspicious unbounded loops
// or unclosed cli windows (between cli and sti/popfd/popfl/iretd/iret/hlt).
// Returns one-line findings.
func scanCLILoops(path, text string) []string {
	normPath := filepath.ToSlash(path)
	ext := strings.ToLower(filepath.Ext(path))
	isAsm := ext == ".asm" || ext == ".s"
	var out []string
	inCLI, cliLine, cliAllowed := false, 0, false
	inBlockComment := false
	hasAsmCounter := false
	labels := map[string]bool{}
	for i, raw := range strings.Split(strings.ReplaceAll(text, "\r\n", "\n"), "\n") {
		lineNo := i + 1
		key := fmt.Sprintf("%s:%d", normPath, lineNo)
		lineBounded := strings.Contains(raw, "cli-bounded:")
		l := raw
		if isAsm {
			if k := strings.IndexAny(l, ";"); k >= 0 {
				l = l[:k]
			}
			if k := strings.Index(l, "//"); k >= 0 {
				l = l[:k]
			}
		} else {
			l, inBlockComment = stripCComments(l, inBlockComment)
		}
		if strings.TrimSpace(l) == "" {
			continue
		}
		if reCLI.MatchString(l) {
			if cliLoopAllow[key] {
				inCLI = false
				continue
			}
			inCLI = true
			cliLine = lineNo
			cliAllowed = lineBounded
			hasAsmCounter = false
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
		if cliLoopAllow[key] || lineBounded {
			continue
		}
		if isAsm {
			if m := reAsmLbl.FindStringSubmatch(l); m != nil {
				labels[m[1]] = true
			}
			if reAsmCounter.MatchString(l) {
				hasAsmCounter = true
			}
			if m := reAsmBr.FindStringSubmatch(l); m != nil && labels[m[2]] {
				isLoopOp := strings.HasPrefix(m[1], "loop")
				if !(isLoopOp && hasAsmCounter) {
					out = append(out, ef("%s:%d: backward branch %s %s inside cli window (cli at line %d)", path, lineNo, m[1], m[2], cliLine).Error())
				}
			}
		} else {
			cleaned := reCMaskHex.ReplaceAllString(l, "")
			if reCInf.MatchString(cleaned) {
				out = append(out, ef("%s:%d: unbounded loop inside cli window (cli at line %d)", path, lineNo, cliLine).Error())
			} else if reCLoop.MatchString(cleaned) && !reCBound.MatchString(cleaned) {
				out = append(out, ef("%s:%d: potentially unbounded loop inside cli window (cli at line %d)", path, lineNo, cliLine).Error())
			}
		}
	}
	if inCLI && !cliAllowed {
		out = append(out, ef("%s:%d: unclosed cli window (no matching sti/popfd/popfl/iretd/iret/hlt)", path, cliLine).Error())
	}
	return out
}

// stripCComments removes // line comments and /* ... */ block comments from a single
// C/C++/header line, carrying block-comment state across lines. It tracks string and
// char literals (with backslash escapes) so comment delimiters inside literals are
// ignored, and replaces each block comment with a single space so adjacent tokens
// never concatenate.
func stripCComments(line string, inBlock bool) (string, bool) {
	var b strings.Builder
	b.Grow(len(line))
	inStr, inChar, esc := false, false, false
	for i := 0; i < len(line); {
		c := line[i]
		if inBlock {
			if c == '*' && i+1 < len(line) && line[i+1] == '/' {
				inBlock = false
				b.WriteByte(' ')
				i += 2
			} else {
				i++
			}
			continue
		}
		if inStr {
			b.WriteByte(c)
			if esc {
				esc = false
			} else if c == '\\' {
				esc = true
			} else if c == '"' {
				inStr = false
			}
			i++
			continue
		}
		if inChar {
			b.WriteByte(c)
			if esc {
				esc = false
			} else if c == '\\' {
				esc = true
			} else if c == '\'' {
				inChar = false
			}
			i++
			continue
		}
		if c == '/' && i+1 < len(line) && line[i+1] == '/' {
			break
		}
		if c == '/' && i+1 < len(line) && line[i+1] == '*' {
			inBlock = true
			b.WriteByte(' ')
			i += 2
			continue
		}
		if c == '"' {
			inStr = true
		} else if c == '\'' {
			inChar = true
		}
		b.WriteByte(c)
		i++
	}
	return b.String(), inBlock
}
