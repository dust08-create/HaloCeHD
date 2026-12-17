package main

import (
	"os"
	"path/filepath"
	"testing"
)

// A project folder is agent/config.json beside the HaloCeHD checkout; no
// CLAUDE.md sentinel is needed (or created) any more.
func projectTree(t *testing.T) string {
	t.Helper()
	proj := t.TempDir()
	mkfile(t, filepath.Join(proj, "agent", "config.json"), "{}")
	mkfile(t, filepath.Join(proj, "HaloCeHD", "go.mod"), "module halo720\n")
	t.Setenv("XBX_ROOT", "")
	return proj
}

func TestProjectRootFromNestedCheckout(t *testing.T) {
	proj := projectTree(t)
	nested := filepath.Join(proj, "HaloCeHD", "tools", "xbx")
	if err := os.MkdirAll(nested, 0o755); err != nil {
		t.Fatal(err)
	}
	t.Chdir(nested)
	got, err := projectRoot()
	if err != nil || got != proj {
		t.Fatalf("projectRoot() = %q, %v; want %q", got, err, proj)
	}
}

func TestProjectRootSkipsStrayWorktreeAgent(t *testing.T) {
	proj := projectTree(t)
	// A stray wt/agent/config.json with no HaloCeHD sibling must not win
	// over the real project folder above it.
	mkfile(t, filepath.Join(proj, "wt", "agent", "config.json"), "{}")
	wt := filepath.Join(proj, "wt", "9")
	if err := os.MkdirAll(wt, 0o755); err != nil {
		t.Fatal(err)
	}
	t.Chdir(wt)
	got, err := projectRoot()
	if err != nil || got != proj {
		t.Fatalf("projectRoot() = %q, %v; want %q", got, err, proj)
	}
}

func TestProjectRootOverrideWins(t *testing.T) {
	proj := projectTree(t)
	override := t.TempDir()
	t.Setenv("XBX_ROOT", override)
	t.Chdir(filepath.Join(proj, "HaloCeHD"))
	got, err := projectRoot()
	if err != nil || got != override {
		t.Fatalf("projectRoot() = %q, %v; want %q", got, err, override)
	}
}
