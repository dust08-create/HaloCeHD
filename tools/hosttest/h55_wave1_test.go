package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

// TestH55Wave1RetiredNASMAbsent verifies that the 4 Wave 1 NASM files are deleted
// from src/asm/, removed from src/halo720.asm and docs/modules/modules.json, and
// replaced by direct OCC_* C targets in src/recipe/image.tsv.
func TestH55Wave1RetiredNASMAbsent(t *testing.T) {
	root := filepath.Join("..", "..")
	retired := []string{
		"src/asm/41_clear.asm",
		"src/asm/42_gov_glue_ab.asm",
		"src/asm/33_dyn_res.asm",
		"src/asm/20_menu.asm",
	}
	for _, rel := range retired {
		if _, err := os.Stat(filepath.Join(root, filepath.FromSlash(rel))); !os.IsNotExist(err) {
			t.Fatalf("retired NASM file still present: %s (err=%v)", rel, err)
		}
	}

	checkAbsent := func(rel string) {
		b, err := os.ReadFile(filepath.Join(root, filepath.FromSlash(rel)))
		if err != nil {
			t.Fatalf("read %s: %v", rel, err)
		}
		s := string(b)
		for _, tok := range []string{"41_clear.asm", "42_gov_glue_ab.asm", "33_dyn_res.asm", "20_menu.asm"} {
			if strings.Contains(s, tok) {
				t.Fatalf("%s still references retired %s", rel, tok)
			}
		}
	}
	checkAbsent("src/halo720.asm")
	checkAbsent("docs/modules/modules.json")

	imgBytes, err := os.ReadFile(filepath.Join(root, "src", "recipe", "image.tsv"))
	if err != nil {
		t.Fatalf("read image.tsv: %v", err)
	}
	img := string(imgBytes)
	for _, want := range []string{
		"d32\t0x7E9AC:0xF3:OCC_clr_hook",
		"rel32\t0x58DD5:0x353B0:OCC_ui_map_load_hook",
		"abs32\t0x209040:0x000CA160:OCC_mod_opts_save",
		"abs32\t0x208938:0x000C7400:OCC_gdi2_dispatch",
	} {
		if !strings.Contains(img, want) {
			t.Fatalf("src/recipe/image.tsv missing Wave 1 C target %q", want)
		}
	}
}

