// tools/hosttest/fsx_multipin_test.go - #238 fz_pins[8] multi-pin & eviction stress hosttest.
// Compiles the exact FZ_MULTIPIN_BEGIN..FZ_MULTIPIN_END block from src/fsx.c.
package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

const fsxMultipinHarness = `
#include <stdio.h>
#include <stdint.h>
#include <string.h>
typedef uint32_t u32; typedef uint8_t u8;
#define FZ_NPINS 8u
#define FZ_LEAF  48u
static u32 fx_len(const char *s) { return (u32)strlen(s); }
static u32 fx_ieq(const char *a, const char *b) {
    while (*a && *b) {
        char ca = *a++, cb = *b++;
        if (ca >= 'A' && ca <= 'Z') ca += 32;
        if (cb >= 'A' && cb <= 'Z') cb += 32;
        if (ca != cb) return 0u;
    }
    return *a == *b;
}
static u32 fz_sfx(const char *s, u32 n, const char *x) {
    u32 nx = (u32)strlen(x);
    return n >= nx && fx_ieq(s + n - nx, x);
}
/*__PROD_BLOCK__*/
static int fails = 0;
static void chk(const char *name, u32 cond) {
    if (!cond) { printf("FAIL %s\n", name); fails++; }
}
typedef struct { char name[FZ_LEAF]; u32 stamp; u8 live; } ent_t;
static ent_t tab[12];
static u32 evict_one(const char *keep) {
    u32 i, b = 0xFFFFFFFFu;
    for (i = 0u; i < 12u; i++)
        if (tab[i].live && !(keep && fx_ieq(tab[i].name, keep)) &&
            !fz_is_pinned(tab[i].name) && (b == 0xFFFFFFFFu || tab[i].stamp < tab[b].stamp)) b = i;
    if (b == 0xFFFFFFFFu) return 0u;
    tab[b].live = 0u;
    return 1u;
}
int main(void) {
    u32 i;
    chk("slot_smm", fz_slot_for_leaf("a30.smm") == 0u);
    chk("slot_occ", fz_slot_for_leaf("a30.occ") == 1u);
    chk("slot_sm",  fz_slot_for_leaf("a30.sm")  == 2u);
    fz_pin_set(0u, "a30.smm"); fz_pin_set(1u, "a30.occ"); fz_pin_set(2u, "a30.sm");
    fz_pin_set(0u, "A30.SMM");
    chk("pin_smm_ci", fz_is_pinned("a30.smm"));
    chk("pin_occ",    fz_is_pinned("a30.occ"));
    chk("pin_sm",     fz_is_pinned("a30.sm"));

    chk("tmp_s", fz_is_temp("a30.s~", 6u) && !fz_is_tracked("a30.s~", 6u));
    chk("tmp_o", fz_is_temp("a30.o~", 6u) && !fz_is_tracked("a30.o~", 6u));
    chk("trk_occ", fz_is_tracked("a30.occ", 7u) && !fz_is_temp("a30.occ", 7u));

    const char *sat[8] = {"a30.smm","a30.occ","a30.sm","a30.a","a30.b","a30.c","a30.d","a30.e"};
    for (i = 0u; i < 8u; i++) { fz_pin_set(i, sat[i]); strcpy(tab[i].name, sat[i]); tab[i].stamp = i + 1u; tab[i].live = 1u; }
    fz_pin_set(8u, "overflow.smm");
    chk("oob_ignored", !fz_is_pinned("overflow.smm"));
    strcpy(tab[8].name, "b30.smm"); tab[8].stamp = 9u; tab[8].live = 1u;
    chk("evict_unpinned_first", evict_one(0) == 1u && !tab[8].live);
    chk("evict_refuses_all_pinned", evict_one(0) == 0u);

    fz_unpin_stale("b40.smm");
    for (i = 0u; i < 8u; i++) chk("stale_cleared", !fz_is_pinned(sat[i]));
    chk("evict_after_unpin", evict_one("b40.smm") == 1u && !tab[0].live);
    return fails ? 1 : 0;
}
`

func TestFSXMultipinStress(t *testing.T) {
	raw, err := os.ReadFile(filepath.Join("..", "..", "src", "fsx.c"))
	if err != nil {
		t.Fatalf("read src/fsx.c: %v", err)
	}
	s := string(raw)
	const bTok, eTok = "/* FZ_MULTIPIN_BEGIN", "/* FZ_MULTIPIN_END */"
	bi, ei := strings.Index(s, bTok), strings.Index(s, eTok)
	if bi < 0 || ei < bi {
		t.Fatalf("FZ_MULTIPIN_BEGIN..END block missing in src/fsx.c")
	}
	src := strings.Replace(fsxMultipinHarness, "/*__PROD_BLOCK__*/", s[bi:ei+len(eTok)], 1)
	dir := t.TempDir()
	cPath := filepath.Join(dir, "fsx_multipin.c")
	exePath := filepath.Join(dir, "fsx_multipin.exe")
	if err := os.WriteFile(cPath, []byte(src), 0644); err != nil {
		t.Fatalf("write C: %v", err)
	}
	if out, err := exec.Command("gcc", "-O2", "-Wall", "-Wextra", "-o", exePath, cPath).CombinedOutput(); err != nil {
		t.Fatalf("gcc failed: %v\n%s", err, out)
	}
	if out, err := exec.Command(exePath).CombinedOutput(); err != nil {
		t.Fatalf("fsx_multipin failed: %v\n%s", err, out)
	}
}
