package main

import (
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"
)

// The build cache (#744, design "Incremental runs, cache and budgets"): content addressed, shared by every worktree,
// in %LOCALAPPDATA%\h7\cache (H7_CACHE overrides it; "off" disables it). The key is the git tree id of src/ (which holds
// the recipe), the stock sha, the toolchain versions, everything that selects the bytes (tag, level, flavour, defines,
// cave, image size, extra flags) and the sha of this program, so a change of the build code never hits an old entry.
// An entry holds the xbe, map, syms and nm and the sizes; the manifest is written fresh (commit, time, paths).
// Only the 3 newest entries are kept.

const cacheKeep = 3

type buildCache struct{ dir string }

var cacheMu sync.Mutex // one prune at a time (an --all build stores 3 entries at once)

func openCache() *buildCache {
	d := os.Getenv("H7_CACHE")
	switch {
	case d == "off":
		return nil
	case d == "":
		l := os.Getenv("LOCALAPPDATA")
		if l == "" {
			c, err := os.UserCacheDir()
			if err != nil {
				return nil
			}
			l = c
		}
		d = filepath.Join(l, "h7", "cache")
	}
	return &buildCache{dir: d}
}

var selfSHA = sync.OnceValue(func() string {
	exe, err := os.Executable()
	if err != nil {
		return "unknown"
	}
	b, err := os.ReadFile(exe)
	if err != nil {
		return "unknown"
	}
	return sha256hex(b)
})

func (sp *spec) cacheKey(treeID, baseSHA string, tv *toolVersions) string {
	lines := []string{
		"h7 " + selfSHA(), "src " + treeID, "stock " + baseSHA, "nasm " + tv.nasm, "gcc " + tv.gcc, "ld " + tv.ld,
		"cc " + sp.tc.cc, "copt " + sp.tc.copt, "cextra " + strings.Join(sp.tc.cextra, " "), "ldextra " + strings.Join(sp.tc.ldextra, " "),
		"tag " + sp.tag, "opt " + sp.opt, "flavour " + sp.fl.Name, "defines " + strings.Join(sp.defines, ","), "asm " + sp.asm,
		fmt.Sprintf("cave %d %d", sp.cave, sp.caveRel), "image " + sp.imageSize,
	}
	return sha256hex([]byte(strings.Join(lines, "\n")))[:32]
}

func (c *buildCache) get(key string) *artifacts {
	d := filepath.Join(c.dir, key)
	facts, err := os.ReadFile(filepath.Join(d, "facts"))
	if err != nil {
		return nil
	}
	a := &artifacts{}
	for _, l := range strings.Split(string(facts), "\n") {
		k, v, ok := strings.Cut(l, " ")
		n, _ := strconv.ParseInt(v, 10, 64)
		if !ok {
			continue
		}
		switch k {
		case "caveused":
			a.CaveUsed = n
		case "asmused":
			a.AsmUsed = n
		case "occsize":
			a.OccSize = n
		case "imageend":
			a.ImageEnd = n
		case "caversize":
			a.CaveRS = n
		case "va":
			a.VA = n
		case "raw":
			a.Raw = n
		}
	}
	for name, dst := range map[string]*[]byte{"xbe": &a.Xbe, "map": &a.Map, "syms": &a.Syms, "nm": &a.Nm} {
		b, err := os.ReadFile(filepath.Join(d, name))
		if err != nil && name != "nm" {
			return nil
		}
		if err == nil {
			*dst = b
		}
	}
	now := time.Now()
	os.Chtimes(d, now, now)
	return a
}

func (c *buildCache) put(key string, a *artifacts) {
	cacheMu.Lock()
	defer cacheMu.Unlock()
	d := filepath.Join(c.dir, key)
	tmp := d + ".tmp"
	os.RemoveAll(tmp)
	if os.MkdirAll(tmp, 0o755) != nil {
		return
	}
	for name, b := range map[string][]byte{"xbe": a.Xbe, "map": a.Map, "syms": a.Syms, "nm": a.Nm} {
		if b != nil && os.WriteFile(filepath.Join(tmp, name), b, 0o644) != nil {
			os.RemoveAll(tmp)
			return
		}
	}
	facts := fmt.Sprintf("caveused %d\nasmused %d\noccsize %d\nimageend %d\ncaversize %d\nva %d\nraw %d\n", a.CaveUsed, a.AsmUsed, a.OccSize, a.ImageEnd, a.CaveRS, a.VA, a.Raw)
	if os.WriteFile(filepath.Join(tmp, "facts"), []byte(facts), 0o644) != nil {
		os.RemoveAll(tmp)
		return
	}
	os.RemoveAll(d)
	if os.Rename(tmp, d) != nil {
		os.RemoveAll(tmp)
		return
	}
	c.prune()
}

// prune keeps the cacheKeep newest entries.
func (c *buildCache) prune() {
	ents, err := os.ReadDir(c.dir)
	if err != nil {
		return
	}
	type ent struct {
		name string
		t    time.Time
	}
	var all []ent
	for _, e := range ents {
		if !e.IsDir() {
			continue
		}
		if st, err := e.Info(); err == nil {
			all = append(all, ent{e.Name(), st.ModTime()})
		}
	}
	sort.Slice(all, func(i, j int) bool { return all[i].t.After(all[j].t) })
	for i := cacheKeep; i < len(all); i++ {
		os.RemoveAll(filepath.Join(c.dir, all[i].name))
	}
}
