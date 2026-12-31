package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"testing"
)

func TestTexFilterSplitByMapContext(t *testing.T) {
	dir := t.TempDir()
	src := filepath.Join(dir, "tfl_split.c")
	bin := filepath.Join(dir, "tfl_split")
	code := `#include <stdio.h>
#include "texfilter_modes.h"
int main(void) {
    /* Distinct rungs: SP=0 (8X), MP=2 (2X), Menu=1 (4X) */
    if (tfl_pick_for_map(0, 2, 1, 0) != 0) return 1; /* SP */
    if (tfl_pick_for_map(0, 2, 1, 1) != 2) return 2; /* MP */
    if (tfl_pick_for_map(0, 2, 1, 2) != 1) return 3; /* Menu */
    /* Adversarial out-of-range map_type falls back safely to SP */
    if (tfl_pick_for_map(3, 1, 0, 99) != 3) return 4;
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
