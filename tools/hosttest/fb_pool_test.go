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

func TestFBPoolBytesForMode(t *testing.T) {
	srcBytes, err := os.ReadFile(filepath.Join("..", "..", "src", "fb_pool.c"))
	if err != nil {
		t.Fatal(err)
	}
	src := string(srcBytes)
	const beg, end = "/* FB_POOL_SIZE_BEGIN", "/* FB_POOL_SIZE_END */"
	i0, i1 := strings.Index(src, beg), strings.Index(src, end)
	if i0 < 0 || i1 < 0 || i1 <= i0 {
		t.Fatal("FB_POOL_SIZE_BEGIN..END markers not found in src/fb_pool.c")
	}
	block := src[i0 : i1+len(end)]

	driver := fmt.Sprintf(`
#include <stdio.h>
#include <stdint.h>
typedef uint32_t u32;
typedef uint16_t u16;
%s
static int fails;
static void eq(const char *n, u32 got, u32 want) {
    if (got != want) { printf("FAIL %%s got=0x%%x want=0x%%x\n", n, got, want); fails++; }
}
int main(void) {
    /* Zero-slack mode-exact fb_pool sizes (#1472) */
    eq("480p_noaa",      fb_pool_mode_bytes(640u,  480u,  0u,      0u, 2u, 480u),  0x04B0000u); /* 4.6875 MiB */
    eq("720p_noaa",      fb_pool_mode_bytes(1280u, 720u,  0u,      0u, 2u, 720u),  0x0E10000u); /* 14.0625 MiB (no 4.44 MiB slack!) */
    eq("480p_wide",      fb_pool_mode_bytes(1280u, 720u,  0x2011u, 1u, 2u, 480u),  0x1068000u); /* 16.40625 MiB (includes 2.34 MiB hybrid temp) */
    eq("720p_2x_msaa",   fb_pool_mode_bytes(1280u, 720u,  0x1121u, 0u, 2u, 720u),  0x189C000u); /* 24.609375 MiB */
    eq("480w_2x_msaa",   fb_pool_mode_bytes(1280u, 720u,  0x1121u, 1u, 2u, 480u),  0x1C20000u); /* 28.125 MiB (+ aa1x) */
    eq("720p_4x_msaa",   fb_pool_mode_bytes(1280u, 720u,  0x1122u, 0u, 2u, 720u),  0x26AC000u); /* 38.671875 MiB */
    eq("1080i_field",    fb_pool_mode_bytes(1920u, 540u,  0u,      0u, 2u, 540u),  0x1540000u); /* 21.25 MiB */
    eq("1080i_noaa",     fb_pool_mode_bytes(1920u, 1080u, 0u,      0u, 2u, 1080u), 0x2A80000u); /* 42.5 MiB */
    if (fails) return 1;
    printf("OK fb_pool_test\n");
    return 0;
}
`, block)

	dir := t.TempDir()
	cpath := filepath.Join(dir, "fb_pool_driver.c")
	if err := os.WriteFile(cpath, []byte(driver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "fb_pool_driver")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	var tried strings.Builder
	built := ""
	for _, cc := range hostCCs() {
		env := append(os.Environ(), "PATH="+filepath.Dir(cc)+string(os.PathListSeparator)+os.Getenv("PATH"))
		cmd := exec.Command(cc, "-O2", "-std=c11", "-Wall", "-Wextra", "-Werror", cpath, "-o", exe)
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
	if got := strings.TrimSpace(strings.ReplaceAll(out.String(), "\r\n", "\n")); got != "OK fb_pool_test" {
		t.Fatalf("output = %q, want %q", got, "OK fb_pool_test")
	}
}
