package main

import (
	"bytes"
	"context"
	"fmt"
	"io/fs"
	"os"
	"path"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"sync"
	"time"
)

// h7 tidy's rules (#788). The table is data/tidy.tsv; the never-touched list below is code, so a table
// typo cannot expose a key file, the BIOS, the game folder or a link target.

type tidyRule struct {
	Kind, Folder, Mode, Pattern, Skip string
	MaxMB                             int64
	AgeDays, Keep                     int
	Note                              string
}

func parseTidyRules(b []byte) ([]tidyRule, error) {
	var out []tidyRule
	header := false
	for n, l := range strings.Split(string(b), "\n") {
		l = strings.TrimRight(l, "\r")
		if l == "" || strings.HasPrefix(l, "#") {
			continue
		}
		if !header {
			header = true
			continue
		}
		p := strings.Split(l, "\t")
		if len(p) < 9 {
			return nil, fmt.Errorf("tidy.tsv line %d: want 9 tab-separated columns, got %d", n+1, len(p))
		}
		num := func(s string) (int64, error) {
			if s == "-" || s == "" {
				return 0, nil
			}
			return strconv.ParseInt(s, 10, 64)
		}
		mb, e1 := num(p[5])
		age, e2 := num(p[6])
		keep, e3 := num(p[7])
		if e1 != nil || e2 != nil || e3 != nil {
			return nil, fmt.Errorf("tidy.tsv line %d: a number column is not a number", n+1)
		}
		out = append(out, tidyRule{p[0], p[1], p[2], p[3], p[4], mb, int(age), int(keep), p[8]})
	}
	return out, nil
}

// tidyNever are root names tidy never moves; tidyProtected adds key/token/BIOS names; sweep tests every name inside a folder unit too, so a folder holding one is listed, never moved.
var tidyNever = map[string]bool{"agents.md": true, "pm.md": true, "claude.md": true, "halo 720p": true, "halocehd": true, "xboxbios.bin": true, "agent": true,
	"archive": true, "ghidra": true, "oxos": true, "restore": true, "sdk docs": true, "telemetry": true, "toolchain": true,
	"wt": true, ".agents": true, ".claude": true, ".git": true}

func tidyProtected(name string) bool {
	n := strings.ToLower(name)
	if tidyNever[n] {
		return true
	}
	for _, w := range []string{"key", "token", "secret", "password", "credential", ".pem", ".pfx", ".env", "xboxbios"} {
		if strings.Contains(n, w) {
			return true
		}
	}
	return false
}

func matchAny(globs, name string) bool {
	if globs == "" || globs == "-" {
		return false
	}
	ln := strings.ToLower(name)
	for _, g := range strings.Split(globs, "|") {
		if ok, _ := path.Match(strings.ToLower(g), ln); ok {
			return true
		}
	}
	return false
}

type tidyAct struct {
	Kind, Verb, Path, Why string
	Size                  int64
}

// Verbs: trash, remove, rotate, expire (done, or would be in a dry run); keep (left on purpose, Why says why);
// busy (a process has it open or the move failed).
type tidy struct {
	Project, Repo, GateDir string
	Now                    time.Time
	Dry                    bool
	Rules                  []tidyRule
	Ticket                 func(ctx context.Context, n int) (string, error)
	Cwd                    string

	mu   sync.Mutex
	Acts []tidyAct
}

func (t *tidy) add(a tidyAct) {
	t.mu.Lock()
	t.Acts = append(t.Acts, a)
	t.mu.Unlock()
}

func norm(p string) string {
	if a, err := filepath.Abs(p); err == nil {
		p = a
	}
	return strings.ToLower(filepath.ToSlash(filepath.Clean(p)))
}

func (t *tidy) holdsCwd(p string) bool {
	if t.Cwd == "" {
		return false
	}
	c, q := norm(t.Cwd), norm(p)
	return c == q || strings.HasPrefix(c, q+"/")
}

func (t *tidy) folder(f string) string {
	switch {
	case f == "root:":
		return t.Project
	case strings.HasPrefix(f, "repo:"):
		return filepath.Join(t.Repo, strings.TrimPrefix(f, "repo:"))
	case f == "wt:":
		return filepath.Join(t.Project, "wt")
	case f == "gate:":
		return t.GateDir
	case f == "trash:":
		return trashDir(t.Project)
	case strings.HasPrefix(f, "agent:"):
		return filepath.Join(t.Project, "agent", strings.TrimPrefix(f, "agent:"))
	}
	return ""
}

