//go:build real

package main

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// #913: a change to the build code that grows the release is judged by its own output: the gate builds the head images with
// the h7 of the branch, so xbe/release/bytes FAILs. (The running h7 is the one of this checkout, which is older than the edit.)
func TestRealBuildCodeGrowthFails(t *testing.T) {
	root := realRoot(t)
	dir := filepath.Join(t.TempDir(), "clone")
	git(t, filepath.Dir(dir), okEmail, "clone", "-q", "--branch", "main", root, dir)
	git(t, dir, okEmail, "checkout", "-q", "-b", "work")
	p := filepath.Join(dir, "tools", "h7", "build.go")
	b, _ := os.ReadFile(p)
	if !strings.Contains(string(b), "a.OccSize = st.Size()\n") {
		t.Fatal("build.go changed shape: update this test")
	}
	os.WriteFile(p, bytes.Replace(b, []byte("a.OccSize = st.Size()\n"), []byte("a.OccSize = st.Size() + 4096\n"), 1), 0o644)
	git(t, dir, okEmail, "commit", "-q", "-a", "-m", "grow\n\nCloses #1")
	t.Setenv("H7_GATE_LOCKED", "1") // main() takes the seat, a test does not: the bench children must not wait for another run's
	t.Setenv("H7_CACHE", t.TempDir())
	t.Setenv("H7_STATE", t.TempDir())
	t.Setenv("H7_BASE_XBE", stockXBEPath(root))
	t.Setenv("H720_TOOLCHAIN", filepath.Join(root, "..", "..", "toolchain", "bin"))
	_, rep, out := h7(t, "gate", "-C", dir, "--base", "origin/main")
	f := finding(rep, "budget")
	if f == nil || f.Verdict != VFail || rep.Ratchet == nil || !strings.Contains(f.Findings[0].Msg, "xbe/release/bytes") {
		t.Fatalf("the growth went through: %+v\n%s", f, out)
	}
}
