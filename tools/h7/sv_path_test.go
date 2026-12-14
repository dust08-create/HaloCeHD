package main

import (
	"bytes"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"testing"
)

// #778 (saves in the game folder). The path rules of src/sv_path.h run here as the console's own code: the test compiles that very header with the
// PC's C compiler behind a few lines that feed it a table (the driver below is a Go string, the program is this test) and compares the answers.
// Nothing is re-implemented in Go: the expected values are the table, the code under test is the console's.

// hostCCs lists the C compilers on the PC, best guess first: H7_HOST_CC, then gcc, cc, clang on the PATH, then the usual Windows places (a clang without
// the C library headers is skipped when it does not compile the driver).
func hostCCs() []string {
	var l []string
	if p := os.Getenv("H7_HOST_CC"); p != "" {
		l = append(l, p)
	}
	for _, n := range []string{"gcc", "cc", "clang"} {
		if p, err := exec.LookPath(n); err == nil {
			l = append(l, p)
		}
	}
	for _, p := range []string{`C:\msys64\ucrt64\bin\gcc.exe`, `C:\msys64\mingw64\bin\gcc.exe`, `C:\Program Files\LLVM\bin\clang.exe`} {
		if _, err := os.Stat(p); err == nil {
			l = append(l, p)
		}
	}
	return l
}

const svDriver = `
typedef unsigned u32;
typedef unsigned char u8;
#include <stdio.h>
#include <string.h>
#include "sv_path.h"
/* check: one folder per input line, the answer per output line. add: "cap<TAB>base<TAB>suffix". */
int main(int argc, char **argv)
{
    char line[1024], buf[1024];
    int add = argc > 1 && !strcmp(argv[1], "add"), let = argc > 1 && !strcmp(argv[1], "letter");
    while (fgets(line, sizeof line, stdin)) {
        size_t n = strlen(line);
        while (n && (line[n - 1] == '\n' || line[n - 1] == '\r')) line[--n] = 0;
        if (let) { printf("%u\n", sv_letter(line, (u32)n)); continue; }
        if (!add) { printf("%u\n", sv_root_check(line, (u32)n)); continue; }
        {
            char *t1 = strchr(line, '\t'), *t2 = t1 ? strchr(t1 + 1, '\t') : 0;
            u32 cap, bn, r;
            if (!t2) { puts("bad"); continue; }
            *t1 = 0; *t2 = 0; cap = (u32)atoi(line);
            strcpy(buf, t1 + 1); bn = (u32)strlen(buf);
            r = sv_add(buf, cap, bn, t2 + 1);
            printf("%u %s\n", r, r ? buf : "-");
        }
    }
    return 0;
}
`

func buildSvDriver(t *testing.T) string {
	t.Helper()
	src, err := filepath.Abs(filepath.Join("..", "..", "src"))
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	c := filepath.Join(dir, "drv.c")
	// the header only needs stdlib's atoi for the driver itself
	if err := os.WriteFile(c, []byte(strings.Replace(svDriver, "#include <string.h>", "#include <string.h>\n#include <stdlib.h>", 1)), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "drv")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	var tried strings.Builder
	for _, cc := range hostCCs() {
		cmd := exec.Command(cc, "-Wall", "-Werror", "-O1", "-I", src, "-o", exe, c)
		cmd.Env = append(os.Environ(), "PATH="+filepath.Dir(cc)+string(os.PathListSeparator)+os.Getenv("PATH")) // a MinGW gcc finds its own DLLs and cc1 there
		out, err := cmd.CombinedOutput()
		if err == nil {
			return exe
		}
		fmt.Fprintf(&tried, "%s: %v\n%s\n", cc, err, out)
	}
	t.Fatalf("no host C compiler built src/sv_path.h with the test driver (set H7_HOST_CC to one that has the C library headers):\n%s", tried.String())
	return ""
}

