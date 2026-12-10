package main

import (
	"context"
	"fmt"
	"os"
	"path"
	"path/filepath"
	"sort"
	"strings"
	"sync"
	"unicode"
	"unicode/utf8"
)

// Shared helpers of the static checks (stack, meter, asm, relint, refcheck, owners; #742 S5). No check lives
// here. A check sees the repository as a fileTree: the tracked files of committed HEAD in gate mode, the tracked
// plus untracked-not-ignored files of the working tree in check mode, so it judges what git would carry.

// fileTree is the file list of the repository plus a cached reader.
type fileTree struct {
	paths []string // sorted, slash form
	set   map[string]bool
	dirs  map[string]bool
	read  func(ctx context.Context, rels []string) ([][]byte, error)

	mu    sync.Mutex
	cache map[string]string
}

// newMemTree builds a tree from file contents (tests, and the parts of a check that judge text only).
func newMemTree(files map[string]string) *fileTree {
	paths := make([]string, 0, len(files))
	for p := range files {
		paths = append(paths, p)
	}
	t := newTree(paths, func(_ context.Context, rels []string) ([][]byte, error) {
		out := make([][]byte, len(rels))
		for i, r := range rels {
			s, ok := files[r]
			if !ok {
				return nil, fmt.Errorf("read %s: no such file", r)
			}
			out[i] = []byte(s)
		}
		return out, nil
	})
	return t
}

func newTree(paths []string, read func(context.Context, []string) ([][]byte, error)) *fileTree {
	sort.Strings(paths)
	t := &fileTree{paths: paths, set: map[string]bool{}, dirs: map[string]bool{}, read: read, cache: map[string]string{}}
	for _, p := range paths {
		t.set[p] = true
		for d := path.Dir(p); d != "." && d != "/" && !t.dirs[d]; d = path.Dir(d) {
			t.dirs[d] = true
		}
	}
	return t
}

// Exists says whether a path is a file or a directory of the tree.
func (t *fileTree) Exists(p string) bool { return t.set[p] || t.dirs[p] }

// Prefetch reads the files in one call (one `git cat-file --batch` in gate mode).
func (t *fileTree) Prefetch(ctx context.Context, rels []string) error {
	t.mu.Lock()
	var need []string
	for _, r := range rels {
		if _, ok := t.cache[r]; !ok {
			need = append(need, r)
		}
	}
	t.mu.Unlock()
	if len(need) == 0 {
		return nil
	}
	bodies, err := t.read(ctx, need)
	if err != nil {
		return err
	}
	t.mu.Lock()
	for i, r := range need {
		t.cache[r] = normNL(string(bodies[i]))
	}
	t.mu.Unlock()
	return nil
}

// Text returns a file with newlines normalised (Python's text mode: \r\n and a lone \r become \n).
func (t *fileTree) Text(ctx context.Context, rel string) (string, error) {
	if err := t.Prefetch(ctx, []string{rel}); err != nil {
		return "", err
	}
	t.mu.Lock()
	defer t.mu.Unlock()
	return t.cache[rel], nil
}

// Under lists the files below dir (a path without a trailing slash) whose name has one of the suffixes, skipping
// any directory named gen (the generated tree), in sorted order.
func (t *fileTree) Under(dir string, suffixes ...string) []string {
	var out []string
	for _, p := range t.paths {
		if !strings.HasPrefix(p, dir+"/") || hasComponent(p, "gen") {
			continue
		}
		for _, s := range suffixes {
			if strings.HasSuffix(p, s) {
				out = append(out, p)
				break
			}
		}
	}
	return out
}

func hasComponent(p, c string) bool {
	for _, s := range strings.Split(p, "/") {
		if s == c {
			return true
		}
	}
	return false
}

func normNL(s string) string {
	if !strings.Contains(s, "\r") {
		return s
	}
	return strings.ReplaceAll(strings.ReplaceAll(s, "\r\n", "\n"), "\r", "\n")
}

var treeCache sync.Map // *Env -> *treeOnce

type treeOnce struct {
	once sync.Once
	t    *fileTree
	err  error
}

