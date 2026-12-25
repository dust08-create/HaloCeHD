package main

import (
	"bytes"
	"context"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"testing"
	"time"
)

// Real folder trees with real git work folders (#788): each way a work folder can hold unsaved or unfinished work
// keeps it, and a restored item has the same bytes.

func tgit(t *testing.T, dir string, args ...string) string {
	t.Helper()
	full := append([]string{"-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "core.autocrlf=false", "-c", "init.defaultBranch=main"}, args...)
	c := exec.Command("git", full...)
	c.Dir = dir
	o, err := c.CombinedOutput()
	fatalIf(t, err != nil, "git %v in %s: %v\n%s", args, dir, err, o)
	return strings.TrimSpace(string(o))
}

func tfile(t *testing.T, p, content string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(p, []byte(content), 0o644); err != nil {
		t.Fatal(err)
	}
}

// tage sets the time of p, and of everything inside it (not through links), to days ago.
func tage(t *testing.T, p string, days int) {
	t.Helper()
	old := time.Now().Add(-time.Duration(days) * 24 * time.Hour)
	var all []string
	filepath.WalkDir(p, func(q string, d os.DirEntry, err error) error {
		if err == nil {
			all = append(all, q)
		}
		return nil
	})
	for i := len(all) - 1; i >= 0; i-- { // children first: touching a child must not move the parent's time
		if fi, err := os.Lstat(all[i]); err == nil && !isLink(fi.Mode()) {
			if err := os.Chtimes(all[i], old, old); err != nil {
				t.Fatal(err)
			}
		}
	}
}

// tlink makes a directory link (a junction on Windows, no privilege needed) from link to target.
func tlink(t *testing.T, link, target string) {
	t.Helper()
	if runtime.GOOS == "windows" {
		if o, err := exec.Command("cmd", "/c", "mklink", "/J", link, target).CombinedOutput(); err != nil {
			t.Fatalf("mklink: %v %s", err, o)
		}
		return
	}
	if err := os.Symlink(target, link); err != nil {
		t.Fatal(err)
	}
}

type tproj struct {
	root, repo string
	tk         map[int]string
}

// Cached template project (bare origin + main checkout with one commit pushed/fetched) copied into each test's TempDir.
var tidyTmpl struct {
	mu   sync.Mutex
	dir  string
	refs int
}

// newProj: a project folder with the main checkout HaloCeHD (origin = a bare repo, main pushed) and an empty wt/.
func newProj(t *testing.T) *tproj {
	t.Helper()
	tidyTmpl.mu.Lock()
	if tidyTmpl.dir == "" {
		d, err := os.MkdirTemp("", "h7-tidy-tmpl-")
		if err != nil {
			tidyTmpl.mu.Unlock()
			t.Fatal(err)
		}
		buildProjTemplate(t, d)
		tidyTmpl.dir = d
	}
	tidyTmpl.refs++
	src := tidyTmpl.dir
	tidyTmpl.mu.Unlock()
	t.Cleanup(func() {
		tidyTmpl.mu.Lock()
		defer tidyTmpl.mu.Unlock()
		if tidyTmpl.refs--; tidyTmpl.refs == 0 {
			os.RemoveAll(tidyTmpl.dir)
			tidyTmpl.dir = ""
		}
	})
	base := t.TempDir()
	copyTree(t, src, base)
	p := &tproj{root: filepath.Join(base, "proj"), tk: map[int]string{}}
	p.repo = filepath.Join(p.root, "HaloCeHD")
	cfgPath := filepath.Join(p.repo, ".git", "config")
	cfg, err := os.ReadFile(cfgPath)
	fatalIf(t, err != nil, "read git config: %v", err)
	cfg = bytes.ReplaceAll(cfg, []byte(filepath.ToSlash(src)), []byte(filepath.ToSlash(base)))
	fatalIf(t, os.WriteFile(cfgPath, cfg, 0o644) != nil, "write git config")
	return p
}

func buildProjTemplate(t *testing.T, base string) {
	t.Helper()
	root := filepath.Join(base, "proj")
	repo := filepath.Join(root, "HaloCeHD")
	bare := filepath.Join(base, "origin.git")
	for _, d := range []string{repo, bare, filepath.Join(root, "wt"), filepath.Join(root, "agent"), filepath.Join(root, "archive")} {
		if err := os.MkdirAll(d, 0o755); err != nil {
			t.Fatal(err)
		}
	}
	tfile(t, filepath.Join(root, "CLAUDE.md"), "card")
	tgit(t, bare, "init", "--bare", "-q")
	tgit(t, repo, "init", "-q")
	tfile(t, filepath.Join(repo, "a.txt"), "one\n")
	tgit(t, repo, "add", "-A")
	tgit(t, repo, "commit", "-qm", "first")
	tgit(t, repo, "remote", "add", "origin", filepath.ToSlash(bare))
	tgit(t, repo, "push", "-q", "origin", "main")
	tgit(t, repo, "fetch", "-q")
}

func (p *tproj) worktree(t *testing.T, n int, state string) string {
	t.Helper()
	dir := filepath.Join(p.root, "wt", fmt.Sprint(n))
	tgit(t, p.repo, "worktree", "add", "-q", "-b", fmt.Sprintf("task/%d-x", n), dir, "main")
	p.tk[n] = state
	return dir
}

func (p *tproj) tidy(dry bool, table string) *tidy {
	rules, err := parseTidyRules([]byte(table))
	if err != nil {
		panic(err)
	}
	return &tidy{Project: p.root, Repo: p.repo, GateDir: filepath.Join(p.root, "gatecache"), Now: time.Now(), Dry: dry, Rules: rules,
		Ticket: func(_ context.Context, n int) (string, error) {
			if s, ok := p.tk[n]; ok {
				return s, nil
			}
			return "", fmt.Errorf("no such ticket")
		}}
}

func (t *tidy) verdict(kind, path string) string {
	for _, a := range t.Acts {
		if a.Kind == kind && a.Path == path {
			return a.Verb + ": " + a.Why
		}
	}
	return ""
}

const tTable = "kind\tfolder\tmode\tpattern\tskip\tmax_mb\tmax_age_days\tkeep_newest\tnote\n" +
	"root\troot:\tany\t*\tCLAUDE.md|HaloCeHD|agent|archive|wt|XboxBios.bin|gatecache\t-\t1\t0\tn\n" +
	"wtloose\twt:\tany\t*\t-\t-\t1\t0\tn\n" +
	"worktrees\twt:\tworktrees\t*\t-\t-\t-\t0\tn\n" +
	"gate\tgate:\tgatewt\t*\t-\t-\t1\t0\tn\n" +
	"agentdirs\tagent:\tdirs\t*\tkeep\t-\t14\t0\tn\n" +
	"hwlog\tagent:\trotate\thw_log.jsonl\t-\t1\t-\t2\tn\n" +
	"trash\ttrash:\texpire\t*\t-\t-\t14\t0\tn\n"

func TestTidyWorkFolders(t *testing.T) {
	t.Parallel()
	t.Run("remove and dry run", func(t *testing.T) {
		t.Parallel()
		p := newProj(t)
		merged := p.worktree(t, 101, "CLOSED")
		d := p.tidy(true, tTable)
		d.run(context.Background())
		if v := d.verdict("worktrees", "wt/101"); !strings.HasPrefix(v, "remove") {
			t.Fatalf("dry run on the clean merged folder: %q", v)
		}
		if _, err := os.Stat(merged); err != nil {
			t.Fatal("a dry run removed a folder")
		}
		r := p.tidy(false, tTable)
		r.run(context.Background())
		if v := r.verdict("worktrees", "wt/101"); !strings.HasPrefix(v, "remove") {
			t.Errorf("clean merged closed: %q", v)
		}
		if _, err := os.Stat(merged); err == nil {
			t.Error("the finished work folder is still there")
		}
		errIf(t, tgit(t, p.repo, "branch", "--list", "task/101-x") == "", "the branch must stay")
	})
	t.Run("keep dirty and unmerged", func(t *testing.T) {
		t.Parallel()
		p := newProj(t)
		uncommitted := p.worktree(t, 102, "CLOSED")
		untracked := p.worktree(t, 103, "CLOSED")
		unmerged := p.worktree(t, 104, "CLOSED")
		tfile(t, filepath.Join(uncommitted, "a.txt"), "changed\n")
		tfile(t, filepath.Join(untracked, "new.txt"), "new\n")
		tfile(t, filepath.Join(unmerged, "b.txt"), "b\n")
		tgit(t, unmerged, "add", "-A")
		tgit(t, unmerged, "commit", "-qm", "work")
		r := p.tidy(false, tTable)
		r.run(context.Background())
		for path, w := range map[string]string{"wt/102": "keep: UNSAVED", "wt/103": "keep: UNSAVED", "wt/104": "keep: branch not merged"} {
			if v := r.verdict("worktrees", path); !strings.HasPrefix(v, w) {
				t.Errorf("%s: got %q, want prefix %q", path, v, w)
			}
		}
		for _, d := range []string{uncommitted, untracked, unmerged} {
			if _, err := os.Stat(d); err != nil {
				t.Errorf("%s was removed", filepath.Base(d))
			}
		}
		if b, _ := os.ReadFile(filepath.Join(untracked, "new.txt")); string(b) != "new\n" {
			t.Error("untracked file lost")
		}
	})
	t.Run("keep open linked and inuse", func(t *testing.T) {
		t.Parallel()
		p := newProj(t)
		open := p.worktree(t, 105, "OPEN")
		linked := p.worktree(t, 106, "CLOSED")
		inuse := p.worktree(t, 107, "CLOSED")
		outside := filepath.Join(t.TempDir(), "outside")
		tfile(t, filepath.Join(outside, "precious.txt"), "precious")
		tlink(t, filepath.Join(linked, "out"), outside)
		tfile(t, filepath.Join(p.repo, ".git", "info", "exclude"), "out\n")
		if runtime.GOOS == "windows" {
			held, err := os.Open(filepath.Join(inuse, "a.txt"))
			if err != nil {
				t.Fatal(err)
			}
			defer held.Close()
		}
		r := p.tidy(false, tTable)
		r.run(context.Background())
		want := map[string]string{"wt/105": "keep: ticket #105 is open", "wt/106": "keep: holds a link"}
		if runtime.GOOS == "windows" {
			want["wt/107"] = "busy"
		}
		for path, w := range want {
			if v := r.verdict("worktrees", path); !strings.HasPrefix(v, w) {
				t.Errorf("%s: got %q, want prefix %q", path, v, w)
			}
		}
		for _, d := range []string{open, linked, inuse} {
			if _, err := os.Stat(d); err != nil {
				t.Errorf("%s was removed", filepath.Base(d))
			}
		}
		if b, err := os.ReadFile(filepath.Join(outside, "precious.txt")); err != nil || string(b) != "precious" {
			t.Error("the link target was touched")
		}
	})
}

func TestTidyTrashRestoreAndNeverTouched(t *testing.T) {
	t.Parallel()
	p := newProj(t)
	data := "line1\r\nline2\x00\xff bytes\n"
	tfile(t, filepath.Join(p.root, "stray.log"), data)
	tfile(t, filepath.Join(p.root, "fresh.log"), "new")
	tfile(t, filepath.Join(p.root, "my_keys.txt"), "k")
	tfile(t, filepath.Join(p.root, "XboxBios.bin"), "bios")
	tfile(t, filepath.Join(p.root, "scratchdir", "x.txt"), "x")
	tfile(t, filepath.Join(p.root, "agent", "keep", "evidence.png"), "png")
	tfile(t, filepath.Join(p.root, "agent", "old_ticket", "f.txt"), "f")
	tfile(t, filepath.Join(p.root, "archive", "other", "z.bin"), "z")
	tfile(t, filepath.Join(p.root, "wt", "loose.log"), "log")
	outside := filepath.Join(t.TempDir(), "outside")
	tfile(t, filepath.Join(outside, "precious.txt"), "precious")
	tlink(t, filepath.Join(p.root, "lnk"), outside)
	for _, f := range []string{"stray.log", "my_keys.txt", "XboxBios.bin", "scratchdir", "lnk", "agent/old_ticket/f.txt", "agent/old_ticket", "agent/keep/evidence.png", "agent/keep", "archive/other/z.bin", "wt/loose.log"} {
		tage(t, filepath.Join(p.root, filepath.FromSlash(f)), 5)
	}
	tage(t, filepath.Join(p.root, "agent", "old_ticket"), 20)
	tage(t, filepath.Join(p.root, "agent", "keep"), 20)
	r := p.tidy(false, tTable)
	r.run(context.Background())
	for _, gone := range []string{"stray.log", "scratchdir", "wt/loose.log", "agent/old_ticket"} {
		if _, err := os.Lstat(filepath.Join(p.root, filepath.FromSlash(gone))); err == nil {
			t.Errorf("%s should be in the trash", gone)
		}
	}
	for _, stay := range []string{"fresh.log", "my_keys.txt", "XboxBios.bin", "lnk", "agent/keep/evidence.png", "archive/other/z.bin", "CLAUDE.md"} {
		if _, err := os.Lstat(filepath.Join(p.root, filepath.FromSlash(stay))); err != nil {
			t.Errorf("%s must stay: %v", stay, err)
		}
	}
	if b, err := os.ReadFile(filepath.Join(outside, "precious.txt")); err != nil || string(b) != "precious" {
		t.Error("the link target was touched")
	}
	day := time.Now().Format(trashDateFmt)
	if b, err := os.ReadFile(filepath.Join(p.root, "archive", "trash", day, "stray.log")); err != nil || string(b) != data {
		t.Fatalf("trashed bytes differ: %v", err)
	}
	// restore: same bytes at the same place, and nothing is overwritten
	var out bytes.Buffer
	if code := realMain([]string{"tidy", "--restore", day + "/stray.log", "--project", p.root}, &out, &out); code != ExitPass {
		t.Fatalf("restore: %d %s", code, out.String())
	}
	if b, err := os.ReadFile(filepath.Join(p.root, "stray.log")); err != nil || string(b) != data {
		t.Fatal("restored bytes differ")
	}
	if code := realMain([]string{"tidy", "--restore", day + "/stray.log", "--project", p.root}, &out, &out); code != ExitRefused {
		t.Errorf("a second restore must refuse, got %d", code)
	}
	tfile(t, filepath.Join(p.root, "stray2.log"), "again")
	tage(t, filepath.Join(p.root, "stray2.log"), 5)
	p.tidy(false, tTable).run(context.Background())
	tfile(t, filepath.Join(p.root, "stray2.log"), "other")
	if code := realMain([]string{"tidy", "--restore", "stray2.log", "--project", p.root}, &out, &out); code != ExitRefused {
		t.Errorf("restore over an existing file must refuse, got %d", code)
	}
	if b, _ := os.ReadFile(filepath.Join(p.root, "stray2.log")); string(b) != "other" {
		t.Error("restore overwrote a file")
	}
}

func TestTidyTrashExpiryRotationAndDryRun(t *testing.T) {
	t.Parallel()
	p := newProj(t)
	oldDay := time.Now().AddDate(0, 0, -15).Format(trashDateFmt)
	newDay := time.Now().AddDate(0, 0, -3).Format(trashDateFmt)
	tfile(t, filepath.Join(p.root, "archive", "trash", oldDay, "x.bin"), "x")
	tfile(t, filepath.Join(p.root, "archive", "trash", newDay, "y.bin"), "y")
	tfile(t, filepath.Join(p.root, "archive", "notadate", "z.bin"), "z")
	tfile(t, filepath.Join(p.root, "agent", "hw_log.jsonl"), strings.Repeat("0123456789abcdef", 1<<17)) // 2 MiB
	tfile(t, filepath.Join(p.root, "agent", "hw_log.jsonl.1"), "older")
	snap := func() string {
		var b strings.Builder
		filepath.WalkDir(p.root, func(q string, d os.DirEntry, err error) error {
			if strings.Contains(q, string(filepath.Separator)+".git") || strings.Contains(q, "origin.git") {
				return nil
			}
			fi, _ := d.Info()
			fmt.Fprintf(&b, "%s %d\n", q, fi.Size())
			return nil
		})
		return b.String()
	}
	before := snap()
	d := p.tidy(true, tTable)
	d.run(context.Background())
	fatalIf(t, snap() != before, "a dry run changed the tree")
	if v := d.verdict("trash", "archive/trash/"+oldDay); !strings.HasPrefix(v, "expire") {
		t.Errorf("dry run expiry: %q", v)
	}
	if v := d.verdict("hwlog", "agent/hw_log.jsonl"); !strings.HasPrefix(v, "rotate") {
		t.Errorf("dry run rotate: %q", v)
	}
	p.tidy(false, tTable).run(context.Background())
	if _, err := os.Stat(filepath.Join(p.root, "archive", "trash", oldDay)); err == nil {
		t.Error("15-day-old trash must be deleted")
	}
	for _, stay := range []string{"archive/trash/" + newDay + "/y.bin", "archive/notadate/z.bin"} {
		if _, err := os.Stat(filepath.Join(p.root, filepath.FromSlash(stay))); err != nil {
			t.Errorf("%s must stay", stay)
		}
	}
	if fi, err := os.Stat(filepath.Join(p.root, "agent", "hw_log.jsonl.1")); err != nil || fi.Size() != 2<<20 {
		t.Errorf("the big log must have become .1: %v", err)
	}
	if b, _ := os.ReadFile(filepath.Join(p.root, "agent", "hw_log.jsonl.2")); string(b) != "older" {
		t.Error(".1 must have become .2")
	}
	if _, err := os.Stat(filepath.Join(p.root, "agent", "hw_log.jsonl")); err == nil {
		t.Error("the writer's file is created by the writer, not by tidy")
	}
}

func TestTidyGateLeftovers(t *testing.T) {
	t.Parallel()
	p := newProj(t)
	g := p.tidy(false, tTable).GateDir
	old := filepath.Join(g, "old-1")
	fresh := filepath.Join(g, "fresh-2")
	tgit(t, p.repo, "worktree", "add", "-q", "--detach", old, "main")
	tgit(t, p.repo, "worktree", "add", "-q", "--detach", fresh, "main")
	filepath.WalkDir(old, func(q string, d os.DirEntry, err error) error {
		if err == nil {
			tage(t, q, 3)
		}
		return nil
	})
	r := p.tidy(false, tTable)
	r.run(context.Background())
	if _, err := os.Stat(old); err == nil {
		t.Error("the old gate folder must be removed")
	}
	if _, err := os.Stat(fresh); err != nil {
		t.Error("the fresh gate folder must stay")
	}
	errIf(t, strings.Contains(tgit(t, p.repo, "worktree", "list"), "old-1"), "git still lists the removed gate folder")
}

func TestTidyTableParsesAndNeverList(t *testing.T) {
	t.Parallel()
	rules, err := parseTidyRules(tidyTable)
	fatalIf(t, err != nil || len(rules) < 8, "embedded table: %v %d", err, len(rules))
	for _, n := range []string{"AGENTS.md", "PM.md", "XboxBios.bin", "my_keys.txt", "api_token.txt", "HaloCeHD", "Halo 720p", "toolchain", "sdk docs", ".agents", ".claude", "archive", "oxos", "ghidra", "bridge_token.txt"} {
		errIf(t, !tidyProtected(n), "%s must be protected", n)
	}
	errIf(t, tidyProtected("run.log"), "run.log is not protected")
}

func TestTidyUntrackedInTheCheckout(t *testing.T) {
	t.Parallel()
	p := newProj(t)
	tfile(t, filepath.Join(p.repo, ".gitignore"), "ignored/\n")
	tgit(t, p.repo, "add", "-A")
	tgit(t, p.repo, "commit", "-qm", "ignore")
	tfile(t, filepath.Join(p.repo, "=1800"), "stray")
	tfile(t, filepath.Join(p.repo, "evidence", "a.bin"), "e")
	tfile(t, filepath.Join(p.repo, "ignored", "b.bin"), "i")
	tfile(t, filepath.Join(p.repo, "fresh.txt"), "f")
	for _, f := range []string{"=1800", "evidence", "ignored", "a.txt"} {
		tage(t, filepath.Join(p.repo, f), 5)
	}
	table := "kind\tfolder\tmode\tpattern\tskip\tmax_mb\tmax_age_days\tkeep_newest\tnote\nrepostray\trepo:\tuntracked\t*\t-\t-\t1\t0\tn\n"
	p.tidy(false, table).run(context.Background())
	for _, gone := range []string{"=1800", "evidence"} {
		if _, err := os.Lstat(filepath.Join(p.repo, gone)); err == nil {
			t.Errorf("%s should be trashed", gone)
		}
	}
	for _, stay := range []string{"ignored/b.bin", "a.txt", "fresh.txt", ".gitignore"} {
		if _, err := os.Lstat(filepath.Join(p.repo, stay)); err != nil {
			t.Errorf("%s must stay", stay)
		}
	}
}

// Review fixes (#788): ignored files, manifest age, lock, stray list, nested checkouts and keys, leftovers.

const tTable2 = "kind\tfolder\tmode\tpattern\tskip\tmax_mb\tmax_age_days\tkeep_newest\tnote\n" +
	"root\troot:\tany\t*\tCLAUDE.*|HaloCeHD|agent|archive|wt|gatecache\t-\t1\t0\tn\n" +
	"wtloose\twt:\tfiles\t*\t-\t-\t1\t0\tn\n" +
	"worktrees\twt:\tworktrees\t*\t__pycache__|gotmp\t-\t-\t0\tn\n" +
	"trash\ttrash:\texpire\t*\t-\t-\t14\t0\tn\n"

func TestTidyIgnoredFilesKeepTheFolder(t *testing.T) {
	t.Parallel()
	p := newProj(t)
	tfile(t, filepath.Join(p.repo, ".gitignore"), "builds/\ngotmp/\n")
	tgit(t, p.repo, "add", "-A")
	tgit(t, p.repo, "commit", "-qm", "ignore")
	tgit(t, p.repo, "push", "-q", "origin", "main")
	tgit(t, p.repo, "fetch", "-q")
	onlyBuild := p.worktree(t, 201, "CLOSED")
	regen := p.worktree(t, 202, "CLOSED")
	tfile(t, filepath.Join(onlyBuild, "builds", "only_copy.xbe"), "the only copy")
	tfile(t, filepath.Join(regen, "gotmp", "junk.o"), "junk")
	r := p.tidy(false, tTable2)
	r.run(context.Background())
	if v := r.verdict("worktrees", "wt/201"); !strings.HasPrefix(v, "keep: UNSAVED WORK: 1 git-ignored") {
		t.Errorf("a folder with an ignored build must be kept: %q", v)
	}
	if b, err := os.ReadFile(filepath.Join(onlyBuild, "builds", "only_copy.xbe")); err != nil || string(b) != "the only copy" {
		t.Error("the ignored file is gone")
	}
	if v := r.verdict("worktrees", "wt/202"); !strings.HasPrefix(v, "remove") {
		t.Errorf("a folder with only regenerable ignored paths is removed: %q", v)
	}
}

func TestTidyTrashAgeFromTheManifest(t *testing.T) {
	t.Parallel()
	p := newProj(t)
	day := func(daysAgo int) string { return time.Now().AddDate(0, 0, -daysAgo).Format(trashDateFmt) }
	mk := func(name string, at time.Time) {
		d := filepath.Join(p.root, "archive", "trash", name)
		tfile(t, filepath.Join(d, "x.bin"), "x")
		if err := writeManifest(filepath.Join(d, manifestName), []trashItem{{Name: "x.bin", Orig: "x.bin", At: at.Unix(), Rule: "t"}}); err != nil {
			t.Fatal(err)
		}
	}
	// dated 14 days ago, but moved 13 days 23 hours ago: not yet 14 days in the trash
	mk(day(14), time.Now().Add(-14*24*time.Hour+time.Hour))
	// dated 20 days ago, one item moved just now (a later run reused the folder name): kept
	mk(day(20), time.Now().Add(-time.Hour))
	// dated 16 days ago, moved 15 days ago: expires
	mk(day(16), time.Now().Add(-15*24*time.Hour))
	p.tidy(false, tTable2).run(context.Background())
	for d, want := range map[string]bool{day(14): true, day(20): true, day(16): false} {
		_, err := os.Stat(filepath.Join(p.root, "archive", "trash", d))
		if (err == nil) != want {
			t.Errorf("trash %s: present=%v want %v", d, err == nil, want)
		}
	}
}

func TestTidyLockAndAtomicManifest(t *testing.T) {
	t.Parallel()
	p := newProj(t)
	rel1, ok := lockTidy(p.root, time.Now(), time.Minute)
	fatalIf(t, !ok, "first lock")
	if _, ok := lockTidy(p.root, time.Now(), time.Minute); ok {
		t.Fatal("a second tidy must not start")
	}
	var out bytes.Buffer
	if code := realMain([]string{"tidy", "--project", p.root, "--no-gc", "--no-nice"}, &out, &out); code != ExitPass || !strings.Contains(out.String(), "another tidy is running") {
		t.Errorf("a locked run: %d %q", code, out.String())
	}
	if _, ok := lockTidy(p.root, time.Now().Add(2*time.Minute), time.Minute); !ok {
		t.Error("a lock older than the stale time is taken over")
	}
	rel1()
	tfile(t, filepath.Join(p.root, "s.log"), "s")
	src := filepath.Join(p.root, "s.log")
	if _, err := trashMove(p.root, time.Now(), src, "t", 1); err != nil {
		t.Fatal(err)
	}
	day := filepath.Join(p.root, "archive", "trash", time.Now().Format(trashDateFmt))
	ents, _ := os.ReadDir(day)
	for _, e := range ents {
		if strings.Contains(e.Name(), ".h7tidy") {
			t.Errorf("manifest temp file left: %s", e.Name())
		}
	}
	if n := len(readManifest(filepath.Join(day, manifestName))); n != 1 {
		t.Errorf("manifest lines: %d", n)
	}
}

func TestTidyStrayListOnly(t *testing.T) {
	t.Parallel()
	p := newProj(t)
	tfile(t, filepath.Join(p.repo, "=1800"), "stray")
	tfile(t, filepath.Join(p.repo, "newdocs", "a.md"), "uncommitted work")
	for _, f := range []string{"=1800", "newdocs"} {
		tage(t, filepath.Join(p.repo, f), 5)
	}
	table := "kind\tfolder\tmode\tpattern\tskip\tmax_mb\tmax_age_days\tkeep_newest\tnote\nrepostray\trepo:\tuntracked\tbugs_pta1|=1800\t-\t-\t1\t0\tn\n"
	r := p.tidy(false, table)
	r.run(context.Background())
	if _, err := os.Lstat(filepath.Join(p.repo, "=1800")); err == nil {
		t.Error("a listed stray name is trashed")
	}
	if _, err := os.Stat(filepath.Join(p.repo, "newdocs", "a.md")); err != nil {
		t.Error("an untracked name that is not on the list must stay")
	}
	if v := r.verdict("repostray", "HaloCeHD/newdocs"); !strings.HasPrefix(v, "keep: untracked, not on the stray list") {
		t.Errorf("it must be listed: %q", v)
	}
}

func TestTidyFoldersWithCheckoutsOrKeysAreOnlyListed(t *testing.T) {
	t.Parallel()
	p := newProj(t)
	tgit(t, p.repo, "worktree", "add", "-q", "--detach", filepath.Join(p.root, "wt", "group", "t1"), "main")
	tfile(t, filepath.Join(p.root, "wt", "plain", "a.txt"), "a")
	tfile(t, filepath.Join(p.root, "plainfolder", "my_token.txt"), "tok")
	tfile(t, filepath.Join(p.root, "wt", "x.h7tidy-probe", "f"), "f")
	for _, f := range []string{"wt/group", "wt/plain", "plainfolder", "wt/x.h7tidy-probe"} {
		tage(t, filepath.Join(p.root, filepath.FromSlash(f)), 5)
	}
	r := p.tidy(false, tTable2)
	r.run(context.Background())
	for _, stay := range []string{"wt/group/t1", "wt/plain/a.txt", "plainfolder/my_token.txt", "wt/x.h7tidy-probe/f"} {
		if _, err := os.Stat(filepath.Join(p.root, filepath.FromSlash(stay))); err != nil {
			t.Errorf("%s must stay: %v", stay, err)
		}
	}
	if v := r.verdict("worktrees", "wt/plain"); !strings.HasPrefix(v, "keep: folder without its own .git") {
		t.Errorf("wt/plain: %q", v)
	}
	if v := r.verdict("worktrees", "wt/x.h7tidy-probe"); !strings.Contains(v, "LEFTOVER") {
		t.Errorf("a leftover probe must be reported: %q", v)
	}
	if v := r.verdict("root", "plainfolder"); !strings.Contains(v, "key/token") {
		t.Errorf("holdskeys: %q", v)
	}
}

func TestFindProject(t *testing.T) {
	t.Parallel()
	root := filepath.Join(t.TempDir(), "proj")
	repo := filepath.Join(root, "HaloCeHD")
	sub := filepath.Join(root, "wt", "931")
	os.MkdirAll(repo, 0o755)
	os.MkdirAll(sub, 0o755)
	// without toolchain, root itself must not match (walking up may still find a real parent project when GOTMPDIR is inside one)
	tfile(t, filepath.Join(repo, "AGENTS.md"), "agents\n")
	errIf(t, findProject(sub) == root, "without toolchain must not match root: %q", findProject(sub))
	// with sibling toolchain + HaloCeHD/AGENTS.md (no CLAUDE.md), matches from nested worktree
	os.MkdirAll(filepath.Join(root, "toolchain"), 0o755)
	errIf(t, findProject(sub) != root, "got %q, want %q", findProject(sub), root)
	// with HaloCeHD/.git instead of AGENTS.md, still matches
	os.Remove(filepath.Join(repo, "AGENTS.md"))
	os.MkdirAll(filepath.Join(repo, ".git"), 0o755)
	errIf(t, findProject(repo) != root, "got %q, want %q", findProject(repo), root)
}
