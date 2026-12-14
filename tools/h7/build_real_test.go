//go:build real

package main

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// The real compilers and the stock xbe (local only; H7_BASE_XBE=<file> or the project folder's base/ when the clone has none,
// see stockXBEPath): `go test -tags real ./tools/h7/`. The byte-identity matrix
// against h720-build is posted on the ticket (#744); these keep the real path from rotting.

func realRoot(t *testing.T) string {
	t.Helper()
	root, _ := filepath.Abs(filepath.Join("..", ".."))
	if _, err := os.Stat(stockXBEPath(root)); err != nil {
		t.Skip("no stock xbe: set H7_BASE_XBE or use a checkout inside the project folder")
	}
	return root
}

func TestRealCave(t *testing.T) {
	t.Parallel()
	root := realRoot(t)
	var o, e bytes.Buffer
	if c := realMain([]string{"cave", "--root", root}, &o, &e); c != ExitPass {
		t.Fatalf("exit %d\n%s\n%s", c, o.String(), e.String())
	}
	for _, f := range []string{"release", "playtest", "dev"} {
		if !strings.Contains(o.String(), "cave "+f+": size 0x") {
			t.Errorf("no line for %s:\n%s", f, o.String())
		}
	}
}

func TestRealBuildIsStable(t *testing.T) {
	root := realRoot(t)
	t.Setenv("H7_CACHE", t.TempDir())
	out := filepath.Join(t.TempDir(), "r1.xbe")
	run := func(extra ...string) (string, string) {
		var o, e bytes.Buffer
		args := append([]string{"build", "r1", "--root", root, "--dirty", "--force", "--out", out}, extra...)
		if c := realMain(args, &o, &e); c != ExitPass {
			t.Fatalf("exit %d\n%s\n%s", c, o.String(), e.String())
		}
		b, _ := os.ReadFile(out)
		return o.String(), sha256hex(b)
	}
	_, a := run("--no-cache")
	_, b := run("--no-cache")
	if a != b {
		t.Errorf("two builds of one tree differ: %s %s", a, b)
	}
}

// #778: the dev image has the stock title-data mapping call replaced (add esp,8 ; xor eax,eax) in the OUTPUT FILE; release and playtest keep the stock call.
func TestRealSavesPatchInTheBuiltImages(t *testing.T) {
	root := realRoot(t)
	t.Setenv("H7_CACHE", t.TempDir())
	r, err := LoadRecipe(filepath.Join(root, "src", "recipe"))
	if err != nil {
		t.Fatal(err)
	}
	at := int(r.Image.TextRaw + r.Image.SavesVA - r.Image.TextVA)
	for _, fl := range []string{"release", "playtest", "dev"} {
		out := filepath.Join(t.TempDir(), fl+".xbe")
		tag := map[string]string{"release": "s778r", "playtest": "s778p", "dev": "s778dev"}[fl]
		var o, e bytes.Buffer
		if c := realMain([]string{"build", tag, "--flavour", fl, "--root", root, "--dirty", "--force", "--out", out}, &o, &e); c != ExitPass {
			t.Fatalf("%s: exit %d\n%s\n%s", fl, c, o.String(), e.String())
		}
		b, err := os.ReadFile(out)
		if err != nil {
			t.Fatal(err)
		}
		want := r.Image.SavesOrig
		if fl == "dev" {
			want = r.Image.SavesNew
		}
		if got := b[at : at+5]; !bytes.Equal(got, want) {
			t.Errorf("%s: bytes at 0x%x are % x, want % x", fl, r.Image.SavesVA, got, want)
		}
	}
}

// #833: the five save-signature patches (jne after the 20-byte digest compare -> 90 90, image.tsv patch rows) are in the built FILE of every flavour: the image's
// .text holds 90 90 at each VA, and the run-time patch table has no record for them (they are not asm rows).
func TestRealSaveSignaturePatchedInTheBuiltImages(t *testing.T) {
	root := realRoot(t)
	t.Setenv("H7_CACHE", t.TempDir())
	r, err := LoadRecipe(filepath.Join(root, "src", "recipe"))
	if err != nil {
		t.Fatal(err)
	}
	want := map[int64]bool{0x2DB8A: true, 0x2DE4A: true, 0x2E2F7: true, 0x2FB03: true, 0x30B23: true}
	if len(r.Image.Patches) != len(want) {
		t.Fatalf("image.tsv has %d patch rows, want %d", len(r.Image.Patches), len(want))
	}
	for _, fl := range []string{"release", "playtest", "dev"} {
		out := filepath.Join(t.TempDir(), fl+".xbe")
		tag := map[string]string{"release": "s833r", "playtest": "s833p", "dev": "s833dev"}[fl]
		var o, e bytes.Buffer
		if c := realMain([]string{"build", tag, "--flavour", fl, "--root", root, "--dirty", "--force", "--out", out}, &o, &e); c != ExitPass {
			t.Fatalf("%s: exit %d\n%s\n%s", fl, c, o.String(), e.String())
		}
		b, err := os.ReadFile(out)
		if err != nil {
			t.Fatal(err)
		}
		for _, p := range r.Image.Patches {
			if !want[p.VA] {
				t.Errorf("unexpected patch at 0x%X", p.VA)
			}
			at := int(r.Image.TextRaw + p.VA - r.Image.TextVA)
			if got := b[at : at+2]; !bytes.Equal(got, []byte{0x90, 0x90}) {
				t.Errorf("%s: bytes at 0x%X are % x, want 90 90", fl, p.VA, got)
			}
		}
	}
}
