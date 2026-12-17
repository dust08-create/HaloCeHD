package main

import (
	"fmt"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync"
	"time"
)

// The build cache (#744, design "Incremental runs, cache and budgets"): content addressed, shared by every worktree,
// in %LOCALAPPDATA%\h7\cache (H7_CACHE overrides it; "off" disables it). The key is the git tree id of src/ (which holds
// the recipe), the stock sha, the toolchain versions, everything that selects the bytes (tag, level, flavour, defines,
// cave, image size, extra flags) and cacheVersion (hand-bumped when the build code changes the bytes).
// An entry holds the xbe, map, syms and nm and the sizes; the manifest is written fresh (commit, time, paths).
// Only the 12 newest entries are kept.

const cacheKeep = 12

type buildCache struct{ dir string }

var cacheMu sync.Mutex // one prune at a time (an --all build stores 3 entries at once)

func openCache() *buildCache {
	d := os.Getenv("H7_CACHE")
	if d == "" {
		d = h7Local("cache")
	}
	if d == "" || d == "off" {
		return nil
	}
	return &buildCache{dir: d}
}

// cacheVersion replaces the hash of h7.exe in the keys (#873): a merge that rebuilds h7.exe no longer makes the next gate
// cold. Bump it by hand in the same change as anything that alters the bytes a build or analysis produces (the compile
// and link steps, the xbe packing, the analysis); a change that does not need no bump.
const cacheVersion = 7

func (sp *spec) cacheKey(treeID, baseSHA string, tv *toolVersions) string {
	lines := []string{
		fmt.Sprint("h7 cache ", cacheVersion), "src " + treeID, "recipe " + sp.r.SHA, "stock " + baseSHA,
		"nasm " + tv.nasm, "gcc " + tv.gcc, "ld " + tv.ld, "bins " + tv.bins,
		"cc " + sp.tc.cc, "copt " + sp.tc.copt,
		"tag " + sp.tag, "opt " + sp.opt, "flavour " + sp.fl.Name, "defines " + strings.Join(sp.defines, ","), "asm " + sp.asm,
		fmt.Sprintf("cave %d %d", sp.cave, sp.caveRel), "image exact",
	}
	if sp.kern != nil {
		lines = append(lines, fmt.Sprintf("kernel %d %s", sp.kern.Size, sp.kern.SHA))
	}
	return sha256hex([]byte(strings.Join(lines, "\n")))[:32]
}

// binSHA is the sha256 of the program a tool name resolves to ("?" when it cannot be read).
func binSHA(prog string) string {
	p := prog
	if lp, err := exec.LookPath(prog); err == nil {
		p = lp
	}
	b, err := os.ReadFile(p)
	if err != nil {
		return "?"
	}
	return p + "=" + sha256hex(b)
}

var cacheFiles = []string{"xbe", "map", "syms", "nm", "elf", "simd", "deps"}

func (a *artifacts) file(name string) *[]byte {
	switch name {
	case "xbe":
		return &a.Xbe
	case "map":
		return &a.Map
	case "syms":
		return &a.Syms
	case "elf":
		return &a.Elf
	case "simd":
		return &a.Simd
	case "deps":
		return &a.Deps
	}
	return &a.Nm
}

// get returns the entry of key, or nil: a missing, unparsable or corrupt entry (any output whose size or sha256 is not
// the one recorded when it was stored) is a miss.
func (c *buildCache) get(key string) *artifacts {
	d := filepath.Join(c.dir, key)
	facts, err := os.ReadFile(filepath.Join(d, "facts"))
	if err != nil {
		return nil
	}
	a := &artifacts{}
	nums := map[string]*int64{"caveused": &a.CaveUsed, "asmused": &a.AsmUsed, "occsize": &a.OccSize, "imageend": &a.ImageEnd, "caversize": &a.CaveRS, "va": &a.VA, "raw": &a.Raw, "boot": &a.Boot}
	seen := map[string]bool{}
	sums := map[string][2]string{} // name -> size, sha
	for _, l := range strings.Split(strings.TrimSpace(string(facts)), "\n") {
		f := strings.Fields(l)
		switch {
		case len(f) == 2 && nums[f[0]] != nil:
			n, err := strconv.ParseInt(f[1], 10, 64)
			if err != nil {
				return nil
			}
			*nums[f[0]] = n
			seen[f[0]] = true
		case len(f) == 4 && f[0] == "file":
			sums[f[1]] = [2]string{f[2], f[3]}
		default:
			return nil
		}
	}
	if len(seen) != len(nums) || sums["xbe"][1] == "" || sums["map"][1] == "" || sums["syms"][1] == "" {
		return nil
	}
	for _, name := range cacheFiles {
		want, stored := sums[name]
		if !stored {
			continue // nm, elf, simd and deps are optional
		}
		b, err := os.ReadFile(filepath.Join(d, name))
		if err != nil || strconv.Itoa(len(b)) != want[0] || sha256hex(b) != want[1] {
			return nil
		}
		*a.file(name) = b
	}
	now := time.Now()
	os.Chtimes(d, now, now)
	return a
}

