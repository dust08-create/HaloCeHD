package main

import (
	"bytes"
	"os"
	"path/filepath"
	"testing"
)

// TestFlatMatchesLocalSets compares the packer with every kernel build set found under $H7_OXOS_PROBES (a folder of probe*/out folders, each holding
// oxoskrnl.exe, kernel_modules.exe and the reference oxoskrnl.flat.exe). Local only: skipped when the variable or the files are absent; no kernel bytes
// are committed.
func TestFlatMatchesLocalSets(t *testing.T) {
	root := os.Getenv("H7_OXOS_PROBES")
	if root == "" {
		t.Skip("H7_OXOS_PROBES not set")
	}
	sets, _ := filepath.Glob(filepath.Join(root, "probe*", "out"))
	n := 0
	for _, dir := range sets {
		k, e1 := os.ReadFile(filepath.Join(dir, "oxoskrnl.exe"))
		m, e2 := os.ReadFile(filepath.Join(dir, "kernel_modules.exe"))
		want, e3 := os.ReadFile(filepath.Join(dir, "oxoskrnl.flat.exe"))
		if e1 != nil || e2 != nil || e3 != nil {
			continue
		}
		n++
		name := filepath.Base(filepath.Dir(dir))
		got, err := flatKernel(k, m, defaultFlashCopy)
		if err != nil {
			t.Errorf("%s: %v", name, err)
			continue
		}
		if !bytes.Equal(got, want) {
			first := -1
			for i := 0; i < min(len(got), len(want)); i++ {
				if got[i] != want[i] {
					first = i
					break
				}
			}
			t.Errorf("%s: flat differs (got %d bytes, want %d, first difference at %#x)", name, len(got), len(want), first)
		} else {
			t.Logf("%s: %d bytes identical", name, len(got))
		}
	}
	if n == 0 {
		t.Skip("no complete set under H7_OXOS_PROBES")
	}
}
