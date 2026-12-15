package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
)

// wt: replaces tools/wt_setup.sh (#757, S9). A ready-to-build worktree: the branch, the stock xbe (sha-checked) and
// re/maps, the two git-ignored inputs a fresh checkout lacks. The Rust gate's target cache and builds/.snap are gone.

func init() {
	register(&Cmd{
		Name:  "wt",
		Short: "make a ready-to-build worktree (or --remove one)",
		Usage: "h7 wt BRANCH DIR [--from REF]   |   h7 wt --remove DIR [--force]",
		Help: `
h7 wt BRANCH DIR: a new BRANCH from --from (default main) at DIR, or BRANCH attached when it exists (detached at its
tip when another worktree has it checked out). Then the stock xbe under base/ (checked against the recipe's stock sha) and
re/maps/ are copied in from the first checkout that has them: H7_BASE_XBE, then $H720_ASSETS, then the worktrees of
the repository. A DIR that already is a worktree only gets its assets refreshed.
h7 wt --remove DIR: removes a linked worktree (never the main checkout); the branch stays. Uncommitted or untracked work
refuses unless --force, which discards it. A re/export junction is unlinked first, never followed into the Ghidra export.
Example: h7 wt task/123-foo wt/123          h7 wt --remove wt/123`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			var from, repoDir string
			var remove, force bool
			fs.StringVar(&from, "from", "main", "start point of a NEW branch")
			fs.StringVar(&repoDir, "C", "", "the repository (default: the current directory)")
			fs.BoolVar(&remove, "remove", false, "remove the worktree DIR")
			fs.BoolVar(&force, "force", false, "with --remove: discard uncommitted and untracked work")
			return func(c *Ctx, pos []string) int {
				ctx := context.Background()
				if remove {
					if len(pos) != 1 {
						fmt.Fprintln(c.Out, "h7 wt: REFUSED  --remove needs exactly one DIR")
						return ExitRefused
					}
					return wtRemove(ctx, c.Out, pos[0], force)
				}
				if len(pos) != 2 {
					fmt.Fprintln(c.Out, "h7 wt: REFUSED  usage: h7 wt BRANCH DIR [--from REF] (an empty argument is dropped by some shells: name both)")
					return ExitRefused
				}
				return wtSetup(ctx, c.Out, repoDir, pos[0], pos[1], from)
			}
		},
	})
}

var hex40 = regexp.MustCompile(`^[0-9a-fA-F]{40}$`)

func wtSetup(ctx context.Context, out io.Writer, repoDir, branch, dir, from string) int {
	refuse := func(format string, a ...any) int {
		fmt.Fprintf(out, "h7 wt: REFUSED  "+format+"\n", a...)
		return ExitRefused
	}
	tool := func(err error) int {
		fmt.Fprintf(out, "h7 wt: TOOL  %v\n", err)
		return ExitTool
	}
	if branch == "" || dir == "" {
		return refuse("an empty BRANCH or DIR; name them")
	}
	if repoDir == "" {
		repoDir = "."
	}
	top, err := gitIn(ctx, repoDir, "rev-parse", "--show-toplevel")
	if err != nil {
		if errors.Is(err, exec.ErrNotFound) {
			return tool(err)
		}
		return refuse("not inside a git repository (%v)", err)
	}
	repo := strings.TrimSpace(string(top))
	// a commit sha used to make a stray branch at main and silently check out main (#328)
	if _, cerr := gitIn(ctx, repo, "check-ref-format", "--branch", branch); hex40.MatchString(branch) || cerr != nil {
		return refuse("%q is not a valid branch name (a commit sha or a malformed name): give a branch like task/123-foo; to inspect a sha use: git worktree add --detach DIR SHA", branch)
	}
	absDir, _ := filepath.Abs(dir)
	if ents, derr := os.ReadDir(absDir); derr == nil && len(ents) > 0 {
		if _, gerr := gitIn(ctx, absDir, "rev-parse", "--git-dir"); gerr != nil {
			return refuse("%s exists and is not a worktree", dir)
		}
		fmt.Fprintf(out, "h7 wt: %s is already a worktree; refreshing assets only\n", dir)
	} else if _, err := gitIn(ctx, repo, "show-ref", "--verify", "-q", "refs/heads/"+branch); err == nil {
		if _, err := gitIn(ctx, repo, "worktree", "add", "-q", absDir, branch); err == nil {
			fmt.Fprintf(out, "h7 wt: attached existing branch %s at %s\n", branch, dir)
		} else { // checked out in another worktree: git refuses a second checkout of it
			if _, err := gitIn(ctx, repo, "worktree", "add", "-q", "--detach", absDir, branch); err != nil {
				return tool(err)
			}
			fmt.Fprintf(out, "h7 wt: %s is checked out in another worktree; %s is DETACHED at its tip; commit there, then: git push origin HEAD:%s\n", branch, dir, branch)
		}
	} else {
		if _, err := gitIn(ctx, repo, "worktree", "add", "-q", "-b", branch, absDir, from); err != nil {
			return tool(err)
		}
		fmt.Fprintf(out, "h7 wt: new branch %s from %s at %s\n", branch, from, dir)
	}
	// the assets
	r, err := LoadRecipe(filepath.Join(absDir, "src", "recipe"))
	if err != nil {
		return tool(fmt.Errorf("the recipe does not load in %s: %v", dir, err))
	}
	stock := ""
	for _, c := range wtAssetSources(ctx, repo, absDir) {
		if p := c.xbe; p != "" {
			if b, err := os.ReadFile(p); err == nil && sha256hex(b) == r.Image.StockSHA {
				stock = p
				if err := os.MkdirAll(filepath.Join(absDir, "base"), 0o755); err != nil {
					return tool(err)
				}
				if err := os.WriteFile(filepath.Join(absDir, "base", stockXBEName(absDir)), b, 0o644); err != nil {
					return tool(err)
				}
				if c.maps != "" {
					copyDir(c.maps, filepath.Join(absDir, "re", "maps"))
				}
				break
			}
		}
	}
	if stock == "" {
		fmt.Fprintf(out, "h7 wt: TOOL  no stock xbe found under base/ (set H7_BASE_XBE or H720_ASSETS); the worktree is made but cannot build\n")
		return ExitTool
	}
	n := 0
	if ents, err := os.ReadDir(filepath.Join(absDir, "re", "maps")); err == nil {
		n = len(ents)
	} else {
		fmt.Fprintf(out, "h7 wt: WARNING no re/maps found beside the stock xbe\n")
	}
	fmt.Fprintf(out, "h7 wt: assets from %s: base/%s (stock sha ok), re/maps/ (%d files)\nh7 wt: next: cd %s && h7 build TAG\n", filepath.Dir(filepath.Dir(stock)), stockXBEName(absDir), n, dir)
	return ExitPass
}

