package main

import (
	"context"
	"os"
	"path"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"
)

// refcheck (was tools/ctx/refcheck.py; ported from git:archive/gate-pre-h7:gate/crates/checks/src/refcheck.rs): authored repository file
// references must resolve. A reference is a rooted repository path (a/b.md), a Markdown link target, a quoted
// #include, or a bare x.md / `x.c` file name (in Python only inside strings and comments). It resolves against the
// referring file's directory, the root, then any file of the tree whose path ends with it. URLs, absolute machine
// paths, globs, placeholders, build outputs and fixture files a Python test writes itself are not claims.
//
// Judged only on the lines the diff adds or changes (a new file: every line; a pure 100 % rename has no hunks, so
// it is judged whole); the Rust twin judged the whole
// tree (117 dangling references on main). Resolution still looks at the whole tree. H7_REFCHECK_ALL=1 judges every authored file (parity runs).

func init() {
	registerCheck(&Check{
		ID:     "refcheck",
		Short:  "file references in the changed authored files resolve",
		Rule:   "refcheck (#48 048g), diff only (#734)",
		Inputs: []string{"*.md", "**/*.md", "src/**", "tools/**", "tests/**", "docs/**"},
		Budget: 10 * time.Second,
		Run:    checkRefcheck,
	})
}

const refExt = "md|c|h|asm|py|pyw|json|tsv|txt|sh|java|html|css|js|inc"

var (
	refAuthored    = map[string]bool{".md": true, ".c": true, ".h": true, ".asm": true, ".py": true, ".pyw": true, ".json": true, ".tsv": true, ".txt": true, ".sh": true, ".java": true, ".html": true}
	refGenIncludes = map[string]bool{"fr_imports.h": true, "fut.inc": true}
	refGenOutputs  = map[string]bool{"docs/codemap/map.html": true, "docs/codemap/map-data.js": true, "docs/codemap/source-data.js": true}
	refOutputRoots = []string{"builds/", "telemetry/", "screenshots/", "captures/", "src/gen/", "re/export/", "re/maps/", "base/", "../agent/", "agent/", "gen/", "hw_lease.d/"}
	refURL         = regexp.MustCompile("^(?:https?://|[A-Za-z]:[\\\\/]|/[\\w.-]+/)[^\\s`'\"<>]*")
	refTokenRe     = regexp.MustCompile(`(?i)^(?:\.\.?/)?(?:[\w.-]+/)+[\w.-]+\.(?:` + refExt + `)(?:[^\w/]|$)`)
	refTokenEnd    = regexp.MustCompile(`(?i)\.(?:` + refExt + `)$`)
	refBareMd      = regexp.MustCompile(`^[\w-]+\.md(?:[^\w/]|$)`)
	refBareTick    = regexp.MustCompile("^`[\\w-]+\\.(?:c|h|asm|py|sh|json|tsv|txt)`")
	refInclude     = regexp.MustCompile(`^\s*[#%]include\s+"([^"]+)"`)
	refLink        = regexp.MustCompile(`\]\(([^)]+)\)`)
	refLineNo      = regexp.MustCompile(`:\d+(?::\d+)?$`)
	refUpperHead   = regexp.MustCompile(`^[A-Z][A-Z_]*$`)
)

// refAlt is one alternative of a lookaround pattern: an anchored regexp, whether a match took no lookahead char
// (its last char is part of the claim), and the lookbehind on the char before the start.
type refAlt struct {
	re     *regexp.Regexp
	ends   func(string) bool
	behind func(rune, bool) bool // char before (ok false at the line start)
}

func prevRune(s string, p int) (rune, bool) {
	if p <= 0 || p > len(s) {
		return 0, false
	}
	r, _ := utf8.DecodeLastRuneInString(s[:p])
	return r, true
}

type refHit struct {
	Pos  int
	Text string
	Alt  int
}

// refFindIter is Python's finditer of a pattern with lookbehinds and lookaheads: at each start (left to right, no
// overlap) the first alternative whose lookbehind holds and that matches there.
func refFindIter(line string, alts []refAlt) []refHit {
	var out []refHit
	p := 0
outer:
	for p < len(line) {
		_, w := utf8.DecodeRuneInString(line[p:])
		before, has := prevRune(line, p)
		for k, a := range alts {
			if !a.behind(before, has) {
				continue
			}
			loc := a.re.FindStringIndex(line[p:])
			if loc == nil {
				continue
			}
			s := line[p : p+loc[1]]
			end := p + loc[1]
			if !a.ends(s) {
				_, lw := utf8.DecodeLastRuneInString(s)
				end -= lw
			}
			if end > p {
				out = append(out, refHit{p, line[p:end], k})
				p = end
				continue outer
			}
		}
		p += w
	}
	return out
}