// TestH55Wave1ClearHotkeyAndShotCapture runs the real production C blocks from
// src/clear_hotkey.c (pad_held_mask_buf, popts_hotkey_pad, shot_opt_saved_c)
// and verifies clr_hook's 0x48(%esp) stack-frame contract and register preservation.
func TestH55Wave1ClearHotkeyAndShotCapture(t *testing.T) {
	if _, err := exec.LookPath("gcc"); err != nil {
		t.Skip("gcc not on PATH")
	}
	chLogic := extractMarkerBlock(t, filepath.Join("src", "clear_hotkey.c"), "/* CH_LOGIC_BEGIN", "/* CH_LOGIC_END */")
	chPad := extractMarkerBlock(t, filepath.Join("src", "clear_hotkey.c"), "/* CH_PAD_BEGIN", "/* CH_PAD_END */")
	chShot := extractMarkerBlock(t, filepath.Join("src", "clear_hotkey.c"), "/* CH_SHOT_BEGIN", "/* CH_SHOT_END */")

	// Also verify the production clr_hook asm block preserves ecx/edx and reads 0x48(%esp) (caller [esp+0x3C] + 4 ret + 8 saves).
	chSrc, err := os.ReadFile(filepath.Join("..", "..", "src", "clear_hotkey.c"))
	if err != nil {
		t.Fatalf("read src/clear_hotkey.c: %v", err)
	}
	for _, needle := range []string{
		"movl  $0xF3, %eax",
		"testw %di, %di",
		"pushl %ecx",
		"pushl %edx",
		"pushl 0x48(%esp)",
		"call  clr_hook_c",
		"addl  $4, %esp",
		"popl  %edx",
		"popl  %ecx",
	} {
		if !strings.Contains(string(chSrc), needle) {
			t.Fatalf("src/clear_hotkey.c clr_hook missing ABI instruction %q", needle)
		}
	}

	harness := `
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

unsigned int g_ini_dirty;
unsigned int g_cap_blk[4];
unsigned char g_shot_prev;
unsigned char set_shot;

` + chLogic + `
` + chPad + `
` + chShot + `

static void fail(const char *msg, unsigned int got, unsigned int want) {
    fprintf(stderr, "FAIL %s: got=0x%x want=0x%x\n", msg, got, want);
    exit(1);
}

int main(void) {
    /* 1. pad_held_mask_buf: ticks==0 -> neither, ticks==1 -> held+fresh, ticks>1 -> held only */
    unsigned char ticks[16] = {0};
    unsigned int held = 0, fresh = 0;
    ticks[0] = 5;   /* A held */
    ticks[9] = 1;   /* DOWN fresh */
    ticks[13] = 20; /* BACK held */
    ticks[15] = 1;  /* R3 fresh */
    pad_held_mask_buf(ticks, &held, &fresh);
    if (held != ((1u << 0) | (1u << 9) | (1u << 13) | (1u << 15))) fail("pad held", held, 0xA201u);
    if (fresh != ((1u << 9) | (1u << 15))) fail("pad fresh", fresh, 0x8200u);

    /* 2. popts_hotkey_pad: BACK+DOWN (0x2200) -> 2 (cycle stats overlay) */
    unsigned char slot0 = 0, slot2 = 1;
    unsigned char *ab[4] = { &slot0, NULL, &slot2, NULL };
    unsigned int r = popts_hotkey_pad(0x2200u, 0x0200u, ab);
    if (r != 2u) fail("BACK+DOWN", r, 2u);

    /* BACK+RIGHT (0x2800) toggles slot0 and dirties ini */
    g_ini_dirty = 0;
    r = popts_hotkey_pad(0x2800u, 0x0800u, ab);
    if (r != 1u || slot0 != 1u || g_ini_dirty != 1u) fail("BACK+RIGHT", r, 1u);

    /* BACK+LEFT (0x2400) toggles slot2 and dirties ini */
    g_ini_dirty = 0;
    r = popts_hotkey_pad(0x2400u, 0x0400u, ab);
    if (r != 1u || slot2 != 0u || g_ini_dirty != 1u) fail("BACK+LEFT", r, 1u);

    /* Held without fresh press does nothing */
    r = popts_hotkey_pad(0x2800u, 0u, ab);
    if (r != 0u) fail("no fresh", r, 0u);

    /* 3. shot_opt_saved_c: transition into CUSTOM(3) arms capture state {1,0,0,600} */
    g_shot_prev = 0;
    set_shot = 2;
    shot_opt_saved_c();
    if (g_shot_prev != 2u || g_cap_blk[0] != 0u) fail("shot non-custom", g_cap_blk[0], 0u);

    g_cap_blk[1] = 0xDEADu; g_cap_blk[2] = 9u; g_cap_blk[3] = 0u;
    set_shot = 3;
    shot_opt_saved_c();
    if (g_shot_prev != 3u || g_cap_blk[0] != 1u || g_cap_blk[1] != 0u || g_cap_blk[2] != 0u || g_cap_blk[3] != 600u)
        fail("shot custom arm", g_cap_blk[0], 1u);

    /* Re-saving CUSTOM(3) when already CUSTOM(3) must not re-arm */
    g_cap_blk[0] = 0u;
    shot_opt_saved_c();
    if (g_cap_blk[0] != 0u) fail("shot custom repeat", g_cap_blk[0], 0u);

    return 0;
}
`
	tmp := t.TempDir()
	cpath := filepath.Join(tmp, "h55_wave1.c")
	epath := filepath.Join(tmp, "h55_wave1.exe")
	if err := os.WriteFile(cpath, []byte(harness), 0o644); err != nil {
		t.Fatal(err)
	}
	if out, err := exec.Command("gcc", "-O2", "-Wall", "-Wextra", "-Werror", cpath, "-o", epath).CombinedOutput(); err != nil {
		t.Fatalf("gcc failed: %v\n%s", err, out)
	}
	if out, err := exec.Command(epath).CombinedOutput(); err != nil {
		t.Fatalf("h55_wave1 hosttest failed: %v\n%s", err, out)
	}
}

