package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

// TestProfSubsplit verifies #1058 CPU REST sub-split bucket mapping, net-of-wait/excl
// accumulation, saturation safety, and exact sum + OTH == REST closure.
func TestProfSubsplit(t *testing.T) {
	if _, err := exec.LookPath("gcc"); err != nil {
		t.Skip("gcc not on PATH")
	}
	inc, err := filepath.Abs(filepath.Join("..", "..", "src"))
	if err != nil {
		t.Fatalf("abs src: %v", err)
	}
	src := `#define TELEM 1
#include <stdio.h>
#include <string.h>
#include "dev/prof_subsplit.h"

static int check(int cond, const char *msg) {
	if (!cond) { printf("FAIL: %s\n", msg); return 1; }
	return 0;
}

int main(void) {
	int bad = 0;
	bad |= check(strcmp(h7_prof_rest_label(H7_PR_OBJ), "OBJ") == 0, "label OBJ");
	bad |= check(strcmp(h7_prof_rest_label(H7_PR_BSP1), "BSP1") == 0, "label BSP1");
	bad |= check(strcmp(h7_prof_rest_label(H7_PR_LIT), "LIT") == 0, "label LIT");
	bad |= check(strcmp(h7_prof_rest_label(H7_PR_WLDN), "WLDN") == 0, "label WLDN");
	bad |= check(strcmp(h7_prof_rest_label(H7_PR_FX), "FX") == 0, "label FX");
	bad |= check(strcmp(h7_prof_rest_label(H7_PR_OTHER), "OTH") == 0, "label OTH");
	bad |= check(strcmp(h7_prof_rest_label(H7_PR_COUNT), "?") == 0, "label OOB");

	bad |= check(h7_prof_sub_mark_bucket(0u) == H7_PR_COUNT, "mk 0 WB");
	bad |= check(h7_prof_sub_mark_bucket(1u) == H7_PR_COUNT, "mk 1 SKY");
	bad |= check(h7_prof_sub_mark_bucket(2u) == H7_PR_COUNT, "mk 2 PREP");
	bad |= check(h7_prof_sub_mark_bucket(3u) == H7_PR_OBJ, "mk 3 OBJ");
	bad |= check(h7_prof_sub_mark_bucket(4u) == H7_PR_BSP1, "mk 4 BSP1");
	for (unsigned m = 5u; m <= 10u; m++)
		bad |= check(h7_prof_sub_mark_bucket(m) == H7_PR_LIT, "mk LIT");
	for (unsigned m = 11u; m <= 16u; m++)
		bad |= check(h7_prof_sub_mark_bucket(m) == H7_PR_WLDN, "mk WLDN");
	for (unsigned m = 17u; m <= 24u; m++)
		bad |= check(h7_prof_sub_mark_bucket(m) == H7_PR_FX, "mk FX");
	bad |= check(h7_prof_sub_mark_bucket(25u) == H7_PR_COUNT, "mk 25 PRESENT");
	bad |= check(h7_prof_sub_mark_bucket(0xFFu) == H7_PR_COUNT, "mk 0xFF idle");

	struct h7_prof_subsplit s;
	h7_prof_sub_reset(&s);
	h7_prof_sub_record(&s, 3u, 1000000u, 100000u, 200000u);
	h7_prof_sub_record(&s, 4u, 800000u, 0u, 300000u);
	h7_prof_sub_record(&s, 6u, 400000u, 500000u, 100000u);
	h7_prof_sub_record(&s, 7u, 300000u, 0u, 0u);
	h7_prof_sub_record(&s, 12u, 200000u, 0u, 0u);
	h7_prof_sub_record(&s, 18u, 100000u, 0u, 0u);
	h7_prof_sub_record(&s, 0xFFu, 999999u, 0u, 0u);
	h7_prof_sub_close(&s, 2000u, 1000u);
	bad |= check(h7_prof_sub_cyc_to_us(s.rest_cyc[H7_PR_OBJ], 1000u) == 700u, "OBJ 700us");
	bad |= check(h7_prof_sub_cyc_to_us(s.rest_cyc[H7_PR_BSP1], 1000u) == 500u, "BSP1 500us");
	bad |= check(h7_prof_sub_cyc_to_us(s.rest_cyc[H7_PR_LIT], 1000u) == 300u, "LIT 300us");
	bad |= check(h7_prof_sub_cyc_to_us(s.rest_cyc[H7_PR_WLDN], 1000u) == 200u, "WLDN 200us");
	bad |= check(h7_prof_sub_cyc_to_us(s.rest_cyc[H7_PR_FX], 1000u) == 100u, "FX 100us");
	bad |= check(s.rest_unaccounted_us == 200u, "OTH 200us residual");
	bad |= check(h7_prof_sub_pct_x10(s.rest_unaccounted_us, 2000u) == 100u, "OTH 10.0%");

	h7_prof_sub_close(&s, 500u, 1000u);
	bad |= check(s.rest_unaccounted_us == 0u, "OTH clamp 0");
	h7_prof_sub_reset(&s);
	h7_prof_sub_record(&s, 3u, 0xFFFFFF00u, 0u, 0u);
	h7_prof_sub_record(&s, 3u, 0x1000u, 0u, 0u);
	bad |= check(s.rest_cyc[H7_PR_OBJ] == 0xFFFFFFFFu, "cyc sat u32max");
	h7_prof_sub_record(&s, 4u, 100u, 0xFFFFFFF0u, 0x100u);
	bad |= check(s.rest_cyc[H7_PR_BSP1] == 0u, "sub sat u32max");

	if (!bad) printf("PASS\n");
	return bad;
}
`
	dir := t.TempDir()
	cfile := filepath.Join(dir, "t.c")
	bin := filepath.Join(dir, "t.exe")
	if err := os.WriteFile(cfile, []byte(src), 0o644); err != nil {
		t.Fatalf("write: %v", err)
	}
	if out, err := exec.Command("gcc", "-O2", "-Wall", "-Wextra", "-Werror", "-I"+inc, cfile, "-o", bin).CombinedOutput(); err != nil {
		t.Fatalf("gcc: %v\n%s", err, out)
	}
	out, err := exec.Command(bin).CombinedOutput()
	if err != nil || !strings.Contains(string(out), "PASS") {
		t.Fatalf("run: %v\n%s", err, out)
	}
}
