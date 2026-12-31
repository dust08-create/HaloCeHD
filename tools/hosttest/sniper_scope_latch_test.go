package hosttest

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// #35: g_sniper_scope_frame must be cleared at every window boundary (gm_wb) as well as at
// present, and only the sniper element/meter wrappers may set it, so split-screen P2..P4
// non-sniper HUDs never inherit P1's latch.
func TestSniperScopeLatchResetAtWindowBegin(t *testing.T) {
	rd := func(n string) string {
		b, err := os.ReadFile(filepath.Join("..", "..", "src", "asm", n))
		if err != nil {
			t.Fatal(err)
		}
		return string(b)
	}
	gt, core, pres := rd("40_gpu_timing.asm"), rd("10_core_hooks.asm"), rd("31_present_pacing.asm")
	i := strings.Index(gt, "\ngm_wb:")
	j := strings.Index(gt[i:], "call    OCC_gm_wb_c")
	if i < 0 || j < 0 {
		t.Fatal("gm_wb / OCC_gm_wb_c not found")
	}
	if !strings.Contains(gt[i:i+j], "mov     byte [g_sniper_scope_frame], 0") {
		t.Fatal("gm_wb does not reset g_sniper_scope_frame before the window begins")
	}
	if !strings.Contains(pres, "mov     byte [g_sniper_scope_frame], 0") {
		t.Fatal("present hook no longer clears g_sniper_scope_frame")
	}
	if n := strings.Count(core, "mov     byte [g_sniper_scope_frame], 1"); n != 2 {
		t.Fatalf("expected exactly 2 latch sites (element + meter wrapper), got %d", n)
	}
}
