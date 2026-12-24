package main

import (
	"cmp"
	"crypto/sha256"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"
)

// GC of xbx's own outputs (#651, D-proc-158) driven by tools/xbx/data/gc.tsv.
type gcRule struct {
	Kind, Folder, Mode, Pattern, Dir, SymsDir, BuildsDir string
	Max                                                  int64
	Age                                                  xdur
	Keep                                                 int
	After                                                xss
	Deployed, Fresh                                      map[string]bool
}

// gcRename is xrn; a test replaces it to make a rename fail.
var gcRename = xrn

// hasKeepDir says whether a folder holds a keep/ folder anywhere inside (a pinned file is there).
func hasKeepDir(p string) bool {
	found := false
	filepath.WalkDir(p, func(q string, d os.DirEntry, err error) error {
		if err == nil && d.IsDir() && q != p && strings.EqualFold(d.Name(), "keep") {
			found = true
			return filepath.SkipAll
		}
		return nil
	})
	return found
}

func keepBuildSyms(dir string, u gcUnit) error {
	for _, ext := range [2]string{".nm", ".map"} {
		i := slices.IndexFunc(u.Paths, func(p string) bool { return xfb(p) == u.Name+ext })
		dst := pjoin(dir, u.Name, u.Name+ext)
		if i < 0 || exists(dst) {
			continue
		}
		if err := copyFile(u.Paths[i], dst); err != nil {
			return err
		}
		if fi, err := xst(u.Paths[i]); err == nil {
			os.Chtimes(dst, fi.ModTime(), fi.ModTime())
		}
	}
	return nil
}

func addConsoleTags(p map[string]bool) {
	for _, ct := range loadConsoleTags() {
		p[ct.Tag], p[ct.FileTag] = true, true
	}
	delete(p, "")
}

func readImageMap(dir, name string) map[string]imageEntry {
	m := map[string]imageEntry{}
	readJSON(pjoin(dir, name), &m)
	return m
}

// gcDeployedTags: every tag this tool ever put on the console (xbx_images.json, console tags).
func gcDeployedTags() map[string]bool {
	p := map[string]bool{}
	if a, err := agentDir(); err == nil {
		for _, e := range readImageMap(a, "xbx_images.json") {
			p[e.Tag] = true
		}
	}
	addConsoleTags(p)
	return p
}

// gcUnit is one thing that is deleted whole: a file, a folder, or every file of a build tag.
type gcUnit struct {
	Name  string
	Paths xss
	Size  int64
	Mod   xtm
	Flav  string // tags: the flavour group
}

// GCResult is one kind's outcome.
type GCResult struct {
	Kind        string `json:"kind"`
	Dir         string `json:"dir"`
	UnitsBefore int    `json:"units_before"`
	BytesBefore int64  `json:"bytes_before"`
	UnitsFreed  int    `json:"units_freed"`
	BytesFreed  int64  `json:"bytes_freed"`
	BytesAfter  int64  `json:"bytes_after"`
	Failed      int    `json:"failed,omitempty"`
	Names       xss    `json:"names,omitempty"`
	Notes       xss    `json:"notes,omitempty"`
}

const gcThrottle = time.Minute

func gcEnabled() bool { return xenv("XBX_GC") != "off" }

// loadGCRules reads data/gc.tsv and resolves each folder. A folder that cannot be resolved or
// does not exist yet is left out (nothing to clean).
func loadGCRules() ([]gcRule, error) {
	rows, err := loadDataTSV("gc.tsv")
	if err != nil {
		return nil, err
	}
	var out []gcRule
	for _, r := range rows {
		rule, err := parseGCRow(r)
		if err != nil {
			return nil, err
		}
		dir, err := gcResolve(rule.Folder)
		if err != nil {
			continue
		}
		rule.Dir = dir
		out = append(out, rule)
	}
	return out, nil
}

