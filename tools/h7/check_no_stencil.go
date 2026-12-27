package main

import (
	"context"
	"path"
	"regexp"
	"strings"
)

// no-stencil (#1382): fail-closed ban on mod code enabling or writing NV2A / D3D8 stencil states
// under src/. Stencil rejection on NV2A runs too late to beat Early-Z and caused severe visual
// regressions (#1381 / #1287 Option B). Only explicit stencil disables (TF_RS_SEN, 0) and
// stock-state save/restore plumbing (gpu_ctx.c, gpu_preempt.c, gpu_res.c read-only check) are allowed.

func init() {
	registerCheck(&Check{
		ID:     "no-stencil",
		Short:  "ban NV2A/D3D8 stencil writes and raw GPU shadow bypasses under src/ (#1382)",
		Rule:   "#1382",
		Core:   true,
		Inputs: []string{"src/**/*.c", "src/**/*.h", "src/**/*.asm"},
		Run:    checkNoStencil,
	})
}

var (
	// Explicit stencil disable calls (TF_RS_SEN, 0 / 0u / 0x0) are allowed so mod passes stay clean.
	reStencilSetRS        = regexp.MustCompile(`\bGC_SETRS\s*\(\s*([^,\)]+)\s*,\s*([^,\)]+)\s*\)`)
	reStencilTablePair    = regexp.MustCompile(`\{\s*(TF_RS_SEN|0[xX]0*(?:7[cCdD]|8[012])[uUlL]*|(?:12[45]|12[89]|130|6[89]|7[0-3])[uUlL]*)\s*,\s*([^}\s,]+)\s*\}`)
	reStencilZeroLit      = regexp.MustCompile(`^(?:0[uUlL]*|0[xX]0+[uUlL]*)$`)
	reStencilD3DIdent     = regexp.MustCompile(`\b(?:D3DRS_STENCIL[A-Z0-9_]*|D3DCLEAR_STENCIL|NV097_SET_STENCIL_[A-Z0-9_]*)\b`)
	reStencilHaloCache    = regexp.MustCompile(`\b0[xX]0*(?:1[fF][bB]608|7[fF]210)[uUlL]*\b`)
	reStencilNV2AMethod   = regexp.MustCompile(`\b0[xX][0-9a-fA-F]{0,4}03(?:2[cC]|6[048cC]|7[048])[uUlL]*\b`)
	reStencilNV2ADisable  = regexp.MustCompile(`^\s*\*?[A-Za-z_][A-Za-z0-9_]*\+\+\s*=\s*0[xX]0*4032[cC][uUlL]*\s*;\s*\*?[A-Za-z_][A-Za-z0-9_]*\+\+\s*=\s*0[uUlL]*\s*;\s*$`)
	reStencilPushHdr      = regexp.MustCompile(`\bPUSH_HDR\s*\(\s*0[xX]0*(?:032[cC]|4032[cC]|036[048cC]|037[048])[uUlL]*\s*,`)
	reStencilRSIndex      = regexp.MustCompile(`^(?:0[xX]0*(?:7[cCdD]|8[012])|12[45]|12[89]|130|6[89]|7[0-3])[uUlL]*$`)
	reStencilRS7CDefine   = regexp.MustCompile(`^\s*#\s*define\s+TF_RS_SEN\b`)
)

var stencilSaveRestoreFiles = map[string]bool{
	"src/gpu_ctx.c":     true,
	"src/gpu_preempt.c": true,
	"src/gpu_res.c":     true,
}

func isStencilSourceFile(p string) bool {
	if !strings.HasPrefix(p, "src/") {
		return false
	}
	switch strings.ToLower(path.Ext(p)) {
	case ".c", ".h", ".asm":
		return true
	}
	return false
}

