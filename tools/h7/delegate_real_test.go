//go:build real

package main

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// #913, #933: a change to the build code that grows the release is judged by its own output: the gate builds the head images with
// the h7 of the branch, so xbe/release/bytes sees the growth. (The running h7 is the one of this checkout, which is older than the edit.)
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
	tp := filepath.Join(dir, "tools", "h7", "data", "targets.tsv")
	tb, _ := os.ReadFile(tp)
	if !bytes.Contains(tb, []byte("xbe/release/bytes\tcave-bytes\tstep\t1\t-\tbudget\ton\t")) {
		tb2 := bytes.Replace(tb, []byte("xbe/release/bytes\tcave-bytes\tstep\t1\t-\tbudget\treport\t"), []byte("xbe/release/bytes\tcave-bytes\tstep\t1\t-\tbudget\ton\t"), 1)
		if bytes.Equal(tb2, tb) {
			t.Fatal("targets.tsv changed shape: update this test")
		}
		os.WriteFile(tp, tb2, 0o644)
	}
	git(t, dir, okEmail, "commit", "-q", "-a", "-m", "grow\n\nCloses #1")
	t.Setenv("H7_GATE_LOCKED", "1")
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