func parseGCRow(r map[string]string) (gcRule, error) {
	g := gcRule{Kind: r["kind"], Folder: r["folder"], Mode: r["mode"], Pattern: r["pattern"]}
	var nums [3]int64
	for i, col := range [3]string{"max_mb", "max_age_days", "keep_newest"} {
		if v := xtrim(r[col]); v != "" && v != "-" {
			n, err := strconv.ParseInt(v, 10, 64)
			if err != nil || n < 0 {
				return g, xef("data/gc.tsv %s: %s %q: want a whole number", g.Kind, col, v)
			}
			nums[i] = n
		}
	}
	g.Max, g.Age, g.Keep = nums[0]<<20, xdur(nums[1])*24*time.Hour, int(nums[2])
	for _, a := range xsplit(r["after"], ",") {
		if a = xtrim(a); a != "" && a != "-" {
			g.After = append(g.After, a)
		}
	}
	if !slices.Contains([]string{"files", "dirs", "rotate", "tags", "tagdirs"}, g.Mode) {
		return g, xef("data/gc.tsv %s: mode %q: want files, dirs, rotate, tags or tagdirs", g.Kind, g.Mode)
	}
	if g.Kind == "" || g.Folder == "" || g.Pattern == "" {
		return g, xef("data/gc.tsv: a row needs kind, folder and pattern")
	}
	return g, nil
}

// gcResolve turns shots: | builds: | agent:SUB into a folder.
func gcResolve(folder string) (string, error) {
	// shots: and builds: are always the project's own gitignored folders. XBX_SHOTS / XBX_BUILDS
	// are not followed: a folder someone pointed them at (maybe inside git) is never cleaned.
	switch {
	case folder == "shots:", folder == "builds:":
		r, err := projectRoot()
		if err != nil {
			return "", err
		}
		return pjoin(r, "HaloCeHD", map[string]string{"shots:": "screenshots", "builds:": "builds"}[folder]), nil
	case xpre(folder, "agent:"):
		a, err := agentDir()
		if err != nil {
			return "", err
		}
		return pjoin(a, filepath.FromSlash(xtpre(folder, "agent:"))), nil
	}
	return "", xef("data/gc.tsv: folder %q: want shots:, builds: or agent:SUB", folder)
}

// gcRoots are the only trees gc may delete in.
func gcRoots() xss {
	var rs xss
	if r, err := projectRoot(); err == nil {
		rs = append(rs, r)
	}
	if a, err := agentDir(); err == nil {
		rs = append(rs, a)
	}
	return rs
}

func isUnder(root, p string) bool {
	rel, err := filepath.Rel(filepath.Clean(root), filepath.Clean(p))
	return err == nil && rel != "." && rel != ".." && !xpre(rel, ".."+string(filepath.Separator))
}

func gcSafe(roots xss, dir, path string) bool {
	if !isUnder(dir, path) || !slices.ContainsFunc(roots, func(r string) bool { return isUnder(r, path) }) {
		return false
	}
	for _, part := range xsplit(filepath.ToSlash(filepath.Clean(path)), "/") {
		if slices.Contains(xss{"keep", ".git", ".claude"}, xlow(part)) {
			return false
		}
	}
	return !slices.Contains(xss{"scenes.local.tsv", "owner-log.tsv", "seat.lock", "config.json"}, xlow(xfb(path)))
}

// ---- listing ----

func dirSize(p string) (size int64, newest xtm) {
	filepath.WalkDir(p, func(_ string, d os.DirEntry, err error) error {
		if err != nil {
			return nil
		}
		if fi, e := d.Info(); e == nil && !d.IsDir() {
			size += fi.Size()
			if fi.ModTime().After(newest) {
				newest = fi.ModTime()
			}
		}
		return nil
	})
	if newest.IsZero() { // an empty folder: its own time
		if fi, err := xst(p); err == nil {
			newest = fi.ModTime()
		}
	}
	return
}

func gcList(rule gcRule) ([]gcUnit, error) {
	ents, err := os.ReadDir(rule.Dir)
	if err != nil {
		return nil, err
	}
	var us []gcUnit
	switch rule.Mode {
	case "files", "dirs", "tagdirs":
		wantDir := rule.Mode != "files"
		for _, e := range ents {
			if e.IsDir() != wantDir || !globAny(rule.Pattern, e.Name()) {
				continue
			}
			p := pjoin(rule.Dir, e.Name())
			if wantDir {
				sz, mod := dirSize(p)
				us = append(us, gcUnit{Name: e.Name(), Paths: xss{p}, Size: sz, Mod: mod, Flav: flavour(e.Name())})
			} else if fi, err := e.Info(); err == nil {
				us = append(us, gcUnit{Name: e.Name(), Paths: xss{p}, Size: fi.Size(), Mod: fi.ModTime()})
			}
		}
	case "tags":
		by := map[string]*gcUnit{}
		for _, e := range ents {
			if e.IsDir() {
				continue
			}
			tag, _, ok := xcut(e.Name(), ".")
			if !ok {
				continue
			}
			u := by[tag]
			if u == nil {
				u = &gcUnit{Name: tag, Flav: flavour(tag)}
				by[tag] = u
			}
			fi, err := e.Info()
			if err != nil {
				continue
			}
			u.Paths = append(u.Paths, pjoin(rule.Dir, e.Name()))
			u.Size += fi.Size()
			if e.Name() == tag+".xbe" {
				u.Mod = fi.ModTime()
			}
		}
		for _, u := range by {
			if !u.Mod.IsZero() { // a tag is a build only when it has its .xbe; other files stay
				us = append(us, *u)
			}
		}
	case "rotate":
		return nil, nil
	}
	slices.SortFunc(us, func(a, b gcUnit) int { return cmp.Or(b.Mod.Compare(a.Mod), strings.Compare(b.Name, a.Name)) })
	return us, nil
}