func (t *tidy) rel(p string) string {
	if r, err := filepath.Rel(t.Project, p); err == nil && !strings.HasPrefix(r, "..") {
		return filepath.ToSlash(r)
	}
	if t.GateDir != "" {
		if r, err := filepath.Rel(t.GateDir, p); err == nil && !strings.HasPrefix(r, "..") {
			return "gate-cache/" + filepath.ToSlash(r)
		}
	}
	return filepath.Base(p)
}

type treeInfo struct {
	Size   int64
	Newest time.Time
	Link   string // first link found, relative; "" when none
	Git    string // first nested .git (a checkout inside), relative; "" when none
	Prot   string // first key/token/BIOS file inside (tidyProtected), relative; "" when none
}

// walkInfo measures a tree without following links. allowLink names a link that is expected (re/export).
func walkInfo(ctx context.Context, root string, allowLink string) treeInfo {
	var ti treeInfo
	filepath.WalkDir(root, func(p string, d fs.DirEntry, err error) error {
		if err != nil || ctx.Err() != nil {
			return nil
		}
		fi, err := d.Info()
		if err != nil {
			return nil
		}
		if fi.ModTime().After(ti.Newest) {
			ti.Newest = fi.ModTime()
		}
		rel, _ := filepath.Rel(root, p)
		rel = filepath.ToSlash(rel)
		if rel != "." {
			if ti.Git == "" && d.Name() == ".git" {
				ti.Git = rel
			}
			if ti.Prot == "" && tidyProtected(d.Name()) {
				ti.Prot = rel
			}
		}
		if isLink(fi.Mode()) {
			if ti.Link == "" && rel != allowLink {
				ti.Link = rel
			}
			return nil
		}
		if !fi.IsDir() {
			ti.Size += fi.Size()
		}
		return nil
	})
	return ti
}

func isCheckout(p string) bool {
	_, err := os.Lstat(filepath.Join(p, ".git"))
	return err == nil
}

// untrackedTop names the top-level entries of the main checkout that git lists as untracked and not ignored
// (bugs_pta1/, gate/, a file named =1800): files nobody added. Tracked and git-ignored paths are never in it.
func (t *tidy) untrackedTop(ctx context.Context) map[string]bool {
	m := map[string]bool{}
	o, err := gitIn(ctx, t.Repo, "-c", "core.quotepath=off", "status", "--porcelain", "--untracked-files=normal")
	if err != nil {
		return m
	}
	for _, l := range strings.Split(string(o), "\n") {
		l = strings.TrimRight(l, "\r")
		if !strings.HasPrefix(l, "?? ") {
			continue
		}
		n := strings.Trim(strings.TrimPrefix(l, "?? "), `"`)
		if !strings.Contains(strings.TrimSuffix(n, "/"), "/") {
			m[strings.TrimSuffix(n, "/")] = true
		}
	}
	return m
}

