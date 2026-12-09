package main

import (
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"
)

// Garbage collection of xbx's own outputs (#651, D-proc-158). xbx cleans what it writes: the
// rules are the table tools/xbx/data/gc.tsv (per output kind: folder, mode, pattern, byte cap,
// age cap, keep-newest-N). A writer calls gcAfterWrite(kind) after it writes; the dispatcher calls
// gcAfterCommand(cmd) after a command whose "after" column lists it. Both are throttled to one
// scan per kind per minute (agent/gc_state.json) and never fail a command. `xbx gc` runs every
// kind now.
//
// What it will never delete: anything outside a rule's folder, anything outside the project
// folder and agent folder, a path with a keep/ or .git component, agent/scenes.local.tsv, the
// owner log, and a file that is not named by the rule's pattern.

type gcRule struct {
	Kind      string
	Folder    string // as written in the table: shots: | agent:SUB | builds:
	Mode      string // files | dirs | rotate | tags | tagdirs
	Pattern   string
	Max       int64           // byte cap (0 = none)
	Age       time.Duration   // age cap (0 = none)
	Keep      int             // newest N units are never deleted (rotate: copies kept)
	After     []string        // commands that run this kind when they finish
	Dir       string          // resolved folder
	SymsDir   string          // builds rule: a deployed build's symbols are copied here before it is deleted
	Deployed  map[string]bool // tags that were ever on the console
	Fresh     map[string]bool // tags whose symbols were copied in this run (shared by the builds and syms rules)
	BuildsDir string          // syms rule: where a deployed tag's build would be
}

// gcRename is os.Rename; a test replaces it to make a rename fail.
var gcRename = os.Rename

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

// keepBuildSyms copies the build's .nm and .map to dir/<tag>/<tag>.* unless that copy exists (the
// copy made at deploy is the one that matches the console, so it is never replaced). A deployed
// build with neither file has nothing to keep.
func keepBuildSyms(dir string, u gcUnit) error {
	d := filepath.Join(dir, u.Name)
	for _, ext := range []string{".nm", ".map"} {
		src := ""
		for _, p := range u.Paths {
			if filepath.Base(p) == u.Name+ext {
				src = p
			}
		}
		if src == "" || exists(filepath.Join(d, u.Name+ext)) {
			continue
		}
		b, err := os.ReadFile(src)
		if err != nil {
			return err
		}
		if err := os.MkdirAll(d, 0o755); err != nil {
			return err
		}
		if err := os.WriteFile(filepath.Join(d, u.Name+ext), b, 0o644); err != nil {
			return err
		}
		if fi, err := os.Stat(src); err == nil { // keep the build's age: the syms rule orders by it
			os.Chtimes(filepath.Join(d, u.Name+ext), fi.ModTime(), fi.ModTime())
		}
	}
	return nil
}

// gcDeployedTags: every tag this tool ever put on the console (xbx_images.json, console tags).
func gcDeployedTags() map[string]bool {
	p := map[string]bool{}
	a, err := agentDir()
	if err != nil {
		return p
	}
	m := map[string]imageEntry{}
	if b, err := os.ReadFile(filepath.Join(a, "xbx_images.json")); err == nil {
		json.Unmarshal(b, &m)
	}
	for _, e := range m {
		p[e.Tag] = true
	}
	for _, ct := range loadConsoleTags() {
		p[ct.Tag], p[ct.FileTag] = true, true
	}
	delete(p, "")
	return p
}

// gcUnit is one thing that is deleted whole: a file, a folder, or every file of a build tag.
type gcUnit struct {
	Name  string
	Paths []string
	Size  int64
	Mod   time.Time
	Flav  string // tags: the flavour group
}

// GCResult is one kind's outcome.
type GCResult struct {
	Kind        string   `json:"kind"`
	Dir         string   `json:"dir"`
	UnitsBefore int      `json:"units_before"`
	BytesBefore int64    `json:"bytes_before"`
	UnitsFreed  int      `json:"units_freed"`
	BytesFreed  int64    `json:"bytes_freed"`
	BytesAfter  int64    `json:"bytes_after"`
	Failed      int      `json:"failed,omitempty"`
	Names       []string `json:"names,omitempty"`
	Notes       []string `json:"notes,omitempty"`
}

const gcThrottle = time.Minute