var flavHead = regexp.MustCompile(`^[a-z]+[0-9]+`)

// flavour groups build tags: t630xpta3 -> xpta, m1971pta -> pta (the letters after the ticket
// number, without the trailing counter). A tag with another shape is its own group "other".
func flavour(tag string) string {
	loc := flavHead.FindStringIndex(tag)
	if loc == nil {
		return "other"
	}
	return xtrr(tag[loc[1]:], "0123456789")
}

// ---- plan ----

func gcPlan(rule gcRule, units []gcUnit, now xtm, protected map[string]bool) (del []gcUnit) {
	if rule.Mode == "tags" {
		seen := map[string]int{}
		for _, u := range units {
			if !protected[u.Name] {
				if seen[u.Flav]++; seen[u.Flav] > rule.Keep {
					del = append(del, u)
				}
			}
		}
		return del
	}
	total := int64(0)
	for _, u := range units {
		total += u.Size
	}
	for i := len(units) - 1; i >= rule.Keep; i-- {
		u := units[i]
		if rule.Mode == "tagdirs" && (protected[u.Name] || rule.Fresh[u.Name] || (rule.Deployed[u.Name] && !exists(pjoin(rule.BuildsDir, u.Name+".xbe")))) {
			continue
		}
		if (rule.Age > 0 && now.Sub(u.Mod) > rule.Age) || (rule.Max > 0 && total > rule.Max) {
			total -= u.Size
			del = append(del, u)
		}
	}
	slices.Reverse(del)
	return del
}

// gcProtectedTags: tags that must survive. The proven (good) set, and the newest few images this
// tool put on the console (agent/xbx_images.json), which are the dev / test / good boot files.
func gcProtectedTags() map[string]bool {
	p := map[string]bool{}
	a, err := agentDir()
	if err != nil {
		return p
	}
	for _, e := range readImageMap(a, "xbx_proven.json") {
		p[e.Tag] = true
	}
	var imgs []imageEntry
	for _, e := range readImageMap(a, "xbx_images.json") {
		imgs = append(imgs, e)
	}
	slices.SortFunc(imgs, func(a, b imageEntry) int { return cmp.Compare(b.At, a.At) })
	for _, e := range imgs[:min(3, len(imgs))] {
		p[e.Tag] = true
	}
	addConsoleTags(p)
	return p
}

// agent/xbx_console_tags.json: what is on the console right now, as this tool put it there:
// {"dev": {tag, file_tag}, "good": ..., "test": ...}. tag is what the build reports, file_tag the
// builds/ name (they can differ). gc keeps both for every slot, in the builds and the syms rules.
type consoleTag struct {
	Tag     string `json:"tag"`
	FileTag string `json:"file_tag"`
	At      string `json:"at,omitempty"`
}

func loadConsoleTags() map[string]consoleTag {
	m := map[string]consoleTag{}
	readAgentJSON("xbx_console_tags.json", &m)
	return m
}

func noteConsoleTag(slot, tag, fileTag string) {
	m := loadConsoleTags()
	m[slot] = consoleTag{Tag: tag, FileTag: fileTag, At: nowStamp()}
	if p, err := agentPath("xbx_console_tags.json"); err == nil {
		writeJSON(p, m, true)
	}
}

