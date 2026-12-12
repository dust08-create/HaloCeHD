package main

import (
	"bytes"
	"encoding/json"
	"flag"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
)

// codemap: the code map of the build the console runs (#753, slice S8 of #734; owner D-proc-232 Q3). h7 map writes the
// map of every build into builds/codemap/<tag>/ (git-ignored); this command asks the console which build it runs (the
// tag of `xbx status`), finds that map and prints where to read it. When the tag has no map yet it asks h7 to make it
// (from builds/<tag>.* or the owner's FTP build agent/ftp/default.*).

var moduleNameRe = regexp.MustCompile(`^[A-Za-z0-9_-]+$`)

func init() {
	register(&Cmd{
		Name:    "codemap",
		Short:   "the code map of the build the console runs: where to read it",
		Summary: "print the path of the code map (index page, or one module page) of the build the console reports, making it with h7 map when missing",
		Usage:   "xbx codemap [MODULE] [--tag TAG] [--print] [--no-make] [--root DIR]",
		Help: `
Asks the console which build it runs (the build tag of xbx status), finds that build's code map under
builds/codemap/<tag>/ and prints the entry page path (index.md: the modules, who calls whom, every function with its
address). The same files are what the owner opens, so an agent and the owner read one map, and it matches the xbe that
is running because it is made from that build's own symbols and commit. When the tag has no map yet, h7 map <tag> is
run to make it (about 2 s; the symbols come from builds/<tag>.nm and .map, or from agent/ftp/default.* when that is
the owner's FTP build of the tag).

Arguments:
  MODULE     print the page of that module (modules/MODULE.md) instead of the index
  --tag TAG  skip the console and use this tag (no seat taken)
  --print    also print the page itself
  --no-make  do not run h7 map when the map is missing: refuse instead
  --root DIR the checkout h7 map runs in (default: the checkout of the working directory, else the project's HaloCeHD)

Example:
  xbx codemap                      the entry page of the running build
  xbx codemap memory --print       the memory module page
  xbx codemap --tag t746dev4       a build you name, console not asked

Exit codes: 0 the page exists (JSON: tag, entry, page); 1 h7 map failed; 2 refused (no tag, no h7, no such module, no seat); 3 console down.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			tagF := fs.String("tag", "", "build tag (skips the console)")
			show := fs.Bool("print", false, "also print the page")
			noMake := fs.Bool("no-make", false, "do not run h7 map")
			root := fs.String("root", "", "the checkout h7 map runs in")
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, pos []string) int {
				if len(pos) > 1 {
					return c.Refuse("usage", "want: codemap [MODULE]", nil)
				}
				page := "index.md"
				if len(pos) == 1 {
					if !moduleNameRe.MatchString(pos[0]) {
						return c.Refuse("bad-module", fmt.Sprintf("%q is not a module name", pos[0]), nil)
					}
					page = "modules/" + pos[0] + ".md"
				}
				tag, fromConsole := *tagF, false
				if tag == "" {
					s, rc := c.Open(*bind)
					if s == nil {
						return rc
					}
					tag, fromConsole = s.Hello.Tag, true
					s.Close()
					if tag == "" {
						return c.Refuse("no-tag", "the console reports no build tag: name one with --tag", nil)
					}
				}
				if !validTag.MatchString(tag) {
					return c.Refuse("bad-tag", fmt.Sprintf("build tag %q: only letters, digits, '.', '_' and '-' are allowed", tag), nil)
				}
				dir := findCodemapDir(tag)
				made := false
				if dir == "" {
					if *noMake {
						return c.Refuse("no-map", fmt.Sprintf("no map of %s under builds/codemap/ (run: h7 map %s)", tag, tag), map[string]any{"tag": tag})
					}
					d, out, code := makeCodemap(tag, *root)
					if code != ExitOK {
						if code == ExitRefused {
							return c.Refuse("no-h7", out, map[string]any{"tag": tag})
						}
						return c.Fail(fmt.Sprintf("h7 map %s failed: %s", tag, out))
					}
					dir, made = d, true
				}
				p := filepath.Join(dir, filepath.FromSlash(page))
				if !exists(p) {
					return c.Refuse("no-module", fmt.Sprintf("no page %s in %s; the modules are: %s", page, dir, strings.Join(modulePages(dir), " ")), map[string]any{"tag": tag, "dir": filepath.ToSlash(dir)})
				}
				entry := filepath.ToSlash(filepath.Join(dir, "index.md"))
				who := "the build named by --tag"
				if fromConsole {
					who = "the build the console runs"
				}
				text := fmt.Sprintf("code map of %s (%s): %s\n(%s)\n", who, tag, filepath.ToSlash(p), mapNote(dir))
				if page != "index.md" {
					text += "entry page: " + entry + "\n"
				}
				if *show {
					b, err := os.ReadFile(p)
					if err != nil {
						return c.Fail(err.Error())
					}
					text += "\n" + string(b)
				}
				c.Detail = "tag=" + tag
				c.Emit(map[string]any{"ok": true, "tag": tag, "console": fromConsole, "made": made, "entry": entry, "page": filepath.ToSlash(p), "made_from": mapNote(dir)}, text)
				return ExitOK
			}
		},
	})
}

// mapMeta is what map.json of a map folder says (commit, source), "" when unreadable.
func mapMeta(dir string) (commit, source string) {
	raw, err := os.ReadFile(filepath.Join(dir, "map.json"))
	if err != nil {
		return "", ""
	}
	var m struct {
		Commit string `json:"commit"`
		Source string `json:"source"`
	}
	if json.Unmarshal(raw, &m) != nil {
		return "", ""
	}
	return m.Commit, m.Source
}

// findCodemapDir finds the map folder builds/codemap/<tag>/ (with its index.md and map.json) in the working directory's
// checkout, in the project's HaloCeHD checkout, then in any worktree wt/*/. When agent/ftp/default.json names the tag
// the map must have been made from that build's commit (else "": make it again); otherwise the newest map wins.
func findCodemapDir(tag string) string {
	rel := filepath.Join("builds", "codemap", tag)
	var cands []string
	if wd, err := os.Getwd(); err == nil {
		if p := walkUp(wd, rel); p != "" {
			cands = append(cands, p)
		}
	}
	if r, err := projectRoot(); err == nil {
		cands = append(cands, filepath.Join(r, "HaloCeHD", rel))
		if ws, _ := filepath.Glob(filepath.Join(r, "wt", "*", rel)); len(ws) > 0 {
			cands = append(cands, ws...)
		}
	}
	ft, fc := ftpMeta()
	var best string
	var bestT int64
	for _, d := range cands {
		st, err := os.Stat(filepath.Join(d, "index.md"))
		if err != nil {
			continue
		}
		if ft == tag && fc != "" {
			if c, _ := mapMeta(d); c != fc {
				continue
			}
		}
		if t := st.ModTime().UnixNano(); best == "" || t > bestT {
			best, bestT = d, t
		}
	}
	return best
}

// mapNote is "commit X, source Y" of a map folder.
func mapNote(dir string) string {
	c, s := mapMeta(dir)
	if c == "" {
		c = "unknown"
	}
	if s == "" {
		s = "unknown"
	}
	return "commit " + c[:min(12, len(c))] + ", source " + s
}

func modulePages(dir string) []string {
	ms, _ := filepath.Glob(filepath.Join(dir, "modules", "*.md"))
	var out []string
	for _, m := range ms {
		out = append(out, strings.TrimSuffix(filepath.Base(m), ".md"))
	}
	sort.Strings(out)
	return out
}

// makeCodemap runs h7 map for the tag in a checkout and returns the map folder. A refusal code means h7 was not found.
func makeCodemap(tag, root string) (dir, out string, code int) {
	h7, err := findH7()
	if err != nil {
		return "", err.Error(), ExitRefused
	}
	if root == "" {
		root = checkoutRoot()
	}
	if root == "" {
		return "", "no checkout found (no docs/modules/modules.json above the working directory or in the project's HaloCeHD): pass --root", ExitRefused
	}
	var b bytes.Buffer
	cmd := exec.Command(h7, "map", tag, "--root", root)
	cmd.Stdout, cmd.Stderr = &b, &b
	if err := cmd.Run(); err != nil {
		return "", strings.TrimSpace(b.String()), ExitFailed
	}
	d := filepath.Join(root, "builds", "codemap", tag)
	if !exists(filepath.Join(d, "index.md")) {
		return "", "h7 map reported success but " + d + " has no index.md: " + strings.TrimSpace(b.String()), ExitFailed
	}
	return d, "", ExitOK
}

// checkoutRoot is the checkout h7 map should run in: the one holding the working directory, else HaloCeHD.
func checkoutRoot() string {
	if wd, err := os.Getwd(); err == nil {
		if p := walkUp(wd, filepath.Join("docs", "modules", "modules.json")); p != "" {
			return filepath.Dir(filepath.Dir(filepath.Dir(p)))
		}
	}
	if r, err := projectRoot(); err == nil {
		if h := filepath.Join(r, "HaloCeHD"); exists(filepath.Join(h, "docs", "modules", "modules.json")) {
			return h
		}
	}
	return ""
}

// findH7 is toolchain/bin/h7.exe of the project, else h7 on the PATH.
func findH7() (string, error) {
	if r, err := projectRoot(); err == nil {
		for _, n := range []string{"h7.exe", "h7"} {
			if p := filepath.Join(r, "toolchain", "bin", n); exists(p) {
				return p, nil
			}
		}
	}
	if p, err := exec.LookPath("h7"); err == nil {
		return p, nil
	}
	return "", fmt.Errorf("h7 not found (toolchain/bin/h7.exe): build it with: go build -o toolchain/bin/h7.exe ./tools/h7")
}