func gcEnabled() bool { return os.Getenv("XBX_GC") != "off" }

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
	num := func(col string) (int64, error) {
		v := strings.TrimSpace(r[col])
		if v == "" || v == "-" {
			return 0, nil
		}
		n, err := strconv.ParseInt(v, 10, 64)
		if err != nil || n < 0 {
			return 0, fmt.Errorf("data/gc.tsv %s: %s %q: want a whole number", g.Kind, col, v)
		}
		return n, nil
	}
	mb, err := num("max_mb")
	if err != nil {
		return g, err
	}
	days, err := num("max_age_days")
	if err != nil {
		return g, err
	}
	keep, err := num("keep_newest")
	if err != nil {
		return g, err
	}
	g.Max, g.Age, g.Keep = mb<<20, time.Duration(days)*24*time.Hour, int(keep)
	for _, a := range strings.Split(r["after"], ",") {
		if a = strings.TrimSpace(a); a != "" && a != "-" {
			g.After = append(g.After, a)
		}
	}
	switch g.Mode {
	case "files", "dirs", "rotate", "tags", "tagdirs":
	default:
		return g, fmt.Errorf("data/gc.tsv %s: mode %q: want files, dirs, rotate, tags or tagdirs", g.Kind, g.Mode)
	}
	if g.Kind == "" || g.Folder == "" || g.Pattern == "" {
		return g, fmt.Errorf("data/gc.tsv: a row needs kind, folder and pattern")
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
		return filepath.Join(r, "HaloCeHD", map[string]string{"shots:": "screenshots", "builds:": "builds"}[folder]), nil
	case strings.HasPrefix(folder, "agent:"):
		a, err := agentDir()
		if err != nil {
			return "", err
		}
		return filepath.Join(a, filepath.FromSlash(strings.TrimPrefix(folder, "agent:"))), nil
	}
	return "", fmt.Errorf("data/gc.tsv: folder %q: want shots:, builds: or agent:SUB", folder)
}

// gcRoots are the only trees gc may delete in.
func gcRoots() []string {
	var rs []string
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
	return err == nil && rel != "." && rel != ".." && !strings.HasPrefix(rel, ".."+string(filepath.Separator))
}

// gcSafe says whether path may be deleted for a rule over dir, inside one of roots.
func gcSafe(roots []string, dir, path string) bool {
	if !isUnder(dir, path) {
		return false
	}
	ok := false
	for _, r := range roots {
		if isUnder(r, path) {
			ok = true
		}
	}
	if !ok {
		return false
	}
	for _, part := range strings.Split(filepath.ToSlash(filepath.Clean(path)), "/") {
		if strings.EqualFold(part, "keep") || strings.EqualFold(part, ".git") || strings.EqualFold(part, ".claude") {
			return false
		}
	}
	switch strings.ToLower(filepath.Base(path)) {
	case "scenes.local.tsv", "owner-log.tsv", "seat.lock", "config.json":
		return false
	}
	return true
}

// ---- listing ----

