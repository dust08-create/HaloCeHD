package hosttest

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

const occGpuHizDriver = `
#include <assert.h>
#include <stdint.h>
#include <stdio.h>

#define OW 256u
#define OH 144u
#define TW (OW / 8u) /* 32 */
#define TH (OH / 8u) /* 18 */

static void ref_collect_hiz(const uint16_t zb[OH * OW], uint16_t hmin[TH * TW], uint16_t hmax[TH * TW])
{
    for (uint32_t ty = 0u; ty < TH; ty++) {
        for (uint32_t tx = 0u; tx < TW; tx++) {
            uint16_t lo = 0xFFFFu, hi = 0u;
            for (uint32_t dy = 0u; dy < 8u; dy++) {
                const uint16_t *row = zb + (ty * 8u + dy) * OW + tx * 8u;
                for (uint32_t dx = 0u; dx < 8u; dx++) {
                    if (row[dx] < lo) lo = row[dx];
                    if (row[dx] > hi) hi = row[dx];
                }
            }
            hmin[ty * TW + tx] = lo;
            hmax[ty * TW + tx] = hi;
        }
    }
}

/* Conservative tile hi-Z test: cull ONLY if hiz_ok != 0, need in [1..0xFFFF],
 * and EVERY covered 8x8 tile has hiz_min[t] > need. */
static uint32_t box_hidden0(uint32_t hiz_ok, const uint16_t hiz_min[TH * TW],
                            int32_t x0, int32_t y0, int32_t x1, int32_t y1, uint32_t need)
{
    if (!hiz_ok || need == 0u || need > 0xFFFFu) return 0u;
    if (x1 < 0 || y1 < 0 || x0 >= (int32_t)OW || y0 >= (int32_t)OH) return 0u;
    if (x0 < 0) x0 = 0;
    if (y0 < 0) y0 = 0;
    if (x1 >= (int32_t)OW) x1 = (int32_t)OW - 1;
    if (y1 >= (int32_t)OH) y1 = (int32_t)OH - 1;
    uint32_t tx0 = (uint32_t)x0 >> 3u, tx1 = (uint32_t)x1 >> 3u;
    uint32_t ty0 = (uint32_t)y0 >> 3u, ty1 = (uint32_t)y1 >> 3u;
    for (uint32_t ty = ty0; ty <= ty1; ty++)
        for (uint32_t tx = tx0; tx <= tx1; tx++)
            if ((uint32_t)hiz_min[ty * TW + tx] <= need) return 0u;
    return 1u;
}

int main(void)
{
    static uint16_t zb[OH * OW], hmin[TH * TW], hmax[TH * TW];
    for (uint32_t i = 0u; i < OH * OW; i++) zb[i] = 0x8000u;
    zb[(3u * 8u + 4u) * OW + (5u * 8u + 2u)] = 0x2000u;
    zb[(3u * 8u + 1u) * OW + (5u * 8u + 7u)] = 0xC000u;
    ref_collect_hiz(zb, hmin, hmax);

    assert(hmin[3u * TW + 5u] == 0x2000u && hmax[3u * TW + 5u] == 0xC000u);
    assert(hmin[3u * TW + 4u] == 0x8000u && hmax[3u * TW + 4u] == 0x8000u);
    assert(box_hidden0(1u, hmin, 0, 0, 31, 23, 0x4000u) == 1u);
    assert(box_hidden0(1u, hmin, 0, 0, 31, 23, 0x8000u) == 0u);   /* equal depth never culls */
    assert(box_hidden0(1u, hmin, 32, 24, 47, 31, 0x4000u) == 0u); /* gap tile (5,3) */
    assert(box_hidden0(1u, hmin, -10, -5, 15, 15, 0x4000u) == 1u);/* frustum boundary */
    assert(box_hidden0(1u, hmin, -10, -5, 45, 30, 0x4000u) == 0u);
    assert(box_hidden0(1u, hmin, 0, 0, 15, 15, 0x10000u) == 0u);  /* qn overflow */
    assert(box_hidden0(0u, hmin, 0, 0, 15, 15, 0x1000u) == 0u);   /* hiz_ok == 0 */
    puts("OK occ_gpu_hiz");
    return 0;
}
`

func TestOccGpuHiZConservative(t *testing.T) {
	dir := t.TempDir()
	src := filepath.Join(dir, "occ_gpu_hiz_driver.c")
	if err := os.WriteFile(src, []byte(occGpuHizDriver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "occ_gpu_hiz_driver")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	var tried strings.Builder
	built := ""
	for _, cc := range hostCCs() {
		cmd := exec.Command(cc, "-O2", "-std=c11", "-Wall", "-Wextra", "-Werror", src, "-o", exe)
		if out, err := cmd.CombinedOutput(); err != nil {
			fmt.Fprintf(&tried, "%s: %v\n%s\n", cc, err, out)
			continue
		}
		built = cc
		break
	}
	if built == "" {
		t.Skipf("no working host C compiler found:\n%s", tried.String())
	}
	out, err := exec.Command(exe).CombinedOutput()
	if err != nil || !strings.Contains(string(out), "OK occ_gpu_hiz") {
		t.Fatalf("occ_gpu_hiz_driver failed (%v):\n%s", err, out)
	}
}
