package main

import (
	"context"
	"path"
	"regexp"
	"strings"
)

// gpu-shadow (#1382): fail-closed ban on bypassing the unified D3D8 / g_vsm CPU shadow state
// outside the whitelisted GPU HAL files. Mod code must call GC_SETRS, gpu_vsc_set, and
// gown_begin/gown_end instead of raw SetVertexShaderConstant (0x183F90), raw inline RS push
// (0x1820A0), or raw NV2A shadowed state method headers.

func init() {
	registerCheck(&Check{
		ID:     "gpu-shadow",
		Short:  "no raw NV2A/D3D shadow bypasses outside whitelisted GPU HAL files (#1382)",
		Rule:   "#1382",
		Core:   true,
		Inputs: []string{"src/**/*.c", "src/**/*.h", "src/**/*.asm"},
		Run:    checkGPUShadow,
	})
}

var gpuShadowWhitelist = map[string]bool{
	"src/gpu_ctx.c":               true,
	"src/gpu_own.c":               true,
	"src/gpu_preempt.c":           true,
	"src/occ_hyb.c":               true,
	"src/gpu_res.c":               true,
	"src/seam.c":                  true,
	"src/seam_model.c":            true,
	"src/asm/40_gpu_timing.asm":   true,
	"src/asm/45_occ_glue.asm":     true,
	"src/asm/80_data.asm":         true,
}

var (
	reShadowRawSetVSC  = regexp.MustCompile(`(?i)\b0x0*183f90[uUlL]*\b`)
	reShadowRawSetRS   = regexp.MustCompile(`(?i)\b0x0*1820a0[uUlL]*\b`)
	reShadowSetVSCMac  = regexp.MustCompile(`\bGC_SETVSCONST\s*\(`)
	// Shadowed NV2A state method packet headers (surface/clip/Z/blend/viewport/VS/stream0/PS):
	reShadowNV2AState  = regexp.MustCompile(`(?i)\b0x00(?:04|08|10|18|40)(?:020[048c]|03(?:0[48c]|3[0c]|5[48c]|84|9[4c]|a0)|0a20|0af0|0b80|17[26]0|1d98|1e70|1e9c|1ea[04])[uUlL]*\b`)
)

func isGPUShadowSource(p string) bool {
	if !strings.HasPrefix(p, "src/") {
		return false
	}
	switch strings.ToLower(path.Ext(p)) {
	case ".c", ".h", ".asm":
		return true
	}
	return false
}

func judgeGPUShadowFile(file, content string) []Finding {
	if !isGPUShadowSource(file) || gpuShadowWhitelist[file] {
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
			Rule: "gpu-shadow",
			Msg:  msg,
			Fix:  "use shadowed wrappers (GC_SETRS, gpu_vsc_set, gown_begin/gown_end) instead of bypassing D3D/g_vsm shadow state (#1382)",
		})
	}
	for i, line := range lines {
		ln := i + 1
		if m := reShadowRawSetVSC.FindString(line); m != "" {
			add(ln, "raw SetVertexShaderConstant address "+m+" bypasses g_vsm shadow (use gpu_vsc_set)")
			continue
		}
		if m := reShadowSetVSCMac.FindString(line); m != "" {
			add(ln, "direct GC_SETVSCONST call bypasses g_vsm shadow (use gpu_vsc_set)")
			continue
		}
		if m := reShadowNV2AState.FindString(line); m != "" {
			add(ln, "raw NV2A shadowed state method header "+m+" outside GPU HAL whitelist")
			continue
		}
		// Only src/late_sky.c sky_zenable_hook inline-asm (which updates 0x18F480/0x18F464 shadow) may call 0x1820A0.
		if m := reShadowRawSetRS.FindString(line); m != "" && file != "src/late_sky.c" {
			add(ln, "raw inline D3D RS push "+m+" bypasses GC_SETRS shadow")
		}
	}
	return out
}

func checkGPUShadow(ctx context.Context, e *Env) ([]Finding, error) {
	var out []Finding
	for _, c := range e.Changes {
		if c.Status == 'D' || !isGPUShadowSource(c.Path) {
			continue
		}
		raw, err := e.Read(ctx, c.Path)
		if err != nil {
			return nil, err
		}
		out = append(out, judgeGPUShadowFile(c.Path, string(raw))...)
	}
	return out, nil
}
