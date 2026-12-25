package hosttest

import (
	"bytes"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

const texFilterDriver = `
#include <stdio.h>
#include <stdint.h>
#include <string.h>

typedef uint8_t  u8;
typedef uint32_t u32;

static u32 fake_tss[4][32];
static u32 fake_tex_buf[4][8];
static u32 fake_dirty;
static u32 fake_bound[4];

#define TFL_STAGES 2u
static u32 tfl_save[TFL_STAGES][2];
static u8  tfl_elig[TFL_STAGES];
static u8  tfl_mod_mask;

static u32 tfl_eligible_host(const u32 *t)
{
    u32 f;
    if (!t || t[4]) return 0u;
    f = t[3];
    return !(f & 4u) && ((f >> 4) & 0xFu) == 2u && ((f >> 16) & 0xFu) > 1u;
}

static void tfl_flush_host(u32 aniso)
{
    u32 s;
    if (!aniso) {
        u32 m = tfl_mod_mask;
        tfl_mod_mask = 0u;
        for (s = 0u; m; s++, m >>= 1) {
            if (m & 1u) {
                fake_tss[s][14] = tfl_save[s][0];
                fake_tss[s][18] = tfl_save[s][1];
            }
        }
        return;
    }
    tfl_mod_mask = 0u;
    for (s = 0u; s < TFL_STAGES; s++) {
        u32 *d;
        tfl_elig[s] = (u8)tfl_eligible_host(fake_bound[s] ? fake_tex_buf[s] : NULL);
        if (!tfl_elig[s]) continue;
        d = fake_tss[s];
        if (d[14] != 2u) continue;
        tfl_save[s][0] = d[14];
        tfl_save[s][1] = d[18];
        d[14] = 3u;
        d[18] = aniso;
        tfl_mod_mask |= (u8)(1u << s);
    }
}

static void tfl_settex_host(const u32 *t, u32 stage)
{
    u32 s = stage & 3u;
    if (s >= TFL_STAGES) return;
    if (tfl_eligible_host(t) != tfl_elig[s]) fake_dirty |= 0x10u;
}

static int fails;
static void eq(const char *n, u32 got, u32 want)
{
    if (got != want) { printf("FAIL %s got=%u want=%u\n", n, got, want); fails++; }
}

int main(void)
{
    u32 s;
    u32 mip4[8] = {0, 0, 0, (2u << 4) | (4u << 16), 0};
    u32 mip1[8] = {0, 0, 0, (2u << 4) | (1u << 16), 0};
    u32 cube[8] = {0, 0, 0, (2u << 4) | (4u << 16) | 4u, 0};
    u32 lin[8]  = {0, 0, 0, (2u << 4) | (4u << 16), 128u};

    /* 1. Eligibility rules: 2D swizzled non-cube >1 mip only */
    eq("elig_mip4", tfl_eligible_host(mip4), 1u);
    eq("elig_mip1", tfl_eligible_host(mip1), 0u);
    eq("elig_cube", tfl_eligible_host(cube), 0u);
    eq("elig_lin",  tfl_eligible_host(lin),  0u);
    eq("elig_null", tfl_eligible_host(NULL), 0u);

    /* 2. Stages 0-1 upgraded (MINFILTER only, MAG/MIP untouched); stages 2-3 untouched */
    for (s = 0u; s < 4u; s++) {
        memcpy(fake_tex_buf[s], mip4, sizeof mip4);
        fake_bound[s] = 1u;
        fake_tss[s][13] = 2u; fake_tss[s][14] = 2u; fake_tss[s][15] = 1u; fake_tss[s][18] = 1u;
    }
    tfl_flush_host(4u);
    eq("s0_mag", fake_tss[0][13], 2u); eq("s0_min", fake_tss[0][14], 3u); eq("s0_mip", fake_tss[0][15], 1u); eq("s0_an", fake_tss[0][18], 4u);
    eq("s1_mag", fake_tss[1][13], 2u); eq("s1_min", fake_tss[1][14], 3u); eq("s1_mip", fake_tss[1][15], 1u); eq("s1_an", fake_tss[1][18], 4u);
    eq("s2_min", fake_tss[2][14], 2u); eq("s2_an",  fake_tss[2][18], 1u);
    eq("s3_min", fake_tss[3][14], 2u); eq("s3_an",  fake_tss[3][18], 1u);

    /* 3. Exact restore */
    tfl_flush_host(0u);
    eq("s0_rest_min", fake_tss[0][14], 2u); eq("s0_rest_an", fake_tss[0][18], 1u);
    eq("s1_rest_min", fake_tss[1][14], 2u); eq("s1_rest_an", fake_tss[1][18], 1u);
    eq("mod_mask_clr", tfl_mod_mask, 0u);

    /* 4. settex ignores stages 2-3, flags dirty on stage 0-1 eligibility change */
    fake_dirty = 0u;
    tfl_settex_host(mip1, 2u);
    tfl_settex_host(mip1, 3u);
    eq("dirty_s23_ignored", fake_dirty, 0u);
    tfl_settex_host(mip1, 0u);
    eq("dirty_s0_flagged", fake_dirty, 0x10u);

    if (fails) return 1;
    printf("OK tex_filter_hosttest\n");
    return 0;
}
`

func TestTexFilterContract(t *testing.T) {
	dir := t.TempDir()
	src := filepath.Join(dir, "tex_filter_driver.c")
	if err := os.WriteFile(src, []byte(texFilterDriver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "tex_filter_driver")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	var tried strings.Builder
	built := ""
	for _, cc := range hostCCs() {
		env := append(os.Environ(), "PATH="+filepath.Dir(cc)+string(os.PathListSeparator)+os.Getenv("PATH"))
		cmd := exec.Command(cc, "-O2", "-std=c11", "-Wall", "-Wextra", "-Werror", "-Wconversion", src, "-o", exe)
		cmd.Env = env
		out, err := cmd.CombinedOutput()
		if err != nil {
			fmt.Fprintf(&tried, "%s: %v\n%s\n", cc, err, out)
			continue
		}
		built = cc
		break
	}
	if built == "" {
		t.Skipf("no host C compiler available:\n%s", tried.String())
	}
	cmd := exec.Command(exe)
	var out, errb bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &errb
	if err := cmd.Run(); err != nil {
		t.Fatalf("driver (%s): %v\nstdout:\n%s\nstderr:\n%s", built, err, out.String(), errb.String())
	}
	if got := strings.TrimSpace(strings.ReplaceAll(out.String(), "\r\n", "\n")); got != "OK tex_filter_hosttest" {
		t.Fatalf("output = %q, want %q", got, "OK tex_filter_hosttest")
	}
}