// sweep handles the any/files/dirs/untracked modes: age, then size, never the newest keep_newest. A folder that holds a
// checkout (.git) or a key/token/BIOS file anywhere inside is listed (keep), never moved. In untracked mode only
// names on the table's pattern list act; any other untracked name is only listed.
func (t *tidy) sweep(ctx context.Context, r tidyRule, only map[string]bool) {
	dir := t.folder(r.Folder)
	ents, err := os.ReadDir(dir)
	if err != nil {
		return
	}
	type unit struct {
		name, p string
		size    int64
		mt      time.Time
	}
	var us []unit
	for _, e := range ents {
		if ctx.Err() != nil {
			return
		}
		name, p := e.Name(), filepath.Join(dir, e.Name())
		if only != nil && !only[name] {
			continue
		}
		if name == ".h7tidy.lock" {
			continue
		}
		if strings.Contains(name, ".h7tidy") {
			t.add(tidyAct{r.Kind, "keep", t.rel(p), "LEFTOVER of an interrupted tidy: rename it back by hand (drop the .h7tidy-... suffix) or delete it", 0})
			continue
		}
		if tidyProtected(name) {
			continue
		}
		if only != nil && !matchAny(r.Pattern, name) {
			t.add(tidyAct{r.Kind, "keep", t.rel(p), "untracked, not on the stray list in tidy.tsv: listed only", 0})
			continue
		}
		if !matchAny(r.Pattern, name) || matchAny(r.Skip, name) {
			continue
		}
		fi, err := os.Lstat(p)
		if err != nil || isLink(fi.Mode()) {
			continue
		}
		if (r.Mode == "files" && fi.IsDir()) || (r.Mode == "dirs" && !fi.IsDir()) {
			continue
		}
		if fi.IsDir() {
			if isCheckout(p) || t.holdsCwd(p) {
				continue
			}
			if _, err := os.Lstat(filepath.Join(p, "keep")); err == nil {
				continue
			}
			ti := walkInfo(ctx, p, "")
			if ti.Git != "" || ti.Prot != "" {
				what := "holds a checkout (" + ti.Git + ")"
				if ti.Git == "" {
					what = "holds a key/token/BIOS file (" + ti.Prot + ")"
				}
				t.add(tidyAct{r.Kind, "keep", t.rel(p), what + ": listed, never moved", ti.Size})
				continue
			}
			if ti.Newest.IsZero() {
				ti.Newest = fi.ModTime()
			}
			us = append(us, unit{name, p, ti.Size, ti.Newest})
		} else {
			us = append(us, unit{name, p, fi.Size(), fi.ModTime()})
		}
	}
	slices.SortFunc(us, func(a, b unit) int { return b.mt.Compare(a.mt) })
	take := make([]bool, len(us))
	why := make([]string, len(us))
	var rest int64
	for i, u := range us {
		if i < r.Keep {
			rest += u.size
			continue
		}
		if r.AgeDays > 0 && t.Now.Sub(u.mt) >= time.Duration(r.AgeDays)*24*time.Hour {
			take[i], why[i] = true, fmt.Sprintf("untouched %d days", int(t.Now.Sub(u.mt).Hours()/24))
			continue
		}
		rest += u.size
	}
	if r.MaxMB > 0 {
		for i := len(us) - 1; i >= r.Keep && rest > r.MaxMB<<20; i-- {
			if !take[i] {
				take[i], why[i] = true, fmt.Sprintf("folder over %d MB", r.MaxMB)
				rest -= us[i].size
			}
		}
	}
	for i, u := range us {
		if take[i] {
			t.discard(r.Kind, u.p, why[i], u.size)
		}
	}
}

func (t *tidy) discard(kind, p, why string, size int64) {
	if t.Dry {
		t.add(tidyAct{kind, "trash", t.rel(p), why, size})
		return
	}
	if _, err := trashMove(t.Project, t.Now, p, kind, size); err != nil {
		t.add(tidyAct{kind, "busy", t.rel(p), "not moved (in use?): " + shortErr(err), size})
		return
	}
	t.add(tidyAct{kind, "trash", t.rel(p), why, size})
}

func shortErr(err error) string {
	s := err.Error()
	if len(s) > 120 {
		s = s[:120]
	}
	return s
}

type gitWT struct {
	Path, Branch string
	Locked       bool
}

func (t *tidy) worktreeList(ctx context.Context) map[string]gitWT {
	m := map[string]gitWT{}
	o, err := gitIn(ctx, t.Repo, "worktree", "list", "--porcelain")
	if err != nil {
		return m
	}
	var cur gitWT
	flush := func() {
		if cur.Path != "" {
			m[norm(cur.Path)] = cur
		}
		cur = gitWT{}
	}
	for _, l := range strings.Split(string(o), "\n") {
		l = strings.TrimRight(l, "\r")
		switch {
		case l == "":
			flush()
		case strings.HasPrefix(l, "worktree "):
			cur.Path = strings.TrimPrefix(l, "worktree ")
		case strings.HasPrefix(l, "branch "):
			cur.Branch = strings.TrimPrefix(strings.TrimPrefix(l, "branch "), "refs/heads/")
		case strings.HasPrefix(l, "locked"):
			cur.Locked = true
		}
	}
	flush()
	return m
}

