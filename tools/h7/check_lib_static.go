package main

import (
	"context"
	"os"
	"path"
	"path/filepath"
	"regexp"
	"slices"
	"sort"
	"strings"
	"sync"
	"unicode"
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

func hasComponent(p, c string) bool { return slices.Contains(strings.Split(p, "/"), c) }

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

// needFiles is the tree and the text of the files a check reads; a missing one is the check's finding (the texts are then nil).
func needFiles(ctx context.Context, e *Env, rule string, paths ...string) (t *fileTree, txt []string, miss []Finding, err error) {
	if t, err = treeOf(ctx, e); err != nil {
		return
	}
	for _, p := range paths {
		if !t.set[p] {
			return t, nil, []Finding{{File: p, Rule: rule, Msg: "file is missing", Fix: "restore " + p + " from main"}}, nil
		}
	}
	for _, p := range paths {
		var s string
		if s, err = t.Text(ctx, p); err != nil {
			return t, nil, nil, err
		}
		txt = append(txt, s)
	}
	return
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

// setOf is a set of words.
func setOf(words ...string) map[string]bool {
	m := map[string]bool{}
	for _, w := range words {
		m[w] = true
	}
	return m
}

func isASCIIWord(c byte) bool {
	return c == '_' || (c >= '0' && c <= '9') || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z')
}

// pySplitLines is Python's str.splitlines().
func pySplitLines(s string) []string {
	l := sxSplitKeep(s)
	for i := range l {
		l[i] = strings.TrimRight(l[i], "\r\n\v\f\x1c\x1d\x1e\u0085\u2028\u2029")
	}
	return l
}

// lineOf is the 1-based line of byte offset off in text.
func lineOf(text string, off int) int {
	off = min(off, len(text))
	return strings.Count(text[:off], "\n") + 1
}

// fnmatch is Python's fnmatch.fnmatchcase: * crosses /, ? is one char, [seq] and [!seq] are classes. The pattern is
// translated to a regexp once.
func fnmatch(name, pat string) bool {
	re, ok := fnCache.Load(pat)
	if !ok {
		var b strings.Builder
		b.WriteString("(?s)^")
		for i := 0; i < len(pat); i++ {
			switch c := pat[i]; c {
			case '*':
				b.WriteString(".*")
			case '?':
				b.WriteByte('.')
			case '[':
				k := i + 2 // the class ends at the first ] after its first character (after a !)
				if k-1 < len(pat) && pat[k-1] == '!' {
					k++
				}
				k = min(k, len(pat))
				j := strings.IndexByte(pat[k:], ']') + k
				if j < k {
					b.WriteString(`\[`)
					continue
				}
				cls := strings.ReplaceAll(pat[i+1:j], `\`, `\\`)
				if cls[0] == '!' {
					cls = "^" + cls[1:]
				}
				b.WriteString("[" + cls + "]")
				i = j
			default:
				b.WriteString(regexp.QuoteMeta(pat[i : i+1]))
			}
		}
		r, _ := regexp.Compile(b.String() + "$") // a class Python drops (a descending range, [z-a]) never matches
		re, _ = fnCache.LoadOrStore(pat, r)
	}
	r, _ := re.(*regexp.Regexp)
	return r != nil && r.MatchString(name)
}

var fnCache sync.Map // pattern -> *regexp.Regexp
