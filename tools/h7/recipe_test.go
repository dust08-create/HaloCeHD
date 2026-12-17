package main

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func recipeDir(t *testing.T) string {
	t.Helper()
	d, err := filepath.Abs(filepath.Join("..", "..", "src", "recipe"))
	if err != nil {
		t.Fatal(err)
	}
	return d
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
	errIf(t, r.DevRegionBytes != 10485760, "dev_region_bytes %d, want 10485760 (D-arch-237)", r.DevRegionBytes)
	errIf(t, r.Image.Org != 0x3B5000 || r.Image.HookVA != 0x15CB1 || len(r.Image.StockSHA) != 64, "image.tsv: %+v", r.Image)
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
		errIf(t, realMain(append([]string{"info", "--json", "--root", ".", "--recipe", rd}, args...), &a, &e) != ExitRefused, "%v accepted", args)
	}
	var def bytes.Buffer
	if rc := realMain([]string{"info", "--json", "--recipe", rd}, &def, &e); rc != 0 || strings.Contains(def.String(), `"-I", "src"`) {
		t.Fatalf("info without --root emitted relative -I src: rc=%d out=%s err=%s", rc, def.String(), e.String())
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