var ticketRe = regexp.MustCompile(`^(?:task/)?(\d+)`)

// probeRename tells whether a process has something open inside dir: Windows refuses to rename a folder then.
func probeRename(dir string) error {
	tmp := dir + ".h7tidy-probe"
	if err := os.Rename(dir, tmp); err != nil {
		return err
	}
	var err error
	for i := 0; i < 20; i++ {
		if err = os.Rename(tmp, dir); err == nil {
			return nil
		}
		<-clk.After(100 * time.Millisecond)
	}
	return fmt.Errorf("PROBE LEFT %s: rename it back to %s by hand (%v)", tmp, dir, err)
}

// worktrees: finished work folders. Order of tests: cheap ones first; the first failing one keeps the folder.
func (t *tidy) worktrees(ctx context.Context, r tidyRule) {
	dir := t.folder(r.Folder)
	ents, err := os.ReadDir(dir)
	if err != nil {
		return
	}
	known := t.worktreeList(ctx)
	var wg sync.WaitGroup
	sem := make(chan struct{}, 4)
	for _, e := range ents {
		p := filepath.Join(dir, e.Name())
		fi, err := os.Lstat(p)
		if err != nil || !fi.IsDir() || isLink(fi.Mode()) {
			continue
		}
		if strings.Contains(e.Name(), ".h7tidy") {
			t.add(tidyAct{r.Kind, "keep", t.rel(p), "LEFTOVER of an interrupted tidy: rename it back by hand (drop the .h7tidy-... suffix); its git link may be broken until then", 0})
			continue
		}
		if !isCheckout(p) {
			t.add(tidyAct{r.Kind, "keep", t.rel(p), "folder without its own .git: listed for the PM, never moved", 0})
			continue
		}
		wg.Add(1)
		sem <- struct{}{}
		go func() {
			defer func() { <-sem; wg.Done() }()
			t.oneWorktree(ctx, r, p, known)
		}()
	}
	wg.Wait()
}

func (t *tidy) oneWorktree(ctx context.Context, r tidyRule, p string, known map[string]gitWT) {
	keep := func(why string, size int64) { t.add(tidyAct{r.Kind, "keep", t.rel(p), why, size}) }
	if ctx.Err() != nil {
		return
	}
	w, ok := known[norm(p)]
	if !ok {
		keep("not a work folder of HaloCeHD", 0)
		return
	}
	if w.Locked {
		keep("locked", 0)
		return
	}
	if t.holdsCwd(p) {
		keep("the running tidy is inside it", 0)
		return
	}
	m := ticketRe.FindStringSubmatch(w.Branch)
	if m == nil {
		m = ticketRe.FindStringSubmatch(filepath.Base(p))
	}
	if m == nil {
		keep("no ticket number in the branch or folder name", 0)
		return
	}
	n, _ := strconv.Atoi(m[1])
	st, terr := t.Ticket(ctx, n)
	tk := fmt.Sprintf("ticket #%d is %s", n, strings.ToLower(st))
	if terr != nil {
		tk = fmt.Sprintf("ticket #%d state unknown", n)
	}
	if _, err := gitIn(ctx, p, "merge-base", "--is-ancestor", "HEAD", "origin/main"); err != nil {
		if ctx.Err() == nil {
			keep("branch not merged into origin/main; "+tk, 0)
		}
		return
	}
	if terr != nil || st != "CLOSED" {
		keep(tk, 0)
		return
	}
	// links first: git status would look through a junction and list its target's files as ignored
	ti := walkInfo(ctx, p, "re/export")
	if ctx.Err() != nil {
		return
	}
	if ti.Link != "" {
		keep("holds a link ("+ti.Link+"): not followed, folder kept", ti.Size)
		return
	}
	so, err := gitIn(ctx, p, "-c", "core.quotepath=off", "status", "--porcelain", "--untracked-files=all", "--ignored")
	if err != nil {
		keep("git status failed", 0)
		return
	}
	changed, odd := 0, []string{}
	for _, l := range strings.Split(string(so), "\n") {
		l = strings.TrimRight(l, "\r")
		switch {
		case l == "":
		case !strings.HasPrefix(l, "!! "):
			changed++
		default:
			ig := strings.TrimSuffix(strings.Trim(strings.TrimPrefix(l, "!! "), `"`), "/")
			ok := matchAny(r.Skip, ig)
			for _, part := range strings.Split(ig, "/") {
				ok = ok || matchAny(r.Skip, part)
			}
			if !ok {
				odd = append(odd, ig)
			}
		}
	}
	if changed > 0 {
		keep(fmt.Sprintf("UNSAVED WORK: %d uncommitted or untracked paths", changed), 0)
		return
	}
	if len(odd) > 0 {
		// git-ignored files are the ones git cannot give back (a build, a capture): kept unless regenerable (the rule's skip list)
		var sz int64
		for i, o := range odd {
			if i < 5 {
				sz += walkInfo(ctx, filepath.Join(p, filepath.FromSlash(o)), "").Size
			}
		}
		show := odd
		if len(show) > 3 {
			show = show[:3]
		}
		keep(fmt.Sprintf("UNSAVED WORK: %d git-ignored paths not on the regenerable list (%s)", len(odd), strings.Join(show, ", ")), sz)
		return
	}
	why := fmt.Sprintf("ticket #%d closed, %s merged, clean", n, branchName(w))
	if t.Dry {
		t.add(tidyAct{r.Kind, "remove", t.rel(p), why, ti.Size})
		return
	}
	if err := probeRename(p); err != nil {
		t.add(tidyAct{r.Kind, "busy", t.rel(p), "a process has it open: " + shortErr(err), ti.Size})
		return
	}
	var buf bytes.Buffer
	if code := wtRemove(ctx, &buf, p, false); code != ExitPass {
		t.add(tidyAct{r.Kind, "busy", t.rel(p), "git refused: " + shortErr(fmt.Errorf("%s", strings.TrimSpace(buf.String()))), ti.Size})
		return
	}
	t.add(tidyAct{r.Kind, "remove", t.rel(p), why, ti.Size})
}