func always(string) bool { return true }

// refMaskURLs blanks URLs, drive paths and absolute /dir/ paths, one space per byte.
func refMaskURLs(line string) string {
	alt := refAlt{refURL, always, func(r rune, has bool) bool { return !has || !(pyWord(r) || r == '.' || r == '/') }}
	var sb strings.Builder
	last := 0
	for _, h := range refFindIter(line, []refAlt{alt}) {
		sb.WriteString(line[last:h.Pos])
		sb.WriteString(strings.Repeat(" ", len(h.Text)))
		last = h.Pos + len(h.Text)
	}
	sb.WriteString(line[last:])
	return sb.String()
}

type refPos struct {
	Pos    int
	Target string
}

func refTokens(masked string) []refPos {
	alt := refAlt{refTokenRe, refTokenEnd.MatchString, func(r rune, has bool) bool {
		return !has || !(pyWord(r) || strings.ContainsRune("./\\:-", r))
	}}
	var out []refPos
	for _, h := range refFindIter(masked, []refAlt{alt}) {
		out = append(out, refPos{h.Pos, h.Text})
	}
	return out
}

func refBare(prose string) []refPos {
	md := refAlt{refBareMd, func(s string) bool { return strings.HasSuffix(s, ".md") }, func(r rune, has bool) bool {
		return !has || !(pyWord(r) || strings.ContainsRune("./-", r))
	}}
	tick := refAlt{refBareTick, always, func(rune, bool) bool { return true }}
	var out []refPos
	for _, h := range refFindIter(prose, []refAlt{md, tick}) {
		t := h.Text
		if h.Alt == 1 {
			t = strings.Trim(t, "`")
		}
		out = append(out, refPos{h.Pos, t})
	}
	return out
}

// refUnquote is urllib.parse.unquote: only two hex digits decode, invalid UTF-8 is replaced.
func refUnquote(s string) string {
	if !strings.Contains(s, "%") {
		return s
	}
	b := []byte(s)
	var out []byte
	for i := 0; i < len(b); i++ {
		if b[i] == '%' && i+2 < len(b) && isHex(b[i+1]) && isHex(b[i+2]) {
			out = append(out, unhex(b[i+1])<<4|unhex(b[i+2]))
			i += 2
			continue
		}
		out = append(out, b[i])
	}
	return strings.ToValidUTF8(string(out), "�")
}

func isHex(c byte) bool {
	return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F')
}

func unhex(c byte) byte {
	switch {
	case c >= 'a':
		return c - 'a' + 10
	case c >= 'A':
		return c - 'A' + 10
	}
	return c - '0'
}

type refClaim struct {
	Line   int
	Target string
}

// refReferences lists (line, target) of every reference claim, in position order, once per line.
func refReferences(text, suffix string) []refClaim {
	proseText := text
	if suffix == ".py" {
		proseText = prosePy(text)
	}
	prose := splitNL(proseText)
	var out []refClaim
	for i, line := range splitNL(text) {
		masked := refMaskURLs(line)
		found := refTokens(masked)
		if m := refInclude.FindStringSubmatchIndex(masked); m != nil {
			found = append(found, refPos{m[2], masked[m[2]:m[3]]})
		}
		if i < len(prose) {
			found = append(found, refBare(refMaskURLs(prose[i]))...)
		}
		if suffix == ".md" {
			for _, m := range refLink.FindAllStringSubmatchIndex(masked, -1) {
				t, _, _ := strings.Cut(masked[m[2]:m[3]], " ")
				t = strings.Trim(t, "<>")
				if t != "" && !strings.HasPrefix(t, "#") {
					found = append(found, refPos{m[2], t})
				}
			}
		}
		sort.SliceStable(found, func(a, b int) bool {
			if found[a].Pos != found[b].Pos {
				return found[a].Pos < found[b].Pos
			}
			return found[a].Target < found[b].Target
		})
		seen := map[string]bool{}
		for _, f := range found {
			t, _, _ := strings.Cut(f.Target, "#")
			t = refLineNo.ReplaceAllString(refUnquote(t), "")
			pos := f.Pos
			if pos > len(masked) {
				pos = len(masked)
			}
			before, has := prevRune(masked, pos)
			if strings.ContainsAny(t, "*?{}<>$") || (has && strings.ContainsRune("*<{$", before)) {
				continue
			}
			if !seen[t] {
				seen[t] = true
				out = append(out, refClaim{i + 1, t})
			}
		}
	}
	return out
}

