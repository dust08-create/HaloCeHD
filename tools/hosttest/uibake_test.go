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

// #897 slice 1: the pure ui.map cache-key logic (src/dev/ui_bake.h) runs here for real. The driver below includes ui_bake.h verbatim, builds a synthetic
// 2048-byte ui cache header (#898: 'head', version 5, "ui" at +0x20, 'foot' at +0x7FC), stamps it, and checks the warm hit plus every invalidation the
// brief names: recipe bump, source size/mtime change, corrupted stamp CRC, and invalid cache headers. The header logic is byte-explicit and
// pointer-size independent, so unlike hit_test.go this driver needs no 32-bit program; it skips cleanly when no host compiler is available.

const uibakeDriver = `
#include <stdio.h>
#include <string.h>
#include <stdint.h>
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32; typedef int32_t s32;
@UIBAKE@

static u8 hdr[UIBAKE_HDR_BYTES];
static int fails;

static void expect(const char *name, unsigned long got, unsigned long want)
{
    if (got == want)
        printf("%s %lu\n", name, got);
    else {
        printf("FAIL %s got %lu want %lu\n", name, got, want);
        fails++;
    }
}

static void make_header(void)
{
    memset(hdr, 0, sizeof hdr);
    memcpy(hdr, "head", 4);
    uibake_w32(hdr + 4, 5u);
    memcpy(hdr + 0x20, "ui", 3);
    memcpy(hdr + 0x7FC, "foot", 4);
}

int main(void)
{
    const u32 size = 0x02300000u, mlo = 0x11111111u, mhi = 0x01D00000u;
    printf("stamp %d off %d recipe %d\n", (int)sizeof(struct h7_uibake_stamp), (int)UIBAKE_STAMP_OFF, (int)UIBAKE_RECIPE_VER);
    expect("crc32 vector", (unsigned long)uibake_crc32((const u8 *)"123456789", 9u), 0xCBF43926ul);

    make_header();
    expect("valid header", uibake_header_valid(hdr), 1);
    expect("no stamp yet", uibake_stamp_match(hdr, UIBAKE_RECIPE_VER, size, mlo, mhi), 0);

    hdr[UIBAKE_STAMP_OFF - 1] = 0xA5;
    hdr[UIBAKE_STAMP_OFF + 32] = 0x5A;
    uibake_stamp_fill(hdr, UIBAKE_RECIPE_VER, size, mlo, mhi, 0xDEADBEEFu, 0u);
    expect("stamp magic", memcmp(hdr + UIBAKE_STAMP_OFF, "H7UB", 4) == 0, 1);
    expect("fill stays in stamp", hdr[UIBAKE_STAMP_OFF - 1] == 0xA5 && hdr[UIBAKE_STAMP_OFF + 32] == 0x5A, 1);
    expect("warm hit", uibake_stamp_match(hdr, UIBAKE_RECIPE_VER, size, mlo, mhi), 1);
    expect("recipe bump", uibake_stamp_match(hdr, UIBAKE_RECIPE_VER + 1u, size, mlo, mhi), 0);
    expect("size change", uibake_stamp_match(hdr, UIBAKE_RECIPE_VER, size + 1u, mlo, mhi), 0);
    expect("mtime lo change", uibake_stamp_match(hdr, UIBAKE_RECIPE_VER, size, mlo + 1u, mhi), 0);
    expect("mtime hi change", uibake_stamp_match(hdr, UIBAKE_RECIPE_VER, size, mlo, mhi + 1u), 0);

    hdr[UIBAKE_STAMP_OFF + 20] ^= 0xFF;               /* baked_crc32: covered by hdr_crc32, so the stamp no longer matches */
    expect("corrupt baked crc", uibake_stamp_match(hdr, UIBAKE_RECIPE_VER, size, mlo, mhi), 0);
    hdr[UIBAKE_STAMP_OFF + 20] ^= 0xFF;
    hdr[UIBAKE_STAMP_OFF + 28] ^= 0x01;               /* hdr_crc32 itself */
    expect("corrupt hdr crc", uibake_stamp_match(hdr, UIBAKE_RECIPE_VER, size, mlo, mhi), 0);
    hdr[UIBAKE_STAMP_OFF + 28] ^= 0x01;
    hdr[UIBAKE_STAMP_OFF] = 'X';
    expect("corrupt magic", uibake_stamp_match(hdr, UIBAKE_RECIPE_VER, size, mlo, mhi), 0);
    expect("null match", uibake_stamp_match(NULL, UIBAKE_RECIPE_VER, size, mlo, mhi), 0);

    make_header();
    hdr[0] = 'x';
    expect("bad head", uibake_header_valid(hdr), 0);
    make_header();
    uibake_w32(hdr + 4, 4u);
    expect("bad version", uibake_header_valid(hdr), 0);
    make_header();
    memcpy(hdr + 0x20, "ux", 3);
    expect("bad name", uibake_header_valid(hdr), 0);
    make_header();
    hdr[0x7FC] = 'x';
    expect("bad foot", uibake_header_valid(hdr), 0);
    expect("null header", uibake_header_valid(NULL), 0);

    puts(fails ? "FAILURES" : "ok");
    return fails != 0;
}
`