func branchName(w gitWT) string {
	if w.Branch == "" {
		return "(detached HEAD)"
	}
	return "branch " + w.Branch
}

// gatewt: gate work folders older than the age, removed through git.
func (t *tidy) gatewt(ctx context.Context, r tidyRule) {
	dir := t.folder(r.Folder)
	ents, err := os.ReadDir(dir)
	if err != nil {
		return
	}
	known := t.worktreeList(ctx)
	removed := false
	for _, e := range ents {
		p := filepath.Join(dir, e.Name())
		fi, err := os.Lstat(p)
		if err != nil || !fi.IsDir() || isLink(fi.Mode()) || ctx.Err() != nil {
			continue
		}
		if strings.Contains(e.Name(), ".h7tidy") {
			t.add(tidyAct{r.Kind, "keep", t.rel(p), "LEFTOVER of an interrupted tidy: rename it back by hand", 0})
			continue
		}
		ti := walkInfo(ctx, p, "")
		if ti.Newest.IsZero() {
			ti.Newest = fi.ModTime()
		}
		if t.Now.Sub(ti.Newest) < time.Duration(r.AgeDays)*24*time.Hour {
			continue
		}
		if _, ok := known[norm(p)]; !ok {
			t.add(tidyAct{r.Kind, "keep", t.rel(p), "not registered with git: left for the PM", ti.Size})
			continue
		}
		if t.Dry {
			t.add(tidyAct{r.Kind, "remove", t.rel(p), "gate work folder older than a day", ti.Size})
			continue
		}
		if err := probeRename(p); err != nil {
			t.add(tidyAct{r.Kind, "busy", t.rel(p), "a gate may be running in it", ti.Size})
			continue
		}
		if _, err := gitIn(ctx, t.Repo, "worktree", "remove", "--force", p); err != nil {
			t.add(tidyAct{r.Kind, "busy", t.rel(p), "git refused: " + shortErr(err), ti.Size})
			continue
		}
		removed = true
		t.add(tidyAct{r.Kind, "remove", t.rel(p), "gate work folder older than a day", ti.Size})
	}
	if removed {
		gitIn(ctx, t.Repo, "worktree", "prune")
	}
}