func dirSize(p string) (size int64, newest time.Time) {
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
		if fi, err := os.Stat(p); err == nil {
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
	case "files":
		for _, e := range ents {
			if m := globAny(rule.Pattern, e.Name()); !m || e.IsDir() {
				continue
			}
			if fi, err := e.Info(); err == nil {
				us = append(us, gcUnit{Name: e.Name(), Paths: []string{filepath.Join(rule.Dir, e.Name())}, Size: fi.Size(), Mod: fi.ModTime()})
			}
		}
	case "dirs", "tagdirs":
		for _, e := range ents {
			if m := globAny(rule.Pattern, e.Name()); !m || !e.IsDir() {
				continue
			}
			p := filepath.Join(rule.Dir, e.Name())
			sz, mod := dirSize(p)
			us = append(us, gcUnit{Name: e.Name(), Paths: []string{p}, Size: sz, Mod: mod, Flav: flavour(e.Name())})
		}
	case "tags":
		by := map[string]*gcUnit{}
		for _, e := range ents {
			if e.IsDir() {
				continue
			}
			tag, _, ok := strings.Cut(e.Name(), ".")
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
			u.Paths = append(u.Paths, filepath.Join(rule.Dir, e.Name()))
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
	sort.Slice(us, func(i, j int) bool {
		if !us[i].Mod.Equal(us[j].Mod) {
			return us[i].Mod.After(us[j].Mod)
		}
		return us[i].Name > us[j].Name
	})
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
	return strings.TrimRight(tag[loc[1]:], "0123456789")
}

// ---- plan ----

// gcPlan picks what to delete from units (newest first). Tag modes keep the protected tags and
// the newest Keep of each flavour and delete the rest; the others keep the newest Keep, delete
// what is older than Age, then delete oldest first until the total is within Max.
func gcPlan(rule gcRule, units []gcUnit, now time.Time, protected map[string]bool) []gcUnit {
	var del []gcUnit
	// tagdirs (agent/syms): capped by size and age like folders, but a tag on the console or proven,
	// one copied in this run, and a deployed tag whose build is gone (this is its only copy) stay.
	locked := func(u gcUnit) bool {
		if rule.Mode != "tagdirs" {
			return false
		}
		return protected[u.Name] || rule.Fresh[u.Name] || (rule.Deployed[u.Name] && !exists(filepath.Join(rule.BuildsDir, u.Name+".xbe")))
	}
	if rule.Mode == "tags" {
		seen := map[string]int{}
		for _, u := range units {
			if protected[u.Name] {
				continue
			}
			seen[u.Flav]++
			if seen[u.Flav] > rule.Keep {
				del = append(del, u)
			}
		}
		return del
	}
	total := int64(0)
	for _, u := range units {
		total += u.Size
	}
	gone := make([]bool, len(units))
	for i := len(units) - 1; i >= rule.Keep; i-- {
		if rule.Age > 0 && now.Sub(units[i].Mod) > rule.Age && !locked(units[i]) {
			gone[i] = true
			total -= units[i].Size
		}
	}
	for i := len(units) - 1; i >= rule.Keep && rule.Max > 0 && total > rule.Max; i-- {
		if !gone[i] && !locked(units[i]) {
			gone[i] = true
			total -= units[i].Size
		}
	}
	for i, u := range units {
		if gone[i] {
			del = append(del, u)
		}
	}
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
	type ent struct {
		Tag string `json:"tag"`
		At  string `json:"at"`
	}
	read := func(name string) []ent {
		b, err := os.ReadFile(filepath.Join(a, name))
		if err != nil {
			return nil
		}
		m := map[string]ent{}
		if json.Unmarshal(b, &m) != nil {
			return nil
		}
		var es []ent
		for _, e := range m {
			es = append(es, e)
		}
		return es
	}
	for _, e := range read("xbx_proven.json") {
		p[e.Tag] = true
	}
	imgs := read("xbx_images.json")
	sort.Slice(imgs, func(i, j int) bool { return imgs[i].At > imgs[j].At })
	for i, e := range imgs {
		if i < 3 {
			p[e.Tag] = true
		}
	}
	for _, ct := range loadConsoleTags() {
		p[ct.Tag], p[ct.FileTag] = true, true
	}
	delete(p, "")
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

func consoleTagsPath() string {
	a, err := agentDir()
	if err != nil {
		return ""
	}
	return filepath.Join(a, "xbx_console_tags.json")
}

func loadConsoleTags() map[string]consoleTag {
	m := map[string]consoleTag{}
	if p := consoleTagsPath(); p != "" {
		if b, err := os.ReadFile(p); err == nil {
			json.Unmarshal(b, &m)
		}
	}
	return m
}

func saveConsoleTags(m map[string]consoleTag) {
	p := consoleTagsPath()
	if p == "" {
		return
	}
	b, _ := json.MarshalIndent(m, "", "  ")
	tmp := p + ".tmp"
	if os.WriteFile(tmp, b, 0o644) == nil {
		os.Rename(tmp, p)
	}
}

// noteConsoleTag records that slot (dev, good or test) now holds the build tag / builds name fileTag.
func noteConsoleTag(slot, tag, fileTag string) {
	m := loadConsoleTags()
	m[slot] = consoleTag{Tag: tag, FileTag: fileTag, At: nowStamp()}
	saveConsoleTags(m)
}

// copyConsoleTag records slot to := what slot from holds (a console-side copy); when from is not
// recorded the fallback tag is used for both names.
func copyConsoleTag(from, to, fallback string) {
	m := loadConsoleTags()
	ct, ok := m[from]
	if !ok {
		ct = consoleTag{Tag: fallback, FileTag: fallback}
	}
	ct.At = nowStamp()
	m[to] = ct
	saveConsoleTags(m)
}

// ---- run ----

// gcRunRule applies one rule. dry reports and deletes nothing.
func gcRunRule(rule gcRule, roots []string, now time.Time, protected map[string]bool, dry bool) GCResult {
	res := GCResult{Kind: rule.Kind, Dir: rule.Dir}
	if rule.Mode == "rotate" {
		return gcRotate(rule, roots, dry, res)
	}
	units, err := gcList(rule)
	if os.IsNotExist(err) {
		return res // the folder is not made yet: nothing to clean, but the kind still shows
	}
	if err != nil {
		res.Notes = append(res.Notes, err.Error())
		return res
	}
	for _, u := range units {
		res.UnitsBefore++
		res.BytesBefore += u.Size
	}
	for _, u := range gcPlan(rule, units, now, protected) {
		ok := true
		for _, p := range u.Paths {
			if !gcSafe(roots, rule.Dir, p) {
				ok = false
			}
		}
		if !ok {
			res.Notes = append(res.Notes, "not deleted (protected): "+u.Name)
			continue
		}
		if (rule.Mode == "dirs" || rule.Mode == "tagdirs") && hasKeepDir(u.Paths[0]) {
			res.Notes = append(res.Notes, "not deleted (holds a keep/ folder): "+u.Name)
			continue
		}
		if rule.Mode == "tags" && rule.SymsDir != "" && rule.Deployed[u.Name] && !dry {
			// a build that was ever on the console: its symbols are kept before the build goes
			if err := keepBuildSyms(rule.SymsDir, u); err != nil {
				res.Failed++
				res.Notes = append(res.Notes, "not deleted (symbols could not be kept: "+err.Error()+"): "+u.Name)
				continue
			}
			if rule.Fresh != nil {
				rule.Fresh[u.Name] = true // the syms rule must not delete it in this run
			}
		}
		if !dry {
			for _, p := range u.Paths {
				if err := os.RemoveAll(p); err != nil {
					res.Failed++
					ok = false
				}
			}
		}
		if ok {
			res.UnitsFreed++
			res.BytesFreed += u.Size
			res.Names = append(res.Names, u.Name)
		}
	}
	res.BytesAfter = res.BytesBefore - res.BytesFreed
	return res
}

// gcRotate: when the file is over Max, it becomes NAME.1 (NAME.1 -> .2, ...), and copies beyond
// Keep are deleted.
func gcRotate(rule gcRule, roots []string, dry bool, res GCResult) GCResult {
	base := filepath.Join(rule.Dir, rule.Pattern)
	size := func(p string) int64 {
		if fi, err := os.Stat(p); err == nil {
			return fi.Size()
		}
		return -1
	}
	for i := 0; i <= rule.Keep+1; i++ {
		p := base
		if i > 0 {
			p = base + "." + strconv.Itoa(i)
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
	res.Notes = append(res.Notes, fmt.Sprintf("%s is %d bytes, over %d: rotated", rule.Pattern, cur, rule.Max))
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
	last := base + "." + strconv.Itoa(rule.Keep)
	if rule.Keep >= 1 {
		if s := size(last); s >= 0 && os.Remove(last) == nil {
			res.UnitsFreed++
			res.BytesFreed += s
		}
		for i := rule.Keep - 1; i >= 1; i-- {
			gcRename(base+"."+strconv.Itoa(i), base+"."+strconv.Itoa(i+1))
		}
		if err := gcRename(tmp, base+".1"); err != nil {
			res.Failed++
			gcRename(tmp, base) // put it back
		}
	} else if os.Remove(tmp) == nil {
		res.UnitsFreed++
		res.BytesFreed += cur
	}
	res.BytesAfter = res.BytesBefore - res.BytesFreed
	return res
}

// gcAll runs every rule (or only the kind). It also reports stale symbol copies.
func gcAll(rules []gcRule, only string, dry bool, now time.Time) []GCResult {
	roots := gcRoots()
	prot := gcProtectedTags()
	var out []GCResult
	fresh := map[string]bool{}
	for _, r := range rules {
		if only != "" && r.Kind != only {
			continue
		}
		r.Fresh = fresh
		if r.Mode == "tags" {
			if a, err := agentDir(); err == nil {
				r.SymsDir = filepath.Join(a, "syms")
				r.Deployed = gcDeployedTags()
			}
		}
		if r.Mode == "tagdirs" {
			r.Deployed = gcDeployedTags()
			r.BuildsDir = r.Dir // placeholder replaced below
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

// staleSyms lists tags whose kept symbol copy (agent/syms/<tag>/) differs in content from the
// builds/ file of the same tag AND whose builds/ file is newer. (symFile prefers the kept copy.)
func staleSyms(buildsDir, symsRoot string) []string {
	ents, err := os.ReadDir(symsRoot)
	if err != nil {
		return nil
	}
	var stale []string
	for _, e := range ents {
		if !e.IsDir() {
			continue
		}
		tag := e.Name()
		for _, ext := range []string{".nm", ".map"} {
			b, err1 := os.Stat(filepath.Join(buildsDir, tag+ext))
			k, err2 := os.Stat(filepath.Join(symsRoot, tag, tag+ext))
			if err1 != nil || err2 != nil || !b.ModTime().After(k.ModTime()) {
				continue
			}
			if b.Size() != k.Size() || fileSum(filepath.Join(buildsDir, tag+ext)) != fileSum(filepath.Join(symsRoot, tag, tag+ext)) {
				stale = append(stale, tag)
				break
			}
		}
	}
	sort.Strings(stale)
	return stale
}

func fileSum(p string) [32]byte {
	f, err := os.Open(p)
	if err != nil {
		return [32]byte{}
	}
	defer f.Close()
	h := sha256.New()
	io.Copy(h, f)
	var s [32]byte
	copy(s[:], h.Sum(nil))
	return s
}

// ---- automatic hooks ----

func gcStatePath() string {
	a, err := agentDir()
	if err != nil {
		return ""
	}
	return filepath.Join(a, "gc_state.json")
}

func gcDue(kind string, now time.Time) bool {
	p := gcStatePath()
	if p == "" {
		return false
	}
	m := map[string]int64{}
	if b, err := os.ReadFile(p); err == nil {
		json.Unmarshal(b, &m)
	}
	if t, ok := m[kind]; ok && now.Sub(time.Unix(t, 0)) < gcThrottle && now.After(time.Unix(t, 0)) {
		return false
	}
	return true
}

func gcMark(kinds []string, now time.Time) {
	p := gcStatePath()
	if p == "" {
		return
	}
	m := map[string]int64{}
	if b, err := os.ReadFile(p); err == nil {
		json.Unmarshal(b, &m)
	}
	for _, k := range kinds {
		m[k] = now.Unix()
	}
	b, _ := json.Marshal(m)
	tmp := p + ".tmp"
	if os.WriteFile(tmp, b, 0o644) == nil {
		os.Rename(tmp, p)
	}
}

// gcAfterWrite is the one line a writer calls after it wrote a file of this kind. It never fails
// and never delays the command by more than one directory scan a minute.
func gcAfterWrite(kind string) { gcAuto(os.Stderr, func(r gcRule) bool { return r.Kind == kind }) }

// gcAfterCommand runs the kinds whose "after" column names the command that just finished.
func gcAfterCommand(w io.Writer, cmd string) {
	gcAuto(w, func(r gcRule) bool {
		for _, a := range r.After {
			if a == cmd {
				return true
			}
		}
		return false
	})
}

func gcAuto(w io.Writer, pick func(gcRule) bool) {
	defer func() { recover() }() // cleaning must never fail the command that triggered it
	if !gcEnabled() {
		return
	}
	now := time.Now()
	rules, err := loadGCRules()
	if err != nil {
		return
	}
	var sel []gcRule
	for _, r := range rules {
		if pick(r) && gcDue(r.Kind, now) {
			sel = append(sel, r)
		}
	}
	if len(sel) == 0 {
		return
	}
	var kinds []string
	for _, r := range sel {
		kinds = append(kinds, r.Kind)
	}
	gcMark(kinds, now)
	for _, res := range gcAll(sel, "", false, now) {
		if res.BytesFreed > 0 || res.UnitsFreed > 0 {
			fmt.Fprintf(w, "xbx: gc %s: freed %s (%d items), %s left\n", res.Kind, humanSize(res.BytesFreed), res.UnitsFreed, humanSize(res.BytesAfter))
		}
	}
}

func humanSize(n int64) string {
	switch {
	case n >= 1<<30:
		return fmt.Sprintf("%.2f GB", float64(n)/(1<<30))
	case n >= 1<<20:
		return fmt.Sprintf("%.1f MB", float64(n)/(1<<20))
	case n >= 1<<10:
		return fmt.Sprintf("%.1f KB", float64(n)/(1<<10))
	}
	return fmt.Sprintf("%d B", n)
}

// ramDefaultFile is where `xbx ram` puts a capture when --out is not given (a gc folder, not the
// working directory).
func ramDefaultFile(name string) string {
	if a, err := agentDir(); err == nil {
		d := filepath.Join(a, "ram")
		if os.MkdirAll(d, 0o755) == nil {
			return filepath.Join(d, name)
		}
	}
	return name
}

// globAny matches name against pattern, which may hold several globs joined with |.
func globAny(pattern, name string) bool {
	for _, p := range strings.Split(pattern, "|") {
		if m, _ := filepath.Match(p, name); m {
			return true
		}
	}
	return false
}