// treeOf lists the repository once per run; the static checks run in parallel and share it.
func treeOf(ctx context.Context, e *Env) (*fileTree, error) {
	v, _ := treeCache.LoadOrStore(e, &treeOnce{})
	o := v.(*treeOnce)
	o.once.Do(func() {
		var paths []string
		if e.Mode == ModeGate {
			b, err := e.Git(ctx, "ls-tree", "-r", "-z", "--name-only", "HEAD")
			if err != nil {
				o.err = err
				return
			}
			paths = splitNul(b)
		} else {
			b, err := e.Git(ctx, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
			if err != nil {
				o.err = err
				return
			}
			for _, p := range splitNul(b) {
				if _, err := os.Lstat(filepath.Join(e.Root, filepath.FromSlash(p))); err == nil {
					paths = append(paths, p)
				}
			}
			paths = dedupe(paths)
		}
		o.t = newTree(paths, func(c context.Context, rels []string) ([][]byte, error) { return e.ReadMany(c, rels) })
	})
	return o.t, o.err
}

func splitNul(b []byte) []string {
	var out []string
	for _, p := range strings.Split(strings.TrimRight(string(b), "\x00"), "\x00") {
		if p != "" {
			out = append(out, p)
		}
	}
	return out
}

func dedupe(in []string) []string {
	seen := map[string]bool{}
	var out []string
	for _, p := range in {
		if !seen[p] {
			seen[p] = true
			out = append(out, p)
		}
	}
	return out
}

// mergeBaseText is a file at the merge base: ok is false when the commit does not have it.
func mergeBaseText(ctx context.Context, e *Env, rel string) (text string, ok bool, err error) {
	ls, err := e.Git(ctx, "ls-tree", "--name-only", e.MergeBase, "--", rel)
	if err != nil {
		return "", false, err
	}
	if len(strings.TrimSpace(string(ls))) == 0 {
		return "", false, nil
	}
	b, err := e.Git(ctx, "show", e.MergeBase+":"+rel)
	if err != nil {
		return "", false, err
	}
	return normNL(string(b)), true, nil
}

// pySpace is Python's str.isspace.
func pySpace(r rune) bool { return unicode.IsSpace(r) || (r >= 0x1c && r <= 0x1f) }

// pyStrip is Python's str.strip().
func pyStrip(s string) string { return strings.TrimFunc(s, pySpace) }

// pyWord is the \w of Python str patterns.
func pyWord(r rune) bool { return r == '_' || unicode.IsLetter(r) || unicode.IsDigit(r) }

func isASCIIWord(c byte) bool {
	return c == '_' || (c >= '0' && c <= '9') || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z')
}

// pySplitLines is Python's str.splitlines().
func pySplitLines(s string) []string {
	var out []string
	start := 0
	for i := 0; i < len(s); {
		r, w := utf8.DecodeRuneInString(s[i:])
		switch r {
		case '\n', '\r', '\v', '\f', 0x1c, 0x1d, 0x1e, 0x85, 0x2028, 0x2029:
			end := i + w
			if r == '\r' && end < len(s) && s[end] == '\n' {
				end++
			}
			out = append(out, s[start:i])
			start = end
			i = end
		default:
			i += w
		}
	}
	if start < len(s) {
		out = append(out, s[start:])
	}
	return out
}

// lineOf is the 1-based line of byte offset off in text.
func lineOf(text string, off int) int {
	if off > len(text) {
		off = len(text)
	}
	return strings.Count(text[:off], "\n") + 1
}

// fnmatch is Python's fnmatch.fnmatchcase: * crosses /, ? is one char, [seq] and [!seq] are classes.
func fnmatch(name, pat string) bool {
	n, p := []rune(name), []rune(pat)
	var class func(j int, c rune) (bool, int, bool)
	class = func(j int, c rune) (bool, int, bool) {
		j++
		neg := j < len(p) && p[j] == '!'
		if neg {
			j++
		}
		start, hit := j, false
		for j < len(p) && (p[j] != ']' || j == start) {
			if j+2 < len(p) && p[j+1] == '-' && p[j+2] != ']' {
				if p[j] <= c && c <= p[j+2] {
					hit = true
				}
				j += 3
			} else {
				if p[j] == c {
					hit = true
				}
				j++
			}
		}
		if j >= len(p) {
			return false, 0, false
		}
		return hit != neg, j + 1, true
	}
	var go_ func(i, j int) bool
	go_ = func(i, j int) bool {
		if j == len(p) {
			return i == len(n)
		}
		switch p[j] {
		case '*':
			for k := i; k <= len(n); k++ {
				if go_(k, j+1) {
					return true
				}
			}
			return false
		case '?':
			return i < len(n) && go_(i+1, j+1)
		case '[':
			if i < len(n) {
				if ok, nj, valid := class(j, n[i]); valid {
					return ok && go_(i+1, nj)
				}
			}
			return i < len(n) && n[i] == '[' && go_(i+1, j+1)
		}
		return i < len(n) && n[i] == p[j] && go_(i+1, j+1)
	}
	return go_(0, 0)
}