// pathSuffix is pathlib's Path.suffix.
func pathSuffix(name string) string {
	if i := strings.LastIndex(name, "."); i > 0 && i+1 < len(name) {
		return name[i:]
	}
	return ""
}

// pathName is PurePosixPath(p).name.
func pathName(p string) string {
	parts := strings.Split(p, "/")
	for i := len(parts) - 1; i >= 0; i-- {
		if parts[i] != "" && parts[i] != "." {
			return parts[i]
		}
	}
	return ""
}

func hasOutputRoot(rel string) bool {
	for _, r := range refOutputRoots {
		if strings.HasPrefix(rel, r) {
			return true
		}
	}
	return false
}

func refSkipDir(rel string) bool {
	if hasComponent(rel, ".git") || hasComponent(rel, "_inputs") || hasComponent(rel, "__pycache__") {
		return true
	}
	for _, r := range refOutputRoots {
		if strings.HasPrefix(rel+"/", r) {
			return true
		}
	}
	return false
}

// isAuthored says whether the refcheck reads the file: root *.md, or an authored suffix under src, tools, tests
// or docs, outside the generated docs/codemap/ and src/gen/.
func isAuthored(rel string) bool {
	if !strings.Contains(rel, "/") {
		return strings.HasSuffix(rel, ".md")
	}
	top, _, _ := strings.Cut(rel, "/")
	if top != "src" && top != "tools" && top != "tests" && top != "docs" {
		return false
	}
	return refAuthored[strings.ToLower(pathSuffix(path.Base(rel)))] &&
		!strings.HasPrefix(rel, "docs/codemap/") && !strings.HasPrefix(rel, "src/gen/") && !hasComponent(rel, "__pycache__")
}

// refDangling returns the sorted dangling references of the given authored files over the tree.
func refDangling(ctx context.Context, t *fileTree, files []string, only map[string]map[int]bool) ([]refClaim2, error) {
	if err := t.Prefetch(ctx, files); err != nil {
		return nil, err
	}
	basenames := map[string][]string{}
	for _, rel := range t.paths {
		if refSkipDir(path.Dir(rel)) || hasOutputRoot(rel) {
			continue
		}
		basenames[path.Base(rel)] = append(basenames[path.Base(rel)], rel)
	}
	found := map[refClaim2]bool{}
	for _, rel := range files {
		text, err := t.Text(ctx, rel)
		if err != nil {
			return nil, err
		}
		suf := pathSuffix(path.Base(rel))
		fixtures := map[string]bool{}
		if suf == ".py" {
			fixtures = pyFixturePaths(text)
		}
		parent := ""
		if i := strings.LastIndex(rel, "/"); i >= 0 {
			parent = rel[:i]
		}
		for _, c := range refReferences(text, suf) {
			if ls, ok := only[rel]; ok && !ls[c.Line] {
				continue
			}
			target := c.Target
			slashT := "/" + target
			if fixtures[target] || hasOutputRoot(target) {
				continue
			}
			skip := false
			for f := range fixtures {
				if strings.HasSuffix(f, slashT) {
					skip = true
					break
				}
			}
			if skip {
				continue
			}
			joined := target
			if !strings.HasPrefix(target, "/") && parent != "" {
				joined = parent + "/" + target
			}
			if refGenOutputs[path.Clean(target)] || refGenOutputs[path.Clean(joined)] || refGenIncludes[target] {
				continue
			}
			if head, _, ok := strings.Cut(target, "/"); ok && refUpperHead.MatchString(head) {
				continue
			}
			if refExists(t, parent, target) {
				continue
			}
			ends := false
			for _, p := range basenames[pathName(target)] {
				if p == target || strings.HasSuffix(p, slashT) {
					ends = true
					break
				}
			}
			if ends {
				continue
			}
			found[refClaim2{rel, c.Line, target}] = true
		}
	}
	out := make([]refClaim2, 0, len(found))
	for f := range found {
		out = append(out, f)
	}
	sort.Slice(out, func(i, j int) bool {
		a, b := out[i], out[j]
		if a.File != b.File {
			return a.File < b.File
		}
		if a.Line != b.Line {
			return a.Line < b.Line
		}
		return a.Target < b.Target
	})
	return out, nil
}

type refClaim2 struct {
	File   string
	Line   int
	Target string
}