func gcRunRule(rule gcRule, roots xss, now xtm, protected map[string]bool, dry bool) GCResult {
	res := GCResult{Kind: rule.Kind, Dir: rule.Dir}
	if rule.Mode == "rotate" {
		return gcRotate(rule, roots, dry, res)
	}
	units, err := gcList(rule)
	if err != nil {
		if !os.IsNotExist(err) {
			res.Notes = append(res.Notes, err.Error())
		}
		return res
	}
	res.UnitsBefore = len(units)
	for _, u := range units {
		res.BytesBefore += u.Size
	}
	for _, u := range gcPlan(rule, units, now, protected) {
		if slices.ContainsFunc(u.Paths, func(p string) bool { return !gcSafe(roots, rule.Dir, p) }) {
			res.Notes = append(res.Notes, "not deleted (protected): "+u.Name)
			continue
		}
		if (rule.Mode == "dirs" || rule.Mode == "tagdirs") && hasKeepDir(u.Paths[0]) {
			res.Notes = append(res.Notes, "not deleted (holds a keep/ folder): "+u.Name)
			continue
		}
		if rule.Mode == "tags" && rule.SymsDir != "" && rule.Deployed[u.Name] && !dry {
			if err := keepBuildSyms(rule.SymsDir, u); err != nil {
				res.Failed++
				res.Notes = append(res.Notes, "not deleted (symbols could not be kept: "+err.Error()+"): "+u.Name)
				continue
			}
			if rule.Fresh != nil {
				rule.Fresh[u.Name] = true
			}
		}
		ok := true
		for _, p := range u.Paths {
			if !dry && os.RemoveAll(p) != nil {
				res.Failed, ok = res.Failed+1, false
			}
		}
		if ok {
			res.UnitsFreed, res.BytesFreed, res.Names = res.UnitsFreed+1, res.BytesFreed+u.Size, append(res.Names, u.Name)
		}
	}
	res.BytesAfter = res.BytesBefore - res.BytesFreed
	return res
}

// gcRotate: when the file is over Max, it becomes NAME.1 (NAME.1 -> .2, ...), and copies beyond
// Keep are deleted.
func gcRotate(rule gcRule, roots xss, dry bool, res GCResult) GCResult {
	base := pjoin(rule.Dir, rule.Pattern)
	size := func(p string) int64 {
		if fi, err := xst(p); err == nil {
			return fi.Size()
		}
		return -1
	}
	rot := func(i int) string { return base + "." + strconv.Itoa(i) }
	for i := 0; i <= rule.Keep+1; i++ {
		p := base
		if i > 0 {
			p = rot(i)
		}
		if s := size(p); s >= 0 {
			res.UnitsBefore++
			res.BytesBefore += s
		}
	}
	res.BytesAfter = res.BytesBefore
	cur := size(base)
	if cur < 0 || rule.Max <= 0 || cur <= rule.Max || !gcSafe(roots, rule.Dir, base) {
		return res
	}
	res.Notes = append(res.Notes, xsp("%s is %d bytes, over %d: rotated", rule.Pattern, cur, rule.Max))
	if dry {
		return res
	}
	// Safe order: the live file moves aside first; if that fails (another xbx has it open) nothing
	// else has changed. Only then do the old copies shift, and the moved file becomes .1.
	tmp := base + ".rot"
	if err := gcRename(base, tmp); err != nil {
		res.Failed++
		return res
	}
	if rule.Keep >= 1 {
		if s := size(rot(rule.Keep)); s >= 0 && xrm(rot(rule.Keep)) == nil {
			res.UnitsFreed, res.BytesFreed = res.UnitsFreed+1, res.BytesFreed+s
		}
		for i := rule.Keep - 1; i >= 1; i-- {
			gcRename(rot(i), rot(i+1))
		}
		if err := gcRename(tmp, base+".1"); err != nil {
			res.Failed++
			gcRename(tmp, base)
		}
	} else if xrm(tmp) == nil {
		res.UnitsFreed, res.BytesFreed = res.UnitsFreed+1, res.BytesFreed+cur
	}
	res.BytesAfter = res.BytesBefore - res.BytesFreed
	return res
}

func gcAll(rules []gcRule, only string, dry bool, now xtm) (out []GCResult) {
	roots, prot, deployed, fresh := gcRoots(), gcProtectedTags(), gcDeployedTags(), map[string]bool{}
	for _, r := range rules {
		if only != "" && r.Kind != only {
			continue
		}
		r.Fresh = fresh
		switch r.Mode {
		case "tags":
			if a, err := agentDir(); err == nil {
				r.SymsDir, r.Deployed = pjoin(a, "syms"), deployed
			}
		case "tagdirs":
			r.Deployed, r.BuildsDir = deployed, r.Dir
			if bd, err := gcResolve("builds:"); err == nil {
				r.BuildsDir = bd
			}
		}
		res := gcRunRule(r, roots, now, prot, dry)
		if r.Kind == "syms" {
			if bd, err := buildsDir(); err == nil {
				for _, t := range staleSyms(bd, r.Dir) {
					res.Notes = append(res.Notes, "stale symbols: "+t+" (builds/ has a different .nm/.map than the kept copy; redeploy the tag to refresh)")
				}
			}
		}
		out = append(out, res)
	}
	return out
}

