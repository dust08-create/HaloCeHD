package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func TestTBRingParamsAndSkipLim(t *testing.T) {
	if _, err := exec.LookPath("gcc"); err != nil {
		t.Skip("gcc not on PATH")
	}
	src, err := os.ReadFile(filepath.Join("..", "..", "src", "res_switch.c"))
	if err != nil {
		t.Fatalf("read res_switch.c: %v", err)
	}
	s := string(src)
	const beg, end = "/* TB_RING_BEGIN", "/* TB_RING_END */"
	i0 := strings.Index(s, beg)
	i1 := strings.Index(s, end)
	if i0 < 0 || i1 < 0 || i1 <= i0 {
		t.Fatalf("TB_RING markers not found in src/res_switch.c")
	}
	block := s[i0 : i1+len(end)]

	harness := `
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
typedef uint32_t u32;
typedef uint8_t u8;
#define RES_SW_ATTR
` + block + `
static void chk_ring(u32 on, u32 nb, u32 aa, u32 h, u32 ww, u32 wm) {
    u32 w = 99, m = 99;
    tb_ring_params(on, nb, aa, h, &w, &m);
    if (w != ww || m != wm) {
        fprintf(stderr, "tb_ring_params(%u,%u,%u,%u)=(%u,%u) want (%u,%u)\n", on, nb, aa, h, w, m, ww, wm);
        exit(1);
    }
}
static void chk_skip(u32 on, u32 f60, u32 nb, u32 aa, u32 h, u32 inf, u32 ld, u32 want) {
    u32 got = tb_should_skip_lim(on, f60, nb, aa, h, inf, ld);
    if (got != want) {
        fprintf(stderr, "tb_should_skip_lim(%u,%u,%u,%u,%u,%u,%u)=%u want %u\n", on, f60, nb, aa, h, inf, ld, got, want);
        exit(2);
    }
}
int main(void) {
    /* Non-AA 3-buf (720p & 1080i): tb_on=1 -> (W=1,M=3), tb_on=0 -> (W=2,M=3) */
    chk_ring(1, 3, 0, 720, 1, 3);
    chk_ring(0, 3, 0, 720, 2, 3);
    chk_ring(1, 3, 0, 1080, 1, 3);
    chk_ring(0, 3, 0, 1080, 2, 3);
    /* AA and 2-buf always use (W=1,M=2) */
    chk_ring(1, 3, 1, 720, 1, 2);
    chk_ring(1, 2, 0, 720, 1, 2);

    /* #1381: Stock D3D_INITFB (0x188D7D) already enables 2-in-flight TB (W=1,M=3), and Halo 0x0BB060 exits
     * immediately below 60 FPS while preventing 60 FPS VSync-wall scanout races -> never skip 0x0BB060. */
    chk_skip(1, 1, 3, 0, 720, 0, 0, 0);
    chk_skip(1, 1, 3, 0, 720, 1, 0, 0);
    chk_skip(1, 1, 3, 0, 720, 2, 0, 0);
    chk_skip(0, 1, 3, 0, 720, 0, 0, 0);
    chk_skip(1, 0, 3, 0, 720, 0, 0, 0);
    chk_skip(1, 1, 2, 0, 720, 0, 0, 0);
    chk_skip(1, 1, 3, 1, 720, 0, 0, 0);
    chk_skip(1, 1, 3, 0, 1080, 0, 0, 0);
    chk_skip(1, 1, 3, 0, 1080, 1, 0, 0);
    chk_skip(1, 1, 3, 0, 1080, 2, 0, 0);
    chk_skip(1, 1, 3, 0, 720, 0, 1, 0);
    /* #16 encoder polarity auto-detect: Conexant (0) -> 0, Focus (1) / Xcalibur (2) -> 1 */
    if (res_field_inv_for_enc(0) != 0 || res_field_inv_for_enc(1) != 1 || res_field_inv_for_enc(2) != 1) {
        fprintf(stderr, "res_field_inv_for_enc mismatch\n");
        return 3;
    }
    return 0;
}
`
	tmp := t.TempDir()
	cpath := filepath.Join(tmp, "tb_flip.c")
	epath := filepath.Join(tmp, "tb_flip.exe")
	if err := os.WriteFile(cpath, []byte(harness), 0o644); err != nil {
		t.Fatal(err)
	}
	if out, err := exec.Command("gcc", "-O2", "-Wall", "-Wextra", "-Werror", cpath, "-o", epath).CombinedOutput(); err != nil {
		t.Fatalf("gcc failed: %v\n%s", err, out)
	}
	if out, err := exec.Command(epath).CombinedOutput(); err != nil {
		t.Fatalf("tb_flip test failed: %v\n%s", err, out)
	}
}
