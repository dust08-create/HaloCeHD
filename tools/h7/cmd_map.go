package main

import (
	"context"
	"flag"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
)

func init() {
	register(&Cmd{
		Name:  "map",
		Short: "the code map of a build: one entry page, a page per module, symbol and call tables (git-ignored)",
		Usage: "h7 map [TAG] [--root DIR] [--out DIR] [--worktree] [--drafts N]",
		Help: `
Writes the code map of one build into builds/codemap/TAG/ (git-ignored, never committed; D-proc-31, D-proc-232 Q3):
  index.md                  the entry page: open this one (its path is printed)
  modules/MODULE.md         one page per module: what it does, who calls it, knobs, every function with its address
  SYMBOLS.tsv  CALLS.tsv    every symbol (module, file:line, address, bytes) and every call edge
  DRAFT_DESCRIPTIONS.tsv    a draft row for every symbol, file or module with no description yet
  map.json                  the header for tools (xbx codemap reads it)
The map joins three things: the build's own symbols (builds/TAG.nm for the C part, TAG.map for the asm labels), the
source of the commit the build was made from (read from git, so the map matches the xbe, not the checkout), and the
hand-written inputs docs/modules/modules.json, docs/modules/entries.toml and docs/codemap/descriptions.tsv.
A missing description prints a draft row and never blocks. Every h7 build runs this on its own output.
  TAG        the build tag. When builds/TAG.* is missing and agent/ftp/default.json names TAG, the owner's FTP build
             (agent/ftp/default.*) is used. No TAG: the tag of agent/ftp/default.json (the build on the console).
  --root     the checkout (default: the current directory)
  --out      the output directory (default ROOT/builds/codemap/TAG)
  --worktree read the source from the working tree instead of the build's commit (a build made from a dirty tree)
  --drafts N print the first N draft rows (default 5)
Exit: 0 written, 1 failed, 2 refused (no artifacts for the tag, bad tag).
Example: h7 map t746dev4`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			root := fs.String("root", "", "the checkout")
			out := fs.String("out", "", "the output directory")
			wt := fs.Bool("worktree", false, "read the source from the working tree")
			drafts := fs.Int("drafts", 5, "draft rows to print")
			return func(c *Ctx, pos []string) int {
				if len(pos) > 1 {
					fmt.Fprintf(c.Err, "h7 map: one tag, please (got %v)\n", pos)
					return ExitRefused
				}
				r := *root
				if r == "" {
					wd, err := os.Getwd()
					if err != nil {
						fmt.Fprintf(c.Err, "h7 map: %v\n", err)
						return ExitRefused
					}
					r = wd
				}
				r = absSlash(r)
				tag := ""
				if len(pos) == 1 {
					tag = pos[0]
				} else if tag = mapFTPTag(r); tag == "" {
					fmt.Fprintln(c.Err, "h7 map: a tag is required (h7 map TAG): there is no agent/ftp/default.json to take it from")
					return ExitRefused
				}
				if !mapTagRe.MatchString(tag) {
					fmt.Fprintf(c.Err, "h7 map: tag %q: only letters, digits, '.', '_' and '-' are allowed\n", tag)
					return ExitRefused
				}
				rq, err := mapFindArtifacts(r, tag)
				if err != nil {
					fmt.Fprintf(c.Err, "h7 map: %v\n", err)
					return ExitRefused
				}
				rq.WorkTree = *wt
				if *out != "" {
					rq.Out = absSlash(*out)
				}
				return runMap(context.Background(), c, rq, *drafts)
			}
		},
	})
}

// runMap generates one map and prints what it wrote.
func runMap(ctx context.Context, c *Ctx, rq mapReq, drafts int) int {
	res, err := generateMap(ctx, rq)
	if err != nil {
		fmt.Fprintf(c.Err, "h7 map: %v\n", err)
		return ExitFail
	}
	for _, n := range res.Notes {
		fmt.Fprintf(c.Err, "WARN: %s\n", n)
	}
	fmt.Fprintf(c.Out, "map %s: %d symbols (%d bound to an address), %d calls, %d modules, %.1f s\n", rq.Tag, res.Syms, res.Bound, res.Calls, res.Modules, res.Elapsed.Seconds())
	fmt.Fprintf(c.Out, "source: %s; symbols: %s\n", res.Source, rq.From)
	if res.Missing > 0 {
		fmt.Fprintf(c.Out, "%d descriptions missing (never blocks); draft rows for docs/codemap/descriptions.tsv, all in %s/DRAFT_DESCRIPTIONS.tsv:\n", res.Missing, res.Dir)
		if raw, err := os.ReadFile(filepath.Join(filepath.FromSlash(res.Dir), "DRAFT_DESCRIPTIONS.tsv")); err == nil {
			lines := strings.Split(strings.TrimRight(string(raw), "\n"), "\n")
			for i := 1; i < len(lines) && i <= drafts; i++ {
				fmt.Fprintf(c.Out, "  %s\n", lines[i])
			}
		}
	}
	fmt.Fprintf(c.Out, "entry: %s\n", res.Entry)
	return ExitPass
}

// mapAfterBuild writes the map of a build that was just installed (every h7 build does, D-proc-232 Q3): the symbols
// are the build's own files next to stem, the source is its commit (the working tree for a dirty build). A map that
// cannot be made never fails the build; the tree without docs/modules (a test checkout) is skipped silently.
func (sp *spec) mapAfterBuild(ctx context.Context, w io.Writer, stem string, dirty, outGiven bool) {
	defer func() { // a map is never worth a failed build
		if r := recover(); r != nil {
			fmt.Fprintf(w, "WARN: code map not written: panic: %v\n", r)
		}
	}()
	if _, err := os.Stat(filepath.Join(sp.root, filepath.FromSlash(mapModulesJSON))); err != nil {
		return
	}
	rq := mapReq{Root: sp.root, Tag: sp.tag, Nm: stem + ".nm", Map: stem + ".map", JSON: stem + ".json", From: "the build just made", WorkTree: dirty}
	if _, err := os.Stat(rq.Nm); err != nil {
		rq.Nm = ""
	}
	if outGiven { // --out moves the build: its map goes beside it, not into the checkout's builds/
		rq.Out = filepath.Join(filepath.Dir(stem), "codemap", sp.tag)
	}
	res, err := generateMap(ctx, rq)
	if err != nil {
		fmt.Fprintf(w, "WARN: code map not written: %v\n", err)
		return
	}
	for _, n := range res.Notes {
		fmt.Fprintf(w, "WARN: code map: %s\n", n)
	}
	fmt.Fprintf(w, "code map %s (%.1f s)\n", res.Entry, res.Elapsed.Seconds())
}