func runSvDriver(t *testing.T, exe, mode, in string) []string {
	t.Helper()
	cmd := exec.Command(exe, mode)
	cmd.Stdin = strings.NewReader(in)
	out, err := cmd.Output()
	if err != nil {
		t.Fatal(err)
	}
	return strings.Split(strings.ReplaceAll(strings.TrimRight(string(out), "\r\n"), "\r", ""), "\n")
}

func TestSavesPathRules(t *testing.T) {
	t.Parallel()
	const (
		ok, empty, notHDD, tooLong = 0, 1, 2, 3 // sv_path.h SV_OK, SV_E_ROOT, SV_E_HDD, SV_E_LONG
		hd                         = `\Device\Harddisk0\Partition1`
	)
	rest := func(n int) string { return `\` + strings.Repeat("a", n-1) } // n characters after the device part, the leading backslash counted
	cases := []struct {
		name, root string
		want       int
	}{
		{"partition root", hd, ok},
		{"partition root with a trailing slash", hd + `\`, ok},
		{"partition root, two trailing slashes", hd + `\\`, ok},
		{"the game folder", hd + `\Halo`, ok},
		{"the game folder with a trailing slash", hd + `\Halo\`, ok},
		{"a subfolder (a dev build run from h720dev\\xbx)", hd + `\Halo\h720dev\xbx`, ok},
		{"lower case partition, as the stock path writes it", `\Device\Harddisk0\partition1\Halo`, ok},
		{"all lower case", `\device\harddisk0\partition1\halo`, ok},
		{"a big partition number", `\Device\Harddisk0\Partition14\Games\Halo`, ok},
		{"empty", ``, empty},
		{"only slashes", `\\\`, empty},
		{"the disc", `\Device\CdRom0`, notHDD},
		{"a disc folder", `\Device\CdRom0\Halo`, notHDD},
		{"a memory unit", `\Device\MU_0\Halo`, notHDD},
		{"the raw disk", `\Device\Harddisk0\Partition0\Halo`, notHDD},
		{"no partition number", `\Device\Harddisk0\Partition\Halo`, notHDD},
		{"a name glued to the number", `\Device\Harddisk0\Partition1x\Halo`, notHDD},
		{"three digit partition", `\Device\Harddisk0\Partition123\Halo`, notHDD},
		{"no disk number", `\Device\Harddisk\Partition1\Halo`, notHDD},
		{"a drive letter, not a device path", `D:\Halo`, notHDD},
		{"a prefix only", `\Device\Harddisk0`, notHDD},
		{"211 characters inside the partition (the most)", hd + rest(211), ok},
		{"212 characters inside the partition", hd + rest(212), tooLong},
		{"211 characters, with a trailing slash", hd + rest(211) + `\`, ok},
		{"a long device part does not count", `\Device\Harddisk0\Partition99` + rest(211), ok},
		{"long and not a disk", `\Device\CdRom0` + rest(300), notHDD},
	}
	exe := buildSvDriver(t)
	var in strings.Builder
	for _, c := range cases {
		in.WriteString(c.root + "\n")
	}
	got := runSvDriver(t, exe, "check", in.String())
	if len(got) != len(cases) {
		t.Fatalf("%d answers for %d cases:\n%v", len(got), len(cases), got)
	}
	for i, c := range cases {
		if g, _ := strconv.Atoi(got[i]); g != c.want {
			t.Errorf("%s: %q -> %s, want %d", c.name, c.root, got[i], c.want)
		}
	}
	// the constants the text and the doc state: 250 - 38 - 1 = 211 (one kept back), and 38 is the deepest save file
	deep := `\saves\UDATA\` + strings.Repeat("0", 12) + `\savegame.bin`
	if len(deep) != 38 || 250-len(deep)-1 != 211 {
		t.Fatalf("the deepest save path is %d characters (%s)", len(deep), deep)
	}
	hdr, err := os.ReadFile(filepath.Join("..", "..", "src", "sv_path.h"))
	if err != nil {
		t.Fatal(err)
	}
	for _, w := range []string{"#define SV_FATX_PATH   250u", "#define SV_DEEPEST     38u"} {
		if !bytes.Contains(hdr, []byte(w)) {
			t.Errorf("src/sv_path.h lost %q", w)
		}
	}
}

func TestSavesPathAppend(t *testing.T) {
	t.Parallel()
	exe := buildSvDriver(t)
	type c struct {
		cap        int
		base, suff string
		fits       bool
	}
	for _, x := range []c{
		{256, hd1 + `\Halo`, `\saves`, true},
		{16, "abcd", "efghij", true},      // 10 chars + NUL in 16
		{11, "abcd", "efghij", true},      // 10 chars + NUL = exactly 11
		{10, "abcd", "efghij", false},     // one short
		{256, strings.Repeat("a", 250), `\UDATA`, false},
		{256, strings.Repeat("a", 249), `\`, true},
		{256, strings.Repeat("a", 255), ``, true}, // nothing to add always fits (base is already inside the buffer)
	} {
		got := runSvDriver(t, exe, "add", fmt.Sprintf("%d\t%s\t%s\n", x.cap, x.base, x.suff))
		var n int
		var s string
		fmt.Sscanf(got[0], "%d %s", &n, &s)
		if x.fits {
			if n != len(x.base)+len(x.suff) || s != x.base+x.suff {
				t.Errorf("add %+v -> %q", x, got[0])
			}
		} else if n != 0 {
			t.Errorf("add %+v -> %q, want no room", x, got[0])
		}
	}
}

const hd1 = `\Device\Harddisk0\Partition1`

// The image patch is made by the build, only for a flavour with the switch, and only over the stock bytes.
func TestPatchSavesOnlyWhereTheSwitchIsOn(t *testing.T) {
	t.Parallel()
	r := loadReal(t)
	im := r.Image
	at := int(im.TextRaw + im.SavesVA - im.TextVA)
	stock := func() []byte {
		x := make([]byte, at+64)
		copy(x[at:], im.SavesOrig)
		return x
	}
	for _, f := range r.Flavours {
		sp := &spec{r: r, defines: r.cDefines(&f, map[string]bool{}, func(string) string { return "" })}
		x := stock()
		if err := sp.patchSaves(x); err != nil {
			t.Fatalf("%s: %v", f.Name, err)
		}
		want := f.Name == "dev" // D-arch-252 / #778: on for dev only until the import (#772 S3, S4) exists
		if got := bytes.Equal(x[at:at+5], im.SavesNew); got != want || (!got && !bytes.Equal(x[at:at+5], im.SavesOrig)) {
			t.Errorf("%s: patched %v, want %v (% x)", f.Name, got, want, x[at:at+5])
		}
	}
	sp := &spec{r: r, defines: []string{im.SavesDefine}}
	if err := sp.patchSaves(make([]byte, at+64)); err == nil {
		t.Error("a patch over bytes that are not the stock call was made")
	}
	if !bytes.Equal(im.SavesNew, []byte{0x83, 0xC4, 0x08, 0x31, 0xC0}) {
		t.Errorf("saves_new % x: add esp,8 ; xor eax,eax", im.SavesNew)
	}
}

// The addresses against the real stock image (local only, as the real build tests: skipped without it).
func TestSavesPatchAddressInTheStockImage(t *testing.T) {
	t.Parallel()
	root, _ := filepath.Abs(filepath.Join("..", ".."))
	b, err := os.ReadFile(stockXBEPath(root))
	if err != nil {
		t.Skip("no stock xbe: set H7_BASE_XBE or use a checkout inside the project folder")
	}
	im := loadReal(t).Image
	at := int(im.TextRaw + im.SavesVA - im.TextVA)
	if at+5 > len(b) || !bytes.Equal(b[at:at+5], im.SavesOrig) {
		t.Fatalf("stock bytes at 0x%x: % x, image.tsv says % x", im.SavesVA, b[at:at+5], im.SavesOrig)
	}
	// the NICKNAME.XBN record sv.c repoints (VA 0x1D6870): { len 0x2F, max 0x30, buf 0x1D6878 }, then the stock text
	// (found by the section table: .rdata)
	base, sh, secs, err := xbeSections(b)
	if err != nil {
		t.Fatal(err)
	}
	_ = sh
	va := int64(0x1D6870)
	for _, s := range secs {
		if va >= int64(s.words[1]) && va < int64(s.words[1])+int64(s.words[2]) {
			off := int64(s.words[3]) + va - int64(s.words[1])
			rec := b[off : off+8+48]
			want := append([]byte{0x2F, 0, 0x30, 0, 0x78, 0x68, 0x1D, 0}, append([]byte(`\Device\Harddisk0\partition1\UDATA\NICKNAME.XBN`), 0)...)
			if !bytes.Equal(rec, want) {
				t.Fatalf("record at 0x1D6870 (section %s, base 0x%x): % x", s.name, base, rec)
			}
			return
		}
	}
	t.Fatal("0x1D6870 is in no section")
}

// D: may point at another drive letter; the boot follows one level (sv_dlink) and then applies the same folder check.
func TestSavesDriveLetterTarget(t *testing.T) {
	t.Parallel()
	exe := buildSvDriver(t)
	cases := []struct {
		in   string
		want string
	}{
		{`\??\E:\Halo`, "1"}, {`\??\e:`, "1"}, {`\??\F:\a\b`, "1"},
		{`\??\E:x`, "0"}, {`\??\1:\a`, "0"}, {`\??\E`, "0"}, {`\??\EE:\a`, "0"}, {`\Device\Harddisk0\Partition1\Halo`, "0"}, {`D:\Halo`, "0"}, {``, "0"},
	}
	var in strings.Builder
	for _, c := range cases {
		in.WriteString(c.in + "\n")
	}
	got := runSvDriver(t, exe, "letter", in.String())
	if len(got) != len(cases) {
		t.Fatalf("answers %v", got)
	}
	for i, c := range cases {
		if got[i] != c.want {
			t.Errorf("sv_letter(%q) = %s, want %s", c.in, got[i], c.want)
		}
	}
}

// A recipe copy with image.tsv changed by edit.
func recipeWith(t *testing.T, edit func(string) string) error {
	t.Helper()
	dir := t.TempDir()
	for _, n := range []string{"flavours", "image", "cflags", "sources", "variants", "memory"} {
		b, err := os.ReadFile(filepath.Join(recipeDir(t), n+".tsv"))
		if err != nil {
			t.Fatal(err)
		}
		s := string(b)
		if n == "image" {
			s = edit(s)
		}
		if err := os.WriteFile(filepath.Join(dir, n+".tsv"), []byte(s), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	_, err := LoadRecipe(dir)
	return err
}

// An h7 that does not know an image.tsv key would ignore it silently (and build a dev image without the saves patch): it refuses instead;
// and a flavour with SAVES_FOLDER is refused when the saves_* rows are gone.
func TestRecipeRefusesUnknownImageKeysAndMissingSavesRows(t *testing.T) {
	t.Parallel()
	if err := recipeWith(t, func(s string) string { return s }); err != nil {
		t.Fatal(err)
	}
	if err := recipeWith(t, func(s string) string { return s + "saves_extra\t1\n" }); err == nil || !strings.Contains(err.Error(), "unknown key") {
		t.Errorf("unknown key: %v", err)
	}
	drop := func(s string) string {
		var o []string
		for _, l := range strings.Split(s, "\n") {
			if !strings.HasPrefix(l, "saves_") {
				o = append(o, l)
			}
		}
		return strings.Join(o, "\n")
	}
	if err := recipeWith(t, drop); err == nil || !strings.Contains(err.Error(), "no saves_* rows") {
		t.Errorf("missing rows: %v", err)
	}
}
