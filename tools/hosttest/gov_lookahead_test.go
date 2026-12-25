package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"testing"
)

func TestGovLookahead(t *testing.T) {
	gcc, err := exec.LookPath("gcc")
	if err != nil {
		t.Skip("gcc not in PATH")
	}
	dir := t.TempDir()
	src := `#include <stdint.h>
#include <stdio.h>
#include <string.h>
typedef uint8_t u8;
typedef uint32_t u32;
typedef int32_t s32;
#include "gov_lookahead.h"
static int fail(const char *m) { fprintf(stderr, "FAIL: %s\n", m); return 1; }
int main(void) {
	struct gov_la_state s;
	int i;
	memset(&s, 0, sizeof(s));
	/* 1. Converge 7/8 EWMA tail estimates: cp0=10ms, cp1=14ms, total=24ms -> tail0->14ms, tail1->10ms */
	for (i = 0; i < 64; i++) {
		if (gov_la_eval(&s, 0u, 10000u, 33333u) != 0u) return fail("under budget cp0");
		if (gov_la_eval(&s, 1u, 14000u, 33333u) != 0u) return fail("under budget cp1");
		gov_la_close(&s, 24000u);
	}
	if (s.tail_us[0] < 13900u || s.tail_us[0] > 14000u) return fail("ewma tail0");
	if (s.tail_us[1] < 9900u  || s.tail_us[1] > 10000u) return fail("ewma tail1");
	if (s.trim != 0u) return fail("trim reset");
	/* 2. Over-budget at cp0 sets bit 0 and stays monotonic through cp1 */
	if (gov_la_eval(&s, 0u, 22000u, 33333u) != 1u) return fail("over budget cp0");
	if (gov_la_eval(&s, 1u, 23000u, 33333u) != 1u) return fail("monotonic cp1 under");
	if (gov_la_eval(&s, 1u, 25000u, 33333u) != 3u) return fail("over budget cp0+cp1");
	/* 3. Underflow guard when tot_us <= cp_us */
	s.cp_us[0] = 30000u; s.cp_us[1] = 35000u;
	gov_la_close(&s, 30000u);
	if (s.trim != 0u) return fail("close resets trim");
	if (s.tail_us[0] > 14000u || s.tail_us[1] > 10000u) return fail("underflow guard");
	return 0;
}
`
	cfile, bin := filepath.Join(dir, "t.c"), filepath.Join(dir, "t.exe")
	if err := os.WriteFile(cfile, []byte(src), 0o644); err != nil {
		t.Fatal(err)
	}
	inc := filepath.Join("..", "..", "src")
	if out, err := exec.Command(gcc, "-O2", "-Wall", "-Wextra", "-Werror", "-I"+inc, cfile, "-o", bin).CombinedOutput(); err != nil {
		t.Fatalf("compile: %v\n%s", err, out)
	}
	if out, err := exec.Command(bin).CombinedOutput(); err != nil {
		t.Fatalf("run: %v\n%s", err, out)
	}
}
