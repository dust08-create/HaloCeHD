package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"sync"
)

// When a branch modifies build code, the gate builds the head images with the h7 of the branch
// rather than the older h7 running the gate, so a build-code change is judged by its own output (#913, #933).

var h7Exes sync.Map // tools tree id -> *h7Exe

type h7Exe struct {
	once sync.Once
	path string
	err  error
}

// h7At is the h7 of rev's committed tools tree, built once per run and per tree: a file in the
// temp folder.
func h7At(ctx context.Context, e *Env, rev string) (string, error) {
	id, ok := gitLine(ctx, e.Root, "rev-parse", rev+":tools")
	if !ok {
		return "", fmt.Errorf("the tools tree of %s is unknown", rev)
	}
	v, _ := h7Exes.LoadOrStore(id, &h7Exe{path: filepath.Join(os.TempDir(), "h7-"+id[:12]+".exe")})
	b := v.(*h7Exe)
	b.once.Do(func() {
		if fileExists(b.path) {
			return
		}
		prog, env := goTool(selfStarts(e.Root)...)
		if prog == "" {
			b.err = errors.New("no Go toolchain: put go on PATH or keep toolchain/go/bin in the project folder")
			return
		}
		tmp, err := os.MkdirTemp("", "h7-src-")
		if err != nil {
			b.err = err
			return
		}
		defer os.RemoveAll(tmp)
		if b.err = e.extractPaths(ctx, rev, tmp, "tools", "go.mod"); b.err != nil {
			return
		}
		staged := filepath.Join(tmp, "h7.exe")
		if out, err := runGo(ctx, tmp, prog, env, "build", "-trimpath", "-o", staged, "./tools/h7"); err != nil {
			b.err = fmt.Errorf("go build ./tools/h7: %v: %s", err, firstLines(string(out), 6))
			return
		}
		if err := os.Rename(staged, b.path); err != nil && !fileExists(b.path) {
			b.err = err
		}
	})
	return b.path, b.err
}

// delegateBuild builds the head flavour fb with the h7 of the branch and reads it from the cache the branch's h7 filled: the
// running h7 may carry older build code (#913, #933). A build that cannot be cached cannot be judged this way.
func delegateBuild(ctx context.Context, e *Env, fb *flavBuild, cache *buildCache, key string) (*artifacts, error) {
	if cache == nil || key == "" {
		return nil, errors.New("the build code changed and the build cache is off: the head cannot be built by its own h7")
	}
	exe, err := h7At(ctx, e, "HEAD")
	if err != nil {
		return nil, err
	}
	dir, err := os.MkdirTemp("", "h7-delegate-")
	if err != nil {
		return nil, err
	}
	defer os.RemoveAll(dir)
	if _, se, err := runCmd(ctx, e.Root, nil, exe, "build", fb.sp.tag, "--flavour", fb.Name, "--root", e.Root, "--out", filepath.Join(dir, "x.xbe")); err != nil {
		return nil, fmt.Errorf("the h7 of the branch: %v: %s", err, errorLines(string(se), 4))
	}
	if a := cache.get(key); a != nil {
		return a, nil
	}
	return importDelegated(cache, key, dir)
}

// importDelegated imports the branch build's outputs when cache.get(key) missed (for example after a cacheVersion bump, #973):
// first matching a freshly written cache entry by xbe bytes (so Elf/Simd/Deps stay intact), else loading the --out files directly.
func importDelegated(cache *buildCache, key, dir string) (*artifacts, error) {
	xbe, err := os.ReadFile(filepath.Join(dir, "x.xbe"))
	if err != nil {
		return nil, errors.New("the h7 of the branch left no cache entry")
	}
	var man struct {
		CaveUsed int64 `json:"cave_used"`
		AsmUsed  int64 `json:"asm_used"`
		CaveRS   int64 `json:"cave_size"`
		OccSize  int64 `json:"occ_size"`
		ImageEnd int64 `json:"image_end"`
	}
	b, jerr := os.ReadFile(filepath.Join(dir, "x.json"))
	a := cache.findXbe(xbe, jerr == nil && json.Unmarshal(b, &man) == nil, man.OccSize, man.CaveUsed)
	if a == nil {
		readOr := func(name string, def []byte) []byte {
			if d, err := os.ReadFile(filepath.Join(dir, name)); err == nil {
				return d
			}
			return def
		}
		a = &artifacts{
			Xbe: xbe, Map: readOr("x.map", []byte{}), Syms: readOr("x.syms", []byte{}), Nm: readOr("x.nm", nil),
			CaveUsed: man.CaveUsed, AsmUsed: man.AsmUsed, CaveRS: man.CaveRS, OccSize: man.OccSize, ImageEnd: man.ImageEnd,
		}
		if _, _, secs, err := xbeSections(xbe); err == nil {
			for _, s := range secs {
				if string(s.name) == ".cave" {
					a.VA, a.Raw = int64(s.words[1]), int64(s.words[3])
				}
			}
		}
	}
	cache.put(key, a)
	if got := cache.get(key); got != nil {
		return got, nil
	}
	return a, nil
}