// findXbe finds the newest valid cache entry matching xbe (and manifest sizes when known), for #973.
func (c *buildCache) findXbe(xbe []byte, hasMan bool, occ, cave int64) *artifacts {
	ents, err := os.ReadDir(c.dir)
	if err != nil {
		return nil
	}
	needle := fmt.Sprintf("file xbe %d %s\n", len(xbe), sha256hex(xbe))
	var best *artifacts
	var bestT time.Time
	for _, e := range ents {
		if !e.IsDir() || strings.HasPrefix(e.Name(), "put-") {
			continue
		}
		if fb, err := os.ReadFile(filepath.Join(c.dir, e.Name(), "facts")); err != nil || !strings.Contains(string(fb), needle) {
			continue
		}
		if st, err := e.Info(); err == nil && (best == nil || st.ModTime().After(bestT)) {
			if a := c.get(e.Name()); a != nil && (!hasMan || a.OccSize == occ && a.CaveUsed == cave) {
				best, bestT = a, st.ModTime()
			}
		}
	}
	return best
}

func (c *buildCache) put(key string, a *artifacts) {
	cacheMu.Lock()
	defer cacheMu.Unlock()
	if os.MkdirAll(c.dir, 0o755) != nil {
		return
	}
	tmp, err := os.MkdirTemp(c.dir, "put-")
	if err != nil {
		return
	}
	fail := func() { os.RemoveAll(tmp) }
	var facts strings.Builder
	fmt.Fprintf(&facts, "caveused %d\nasmused %d\noccsize %d\nimageend %d\ncaversize %d\nva %d\nraw %d\nboot %d\n", a.CaveUsed, a.AsmUsed, a.OccSize, a.ImageEnd, a.CaveRS, a.VA, a.Raw, a.Boot)
	for _, name := range cacheFiles {
		b := *a.file(name)
		if b == nil {
			continue
		}
		if os.WriteFile(filepath.Join(tmp, name), b, 0o644) != nil {
			fail()
			return
		}
		fmt.Fprintf(&facts, "file %s %d %s\n", name, len(b), sha256hex(b))
	}
	if os.WriteFile(filepath.Join(tmp, "facts"), []byte(facts.String()), 0o644) != nil {
		fail()
		return
	}
	d := filepath.Join(c.dir, key)
	os.RemoveAll(d)
	if os.Rename(tmp, d) != nil {
		fail()
		return
	}
	c.prune()
}

// putStale is how old a put-* temp directory is when prune removes it: a killed run leaves one behind (S3 review nit).
const putStale = time.Hour

// pruneOldest keeps the keep newest entries in dir matching match (returning true to keep as a candidate) and removes the rest with rm.
func pruneOldest(dir string, keep int, match func(os.DirEntry, fs.FileInfo) bool, rm func(string) error) {
	ents, err := os.ReadDir(dir)
	if err != nil {
		return
	}
	type ent struct {
		name string
		t    time.Time
	}
	var all []ent
	for _, e := range ents {
		if st, err := e.Info(); err == nil && match(e, st) {
			all = append(all, ent{e.Name(), st.ModTime()})
		}
	}
	slices.SortFunc(all, func(a, b ent) int { return b.t.Compare(a.t) })
	for i := keep; i < len(all); i++ {
		rm(filepath.Join(dir, all[i].name))
	}
}

// prune keeps the cacheKeep newest entries and removes put-* temp directories older than putStale.
func (c *buildCache) prune() {
	pruneOldest(c.dir, cacheKeep, func(e os.DirEntry, st fs.FileInfo) bool {
		if !e.IsDir() {
			return false
		}
		if strings.HasPrefix(e.Name(), "put-") {
			if time.Since(st.ModTime()) > putStale {
				os.RemoveAll(filepath.Join(c.dir, e.Name()))
			}
			return false
		}
		return true
	}, os.RemoveAll)
}
