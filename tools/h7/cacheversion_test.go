package main

import (
	"bytes"
	"os"
	"path/filepath"
	"sort"
	"testing"
)

// cacheDigest is the digest of the files that make the bytes a build or analysis caches, as of cacheVersion. The cache key
// holds no hash of h7.exe (#873), so a change to these files that alters the bytes needs a hand bump of cacheVersion.
const (
	cacheDigestFor = 7
	cacheDigest    = "adcc80008a82e81a" // NOLOAD C .bss (build_c.go, build.go): occ.bin drops the .bss zeros, smaller xbe bytes; symsInc reads mapParseNm, same equates; #976: StellarOS extended XBE kernel import thunk table + entry trampoline (build_xbe.go, build.go); #889 S5e: every flavour carries H7BOOT and the kernel pin (build.go); #964 deduplicated build/analysis/CLI helpers, same bytes; #843 S2 spec 3.4 asm_bss_start overlap check (build.go), same bytes; #843 trimmed trailing zero pages from .cave RawSize (build.go, build_xbe.go), smaller xbe bytes; #960 pruned dead analysisOf/analysisMemo, same bytes; #944 pruned checks (analysis_baseline.go gone, comments), same bytes; #936 deduplicated normNL/pruneOldest/memoMap/slices helpers, same bytes; #913 asmEnd moved to facts.go, same bytes; #904 the tree id of a build carries the build code's blob ids (same bytes); #910 stdlib helpers, same bytes; #900: the det-ctr dev build links src/dev/boot_sec.c at its own address and adds the section H7BOOT (build_c.go, build.go); the cache facts hold its sizes
)

func byteProducers(t *testing.T) string {
	var files []string
	for _, g := range []string{"build*.go", "analysis_*.go", "recipe.go", "kernel.go", "../xbepack/*.go"} {
		m, _ := filepath.Glob(g)
		files = append(files, m...)
	}
	sort.Strings(files)
	var all []byte
	for _, f := range files {
		if filepath.Ext(f) != ".go" || len(f) > 8 && f[len(f)-8:] == "_test.go" {
			continue
		}
		b, err := os.ReadFile(f)
		if err != nil {
			t.Fatal(err)
		}
		all = append(all, filepath.ToSlash(f)+"\n"...)
		all = append(all, bytes.ReplaceAll(b, []byte("\r\n"), []byte("\n"))...)
	}
	return sha256hex(all)[:16]
}

func TestCacheVersionGuard(t *testing.T) {
	t.Parallel()
	got := byteProducers(t)
	if got != cacheDigest || cacheVersion != cacheDigestFor {
		t.Fatalf("the build or analysis code changed (digest %s, recorded %s for cacheVersion %d, now %d): if the change alters the bytes a build or analysis produces, bump cacheVersion in cache.go; then set cacheDigestFor to cacheVersion and cacheDigest to %s here",
			got, cacheDigest, cacheDigestFor, cacheVersion, got)
	}
}
