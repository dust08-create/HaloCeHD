package main

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// Parity of `h7 info` with `h720-build --info` (#741): testdata/info_golden.tsv holds what the Rust build crate
// printed for every case of testdata/info_cases.tsv (see testdata/info_golden.md for how it was made); the test runs
// the real command (realMain, real flag parsing) on the committed src/recipe files and compares the text.

func recipeDir(t *testing.T) string {
	t.Helper()
	d, err := filepath.Abs(filepath.Join("..", "..", "src", "recipe"))
	if err != nil {
		t.Fatal(err)
	}
	return d
}

// rows reads a testdata tsv: three tab fields per row, '#' lines skipped.
func rows(t *testing.T, name string) [][3]string {
	t.Helper()
	b, err := os.ReadFile(filepath.Join("testdata", name))
	if err != nil {
		t.Fatal(err)
	}
	var out [][3]string
	for _, l := range strings.Split(string(b), "\n") {
		if l == "" || strings.HasPrefix(l, "#") {
			continue
		}
		f := strings.SplitN(l, "\t", 3)
		if len(f) != 3 {
			t.Fatalf("%s: bad row %q", name, l)
		}
		out = append(out, [3]string{f[0], f[1], f[2]})
	}
	return out
}

// words splits case arguments like a shell would for the forms the cases use: spaces, "" and "a b".
func words(s string) []string {
	var out []string
	var cur strings.Builder
	in, started := false, false
	for _, r := range s {
		switch {
		case r == '"':
			in, started = !in, true
		case r == ' ' && !in:
			if started {
				out = append(out, cur.String())
				cur.Reset()
				started = false
			}
		default:
			cur.WriteRune(r)
			started = true
		}
	}
	if started {
		out = append(out, cur.String())
	}
	return out
}

func TestInfoParityWithH720Build(t *testing.T) {
	golden := map[string][3]string{}
	for _, g := range rows(t, "info_golden.tsv") {
		golden[g[0]] = g
	}
	cases := rows(t, "info_cases.tsv")
	if len(cases) < 100 || len(golden) != len(cases) {
		t.Fatalf("%d cases, %d golden rows", len(cases), len(golden))
	}
	rd := recipeDir(t)
	for _, c := range cases {
		id, envs, args := c[0], c[1], c[2]
		g, ok := golden[id]
		if !ok {
			t.Fatalf("%s: no golden row", id)
		}
		for _, k := range []string{"H720_CC", "H720_COPT", "H720_CEXTRA", "H720_RATE", "H720_TOOLCHAIN"} {
			t.Setenv(k, "")
			os.Unsetenv(k)
		}
		t.Setenv("H720_CC", "i686-elf-gcc")
		if envs != "-" {
			k, v, _ := strings.Cut(envs, "=")
			t.Setenv(k, v)
		}
		var out, errb bytes.Buffer
		argv := append([]string{"info", "--json", "--root", ".", "--recipe", rd}, words(args)...)
		code := realMain(argv, &out, &errb)
		if g[1] == "0" {
			if code != 0 || out.String() != g[2]+"\n" {
				t.Errorf("%s: exit %d\n got  %s\n want %s\n err %s", id, code, out.String(), g[2], errb.String())
			}
		} else if code != 2 || out.Len() != 0 {
			t.Errorf("%s: want exit %s with no output, got %d %q", id, g[1], code, out.String())
		}
	}
}

func TestRecipeFilesLoad(t *testing.T) {
	t.Parallel()
	r, err := LoadRecipe(recipeDir(t))
	if err != nil {
		t.Fatal(err)
	}
	if got := len(r.Flavours); got != 3 {
		t.Errorf("%d flavours, want release, playtest, dev (D-arch-238)", got)
	}
	if r.DevRegionBytes != 10485760 {
		t.Errorf("dev_region_bytes %d, want 10485760 (D-arch-237)", r.DevRegionBytes)
	}
	if r.Image.Org != 0x3B5000 || r.Image.HookVA != 0x15CB1 || len(r.Image.StockSHA) != 64 {
		t.Errorf("image.tsv: %+v", r.Image)
	}
}

func TestRecipeRefusesBadFiles(t *testing.T) {
	t.Parallel()
	good, err := os.ReadFile(filepath.Join(recipeDir(t), "memory.tsv"))
	if err != nil {
		t.Fatal(err)
	}
	for name, mut := range map[string]func(string) string{
		"wrong header":  func(s string) string { return strings.Replace(s, "# key\tvalue", "# key\tval", 1) },
		"no header":     func(s string) string { return strings.TrimPrefix(s, "# key\tvalue\n") },
		"extra field":   func(s string) string { return s + "x\ty\tz\n" },
		"bad number":    func(s string) string { return strings.Replace(s, "10485760", "ten", 1) },
		"unknown key":   func(s string) string { return s + "other\t1\n" },
		"missing value": func(s string) string { return strings.Replace(s, "dev_region_bytes\t10485760\n", "", 1) },
		"empty field":   func(s string) string { return strings.Replace(s, "10485760", "", 1) },
	} {
		dir := t.TempDir()
		for _, n := range []string{"flavours", "image", "cflags", "sources", "variants"} {
			b, _ := os.ReadFile(filepath.Join(recipeDir(t), n+".tsv"))
			os.WriteFile(filepath.Join(dir, n+".tsv"), b, 0o644)
		}
		os.WriteFile(filepath.Join(dir, "memory.tsv"), []byte(mut(string(good))), 0o644)
		if _, err := LoadRecipe(dir); err == nil {
			t.Errorf("%s: accepted", name)
		}
	}
}

func TestInfoFlavourFlag(t *testing.T) {
	t.Parallel()
	var a, b, e bytes.Buffer
	rd := recipeDir(t)
	if realMain([]string{"info", "--json", "--cc", "gcc", "--flavour", "dev", "--root", ".", "--recipe", rd}, &a, &e) != 0 ||
		realMain([]string{"info", "--json", "--cc", "gcc", "--dev", "--root", ".", "--recipe", rd}, &b, &e) != 0 || a.String() != b.String() {
		t.Errorf("--flavour dev differs from --dev: %s", e.String())
	}
	for _, args := range [][]string{{"--flavour", "ptagent"}, {"--flavour", "release", "--dev"}} {
		if realMain(append([]string{"info", "--json", "--root", ".", "--recipe", rd}, args...), &a, &e) != ExitRefused {
			t.Errorf("%v accepted", args)
		}
	}
}

func TestPyInt0(t *testing.T) {
	t.Parallel()
	for s, want := range map[string]int64{"0x6E000": 0x6E000, "4096": 4096, "0o17": 15, "0b101": 5, "-0x10": -16, " 1_000 ": 1000, "0x_1f": 31, "00": 0} {
		if v, ok := pyInt0(s); !ok || v != want {
			t.Errorf("%q: %d %v", s, v, ok)
		}
	}
	for _, s := range []string{"zz", "010", "1__0", "_1", "0x", "", "1_", "--5"} {
		if _, ok := pyInt0(s); ok {
			t.Errorf("%q accepted", s)
		}
	}
}
