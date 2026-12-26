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
#define FB_POOL_720  0x1280000u
#define FB_POOL_2X   0x1E00000u
#define FB_POOL_HUGE 0x2A80000u
%s
static int fails;
static void eq(const char *n, u32 got, u32 want) {
    if (got != want) { printf("FAIL %%s got=0x%%x want=0x%%x\n", n, got, want); fails++; }
}
int main(void) {
    eq("720p_noaa",    fb_pool_bytes_for_mode(720u, 0u),       FB_POOL_720);
    eq("720p_1x",      fb_pool_bytes_for_mode(720u, 0x2011u),  FB_POOL_720);
    eq("720p_2x_msaa", fb_pool_bytes_for_mode(720u, 0x1121u),  FB_POOL_2X);
    eq("720p_2x_ssv",  fb_pool_bytes_for_mode(720u, 0x2012u),  FB_POOL_2X);
    eq("720p_4x_msaa", fb_pool_bytes_for_mode(720u, 0x1122u),  FB_POOL_HUGE);
    eq("1080i_noaa",   fb_pool_bytes_for_mode(1080u, 0u),      FB_POOL_HUGE);
    eq("1088_noaa",    fb_pool_bytes_for_mode(1088u, 0u),      FB_POOL_HUGE);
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
