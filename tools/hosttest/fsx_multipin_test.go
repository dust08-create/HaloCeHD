package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

const fsxMultiPinDriver = `
#include <stdio.h>
#include <stdint.h>
#include <string.h>

typedef uint8_t  u8;
typedef uint32_t u32;

#define FZ_NPINS 8u
#define FZ_LEAF  44u

static u32 fx_len(const char *s) {
    u32 n = 0u;
    while (s[n]) n++;
    return n;
}
static u32 fx_ieq(const char *a, const char *b) {
    while (*a && *b) {
        u8 ca = (u8)*a++, cb = (u8)*b++;
        if (ca >= 'A' && ca <= 'Z') ca |= 0x20u;
        if (cb >= 'A' && cb <= 'Z') cb |= 0x20u;
        if (ca != cb) return 0u;
    }
    return *a == 0 && *b == 0;
}
static u32 fz_sfx(const char *s, u32 n, const char *x) {
    u32 k = fx_len(x);
    return n > k && fx_ieq(s + n - k, x);
}

%PROD_BLOCK%

int main(void) {
    /* 1. Extension tracking: .sm, .smm, .occ tracked; .s~, .o~ temps; foreign untouched */
    if (!fz_is_tracked("a30.sm", 6u)) return 1;
    if (!fz_is_tracked("a30.smm", 7u)) return 2;
    if (!fz_is_tracked("A30.OCC", 7u)) return 3;
    if (fz_is_tracked("savegame.bin", 12u)) return 4;
    if (fz_is_tracked(".occ", 4u)) return 5; /* empty stem must not match */
    if (!fz_is_temp("a30.s~", 6u) || !fz_is_temp("a30.o~", 6u)) return 6;
    if (fz_is_temp("a30.occ", 7u)) return 7;

    /* 2. Automatic client slot routing: .smm -> slot 0, .occ -> slot 1 (no clobbering!) */
    if (fz_slot_for_leaf("a30.smm") != 0u) return 10;
    if (fz_slot_for_leaf("a30.occ") != 1u) return 11;
    if (fz_slot_for_leaf("a30.sm") != 2u) return 19; /* .sm separate from .smm */

    fz_pin_set(fz_slot_for_leaf("a30.smm"), "a30.smm");
    fz_pin_set(fz_slot_for_leaf("a30.occ"), "a30.occ");
    if (!fz_is_pinned("a30.smm") || !fz_is_pinned("A30.OCC")) return 12;
    if (fz_is_pinned("b30.smm") || fz_is_pinned("b30.occ")) return 13;

    /* 3. Same-map clients coexist; switching maps drops the previous map's .occ/.smm/.sm pins */
    fz_unpin_stale("A30.smm");
    if (!fz_is_pinned("a30.smm") || !fz_is_pinned("a30.occ")) return 20;
    fz_pin_set(2u, "a30.sm");
    if (!fz_is_pinned("a30.smm") || !fz_is_pinned("a30.sm")) return 21;
    fz_unpin_stale("b30.smm");
    fz_pin_set(fz_slot_for_leaf("b30.smm"), "b30.smm");
    if (fz_is_pinned("a30.smm") || fz_is_pinned("a30.occ") || fz_is_pinned("a30.sm")) return 14;
    if (!fz_is_pinned("b30.smm")) return 15;

    /* 4. Explicit additional client slots (2..7) and out-of-range / NULL clear safety */
    fz_pin_set(2u, "zram_spill.bin");
    fz_pin_set(7u, "tex_lru.bin");
    fz_pin_set(8u, "oob.bin"); /* ignored cleanly */
    if (!fz_is_pinned("zram_spill.bin") || !fz_is_pinned("tex_lru.bin") || fz_is_pinned("oob.bin")) return 16;

    /* 5. Overlong filename truncates safely within FZ_LEAF without overflow */
    fz_pin_set(3u, "01234567890123456789012345678901234567890123456789.occ");
    if (fz_pins[3][FZ_LEAF - 1u] != 0) return 17;

    fz_pin_set(2u, NULL);
    if (fz_is_pinned("zram_spill.bin")) return 18;
    return 0;
}
`

func TestH238FsxMultiPin(t *testing.T) {
	gcc, err := exec.LookPath("gcc")
	if err != nil {
		t.Skipf("gcc not in PATH: %v", err)
	}
	root := filepath.Join("..", "..")
	raw, err := os.ReadFile(filepath.Join(root, "src", "fsx.c"))
	if err != nil {
		t.Fatalf("read src/fsx.c: %v", err)
	}
	s := string(raw)
	const beg = "/* FZ_MULTIPIN_BEGIN"
	const end = "/* FZ_MULTIPIN_END */"
	i0 := strings.Index(s, beg)
	i1 := strings.Index(s, end)
	if i0 < 0 || i1 < 0 || i1 <= i0 {
		t.Fatalf("missing FZ_MULTIPIN_BEGIN/END markers in src/fsx.c")
	}
	src := strings.Replace(fsxMultiPinDriver, "%PROD_BLOCK%", s[i0:i1+len(end)], 1)

	dir := t.TempDir()
	cPath := filepath.Join(dir, "fsx_multipin_test.c")
	binName := "fsx_multipin_test"
	if runtime.GOOS == "windows" {
		binName += ".exe"
	}
	binPath := filepath.Join(dir, binName)
	if err := os.WriteFile(cPath, []byte(src), 0644); err != nil {
		t.Fatalf("write driver: %v", err)
	}
	cmd := exec.Command(gcc, "-std=c99", "-O2", "-Wall", "-Wextra", "-Werror", cPath, "-o", binPath)
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("gcc compile failed: %v\n%s", err, out)
	}
	if out, err := exec.Command(binPath).CombinedOutput(); err != nil {
		t.Fatalf("fsx_multipin_test failed: %v\n%s", err, out)
	}
}
