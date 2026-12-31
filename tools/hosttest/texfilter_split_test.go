package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func TestTexFilterSplitByMapContext(t *testing.T) {
	uiBytes, err := os.ReadFile(filepath.Join("..", "..", "src", "ui_opts.c"))
	if err != nil {
		t.Fatal(err)
	}
	uiSrc := string(uiBytes)
	// Extract real ui_map_pick() body from src/ui_opts.c to prove real production wiring.
	sIdx := strings.Index(uiSrc, "static u8 *const map_pick[5][3]")
	if sIdx < 0 {
		t.Fatalf("could not locate map_pick in src/ui_opts.c")
	}
	relEnd := strings.Index(uiSrc[sIdx:], "#pragma GCC pop_options")
	if relEnd < 0 {
		t.Fatalf("could not locate pop_options after map_pick in src/ui_opts.c")
	}
	slice := strings.ReplaceAll(uiSrc[sIdx:sIdx+relEnd], "UI_A4", "")
	slice = strings.ReplaceAll(slice, "#pragma GCC push_options", "")
	slice = strings.ReplaceAll(slice, `#pragma GCC target("no-sse,no-mmx")`, "")
	slice = strings.ReplaceAll(slice, `#pragma GCC optimize("Os")`, "")
	slice = strings.ReplaceAll(slice, "*(volatile u16 *)STK_MAP_TYPE", "mock_map_type")

	dir := t.TempDir()
	src := filepath.Join(dir, "tfl_split.c")
	bin := filepath.Join(dir, "tfl_split")
	code := `#include <stdio.h>
#include <stdint.h>
#include "texfilter_modes.h"
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32;
static u16 mock_map_type;
static u8 set_res_sp, set_res_mp, set_res_menu;
static u8 set_msaa_sp, set_msaa_mp, set_msaa_menu;
static u8 set_vsync_sp, set_vsync_mp, set_vsync_menu, set_vsync;
static u8 set_fps_sp, set_fps_mp, set_fps_menu, set_fps;
static u8 set_aniso, set_aniso_sp, set_aniso_mp, set_aniso_menu;
` + slice + `
int main(void) {
    /* 1. Helper tfl_pick_for_map checks */
    if (tfl_pick_for_map(0, 2, 1, 0) != 0) return 1;
    if (tfl_pick_for_map(0, 2, 1, 1) != 2) return 2;
    if (tfl_pick_for_map(0, 2, 1, 2) != 1) return 3;
    if (tfl_pick_for_map(3, 1, 0, 99) != 3) return 4;

    /* 2. One-shot legacy ini migration: set_aniso=3 seeds all 3 split bytes on first ui_map_pick */
    set_aniso = 3;
    mock_map_type = 2; /* MENU */
    ui_map_pick();
    if (set_aniso_sp != 3 || set_aniso_mp != 3 || set_aniso_menu != 3 || set_aniso != 3) return 5;

    /* 3. Independent per-context selection across SP(0), MP(1), MENU(2) */
    set_aniso_sp = 3; set_aniso_mp = 1; set_aniso_menu = 2;
    mock_map_type = 0; ui_map_pick(); if (set_aniso != 3) return 6;
    mock_map_type = 1; ui_map_pick(); if (set_aniso != 1) return 7;
    mock_map_type = 2; ui_map_pick(); if (set_aniso != 2) return 8;

    /* 4. Opposite-regime regression check: setting all 3 back to 0 (OFF) must NOT resurrect stale set_aniso! */
    set_aniso_sp = 0; set_aniso_mp = 0; set_aniso_menu = 0;
    mock_map_type = 2; ui_map_pick();
    if (set_aniso != 0 || set_aniso_sp != 0 || set_aniso_mp != 0 || set_aniso_menu != 0) return 9;

    puts("OK");
    return 0;
}
`
	if err := os.WriteFile(src, []byte(code), 0644); err != nil {
		t.Fatal(err)
	}
	inc := filepath.Join("..", "..", "src")
	cmd := exec.Command("gcc", "-std=c99", "-O2", "-Wall", "-Wextra", "-Werror", "-I", inc, src, "-o", bin)
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("gcc: %v\n%s", err, out)
	}
	if out, err := exec.Command(bin).CombinedOutput(); err != nil {
		t.Fatalf("run: %v\n%s", err, out)
	}
}