type wtSource struct{ xbe, maps string }

// wtAssetSources lists where the assets may come from, in order, never the worktree being made.
func wtAssetSources(ctx context.Context, repo, self string) []wtSource {
	var out []wtSource
	add := func(root string) {
		if a, err := filepath.Abs(root); err == nil && !sameDir(a, self) {
			out = append(out, wtSource{xbe: filepath.Join(a, "base", stockXBEName(self)), maps: filepath.Join(a, "re", "maps")})
		}
	}
	if v := os.Getenv("H7_BASE_XBE"); v != "" {
		out = append(out, wtSource{xbe: v, maps: filepath.Join(filepath.Dir(filepath.Dir(v)), "re", "maps")})
	}
	if v := os.Getenv("H720_ASSETS"); v != "" {
		add(v)
	}
	if o, err := gitIn(ctx, repo, "worktree", "list", "--porcelain"); err == nil {
		for _, l := range strings.Split(string(o), "\n") {
			if p, ok := strings.CutPrefix(strings.TrimRight(l, "\r"), "worktree "); ok {
				add(p)
			}
		}
	}
	return out
}

func sameDir(a, b string) bool {
	x, e1 := os.Stat(a)
	y, e2 := os.Stat(b)
	return e1 == nil && e2 == nil && os.SameFile(x, y)
}

func copyDir(from, to string) {
	filepath.WalkDir(from, func(p string, d os.DirEntry, err error) error {
		if err != nil {
			return nil
		}
		rel, _ := filepath.Rel(from, p)
		if d.IsDir() {
			return os.MkdirAll(filepath.Join(to, rel), 0o755)
		}
		if b, err := os.ReadFile(p); err == nil {
			os.WriteFile(filepath.Join(to, rel), b, 0o644)
		}
		return nil
	})
}

func wtRemove(ctx context.Context, out io.Writer, dir string, force bool) int {
	refuse := func(format string, a ...any) int {
		fmt.Fprintf(out, "h7 wt: REFUSED  "+format+"\n", a...)
		return ExitRefused
	}
	absDir, _ := filepath.Abs(dir)
	gd, err := gitIn(ctx, absDir, "rev-parse", "--path-format=absolute", "--git-dir")
	if err != nil {
		return refuse("%s is not a worktree", dir)
	}
	cd, err := gitIn(ctx, absDir, "rev-parse", "--path-format=absolute", "--git-common-dir")
	if err != nil {
		return refuse("%s is not a worktree", dir)
	}
	if strings.TrimSpace(string(gd)) == strings.TrimSpace(string(cd)) {
		return refuse("%s is the main checkout, not a linked worktree: not removed", dir)
	}
	if !force {
		st, err := gitIn(ctx, absDir, "status", "--porcelain")
		if err != nil {
			fmt.Fprintf(out, "h7 wt: TOOL  %v\n", err)
			return ExitTool
		}
		if strings.TrimSpace(string(st)) != "" {
			return refuse("%s has uncommitted or untracked work; commit it or pass --force to discard it", dir)
		}
	}
	// a junction to the Ghidra export: unlink it, never follow it
	exp := filepath.Join(absDir, "re", "export")
	if fi, err := os.Lstat(exp); err == nil && fi.Mode()&(os.ModeSymlink|os.ModeIrregular) != 0 {
		if err := os.Remove(exp); err != nil {
			return refuse("cannot unlink the junction %s (%v); remove the link by hand, never the target", exp, err)
		}
	}
	// run git from the common dir: a worktree cannot remove the directory it runs in
	common := filepath.Dir(strings.TrimSpace(string(cd)))
	if _, err := gitIn(ctx, common, "worktree", "remove", "--force", absDir); err != nil {
		fmt.Fprintf(out, "h7 wt: TOOL  %v\n", err)
		return ExitTool
	}
	fmt.Fprintf(out, "h7 wt: removed %s\n", dir)
	return ExitPass
}
