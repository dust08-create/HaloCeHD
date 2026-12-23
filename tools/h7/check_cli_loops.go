package main

import (
	P "path/filepath"
	S "strings"
)

var (
	reCLI        = sxRe(`\bcli\b`)
	reCLIEnd     = sxRe(`\b(sti|popfd|popfl|iretd|iret|hlt)\b`)
	reAsmLbl     = sxRe(`^\s*([A-Za-z_.][A-Za-z0-9_.$]*)\s*:`)
	reAsmBr      = sxRe(`\b(j[a-z]{1,3}|loop[a-z]{0,2})\s+([A-Za-z_.][A-Za-z0-9_.$]*)`)
	reAsmCall    = sxRe(`\bcall\b`)
	reAsmCounter = sxRe(`\b(mov\s+e?cx\s*,\s*(?:0x[0-9a-fA-F]+|\d+))\b`)
	reCLoop      = sxRe(`\b(for|while)\s*\(`)
	reCInf       = sxRe(`\bwhile\s*\(\s*(?:1|true)\s*\)|\bfor\s*\(\s*;\s*;\s*\)`)
	reCMaskHex   = sxRe(`[&|]\s*0x[0-9a-fA-F]+\b`)
	reCBound     = sxRe(`(--|-\s*1|<|<=|sizeof)`)
	reLiveMMIO   = sxRe(`(?i)0x(?:FD400[0-9a-f]{3}|FD0032[0-9a-f]{2}|FEF00[0-9a-f]{3})[ul]*\b`)
)

// cliLoopAllow lists pre-existing known-safe cli and cli-call sites (shrink-only).
var cliLoopAllow = map[string]bool{
	"src/kern.c:110": true, "src/kern.c:263": true, "src/dev/swap_hw.c:182": true, "src/ui_inject.c:343": true,
	"src/asm/30_res_modes.asm:372": true, "src/asm/30_res_modes.asm:374": true,
	"src/asm/31_present_pacing.asm:244": true, "src/asm/31_present_pacing.asm:246": true,
	"src/asm/32_res_switch.asm:131": true,
	"oxos/kernel/src/arch/entry.S:34": true, "oxos/kernel/src/arch/kernel_from_disk.S:80": true,
	"oxos/kernel/src/arch/quick_reboot.S:7": true, "oxos/kernel/src/core/bugcheck.cpp:26": true,
	"oxos/kernel/src/core/exceptions.cpp:269": true, "oxos/kernel/src/core/interrupts.cpp:46": true,
	"oxos/kernel/src/core/interrupts.cpp:298": true, "oxos/kernel/src/core/startup.cpp:232": true,
	"oxos/kernel/src/titles/kernel_from_disk.cpp:329": true, "oxos/kernel/src/titles/title_tracer.cpp:32": true,
}

// mmioAllow lists src/ files permitted to reference live PGRAPH/PFIFO/NVNet MMIO (shrink-only; else annotate mmio-safe:).
var mmioAllow = map[string]bool{
	"src/dev/ep_wd_gpu.h": true, "src/dev/rl.c": true, "src/dev/swap_hw.c": true,
	"src/kern.c": true, "src/res_switch.c": true,
}

func init() {
	registerCheck(&Check{
		ID:    "cli-loops",
		Short: "no unbounded loops, calls, unclosed cli windows, or unallowlisted live NV2A/NIC MMIO",
		Rule:  "#763",
		Core:  true,
		Inputs: sxStrs{
			"src/**/*.c", "src/**/*.cpp", "src/**/*.h", "src/**/*.asm", "src/**/*.S",
			"oxos/kernel/src/**/*.c", "oxos/kernel/src/**/*.cpp", "oxos/kernel/src/**/*.h", "oxos/kernel/src/**/*.asm", "oxos/kernel/src/**/*.S",
		},
		Run: checkCLILoops,
	})
}

func checkCLILoops(ctx xctx, e *Env) (sxFindings, error) {
	paths, err := gatePaths(ctx, e)
	if err != nil {
		return nil, err
	}
	bodies, err := e.ReadMany(ctx, paths)
	if err != nil {
		return nil, err
	}
	var out sxFindings
	for i, p := range paths {
		np, ext := P.ToSlash(p), xlo(P.Ext(p))
		if len(bodies[i]) == 0 || (!hp(np, "src/") && !hp(np, "oxos/kernel/src/")) ||
			(ext != ".c" && ext != ".cpp" && ext != ".h" && ext != ".asm" && ext != ".s") {
			continue
		}
		for _, msg := range scanCLILoops(p, string(bodies[i])) {
			out = append(out, Finding{
				File: p, Rule: "#763", Msg: msg,
				Fix: "bound loops/calls under cli (or annotate cli-bounded:), close cli with sti/popfd/popfl/iretd/iret/hlt, and avoid unallowlisted live NV2A/NIC MMIO (or annotate mmio-safe:)",
			})
		}
	}
	return out, nil
}

