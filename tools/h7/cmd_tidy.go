package main

import (
	"cmp"
	"context"
	_ "embed"
	"flag"
	"fmt"
	"io"
	"maps"
	"os"
	"path/filepath"
	"slices"
	"sort"
	"strconv"
	"strings"
	"time"
)

// h7 tidy (#788, D-proc-239/240): the clean-up of what agents leave behind. Rules: data/tidy.tsv, rule code: tidy_rules.go,
// the trash and its restore: tidy_trash.go.

//go:embed data/tidy.tsv
var tidyTable []byte

func init() {
	register(&Cmd{
		Name:  "tidy",
		Short: "clean up what agents leave behind (project root, wt/, agent/, gate leftovers)",
		Usage: "h7 tidy [--dry-run] [-v]   |   h7 tidy --list   |   h7 tidy --restore ITEM",
		Help: `
h7 tidy applies the table tools/h7/data/tidy.tsv to the project folder (found upward from the current folder, or --project):
  root     anything not on the list of what belongs there, untouched for 24 hours, goes to the trash
  wt/      loose files and folders the same way; a work folder is removed (git worktree remove, the branch stays) when its
           ticket is closed, its branch is merged into origin/main and nothing in it is uncommitted or untracked.
           A folder with unsaved work, a link, an open ticket or an unmerged branch is kept and listed (keep lines)
  gate     gate work folders in the gate cache older than a day, removed through git
  agent/   caps by age and size per folder, agent/scratch included; agent/keep (xbx keep) is never touched; hw_log.jsonl is rotated by size
  trash    archive/trash/DATE/ with .manifest.tsv saying where each item came from. h7 tidy --restore DATE/NAME (or NAME) puts it
           back, same bytes. DATE folders older than 14 days are deleted for good (D-proc-240); nothing else is ever deleted
  then     xbx gc --no-console (xbx's own outputs), unless --no-gc
Never touched: key and token files, XboxBios.bin, the game folder, HaloCeHD, oxos, toolchain, sdk docs, ghidra, AGENTS.md, PM.md, .agents, .claude,
the rest of archive/, links (never followed), anything a running process has open (a folder is probed by renaming it).
A work folder is kept when git lists any ignored path in it that is not on the regenerable list (tidy.tsv, worktrees row), because git cannot give such a file back.
Folders without their own .git, or holding a checkout or a key/token file, and any leftover .h7tidy-* name are only listed. One tidy runs at a time (agent/.h7tidy.lock).
Probe window: a real run renames a work folder away and back for a moment to see whether a process has it open; a git or build started in it at that instant fails once. A crash leaves NAME.h7tidy-probe, which later runs report.
It runs below normal priority and stops at --budget (default 55s); a partial run is safe.
Flags: --dry-run lists and changes nothing (per rule counts and sizes, one line per item; a folder in use is not probed);
-v lists the items of a real run; --list shows the trash; --restore ITEM; --project DIR; --gate-dir DIR (default ~/.cache/halo720-gate/wt);
--repo NAME (default: the origin remote of the main checkout, for gh); --no-gc; --budget DUR.
A real run writes agent/tidy_last.tsv (every item with its verdict) for the PM.
Example: h7 tidy --dry-run          h7 tidy --restore 2026-12-13/old_build.log
Exit: 0 done (also when items were kept or busy), 2 refused (no project folder, ITEM not restorable), 4 the rule table or a tool is broken.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			var project, gateDir, repoName, restore string
			var dry, verbose, list, noGC, noNice bool
			var budget time.Duration
			fs.StringVar(&project, "project", "", "the project folder (default: found upward from the current folder)")
			fs.StringVar(&gateDir, "gate-dir", "", "the gate work folders (default ~/.cache/halo720-gate/wt)")
			fs.StringVar(&repoName, "repo", "", "GitHub repository for ticket states")
			fs.StringVar(&restore, "restore", "", "put the trash item DATE/NAME back")
			fs.BoolVar(&dry, "dry-run", false, "list, change nothing")
			fs.BoolVar(&verbose, "v", false, "list every item")
			fs.BoolVar(&list, "list", false, "list the trash")
			fs.BoolVar(&noGC, "no-gc", false, "do not run xbx gc afterwards")
			fs.BoolVar(&noNice, "no-nice", false, "keep normal priority")
			fs.DurationVar(&budget, "budget", 55*time.Second, "stop after this long")
			return func(c *Ctx, pos []string) int {
				if len(pos) > 0 {
					fmt.Fprintln(c.Out, "h7 tidy: REFUSED  no positional arguments (see: h7 help tidy)")
					return ExitRefused
				}
				if project == "" {
					cwd, _ := os.Getwd()
					project = findProject(cwd)
				}
				if project == "" {
					fmt.Fprintln(c.Out, "h7 tidy: REFUSED  no project folder (a folder with HaloCeHD and toolchain) above here; pass --project DIR")
					return ExitRefused
				}
				project, _ = filepath.Abs(project)
				switch {
				case restore != "":
					orig, err := restoreTrash(project, restore)
					if err != nil {
						fmt.Fprintf(c.Out, "h7 tidy: REFUSED  %v\n", err)
						return ExitRefused
					}
					fmt.Fprintf(c.Out, "h7 tidy: restored %s\n", orig)
					return ExitPass
				case list:
					for _, it := range listTrash(project) {
						fmt.Fprintf(c.Out, "%s/%s\t%s\t%s\t%s\n", it.Day, it.Name, humanBytes(it.Size), it.Orig, it.Rule)
					}
					return ExitPass
				}
				rules, err := parseTidyRules(tidyTable)
				if err != nil {
					fmt.Fprintf(c.Out, "h7 tidy: TOOL  %v\n", err)
					return ExitTool
				}
				if gateDir == "" {
					if h, err := os.UserHomeDir(); err == nil {
						gateDir = filepath.Join(h, ".cache", "halo720-gate", "wt")
					}
				}
				if !noNice && !dry {
					lowerPriority()
				}
				cwd, _ := os.Getwd()
				t := &tidy{Project: project, Repo: filepath.Join(project, "HaloCeHD"), GateDir: gateDir, Now: clk.Now(), Dry: dry,
					Rules: rules, Cwd: cwd, Ticket: ghTicketState(cmp.Or(repoName, originRepo(filepath.Join(project, "HaloCeHD"))))}
				if !dry {
					release, ok := lockTidy(project, t.Now, budget+time.Minute)
					if !ok {
						fmt.Fprintln(c.Out, "h7 tidy: another tidy is running (agent/.h7tidy.lock); nothing done")
						return ExitPass
					}
					defer release()
				}
				ctx, cancel := context.WithTimeout(context.Background(), budget)
				defer cancel()
				t.run(ctx)
				cut := ctx.Err() != nil
				gc := ""
				if !dry && !noGC && !cut {
					gc = runXbxGC(ctx, project)
				}
				return t.report(c.Out, verbose || dry, cut, gc)
			}
		},
	})
}

func findProject(dir string) string {
	for d := dir; d != ""; {
		repo := filepath.Join(d, "HaloCeHD")
		_, eTC := os.Stat(filepath.Join(d, "toolchain"))
		_, eGit := os.Stat(filepath.Join(repo, ".git"))
		_, eAgents := os.Stat(filepath.Join(repo, "AGENTS.md"))
		if eTC == nil && (eGit == nil || eAgents == nil) {
			return d
		}
		p := filepath.Dir(d)
		if p == d {
			break
		}
		d = p
	}
	return ""
}

func ghTicketState(repo string) func(context.Context, int) (string, error) {
	return func(ctx context.Context, n int) (string, error) {
		so, _, err := runCmd(ctx, "", nil, "gh", "issue", "view", strconv.Itoa(n), "-R", repo, "--json", "state", "-q", ".state")
		if err != nil {
			return "", err
		}
		return strings.TrimSpace(string(so)), nil
	}
}

func runXbxGC(ctx context.Context, project string) string {
	exe := filepath.Join(project, "toolchain", "bin", "xbx.exe")
	if _, err := os.Stat(exe); err != nil {
		return "xbx gc skipped (no xbx.exe)"
	}
	if _, _, err := runCmd(ctx, project, nil, exe, "gc", "--no-console"); err != nil {
		return "xbx gc FAILED (" + shortErr(err) + ")"
	}
	return "xbx gc ok"
}

func humanBytes(n int64) string {
	switch {
	case n >= 1<<30:
		return fmt.Sprintf("%.1f GB", float64(n)/(1<<30))
	case n >= 1<<20:
		return fmt.Sprintf("%.1f MB", float64(n)/(1<<20))
	case n >= 1<<10:
		return fmt.Sprintf("%.0f KB", float64(n)/(1<<10))
	}
	return fmt.Sprintf("%d B", n)
}

// report prints the one result line and, when asked, the per-rule table and every item.
func (t *tidy) report(out io.Writer, detail, cut bool, gc string) int {
	type agg struct {
		n    int
		size int64
	}
	byVerb := map[string]agg{}
	byKind := map[string]agg{}
	unsaved := 0
	for _, a := range t.Acts {
		v := byVerb[a.Verb]
		v.n++
		v.size += a.Size
		byVerb[a.Verb] = v
		k := byKind[a.Kind+" "+a.Verb]
		k.n++
		k.size += a.Size
		byKind[a.Kind+" "+a.Verb] = k
		if strings.HasPrefix(a.Why, "UNSAVED") {
			unsaved++
		}
	}
	part := func(verb, label string) string {
		if a := byVerb[verb]; a.n > 0 {
			return fmt.Sprintf("%s %d (%s)", label, a.n, humanBytes(a.size))
		}
		return ""
	}
	var parts []string
	for _, p := range []string{part("trash", "trashed"), part("remove", "work folders removed"), part("rotate", "rotated"), part("expire", "trash expired")} {
		if p != "" {
			parts = append(parts, p)
		}
	}
	if a := byVerb["keep"]; a.n > 0 {
		parts = append(parts, fmt.Sprintf("kept %d (%d with unsaved work)", a.n, unsaved))
	}
	if a := byVerb["busy"]; a.n > 0 {
		parts = append(parts, fmt.Sprintf("busy %d", a.n))
	}
	if len(parts) == 0 {
		parts = append(parts, "nothing to do")
	}
	head := "h7 tidy: DONE  "
	if t.Dry {
		head = "h7 tidy: DRY RUN, nothing changed; would do:  "
	}
	line := head + strings.Join(parts, ", ")
	if gc != "" {
		line += "; " + gc
	}
	if cut {
		line += "; STOPPED at the time budget (a partial run is safe)"
	}
	fmt.Fprintln(out, line)
	acts := append([]tidyAct(nil), t.Acts...)
	sort.SliceStable(acts, func(i, j int) bool {
		if acts[i].Kind != acts[j].Kind {
			return acts[i].Kind < acts[j].Kind
		}
		if acts[i].Verb != acts[j].Verb {
			return acts[i].Verb < acts[j].Verb
		}
		return acts[i].Path < acts[j].Path
	})
	if detail {
		keys := slices.Sorted(maps.Keys(byKind))
		fmt.Fprintln(out, "per rule:")
		for _, k := range keys {
			fmt.Fprintf(out, "  %-14s %4d  %s\n", k, byKind[k].n, humanBytes(byKind[k].size))
		}
		fmt.Fprintln(out, "items (rule, verdict, path, size, why):")
		for _, a := range acts {
			fmt.Fprintf(out, "  %s\t%s\t%s\t%s\t%s\n", a.Kind, a.Verb, a.Path, humanBytes(a.Size), a.Why)
		}
	}
	if !t.Dry {
		var b strings.Builder
		for _, a := range acts {
			fmt.Fprintf(&b, "%s\t%s\t%s\t%d\t%s\t%s\n", t.Now.Format(time.RFC3339), a.Kind, a.Verb, a.Size, a.Path, a.Why)
		}
		if len(acts) > 0 {
			os.WriteFile(filepath.Join(t.Project, "agent", "tidy_last.tsv"), []byte(b.String()), 0o644)
		}
	}
	return ExitPass
}