// refExists is `file_dir.join(target).exists() || root.join(target).exists()` over the tree: a file or directory.
func refExists(t *fileTree, parent, target string) bool {
	if strings.HasPrefix(target, "/") {
		return false
	}
	for _, base := range []string{parent, ""} {
		p := path.Clean(path.Join(base, target))
		if p == "." {
			return true // the root itself
		}
		if p == ".." || strings.HasPrefix(p, "../") {
			continue
		}
		if t.Exists(p) {
			return true
		}
	}
	return false
}

func checkRefcheck(ctx context.Context, e *Env) ([]Finding, error) {
	t, err := treeOf(ctx, e)
	if err != nil {
		return nil, err
	}
	var files []string
	var only map[string]map[int]bool
	if os.Getenv("H7_REFCHECK_ALL") == "1" {
		for _, p := range t.paths {
			if isAuthored(p) {
				files = append(files, p)
			}
		}
	} else {
		for _, ch := range e.Changes {
			if ch.Status != 'D' && t.set[ch.Path] && isAuthored(ch.Path) {
				files = append(files, ch.Path)
			}
		}
		if only, err = addedLines(ctx, e, e.Changes, files); err != nil {
			return nil, err
		}
	}
	dang, err := refDangling(ctx, t, files, only)
	if err != nil {
		return nil, err
	}
	var out []Finding
	for _, d := range dang {
		out = append(out, Finding{File: d.File, Line: d.Line, Rule: "refcheck", Msg: "dangling reference " + d.Target,
			Fix: "point it at an existing path, or remove the reference (`" + d.Target + "` is in no file of the tree)"})
	}
	return out, nil
}

var hunkRe = regexp.MustCompile(`^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@`)

// parseAddedLines reads `git diff -U0` output: the added or changed line numbers of each new-side path.
// A hunk header says how many old and new lines follow it; those lines are counted off and never read as
// headers, so an added line `++ x` (shown as `+++ x`) cannot reset the file.
func parseAddedLines(diff string) map[string]map[int]bool {
	out := map[string]map[int]bool{}
	var cur map[int]bool
	oldRem, newRem, newAt := 0, 0, 0
	for _, l := range strings.Split(diff, "\n") {
		if oldRem > 0 || newRem > 0 {
			switch {
			case strings.HasPrefix(l, "+"):
				if cur != nil {
					cur[newAt] = true
				}
				newAt++
				newRem--
				continue
			case strings.HasPrefix(l, "-"):
				oldRem--
				continue
			case strings.HasPrefix(l, " "):
				oldRem--
				newRem--
				newAt++
				continue
			case strings.HasPrefix(l, `\`):
				continue
			}
			oldRem, newRem = 0, 0 // a malformed hunk: fall through and read the line as a header
		}
		if p, ok := strings.CutPrefix(l, "+++ "); ok {
			cur = nil
			if p = strings.TrimPrefix(p, "b/"); p != "/dev/null" {
				cur = map[int]bool{}
				out[strings.Trim(p, "\"")] = cur
			}
			continue
		}
		if m := hunkRe.FindStringSubmatch(l); m != nil {
			oldRem, newRem = 1, 1
			if m[1] != "" {
				oldRem, _ = strconv.Atoi(m[1])
			}
			if m[3] != "" {
				newRem, _ = strconv.Atoi(m[3])
			}
			newAt, _ = strconv.Atoi(m[2])
		}
	}
	return out
}

// addedLines gives, for each changed file that existed at the merge base, the lines this change added or
// changed. A file with no entry (a new file) is judged whole.
func addedLines(ctx context.Context, e *Env, changes []Change, files []string) (map[string]map[int]bool, error) {
	want := map[string]bool{}
	for _, f := range files {
		want[f] = true
	}
	var paths []string
	for _, ch := range changes {
		if !want[ch.Path] || ch.Status == 'A' || ch.Status == 'C' {
			continue
		}
		paths = append(paths, ch.Path)
		if ch.Old != "" {
			paths = append(paths, ch.Old)
		}
	}
	if len(paths) == 0 {
		return nil, nil
	}
	args := []string{"diff", "-U0", "--no-color", "--no-ext-diff", "-M", e.MergeBase}
	if e.Mode == ModeGate {
		args = append(args, "HEAD")
	}
	b, err := e.Git(ctx, append(append(args, "--"), paths...)...)
	if err != nil {
		return nil, err
	}
	return parseAddedLines(string(b)), nil
}

// splitNL splits on \n only, so a line number is the one git prints (Python's splitlines also breaks on \v, \f,
// \x1c..\x1e, \x85 and U+2028/9, which would shift every later line of a file that holds one).
func splitNL(s string) []string {
	if s == "" {
		return nil
	}
	return strings.Split(strings.TrimSuffix(s, "\n"), "\n")
}
