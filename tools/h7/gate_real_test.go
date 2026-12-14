//go:build real

package main

import (
	"bytes"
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