func staleSyms(buildsDir, symsRoot string) (stale xss) {
	ents, err := os.ReadDir(symsRoot)
	if err != nil {
		return nil
	}
	for _, e := range ents {
		if !e.IsDir() {
			continue
		}
		tag := e.Name()
		for _, ext := range [2]string{".nm", ".map"} {
			bp, kp := pjoin(buildsDir, tag+ext), pjoin(symsRoot, tag, tag+ext)
			b, err1 := xst(bp)
			k, err2 := xst(kp)
			if err1 == nil && err2 == nil && b.ModTime().After(k.ModTime()) && (b.Size() != k.Size() || fileSum(bp) != fileSum(kp)) {
				stale = append(stale, tag)
				break
			}
		}
	}
	slices.Sort(stale)
	return stale
}

func fileSum(p string) [32]byte {
	if b, err := xrf(p); err == nil {
		return sha256.Sum256(b)
	}
	return [32]byte{}
}

func readGCState() (string, map[string]int64) {
	m := map[string]int64{}
	return readAgentJSON("gc_state.json", &m), m
}

func gcDueAt(m map[string]int64, kind string, now xtm) bool {
	t, ok := m[kind]
	return !(ok && now.Sub(time.Unix(t, 0)) < gcThrottle && now.After(time.Unix(t, 0)))
}

func gcDue(kind string, now xtm) bool {
	p, m := readGCState()
	return p != "" && gcDueAt(m, kind, now)
}

func gcMark(kinds xss, now xtm) {
	if p, m := readGCState(); p != "" {
		for _, k := range kinds {
			m[k] = now.Unix()
		}
		writeJSON(p, m, false)
	}
}

func gcAfterWrite(kind string) { gcAuto(os.Stderr, func(r gcRule) bool { return r.Kind == kind }) }
func gcAfterCommand(w io.Writer, cmd string) {
	gcAuto(w, func(r gcRule) bool { return slices.Contains(r.After, cmd) })
}

func gcAuto(w io.Writer, pick func(gcRule) bool) {
	defer func() { recover() }()
	if !gcEnabled() {
		return
	}
	now := xnow()
	rules, err := loadGCRules()
	if err != nil {
		return
	}
	p, st := readGCState()
	if p == "" {
		return
	}
	var sel []gcRule
	for _, r := range rules {
		if pick(r) && gcDueAt(st, r.Kind, now) {
			sel, st[r.Kind] = append(sel, r), now.Unix()
		}
	}
	if len(sel) == 0 {
		return
	}
	writeJSON(p, st, false)
	for _, res := range gcAll(sel, "", false, now) {
		if res.BytesFreed > 0 || res.UnitsFreed > 0 {
			xfp(w, "xbx: gc %s: freed %s (%d items), %s left\n", res.Kind, humanSize(res.BytesFreed), res.UnitsFreed, humanSize(res.BytesAfter))
		}
	}
}

func humanSize(n int64) string {
	switch {
	case n >= 1<<30:
		return xsp("%.2f GB", float64(n)/(1<<30))
	case n >= 1<<20:
		return xsp("%.1f MB", float64(n)/(1<<20))
	case n >= 1<<10:
		return xsp("%.1f KB", float64(n)/(1<<10))
	}
	return xsp("%d B", n)
}

// ramDefaultFile is where `xbx ram` puts a capture when --out is not given (a gc folder, not the
// working directory).
func ramDefaultFile(name string) string {
	if a, err := agentDir(); err == nil {
		d := pjoin(a, "ram")
		if xmk(d, 0o755) == nil {
			return pjoin(d, name)
		}
	}
	return name
}

// globAny matches name against pattern, which may hold several globs joined with |.
func globAny(pattern, name string) bool {
	return slices.ContainsFunc(xsplit(pattern, "|"), func(p string) bool { m, _ := filepath.Match(p, name); return m })
}