// stripCodeComments removes /* ... */ and // ... comments (for C/H) or ; ... comments (for ASM)
// while preserving line breaks so reported line numbers remain exact.
func stripCodeComments(src string, isAsm bool) string {
	var b strings.Builder
	b.Grow(len(src))
	if isAsm {
		inQuote := byte(0)
		for i := 0; i < len(src); i++ {
			c := src[i]
			if c == '\n' {
				inQuote = 0
				b.WriteByte('\n')
				continue
			}
			if inQuote != 0 {
				b.WriteByte(c)
				if c == inQuote {
					inQuote = 0
				}
				continue
			}
			if c == '\'' || c == '"' {
				inQuote = c
				b.WriteByte(c)
				continue
			}
			if c == ';' {
				for i < len(src) && src[i] != '\n' {
					i++
				}
				if i < len(src) {
					b.WriteByte('\n')
				}
				continue
			}
			b.WriteByte(c)
		}
		return b.String()
	}
	inStr := byte(0)
	for i := 0; i < len(src); i++ {
		c := src[i]
		if inStr != 0 {
			b.WriteByte(c)
			if c == '\\' && i+1 < len(src) {
				i++
				b.WriteByte(src[i])
				continue
			}
			if c == inStr || c == '\n' {
				inStr = 0
			}
			continue
		}
		if c == '"' || c == '\'' {
			inStr = c
			b.WriteByte(c)
			continue
		}
		if c == '/' && i+1 < len(src) {
			if src[i+1] == '/' {
				for i < len(src) && src[i] != '\n' {
					i++
				}
				if i < len(src) {
					b.WriteByte('\n')
				}
				continue
			}
			if src[i+1] == '*' {
				i += 2
				for i < len(src) {
					if src[i] == '\n' {
						b.WriteByte('\n')
					}
					if src[i] == '*' && i+1 < len(src) && src[i+1] == '/' {
						i++
						break
					}
					i++
				}
				continue
			}
		}
		b.WriteByte(c)
	}
	return b.String()
}

func judgeNoStencilFile(file, content string) []Finding {
	if !isStencilSourceFile(file) || stencilSaveRestoreFiles[file] {
		return nil
	}
	isAsm := strings.EqualFold(path.Ext(file), ".asm")
	clean := stripCodeComments(content, isAsm)
	lines := strings.Split(clean, "\n")
	var out []Finding
	add := func(line int, msg string) {
		out = append(out, Finding{
			File: file,
			Line: line,
			Rule: "no-stencil",
			Msg:  msg,
			Fix:  "remove stencil usage; use NV2A Early-Z / depth-based rejection instead (#1382)",
		})
	}

	for i, line := range lines {
		ln := i + 1
		if reStencilRS7CDefine.MatchString(line) {
			continue
		}
		if m := reStencilD3DIdent.FindString(line); m != "" {
			add(ln, "forbidden stencil identifier "+m)
			continue
		}
		if m := reStencilHaloCache.FindString(line); m != "" {
			add(ln, "forbidden Halo stencil state/helper address "+m)
			continue
		}
		if m := reStencilPushHdr.FindString(line); m != "" {
			add(ln, "forbidden raw NV2A stencil PUSH_HDR "+m)
			continue
		}
		if m := reStencilNV2AMethod.FindString(line); m != "" {
			if !reStencilNV2ADisable.MatchString(line) {
				add(ln, "forbidden NV2A stencil method "+m)
				continue
			}
		}
		for _, m := range reStencilSetRS.FindAllStringSubmatch(line, -1) {
			rs := strings.TrimSpace(m[1])
			val := strings.TrimSpace(m[2])
			if rs == "TF_RS_SEN" {
				if !reStencilZeroLit.MatchString(val) {
					add(ln, "enabling stencil via GC_SETRS(TF_RS_SEN, "+val+") is banned")
				}
				continue
			}
			if reStencilRSIndex.MatchString(rs) {
				if (strings.EqualFold(rs, "0x7c") || strings.EqualFold(rs, "0x7cu") || rs == "124" || rs == "124u") &&
					reStencilZeroLit.MatchString(val) {
					continue
				}
				add(ln, "writing stencil render state "+rs+" via GC_SETRS is banned")
			}
		}
		if !isAsm {
			for _, m := range reStencilTablePair.FindAllStringSubmatch(line, -1) {
				rs := strings.TrimSpace(m[1])
				val := strings.TrimSpace(m[2])
				isSen := rs == "TF_RS_SEN" || strings.EqualFold(rs, "0x7c") || strings.EqualFold(rs, "0x7cu") || rs == "124" || rs == "124u"
				if isSen && reStencilZeroLit.MatchString(val) {
					continue
				}
				add(ln, "writing stencil state in table { "+rs+", "+val+" } is banned")
			}
		}
	}
	return out
}

func checkNoStencil(ctx context.Context, e *Env) ([]Finding, error) {
	var out []Finding
	for _, c := range e.Changes {
		if c.Status == 'D' || !isStencilSourceFile(c.Path) {
			continue
		}
		raw, err := e.Read(ctx, c.Path)
		if err != nil {
			return nil, err
		}
		s := string(raw)
		out = append(out, judgeNoStencilFile(c.Path, s)...)
		out = append(out, judgeGPUShadowFile(c.Path, s)...)
	}
	return out, nil
}
