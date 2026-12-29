package main

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// TestExtractPathsOxosModules verifies #1422: h7-base-* extracts oxos/kernel/modules
// when present at MergeBase (required since #1380 src/memory.h includes oxos_mm_v2.h)
// and degrades cleanly when absent on pre-#1380 commits.
func TestExtractPathsOxosModules(t *testing.T) {
	t.Parallel()
	dir := t.TempDir()
	gitFx(t, dir, "init", "-q")
	writeFile := func(rel, body string) {
		p := filepath.Join(dir, filepath.FromSlash(rel))
		if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(p, []byte(body), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	writeFile("src/memory.h", "#include \"../oxos/kernel/modules/mm_v2/oxos_mm_v2.h\"\n")
	gitFx(t, dir, "add", ".")
	gitFx(t, dir, "commit", "-q", "-m", "pre-1380")
	oldRev := "HEAD~1"

	writeFile("oxos/kernel/modules/mm_v2/oxos_mm_v2.h", "#define OXOS_MM_V2_ABI_VER 2u\n")
	gitFx(t, dir, "add", ".")
	gitFx(t, dir, "commit", "-q", "-m", "with-mm-v2")

	e := &Env{Root: dir}
	ctx := context.Background()

	// Pre-#1380 commit: src extracts cleanly; missing oxos/kernel/modules returns an error we can ignore.
	dstOld := t.TempDir()
	if err := e.extractPaths(ctx, oldRev, dstOld, "src"); err != nil {
		t.Fatalf("extract src @ %s: %v", oldRev, err)
	}
	if err := e.extractPaths(ctx, oldRev, dstOld, "oxos/kernel/modules"); err == nil {
		t.Fatalf("expected error extracting absent oxos/kernel/modules @ %s", oldRev)
	}

	// Post-#1380 commit: both src and oxos/kernel/modules extract cleanly into the temp base dir.
	dstNew := t.TempDir()
	if err := e.extractPaths(ctx, "HEAD", dstNew, "src"); err != nil {
		t.Fatalf("extract src @ HEAD: %v", err)
	}
	if err := e.extractPaths(ctx, "HEAD", dstNew, "oxos/kernel/modules"); err != nil {
		t.Fatalf("extract oxos/kernel/modules @ HEAD: %v", err)
	}
	got, err := os.ReadFile(filepath.Join(dstNew, "oxos", "kernel", "modules", "mm_v2", "oxos_mm_v2.h"))
	if err != nil || strings.TrimSpace(string(got)) != "#define OXOS_MM_V2_ABI_VER 2u" {
		t.Fatalf("extracted header mismatch: got=%q err=%v", string(got), err)
	}
}