func buildUibakeDriver(t *testing.T) string {
	t.Helper()
	hdr, err := os.ReadFile(filepath.Join("..", "..", "src", "dev", "ui_bake.h"))
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	src := filepath.Join(dir, "uibake.c")
	driver := strings.Replace(uibakeDriver, "@UIBAKE@", strings.ReplaceAll(string(hdr), "\r\n", "\n"), 1)
	if err := os.WriteFile(src, []byte(driver), 0o644); err != nil {
		t.Fatal(err)
	}
	probe := filepath.Join(dir, "probe.c")
	if err := os.WriteFile(probe, []byte("#include <stdio.h>\nint main(void) { puts(\"probe\"); return 0; }\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "uibake")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	flags := []string{"-O2", "-Wall", "-Wextra", "-Werror"}
	var tried strings.Builder
	for _, cc := range hostCCs() {
		env := append(os.Environ(), "PATH="+filepath.Dir(cc)+string(os.PathListSeparator)+os.Getenv("PATH"))
		// Only a compiler that builds and links a program is a candidate; with one, a driver
		// failure is a real failure in ui_bake.h, not a missing toolchain to skip over.
		cmd := exec.Command(cc, append(append([]string{}, flags...), "-o", filepath.Join(dir, "probe"), probe)...)
		cmd.Env = env
		if out, err := cmd.CombinedOutput(); err != nil {
			fmt.Fprintf(&tried, "%s: %v\n%s\n", cc, err, out)
			continue
		}
		cmd = exec.Command(cc, append(append([]string{}, flags...), "-o", exe, src)...)
		cmd.Env = env
		if out, err := cmd.CombinedOutput(); err != nil {
			t.Fatalf("%s builds programs but not the ui_bake driver:\n%s", cc, out)
		}
		return exe
	}
	t.Skipf("no host C compiler can build a program (set H7_HOST_CC to one that can):\n%s", tried.String())
	return ""
}

func TestUibakeStamp(t *testing.T) {
	exe := buildUibakeDriver(t)
	cmd := exec.Command(exe)
	var out, errb bytes.Buffer
	cmd.Stdout = &out
	cmd.Stderr = &errb
	if err := cmd.Run(); err != nil {
		t.Fatalf("driver: %v\nstdout:\n%s\nstderr:\n%s", err, out.String(), errb.String())
	}
	want := `stamp 32 off 128 recipe 1
crc32 vector 3421780262
valid header 1
no stamp yet 0
stamp magic 1
fill stays in stamp 1
warm hit 1
recipe bump 0
size change 0
mtime lo change 0
mtime hi change 0
corrupt baked crc 0
corrupt hdr crc 0
corrupt magic 0
null match 0
bad head 0
bad version 0
bad name 0
bad foot 0
null header 0
ok
`
	if got := strings.ReplaceAll(out.String(), "\r\n", "\n"); got != want {
		t.Errorf("driver output:\n%s\nwant:\n%s", got, want)
	}
}