// rotate: one file, by size.
func (t *tidy) rotate(r tidyRule) {
	base := filepath.Join(t.folder(r.Folder), r.Pattern)
	if _, err := os.Lstat(base + ".h7tidy-new"); err == nil {
		t.add(tidyAct{r.Kind, "keep", t.rel(base) + ".h7tidy-new", "LEFTOVER of an interrupted rotation: it holds the log; rename it to " + r.Pattern + ".1 by hand", 0})
		return
	}
	fi, err := os.Lstat(base)
	if err != nil || isLink(fi.Mode()) || r.MaxMB <= 0 || fi.Size() <= r.MaxMB<<20 {
		return
	}
	why := fmt.Sprintf("over %d MB", r.MaxMB)
	if t.Dry {
		t.add(tidyAct{r.Kind, "rotate", t.rel(base), why, fi.Size()})
		return
	}
	tmp := base + ".h7tidy-new"
	if err := os.Rename(base, tmp); err != nil {
		t.add(tidyAct{r.Kind, "busy", t.rel(base), "a writer has it open: " + shortErr(err), fi.Size()})
		return
	}
	old := func(i int) string { return fmt.Sprintf("%s.%d", base, i) }
	if _, err := os.Lstat(old(r.Keep)); err == nil {
		if _, err := trashMove(t.Project, t.Now, old(r.Keep), r.Kind, 0); err != nil {
			os.Rename(tmp, base)
			t.add(tidyAct{r.Kind, "busy", t.rel(base), "old copy not moved: " + shortErr(err), fi.Size()})
			return
		}
	}
	for i := r.Keep - 1; i >= 1; i-- {
		if _, err := os.Lstat(old(i)); err == nil {
			os.Rename(old(i), old(i+1))
		}
	}
	if err := os.Rename(tmp, old(1)); err != nil {
		os.Rename(tmp, base)
		t.add(tidyAct{r.Kind, "busy", t.rel(base), shortErr(err), fi.Size()})
		return
	}
	t.add(tidyAct{r.Kind, "rotate", t.rel(base), why, fi.Size()})
}

// expire: the only permanent delete (D-proc-240): DATE folders of the trash past the age.
func (t *tidy) expire(ctx context.Context, r tidyRule) {
	dir := t.folder(r.Folder)
	ents, err := os.ReadDir(dir)
	if err != nil {
		return
	}
	for _, e := range ents {
		d, err := time.ParseInLocation(trashDateFmt, e.Name(), time.Local)
		p := filepath.Join(dir, e.Name())
		if err != nil || !e.IsDir() || ctx.Err() != nil {
			continue
		}
		if fi, err := os.Lstat(p); err != nil || isLink(fi.Mode()) {
			continue
		}
		// age from the newest move recorded in the manifest (D-proc-240: 14 days in the trash, not from midnight of the
		// folder's date); a folder with no manifest line counts from the end of its date
		ref := d.Add(24 * time.Hour)
		if its := readManifest(filepath.Join(p, manifestName)); len(its) > 0 {
			ref = time.Time{}
			for _, it := range its {
				if at := time.Unix(it.At, 0); at.After(ref) {
					ref = at
				}
			}
		}
		if t.Now.Sub(ref) < time.Duration(r.AgeDays)*24*time.Hour {
			continue
		}
		ti := walkInfo(ctx, p, "")
		why := fmt.Sprintf("in the trash %d days", int(t.Now.Sub(ref).Hours()/24))
		if !t.Dry {
			if err := rmTree(p); err != nil {
				t.add(tidyAct{r.Kind, "busy", t.rel(p), "not deleted: " + shortErr(err), ti.Size})
				continue
			}
		}
		t.add(tidyAct{r.Kind, "expire", t.rel(p), why, ti.Size})
	}
}

func (t *tidy) run(ctx context.Context) {
	for _, r := range t.Rules {
		if ctx.Err() != nil {
			return
		}
		switch r.Mode {
		case "any", "files", "dirs":
			t.sweep(ctx, r, nil)
		case "untracked":
			t.sweep(ctx, r, t.untrackedTop(ctx))
		case "worktrees":
			t.worktrees(ctx, r)
		case "gatewt":
			t.gatewt(ctx, r)
		case "rotate":
			t.rotate(r)
		case "expire":
			t.expire(ctx, r)
		}
	}
}
