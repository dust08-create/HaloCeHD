package main

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

// TestConsoleXwProtRule compiles the console's own xw_prot (the text of src/dev/xl/xw.c, cut out between xw_lc and xw_dirl, not a copy)
// with a host C compiler and runs the table of names through it. Skipped when no host clang is installed.
// The rule (#793, D-proc-241): in the game root only a rename onto exactly default.xbe (mode 2) passes; every other default* name,
// the stock files and the game's folders stay protected in every mode; put / copy-to / mkdir (mode 1) and rm / rename-from (mode 0) refuse default.xbe.
func TestConsoleXwProtRule(t *testing.T) {
	cc, err := exec.LookPath("clang")
	if err != nil {
		if p := `C:\Program Files\LLVM\bin\clang.exe`; exists(p) {
			cc = p
		} else {
			t.Skip("no host clang: the rule is checked on the gate machine")
		}
	}
	src, err := os.ReadFile(filepath.Join("..", "..", "src", "dev", "xl", "xw.c"))
	if err != nil {
		t.Fatal(err)
	}
	s := string(src)
	i, j := strings.Index(s, "XLF static u32 xw_lc("), strings.Index(s, "XLF static u32 xw_dirl(")
	if i < 0 || j < i {
		t.Fatal("xw_lc .. xw_dirl not found in xw.c")
	}
	body := s[i:j]
	if !strings.Contains(body, "xw_prot(") || !strings.Contains(body, "xw_isdef(") {
		t.Fatal("xw_prot / xw_isdef are not in the cut-out text")
	}
	type tc struct {
		name string
		mode int
		want int
	}
	cases := []tc{
		// the one allowance: a rename onto default.xbe
		{"default.xbe", 2, 0}, {"DEFAULT.XBE", 2, 0}, {"Default.Xbe", 2, 0},
		// refused in every other mode
		{"default.xbe", 0, 1}, {"default.xbe", 1, 1}, // mode 1 is also what a rename of a FOLDER onto default.xbe gets (isdir)
		{"DEFAULT.XBE", 1, 1}, {"h720dev/boot/default.bak2", 2, 0}, {"default.bak2", 2, 1},
		// every other default* name, in every mode (the rename target mode included)
		{"default.xbe_orig", 2, 1}, {"default.xbe_orig", 1, 1}, {"default.xbe_orig", 0, 1}, {"default_hdd_patched.xbe", 2, 1}, {"defaultv1.xbe", 2, 1},
		{"default.xbe.old", 2, 1}, {"default.xbe.bak", 2, 1}, {"default.xbe ", 2, 1}, {"default.xb", 2, 1}, {"defaultnewcavev2.xbe", 2, 1}, {"default", 2, 1}, {"default.tbn", 2, 1},
		// not the root: a folder part named default.xbe is not the root file
		{"default.xbe/x", 2, 1}, {"h720dev/boot/default.new", 2, 0}, {"h720dev/boot/default.bak", 1, 0}, {"h720dev/xbx/default.xbe", 2, 0},
		// the stock files and the game's folders
		{"maps", 2, 1}, {"maps/b30.map", 2, 1}, {"bink", 2, 1}, {"xdemos", 2, 1}, {"_resources", 2, 1}, {"fanart.jpg", 2, 1}, {"icon.png", 2, 1},
		// the owner's own files keep their old behaviour: refused to rm / rename away (mode 0), writable by the deploy (modes 1, 2)
		{"dev.xbe", 0, 1}, {"dev.xbe", 1, 0}, {"dev.xbe", 2, 0}, {"halo_hd.ini", 0, 1}, {"halo_hd.ini", 2, 0}, {"good.xbe", 0, 1},
	}
	// no C library needed: the harness is freestanding, its table is in the C text, and its exit code is the number of the first wrong case (0: all right)
	var h strings.Builder
	h.WriteString("typedef unsigned int u32; typedef unsigned char u8;\n#define XLF static\n")
	h.WriteString(body)
	h.WriteString("struct tc { const char *n; u32 m; u32 want; };\nstatic const struct tc tab[] = {\n")
	for _, c := range cases {
		fmt.Fprintf(&h, "  { %q, %d, %d },\n", c.name, c.mode, c.want)
	}
	h.WriteString("};\nint main(void){ u32 i, n; for (i = 0; i < sizeof tab / sizeof tab[0]; i++) { for (n = 0; tab[i].n[n]; n++) ; if (xw_prot((const u8 *)tab[i].n, n, tab[i].m) != tab[i].want) return (int)i + 1; } return 0; }\n")
	dir := t.TempDir()
	cf, exe := filepath.Join(dir, "p.c"), filepath.Join(dir, "p.exe")
	if err := os.WriteFile(cf, []byte(h.String()), 0o644); err != nil {
		t.Fatal(err)
	}
	if out, err := exec.Command(cc, "-w", "-ffreestanding", "-nostdlib", "-fuse-ld=lld", "-Wl,/entry:main", "-Wl,/subsystem:console", "-o", exe, cf).CombinedOutput(); err != nil {
		t.Skipf("this clang cannot make a freestanding Windows program (%v): %s", err, out)
	}
	if err := exec.Command(exe).Run(); err != nil {
		if ee, ok := err.(*exec.ExitError); ok && ee.ExitCode() >= 1 && ee.ExitCode() <= len(cases) {
			c := cases[ee.ExitCode()-1]
			t.Fatalf("xw_prot(%q, mode %d) gave the wrong answer (want %d)", c.name, c.mode, c.want)
		}
		t.Fatal(err)
	}
	// the call sites: only the rename target uses mode 2, nothing else does
	// (a FOLDER as the rename source gets mode 1, which refuses default.xbe: the table's mode 1 row is that case)
	for _, want := range []string{"xw_prot(a, n1, 0) || xw_prot(b, n2, isdir ? 1u : 2u)"} {
		if !strings.Contains(s, want) {
			t.Errorf("xw.c lost the rename call %q", want)
		}
	}
	if strings.Count(s, ": 2u)") != 1 || strings.Contains(s, ", 2)") {
		t.Errorf("exactly one xw_prot call may use mode 2 (the rename target of a file)")
	}
}
