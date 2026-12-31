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
	if n := strings.Count(core, "mov     byte [g_sniper_scope_frame], 1"); n != 1 {
		t.Fatalf("expected exactly 1 latch store (sniper_scope_latch; sniper_scope_active latches via the same flag), got %d", n)
	}
	// the scope-active latch is single-sourced: element/meter wrappers go through the helpers
	if n := strings.Count(core, "call    sniper_scope_latch"); n != 3 {
		t.Fatalf("expected element wrapper, meter wrapper and sniper_scope_active to call sniper_scope_latch, got %d", n)
	}
	if !strings.Contains(core, "call    sniper_scope_active") {
		t.Fatal("element 0 (range text labels) must follow sniper_scope_active")
	}
	for _, h := range []string{"\nsniper_scope_latch:", "\nsniper_scope_active:"} {
		if !strings.Contains(core, h) {
			t.Fatalf("%s missing", strings.TrimSpace(h))
		}
	}
}

// #35: RE-proven call-site map of the sniper scope HUD (hud_overlay_render 0xDB5D0).  The scope's
// black inner ticks (0xE20A0 meters @0xDBF0E, 0xE16B0 crosshair overlays @0xDC09C) and the
// distance/elevation numbers (0xE1A60 slot 6/7 @0xDC011) must be hooked; the three 0xE20A0
// calls in q_render_hud_elements (unit hud: 0xDD2EA/0xDD52E/0xDD97B) must stay stock.
func TestSniperScopeHooksCoverOverlayPass(t *testing.T) {
	rd := func(parts ...string) string {
		b, err := os.ReadFile(filepath.Join(append([]string{"..", ".."}, parts...)...))
		if err != nil {
			t.Fatal(err)
		}
		return string(b)
	}
	img, core, data := rd("src", "recipe", "image.tsv"), rd("src", "asm", "10_core_hooks.asm"), rd("src", "asm", "80_data.asm")
	for _, h := range []string{
		"rel32\t0xDBEA0:0xE1830:element_wrapper",
		"rel32\t0xDBF0F:0xE20A0:sniper_e20a0_wrapper",
		"rel32\t0xDC012:0xE1A60:meter_wrapper",
		"rel32\t0xDC0F1:0xE1A60:meter_wrapper",
	} {
		if !strings.Contains(img, h) {
			t.Errorf("image.tsv missing scope hook %q", h)
		}
	}
	for _, bad := range []string{"0xDD2EB:", "0xDD52F:", "0xDD97C:", "sniper_e16b0_wrapper", "0xDC09D:"} {
		if strings.Contains(img, bad) {
			t.Errorf("image.tsv wraps unit-hud 0xE20A0 call site %s (not the sniper scope)", bad)
		}
	}
	// distance / elevation numbers (state slot 6/7) are scope readouts in any wphi
	mi := strings.Index(core, "\nmeter_wrapper:")
	me := strings.Index(core, ".meter_original:")
	if mi < 0 || me < mi {
		t.Fatal("meter_wrapper not found")
	}
	mw := core[mi:me]
	for _, want := range []string{"cmp     dword [ebx + 0x60], 3", "mov     eax, [esp + 0x0C]", "movsx   eax, word [eax - 0x24]", "sub     eax, 6", "cmp     eax, 1", "ja      .meter_original"} {
		if !strings.Contains(mw, want) {
			t.Errorf("meter_wrapper lost slot-6/7 number gate: missing %q", want)
		}
	}
	// the e20a0 wrapper must be latch-gated, balanced push/pop, reentrant-safe and tail-return
	for _, name := range []string{"sniper_e20a0_wrapper"} {
		i := strings.Index(core, "\n"+name+":")
		if i < 0 {
			t.Fatalf("%s missing", name)
		}
		body := core[i+1:]
		if k := strings.Index(body, "\n; ===="); k > 0 {
			body = body[:k]
		}
		if !strings.Contains(body, "cmp     byte [g_sniper_scope_frame], 0") {
			t.Errorf("%s not gated on the scope latch", name)
		}
		if strings.Count(body, "call    OCC_zoom_hud_push") != 1 || strings.Count(body, "call    OCC_zoom_hud_pop") != 1 {
			t.Errorf("%s zoom_hud push/pop not balanced", name)
		}
		if strings.Contains(body, "mov     byte [g_sniper_scope_frame]") {
			t.Errorf("%s must not touch the scope latch", name)
		}
		if strings.Count(body, "push    viewport_sniper") != 1 || strings.Count(body, "push    dword [hud_vp_restore]") != 1 {
			t.Errorf("%s viewport set/restore not paired", name)
		}
	}
	for _, sym := range []string{"e20a0_return_addr:", "e20a0_return_value:", "g_sniper_scope_frame:"} {
		if !strings.Contains(data, sym) {
			t.Errorf("80_data.asm missing %s", sym)
		}
	}
	for _, dead := range []string{"e16b0_return_addr", "e16b0_return_value", "g_sniper_dbg"} {
		if strings.Contains(data, dead) || strings.Contains(core, dead) {
			t.Errorf("dead scope diagnostic %s still present", dead)
		}
	}
}
