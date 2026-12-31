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
	if n := strings.Count(core, "call    sniper_scope_latch"); n != 4 {
		t.Fatalf("expected element wrapper (tag3 + child-wphi slot-6/7 path), meter wrapper and sniper_scope_active to call sniper_scope_latch, got %d", n)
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

// #35: the TARGET DISTANCE / TARGET ELEVATION label statics live in a child wphi whose static count
// is not 3; element_wrapper must scan that wphi's number array (count +0x78, base +0x7C, stride
// 0xA0, word [num+0] in {6,7}) so the labels scale with their slot-6/7 numbers.  And the stage
// bitmap read in zoom_scale_c must not be gated on the 343GS cutscene flag p1[0x23], and
// geom_conditional must publish / clear OCC_g_zoom_param1.
func TestSniperChildWphiLabelsAndInnerTickParam1(t *testing.T) {
	rd := func(parts ...string) string {
		b, err := os.ReadFile(filepath.Join(append([]string{"..", ".."}, parts...)...))
		if err != nil {
			t.Fatal(err)
		}
		return strings.ReplaceAll(string(b), "\r\n", "\n")
	}
	core, data, gres := rd("src", "asm", "10_core_hooks.asm"), rd("src", "asm", "80_data.asm"), rd("src", "gpu_res.c")
	ei := strings.Index(core, "\nelement_wrapper:")
	ee := strings.Index(core, ".call_original:")
	if ei < 0 || ee < ei {
		t.Fatal("element_wrapper not found")
	}
	ew := core[ei:ee]
	for _, want := range []string{"cmp     dword [ebx + 0x60], 3", "je      .elem_tag3", "call    sniper_wphi_has_scope_nums", "jz      .call_original", "call    sniper_scope_latch", ".elem_tag3:"} {
		if !strings.Contains(ew, want) {
			t.Errorf("element_wrapper child-wphi label path: missing %q", want)
		}
	}
	if strings.Contains(ew, "jne     .call_original\n    ; Elements 1/2") {
		t.Error("element_wrapper still hard-rejects every wphi with static count != 3")
	}
	si := strings.Index(core, "\nsniper_wphi_has_scope_nums:")
	se := strings.Index(core, "\nsniper_e20a0_wrapper:")
	if si < 0 || se < si {
		t.Fatal("sniper_wphi_has_scope_nums not found")
	}
	for _, want := range []string{"pushad", "mov     ecx, [ebx + 0x78]", "mov     edx, [ebx + 0x7C]", "movsx   eax, word [edx]", "sub     eax, 6", "cmp     eax, 1", "jbe     .found", "add     edx, 0xA0", "popad"} {
		if !strings.Contains(core[si:se], want) {
			t.Errorf("sniper_wphi_has_scope_nums: missing %q", want)
		}
	}
	zi := strings.Index(gres, "void GC_FAST zoom_scale_c")
	if zi < 0 {
		t.Fatal("zoom_scale_c not found")
	}
	zs := gres[zi:]
	if strings.Contains(zs[:strings.Index(zs, "zoom_mark_linear_masks")], "p1[0x23]") {
		t.Error("zoom_scale_c still gates the stage 1/2 bitmap read on the 343GS cutscene flag p1[0x23]")
	}
	if !strings.Contains(zs, "if (p1 && m[s]) bmp = (const u8 *)(*(const u32 *)(p1 + boff[s]));") || !strings.Contains(zs, "if (bmp && (bmp[0x0E] & 0x10u)) lin[s] = 1u;") {
		t.Error("zoom_scale_c must read stage bitmaps whenever p1 && m[s] and null-check bmp before bmp[0x0E]")
	}
	gi := strings.Index(data, "\ngeom_conditional:")
	pi := strings.Index(data, ".post_geom:")
	if gi < 0 || pi < gi {
		t.Fatal("geom_conditional / .post_geom not found")
	}
	if !strings.Contains(data[gi:pi], "mov     [OCC_g_zoom_param1], eax") {
		t.Error("geom_conditional does not store param_1 into OCC_g_zoom_param1")
	}
	if !strings.Contains(data[pi:pi+120], "mov     dword [OCC_g_zoom_param1], 0") {
		t.Error(".post_geom does not clear OCC_g_zoom_param1")
	}
}