// scanCLILoops checks asm/S and C/C++ source text for unbounded loops, asm calls,
// unclosed cli windows, and unallowlisted live NV2A/NIC MMIO in src/.
func scanCLILoops(path, text string) sxStrs {
	np, ext := P.ToSlash(path), xlo(P.Ext(path))
	isAsm := ext == ".asm" || ext == ".s"
	checkMMIO := hp(np, "src/") && !mmioAllow[np]
	var out sxStrs
	inCLI, cliLine, cliAllowed, inBlk, hasCtr := false, 0, false, false, false
	var labels map[string]bool
	for i, raw := range S.Split(normNL(text), "\n") {
		ln := i + 1
		key, bounded := xsp("%s:%d", np, ln), S.Contains(raw, "cli-bounded:")
		l := raw
		if isAsm {
			l, _, _ = S.Cut(l, ";")
			l, _, _ = S.Cut(l, "//")
		} else {
			l, inBlk = stripCComments(l, inBlk)
		}
		if xtr(l) == "" {
			continue
		}
		if checkMMIO && !S.Contains(raw, "mmio-safe:") && reLiveMMIO.MatchString(l) {
			out = append(out, xsp("%s:%d: unallowlisted live NV2A/NIC MMIO access (use RAM notifier or annotate mmio-safe:)", path, ln))
		}
		if reCLI.MatchString(l) {
			if cliLoopAllow[key] {
				inCLI = false
				continue
			}
			inCLI, cliLine, cliAllowed, hasCtr, labels = !reCLIEnd.MatchString(l), ln, bounded, false, map[string]bool{}
			continue
		}
		if !inCLI {
			continue
		}
		if reCLIEnd.MatchString(l) {
			inCLI = false
			continue
		}
		if cliLoopAllow[key] || bounded {
			continue
		}
		if isAsm {
			if m := reAsmLbl.FindStringSubmatch(l); m != nil {
				labels[m[1]] = true
			}
			if reAsmCounter.MatchString(l) {
				hasCtr = true
			}
			if reAsmCall.MatchString(l) {
				out = append(out, xsp("%s:%d: call inside cli window (cli at line %d)", path, ln, cliLine))
			}
			if m := reAsmBr.FindStringSubmatch(l); m != nil && labels[m[2]] && !(hp(m[1], "loop") && hasCtr) {
				out = append(out, xsp("%s:%d: backward branch %s %s inside cli window (cli at line %d)", path, ln, m[1], m[2], cliLine))
			}
		} else {
			c := reCMaskHex.ReplaceAllString(l, "")
			if reCInf.MatchString(c) {
				out = append(out, xsp("%s:%d: unbounded loop inside cli window (cli at line %d)", path, ln, cliLine))
			} else if reCLoop.MatchString(c) && !reCBound.MatchString(c) {
				out = append(out, xsp("%s:%d: potentially unbounded loop inside cli window (cli at line %d)", path, ln, cliLine))
			}
		}
	}
	if inCLI && !cliAllowed {
		out = append(out, xsp("%s:%d: unclosed cli window (no matching sti/popfd/popfl/iretd/iret/hlt)", path, cliLine))
	}
	return out
}

// stripCComments strips // and /* ... */ comments while respecting quoted literals.
func stripCComments(line string, inBlock bool) (string, bool) {
	var b S.Builder
	b.Grow(len(line))
	var q byte
	for i, esc := 0, false; i < len(line); i++ {
		c, nx := line[i], byte(0)
		if i+1 < len(line) {
			nx = line[i+1]
		}
		if inBlock {
			if c == '*' && nx == '/' {
				inBlock = false
				b.WriteByte(' ')
				i++
			}
			continue
		}
		if q != 0 {
			b.WriteByte(c)
			if esc {
				esc = false
			} else if c == '\\' {
				esc = true
			} else if c == q {
				q = 0
			}
			continue
		}
		if c == '/' && nx == '/' {
			break
		}
		if c == '/' && nx == '*' {
			inBlock = true
			b.WriteByte(' ')
			i++
			continue
		}
		if c == '"' || c == '\'' {
			q = c
		}
		b.WriteByte(c)
	}
	return b.String(), inBlock
}
