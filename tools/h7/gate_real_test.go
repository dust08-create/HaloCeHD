//go:build real

package main

import (
	"bytes"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
	"testing"
)

// The build stage on the real compilers (#749): `go test -tags real ./tools/h7/`.

// The gate checks that read images pass on the checkout as it is (a dirty tree builds uncached, as `h7 check` does).
func TestRealStageChecks(t *testing.T) {
	root := realRoot(t)
	t.Setenv("H7_CACHE", t.TempDir())
	var o, e bytes.Buffer
	code := realMain([]string{"check", "-C", root, "-v", "build", "cave", "release", "dpath", "isa", "folders", "dev-cap"}, &o, &e)
	if code != ExitPass {
		t.Fatalf("exit %d\n%s\n%s", code, o.String(), e.String())
	}
	for _, want := range []string{"cave dev: size 0x", "dpath release:", "isa dev:", "folders release:", "dev-cap dev: DV_CAP 10485760 in the image"} {
		if !strings.Contains(o.String(), want) {
			t.Errorf("no %q in\n%s", want, o.String())
		}
	}
}

var rustHit = regexp.MustCompile(`^\s+0x([0-9a-f]+) (ascii|utf16) (".*")$`)

// Parity of dpath with the Rust twin (H7_RUST_GATE=path of a built gate.exe): the same literals at the same offsets on
// a release image (clean), a dev image (many literals) and a release image with a planted one.
func TestRealDpathParityWithRust(t *testing.T) {
	rust := os.Getenv("H7_RUST_GATE")
	if rust == "" {
		t.Skip("H7_RUST_GATE is not set")
	}
	root := realRoot(t)
	t.Setenv("H7_CACHE", t.TempDir())
	dir := t.TempDir()
	for _, f := range []string{"release", "dev"} {
		var o, e bytes.Buffer
		if c := realMain([]string{"build", "par" + f, "--root", root, "--dirty", "--flavour", f, "--out", filepath.Join(dir, f+".xbe")}, &o, &e); c != ExitPass {
			t.Fatalf("build %s: %d\n%s%s", f, c, o.String(), e.String())
		}
	}
	stockPath := filepath.Join(root, "base", "defaultHaloCE.xbe")
	stock, _ := os.ReadFile(stockPath)
	planted, _ := os.ReadFile(filepath.Join(dir, "release.xbe"))
	planted = append(planted, []byte(`\??\D:\crash.log`+"\x00")...)
	os.WriteFile(filepath.Join(dir, "planted.xbe"), planted, 0o644)
	for _, name := range []string{"release", "dev", "planted"} {
		img, _ := os.ReadFile(filepath.Join(dir, name+".xbe"))
		var mine []string
		for _, h := range dpathViolations(img, stock) {
			enc := "ascii"
			if h.wide {
				enc = "utf16"
			}
			mine = append(mine, fmt.Sprintf("%x %s %q", h.off, enc, h.path))
		}
		out, _ := exec.Command(rust, "check", "dpath", "--xbe", filepath.Join(dir, name+".xbe"), "--stock", stockPath).CombinedOutput()
		var theirs []string
		for _, l := range strings.Split(string(out), "\n") {
			if m := rustHit.FindStringSubmatch(strings.TrimRight(l, "\r")); m != nil {
				theirs = append(theirs, m[1]+" "+m[2]+" "+m[3])
			}
		}
		sort.Strings(mine)
		sort.Strings(theirs)
		if strings.Join(mine, "\n") != strings.Join(theirs, "\n") {
			t.Errorf("%s: dpath differs from the Rust check\nh7:   %v\nrust: %v", name, mine, theirs)
		}
		t.Logf("%s: %d violation(s), the same in both", name, len(mine))
	}
}
