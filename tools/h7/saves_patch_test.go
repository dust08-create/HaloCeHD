package main

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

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
