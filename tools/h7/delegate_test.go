package main

import (
	"bytes"
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func delegateBuildTestHelper(args []string) {
	var out string
	for i := 0; i+1 < len(args); i++ {
		if args[i] == "--out" {
			out = args[i+1]
		}
	}
	mode := os.Getenv("H7_DELEGATE_TEST_MODE")
	if out == "" || mode == "no-xbe" {
		return
	}
	xbe, _, _ := addSection(miniXBE(), ".cave", 0x1800, 7)
	stem := strings.TrimSuffix(out, ".xbe")
	_ = os.WriteFile(out, xbe, 0o644)
	_ = os.WriteFile(stem+".json", []byte(`{"cave_used":1234,"asm_used":456,"cave_size":8192,"occ_size":778,"image_end":98304}`), 0o644)
	_ = os.WriteFile(stem+".nm", []byte("00013000 T fn_a\n"), 0o644)
	_ = os.WriteFile(stem+".map", []byte("000131c8 000131c8 asm_end\n"), 0o644)
	if mode == "v5-cache" {
		_ = os.WriteFile(stem+".syms", []byte("OCC_x equ 1\n"), 0o644)
		if cd := os.Getenv("H7_CACHE"); cd != "" {
			(&buildCache{dir: cd}).put("v5-branch-key", &artifacts{
				Xbe: xbe, Map: []byte("000131c8 000131c8 asm_end\n"), Syms: []byte("OCC_x equ 1\n"), Nm: []byte("00013000 T fn_a\n"),
				Elf: []byte("elf-bytes"), Simd: []byte("simd-lines"), Deps: []byte("src/a.c\n"),
				CaveUsed: 1234, AsmUsed: 456, CaveRS: 8192, OccSize: 778, ImageEnd: 98304, VA: 0x13000, Raw: 0x3000, Boot: 0x1000,
			})
		}
	}
}

func TestDelegateBuildGuards(t *testing.T) {
	t.Parallel()
	ctx := context.Background()
	if _, err := delegateBuild(ctx, &Env{}, &flavBuild{}, nil, "k"); err == nil || !strings.Contains(err.Error(), "build cache is off") {
		t.Errorf("nil cache must fail: %v", err)
	}
	if _, err := delegateBuild(ctx, &Env{}, &flavBuild{}, &buildCache{}, ""); err == nil || !strings.Contains(err.Error(), "build cache is off") {
		t.Errorf("empty key must fail: %v", err)
	}
	dir := fixture(t)
	e := &Env{Root: dir}
	if _, err := h7At(ctx, e, "nonexistent-rev"); err == nil || !strings.Contains(err.Error(), "is unknown") {
		t.Errorf("unknown rev must fail: %v", err)
	}
}

// #973: when the branch bumped cacheVersion, the branch h7 writes outputs into --out (and/or a new cache key) while
// cache.get(key) misses. delegateBuild imports them into cache under key so *artifacts survives temp dir removal.
func TestDelegateBuildCacheFallback(t *testing.T) {
	ctx := context.Background()
	repo := t.TempDir()
	git(t, repo, okEmail, "init", "-q")
	write(t, repo, "tools/stub.txt", "stub\n")
	git(t, repo, okEmail, "add", "tools/stub.txt")
	git(t, repo, okEmail, "commit", "-q", "-m", "stub")
	id, ok := gitLine(ctx, repo, "rev-parse", "HEAD:tools")
	fatalIf(t, !ok, "rev-parse HEAD:tools failed")
	exe, err := os.Executable()
	fatalIf(t, err != nil, "os.Executable: %v", err)
	h7Exes.Store(id, &h7Exe{path: exe})
	t.Cleanup(func() { h7Exes.Delete(id) })

	wantXbe, info, err := addSection(miniXBE(), ".cave", 0x1800, 7)
	fatalIf(t, err != nil, "addSection: %v", err)
	fb := &flavBuild{Name: "release", sp: &spec{tag: "gate"}}
	e := &Env{Root: repo}

	t.Run("out-dir-only", func(t *testing.T) {
		cdir := t.TempDir()
		t.Setenv("H7_HELPER", "delegate-build")
		t.Setenv("H7_DELEGATE_TEST_MODE", "out-dir")
		t.Setenv("H7_CACHE", cdir)
		cache := &buildCache{dir: cdir}
		got, err := delegateBuild(ctx, e, fb, cache, "v4-key-outdir")
		fatalIf(t, err != nil, "delegateBuild: %v", err)
		errIf(t, !bytes.Equal(got.Xbe, wantXbe), "xbe mismatch")
		errIf(t, string(got.Map) != "000131c8 000131c8 asm_end\n", "map = %q", got.Map)
		errIf(t, string(got.Nm) != "00013000 T fn_a\n", "nm = %q", got.Nm)
		errIf(t, got.CaveUsed != 1234 || got.AsmUsed != 456 || got.CaveRS != 8192 || got.OccSize != 778 || got.ImageEnd != 98304, "sizes = %+v", got)
		errIf(t, got.VA != info.va || got.Raw != info.raw, "va/raw = 0x%x/0x%x, want 0x%x/0x%x", got.VA, got.Raw, info.va, info.raw)
		cached := cache.get("v4-key-outdir")
		fatalIf(t, cached == nil, "cache.get(key) nil after delegateBuild")
		errIf(t, !bytes.Equal(cached.Xbe, wantXbe) || string(cached.Nm) != "00013000 T fn_a\n", "cached mismatch: %+v", cached)
	})

	t.Run("cache-version-bump", func(t *testing.T) {
		cdir := t.TempDir()
		cache := &buildCache{dir: cdir}
		// Pre-populate an older entry with matching xbe but stale OccSize to verify newest matching entry wins.
		cache.put("old-key", &artifacts{Xbe: wantXbe, Map: []byte("old"), Syms: []byte("old"), OccSize: 1, CaveUsed: 1})
		past := time.Now().Add(-time.Minute)
		_ = os.Chtimes(filepath.Join(cdir, "old-key"), past, past)

		t.Setenv("H7_HELPER", "delegate-build")
		t.Setenv("H7_DELEGATE_TEST_MODE", "v5-cache")
		t.Setenv("H7_CACHE", cdir)
		got, err := delegateBuild(ctx, e, fb, cache, "v4-key-bump")
		fatalIf(t, err != nil, "delegateBuild: %v", err)
		errIf(t, !bytes.Equal(got.Xbe, wantXbe), "xbe mismatch")
		errIf(t, string(got.Elf) != "elf-bytes" || string(got.Simd) != "simd-lines" || string(got.Deps) != "src/a.c\n", "elf/simd/deps = %q/%q/%q", got.Elf, got.Simd, got.Deps)
		errIf(t, got.OccSize != 778 || got.Boot != 0x1000 || got.VA != 0x13000, "sizes/boot = %+v", got)
		cached := cache.get("v4-key-bump")
		fatalIf(t, cached == nil || string(cached.Elf) != "elf-bytes", "cached missing elf: %+v", cached)
	})

	t.Run("missing-xbe-fails", func(t *testing.T) {
		cdir := t.TempDir()
		t.Setenv("H7_HELPER", "delegate-build")
		t.Setenv("H7_DELEGATE_TEST_MODE", "no-xbe")
		t.Setenv("H7_CACHE", cdir)
		if _, err := delegateBuild(ctx, e, fb, &buildCache{dir: cdir}, "v4-key-miss"); err == nil || !strings.Contains(err.Error(), "left no cache entry") {
			t.Errorf("missing xbe must fail: %v", err)
		}
	})
}
