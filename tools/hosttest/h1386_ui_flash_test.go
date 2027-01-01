package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func extractMarkerBlock(t *testing.T, relPath, beg, end string) string {
	t.Helper()
	src, err := os.ReadFile(filepath.Join("..", "..", relPath))
	if err != nil {
		t.Fatalf("read %s: %v", relPath, err)
	}
	s := string(src)
	i0 := strings.Index(s, beg)
	i1 := strings.Index(s, end)
	if i0 < 0 || i1 < 0 || i1 <= i0 {
		t.Fatalf("markers %q..%q not found in %s", beg, end, relPath)
	}
	return s[i0 : i1+len(end)]
}

func TestH1386UiMapZeroPerfFlashFix(t *testing.T) {
	if _, err := exec.LookPath("gcc"); err != nil {
		t.Skip("gcc not on PATH")
	}
	vsyncBlock := extractMarkerBlock(t, filepath.Join("src", "present_pacing.c"), "/* PP_VSYNC_BEGIN", "/* PP_VSYNC_END */")
	clrBlock := extractMarkerBlock(t, filepath.Join("src", "gpu_own.c"), "/* GOWN_CLR_BEGIN", "/* GOWN_CLR_END */")

	harness := `
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
typedef uint32_t u32;
typedef uint16_t u16;
typedef uint8_t u8;

` + vsyncBlock + `
` + clrBlock + `

static void chk_tear(u32 phys_h, u32 res_cur, u32 mode, u32 late, u32 soft_ok, u32 want) {
    u32 got = pp_vsync_tear_c(phys_h, res_cur, mode, late, soft_ok);
    if (got != want) {
        fprintf(stderr, "pp_vsync_tear_c(h=%u,res=%u,mode=%u,late=%u,soft=%u)=%u want %u\n",
                phys_h, res_cur, mode, late, soft_ok, got, want);
        exit(1);
    }
}

static void chk_clr(u32 bink, u32 map_type, u32 occ_on, u32 cam_mirror, u32 bsp1_en, u32 want_defer) {
    u32 defer = gown_clr_should_defer(bink, map_type, occ_on, cam_mirror, bsp1_en);
    u32 flags = 0xF3u - (defer * 0xF0u);
    u32 want_flags = want_defer ? 0x03u : 0xF3u;
    if (defer != want_defer || flags != want_flags) {
        fprintf(stderr, "gown_clr_should_defer(bink=%u,map=%u,occ=%u,mir=%u,bsp1=%u)=%u (flags=0x%x) want %u (0x%x)\n",
                bink, map_type, occ_on, cam_mirror, bsp1_en, defer, flags, want_defer, want_flags);
        exit(2);
    }
}

int main(void) {
    /* Trigger 1: regular 1080i (phys_h=1080, res_cur=4) must NEVER emit immediate flip */
    chk_tear(1080, 4, 0, 1, 1, 0);
    chk_tear(1080, 4, 1, 1, 1, 0);
    chk_tear(1080, 4, 2, 1, 0, 0);
    chk_tear(1080, 4, 2, 1, 1, 0);

    /* 1080I FIELD (phys_h=540, res_cur=7) keeps ADAPTIVE/SOFT when late */
    chk_tear(540, 7, 2, 1, 0, 1);
    chk_tear(540, 7, 1, 1, 1, 1);
    chk_tear(540, 7, 1, 1, 0, 0);
    chk_tear(540, 7, 0, 1, 1, 0);
    chk_tear(540, 7, 2, 0, 1, 0);

    /* Progressive 720p (res=3), DYN (res=6), 480p (res=0/2) keep ADAPTIVE/SOFT */
    chk_tear(720, 3, 2, 1, 0, 1);
    chk_tear(720, 3, 1, 1, 1, 1);
    chk_tear(720, 3, 1, 1, 0, 0);
    chk_tear(720, 3, 0, 1, 1, 0);
    chk_tear(720, 3, 2, 0, 1, 0);
    chk_tear(720, 6, 2, 1, 0, 1);
    chk_tear(480, 0, 2, 1, 0, 1);
    chk_tear(480, 2, 1, 1, 1, 1);

    /* Trigger 2: ui.map (map_type=2), Bink, culler-off (occ_on=0), mirror, and bsp1_en=0 (#1496 a10 cutscene) keep native 0xF3 clear */
    chk_clr(0, 2, 0, 0, 1, 0);  /* ui.map normal (occ_on=0) -> native 0xF3 */
    chk_clr(0, 2, 2, 0, 1, 0);  /* ui.map frame 0 before occ_on_tick -> still native 0xF3 */
    chk_clr(1, 0, 2, 0, 1, 0);  /* Bink playing -> native 0xF3 */
    chk_clr(0, 0, 0, 0, 1, 0);  /* SP culler disabled -> native 0xF3 */
    chk_clr(0, 1, 0, 0, 1, 0);  /* MP culler disabled -> native 0xF3 */
    chk_clr(0, 0, 2, 1, 1, 0);  /* Planar mirror window -> native 0xF3 */
    chk_clr(0, 0, 2, 0, 0, 0);  /* #1496: BSP-less cutscene (g_bsp1_enabled==0) -> native 0xF3 */

    /* Gameplay SP (map=0) and MP (map=1) with culler active and BSP1 enabled defer color clear (0x03) to gown_clrfix */
    chk_clr(0, 0, 2, 0, 1, 1);
    chk_clr(0, 0, 1, 0, 1, 1);
    chk_clr(0, 1, 2, 0, 1, 1);
    return 0;
}
`
	tmp := t.TempDir()
	cpath := filepath.Join(tmp, "h1386_ui_flash.c")
	epath := filepath.Join(tmp, "h1386_ui_flash.exe")
	if err := os.WriteFile(cpath, []byte(harness), 0o644); err != nil {
		t.Fatal(err)
	}
	if out, err := exec.Command("gcc", "-O2", "-Wall", "-Wextra", "-Werror", cpath, "-o", epath).CombinedOutput(); err != nil {
		t.Fatalf("gcc failed: %v\n%s", err, out)
	}
	if out, err := exec.Command(epath).CombinedOutput(); err != nil {
		t.Fatalf("h1386_ui_flash test failed: %v\n%s", err, out)
	}
}