// TestH55Wave1EngineABISignatures compiles the exact i386 fastcall/stdcall prototypes
// of mod_opts_save, gdi2_dispatch, and ui_map_load_hook with i686-elf-gcc (when present)
// and verifies ret 4 / ret 0 / ret 4 stack cleanup and zero XMM/MMX instructions.
func TestH55Wave1EngineABISignatures(t *testing.T) {
	cc, err := exec.LookPath("i686-elf-gcc")
	if err != nil {
		cc = `C:\Halo720Project\toolchain\bin\i686-elf-gcc.exe`
		if _, st := os.Stat(cc); st != nil {
			t.Skip("i686-elf-gcc not available")
		}
	}
	objdump := strings.Replace(cc, "i686-elf-gcc", "i686-elf-objdump", 1)

	src := `
typedef unsigned int u32;
extern u32 stub_save(u32 w);
extern void stub_req(void);
extern void stub_gdi2(u32 w, const u32 *rm, const unsigned char *ss);
extern u32 __attribute__((stdcall)) stub_map_load(const char *name);
extern const u32 *rm_ptr;
extern const unsigned char *ss_ptr;

#pragma GCC target("no-sse,no-mmx")
#pragma GCC optimize("Os")

u32 __attribute__((fastcall)) mod_opts_save(u32 w, u32 dummy_edx, u32 arg) {
    (void)dummy_edx; (void)arg;
    if (stub_save(w)) stub_req();
    return 1u;
}

void __attribute__((fastcall)) gdi2_dispatch(u32 w) {
    stub_gdi2(w, rm_ptr, ss_ptr);
}

u32 __attribute__((stdcall)) ui_map_load_hook(const char *map_name) {
    u32 r = stub_map_load(map_name);
    stub_req();
    return r;
}
`
	tmp := t.TempDir()
	cpath := filepath.Join(tmp, "abi.c")
	opath := filepath.Join(tmp, "abi.o")
	if err := os.WriteFile(cpath, []byte(src), 0o644); err != nil {
		t.Fatal(err)
	}
	if out, err := exec.Command(cc, "-m32", "-march=pentium3", "-mno-sse2", "-Os", "-c", cpath, "-o", opath).CombinedOutput(); err != nil {
		t.Fatalf("i686-elf-gcc failed: %v\n%s", err, out)
	}
	dis, err := exec.Command(objdump, "-d", opath).CombinedOutput()
	if err != nil {
		t.Fatalf("objdump failed: %v\n%s", err, dis)
	}
	text := strings.ReplaceAll(string(dis), "\r\n", "\n")
	if strings.Contains(text, "%xmm") || strings.Contains(text, "%mm") {
		t.Fatalf("unexpected XMM/MMX register in no-sse engine ABI entry points:\n%s", text)
	}
	fnSlice := func(name string) string {
		marker := "<" + name + ">:"
		i := strings.Index(text, marker)
		if i < 0 {
			t.Fatalf("missing symbol %s in objdump:\n%s", name, text)
		}
		rest := text[i+len(marker):]
		if j := strings.Index(rest, "\n\n"); j >= 0 {
			return rest[:j]
		}
		return rest
	}
	if s := fnSlice("mod_opts_save"); !strings.Contains(s, "ret    $0x4") {
		t.Fatalf("mod_opts_save must pop 1 stack arg (ret $0x4):\n%s", s)
	}
	if s := fnSlice("gdi2_dispatch"); strings.Contains(s, "ret    $0x") {
		t.Fatalf("gdi2_dispatch must pop 0 stack args (plain ret):\n%s", s)
	}
	if s := fnSlice("ui_map_load_hook"); !strings.Contains(s, "ret    $0x4") {
		t.Fatalf("ui_map_load_hook must pop 1 stack arg (ret $0x4):\n%s", s)
	}
}
