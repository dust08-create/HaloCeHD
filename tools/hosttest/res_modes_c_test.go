package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

func TestWave2RetiredNasmFilesAbsent(t *testing.T) {
	root := filepath.Join("..", "..")
	retired := []string{
		"src/asm/30_res_modes.asm",
		"src/asm/32_res_switch.asm",
		"src/asm/34_msaa_resolve.asm",
		"src/asm/35_hybrid_480w.asm",
	}
	for _, rel := range retired {
		p := filepath.Join(root, filepath.FromSlash(rel))
		if _, err := os.Stat(p); !os.IsNotExist(err) {
			t.Errorf("retired Wave 2 NASM file still present: %s", rel)
		}
	}
	haloAsm, err := os.ReadFile(filepath.Join(root, "src", "halo720.asm"))
	if err != nil {
		t.Fatalf("read src/halo720.asm: %v", err)
	}
	s := string(haloAsm)
	for _, base := range []string{"30_res_modes.asm", "32_res_switch.asm", "34_msaa_resolve.asm", "35_hybrid_480w.asm"} {
		if strings.Contains(s, base) {
			t.Errorf("src/halo720.asm still references retired %s", base)
		}
	}
}

const resModesCDriver = `
#include <stdio.h>
#include <stdint.h>
#include <math.h>

typedef uint8_t  u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef int32_t  s32;

/* Globals owned by gpu_res.c / seam.c in the real occ.c TU */
s32   g_res_W = 1280;
s32   g_res_H = 720;
s32   g_res_physW = 1280;
s32   g_res_physH = 720;
u32   g_force_plain = 0;
float g_ana_k = 1.0f;
float g_ana_ik = 1.0f;
float g_ana_1mik = 0.0f;
float g_sun_hx = 32.0f;
u8    g_seam_on = 0;
u8    g_seam_menu = 0;

/* Compile the ACTUAL production src/res_modes.c directly */
#include "res_modes.c"

static int feq(float a, float b) { return fabsf(a - b) < 1e-5f; }
static u32 fbits(float f) { u32 u; __builtin_memcpy(&u, &f, 4); return u; }

int main(void) {
    /* 1. Mode 0: 480P stock */
    g_req_msaa = 0u; g_force_plain = 0u; g_ir_flip = 1u;
    res_compute(0u);
    if (g_res_physW != 640 || g_res_physH != 480 || g_res_W != 640 || g_res_H != 480) return 1;
    if (g_res_flags != 0x41u || g_hd != 0u || g_ir != 0u || g_ana != 0u) return 2;
    if (g_res_UIw != 640u || g_res_xoff != 0u || g_res_343 != 0u) return 3;
    if (viewport_sniper[3] != 480u || viewport_sniper_numbers[3] != 480u) return 4;
    if (fbits(g_ana_k) != 0x3F800000u || fbits(g_sun_hx) != 0x42000000u) return 5;
    if (g_uv_inset_on != 0u || g_res_ms != 0u || g_res_bbcount != 2u) return 6;

    /* 2. Mode 1: 480P ANA (anamorphic 16:9) */
    g_req_msaa = 1u; /* 2x MSAA */
    res_compute(1u);
    if (g_res_physW != 640 || g_res_physH != 480 || g_res_W != 640 || g_res_H != 480) return 10;
    if (g_res_flags != 0x51u || g_hd != 1u || g_ir != 0u || g_ana != 1u) return 11;
    if (g_res_UIw != 480u || g_res_xoff != 80u) return 12;
    if (fbits(g_ana_k) != 0x3F400000u || fbits(g_ana_ik) != 0x3FAAAAABu ||
        fbits(g_ana_1mik) != 0xBEAAAAABu || fbits(g_sun_hx) != 0x41C00000u) return 13;
    if (g_res_ms != 0x1021u || g_res_pitchW != 1280u || g_uv_inset_on != 1u) return 14;
    if (viewport_sniper[3] != 480u || viewport_sniper_numbers[3] != 480u) return 15;

    /* 3. Mode 2: 480P WIDE (854x480 -> 1280x720, ir=1) + SS clamp -> MSAA 2x */
    g_req_msaa = 6u; /* 2x SS horizontal: clamped to msidx=1 in IR mode */
    res_compute(2u);
    if (g_res_physW != 1280 || g_res_physH != 720 || g_res_W != 854 || g_res_H != 480) return 20;
    if (g_hd != 1u || g_ir != 1u || g_ana != 0u || g_res_UIw != 640u || g_res_xoff != 107u) return 21;
    if (g_res_msidx != 1u || g_res_ms != 0x1021u || g_res_pitchW != 2560u) return 22;
    if (!feq(g_bbscale_x, 854.0f / 1280.0f) || !feq(g_bbscale_y, 480.0f / 720.0f)) return 23;
    if (viewport_sniper[3] != 480u || viewport_sniper_numbers[3] != 480u) return 24;

    /* 4. Mode 3: 720P native */
    g_req_msaa = 0u;
    res_compute(3u);
    if (g_res_physW != 1280 || g_res_physH != 720 || g_res_W != 1280 || g_res_H != 720) return 30;
    if (g_res_UIw != 960u || g_res_xoff != 160u || g_res_343 != 1u) return 31;
    if (viewport_full[2] != 1280u || viewport_full[3] != 720u) return 32;
    if (viewport_scaled[0] != 160u || viewport_scaled[2] != 960u || viewport_scaled[3] != 720u) return 33;
    if (viewport_sniper[0] != 272u || viewport_sniper[1] != 100u ||
        viewport_sniper[2] != 640u || viewport_sniper[3] != 480u) return 34;
    if (viewport_sniper_numbers[0] != 272u || viewport_sniper_numbers[1] != 102u ||
        viewport_sniper_numbers[2] != 640u || viewport_sniper_numbers[3] != 480u) return 35;
    if (!feq(constants_vec23_2x[0], 0.625f / 1280.0f) || !feq(constants_vec23_2x[5], 1.125f / 720.0f)) return 36;
    if (!feq(scale_factor, 1.5f) || !feq(scale_x, 1.5f) || !feq(x_offset, 160.0f)) return 37;
    if (g_uv_inset_on != 1u || !feq(g_uv_inset_u, 0.4f) || !feq(g_uv_inset_v, 0.4f)) return 38;

    /* 5. Mode 4: 1080I (D3D AA clamped to 0, SEAM preserved) */
    g_req_msaa = 2u; /* 4x MSAA -> clamped to 0 */
    res_compute(4u);
    if (g_res_physW != 1920 || g_res_physH != 1080 || g_res_W != 1920 || g_res_H != 1080) return 40;
    if (g_res_flags != 0x31u || g_res_UIw != 1440u || g_res_xoff != 240u || g_res_343 != 0u) return 41;
    if (g_res_msidx != 0u || g_res_ms != 0u || g_seam_on != 0u) return 42;
    if (viewport_sniper[3] != 480u || viewport_sniper_numbers[3] != 480u) return 43;
    g_req_msaa = RM_SEAM_IDX;
    res_compute(4u);
    if (g_res_msidx != RM_SEAM_IDX || g_res_ms != 0u || g_seam_on != 1u || g_seam_menu != 1u) return 44;

    /* 6. Mode 6: DYN (stepped to 832x468 inside 1280x720) */
    g_req_msaa = 0u;
    res_modes[6u * RM_MODE_DWORDS + 5u] = 832u;
    res_modes[6u * RM_MODE_DWORDS + 6u] = 468u;
    res_compute(6u);
    if (g_res_physW != 1280 || g_res_physH != 720 || g_res_W != 832 || g_res_H != 468) return 50;
    if (g_ir != 1u || !feq(g_bbscale_x, 832.0f / 1280.0f) || !feq(g_bbscale_y, 468.0f / 720.0f)) return 51;
    if (viewport_sniper[3] != 480u || viewport_sniper_numbers[3] != 480u) return 52;
    /* When g_ir_flip == 0 and ms == 0 in IR mode, falls back to 0x2011 */
    g_ir_flip = 0u;
    res_compute(6u);
    if (g_res_ms != 0x2011u) return 53;
    g_ir_flip = 1u;

    /* 7. Mode 7: 1080I FIELD (#1189: 1920x540, ana=2 -> 2.0f, D3D AA clamped, SEAM preserved) */
    g_req_msaa = 1u;
    res_compute(7u);
    if (g_res_physW != 1920 || g_res_physH != 540 || g_res_W != 1920 || g_res_H != 540) return 60;
    if (g_res_flags != 0x31u || g_hd != 1u || g_ir != 0u || g_ana != 2u) return 61;
    if (fbits(g_ana_k) != 0x40000000u || fbits(g_ana_ik) != 0x3F000000u ||
        fbits(g_ana_1mik) != 0x3F000000u || fbits(g_sun_hx) != 0x42800000u) return 62;
    if (g_res_UIw != 1440u || g_res_xoff != 240u) return 63;
    if (viewport_sniper[2] != 640u || viewport_sniper[3] != 480u ||
        viewport_sniper_numbers[2] != 640u || viewport_sniper_numbers[3] != 480u) return 64;
    if (g_res_msidx != 0u || g_res_ms != 0u || g_seam_on != 0u) return 65;
    g_req_msaa = RM_SEAM_IDX;
    res_compute(7u);
    if (g_res_msidx != RM_SEAM_IDX || g_seam_on != 1u) return 66;

    /* 8. #1394 idempotency: repeated res_compute(3) after hybrid_hud_720 viewport scaling */
    g_req_msaa = 0u;
    for (u32 iter = 0u; iter < 100u; iter++) {
        viewport_sniper[3] = 360u;
        viewport_sniper_numbers[3] = 720u;
        res_compute(3u);
        if (viewport_sniper[3] != 480u || viewport_sniper_numbers[3] != 480u) return 70;
        if (viewport_sniper[2] != 640u || viewport_sniper[0] != 272u || viewport_sniper[1] != 100u) return 71;
    }

    /* 9. res_site_desc & res_site_value parity check (720p -> 0x4F2CF4FF) */
    if (res_site_desc() != 0x4F2CF4FFu) return 80;
    {
        u8 code[19];
        res_site_value(RM_RK_CODE2CE, code);
        if (code[0] != 0xBBu || code[5] != 0xBFu || code[10] != 0x31u || code[11] != 0xEDu ||
            code[12] != 0xB8u || code[17] != 0xEBu || code[18] != 0x63u) return 81;
    }

    /* 10. Force-plain (loading screen override) forces ms=0 and bbcount=0 */
    g_req_msaa = 2u; g_force_plain = 1u;
    res_compute(3u);
    if (g_res_ms != 0u || g_res_bbcount != 0u || g_res_msidx != 0u) return 90;

    printf("PASS res_modes_c_parity all_modes=ok idempotent_sniper_h=480 desc720=0x%08X\n", res_site_desc());
    return 0;
}
`

func TestResModesCProductionParity(t *testing.T) {
	gcc, err := exec.LookPath("gcc")
	if err != nil {
		t.Skip("gcc not in PATH")
	}
	dir := t.TempDir()
	src := filepath.Join(dir, "driver.c")
	exe := filepath.Join(dir, "driver")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	if err := os.WriteFile(src, []byte(resModesCDriver), 0644); err != nil {
		t.Fatal(err)
	}
	srcInc := filepath.Join("..", "..", "src")
	cmd := exec.Command(gcc, "-O2", "-Wall", "-Wextra", "-Werror", "-I"+srcInc, src, "-o", exe, "-lm")
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("compile failed: %v\n%s", err, out)
	}
	if out, err := exec.Command(exe).CombinedOutput(); err != nil {
		t.Fatalf("driver failed: %v\n%s", err, out)
	}
}
