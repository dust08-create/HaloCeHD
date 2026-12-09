package main

import (
	"flag"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"
)

func init() {
	register(&Cmd{
		Name:    "gc",
		Short:   "clean xbx's own outputs now (screenshots, pulls, builds, log)",
		Summary: "garbage-collect xbx's outputs by the caps in data/gc.tsv; --dry-run lists, deletes nothing",
		Usage:   "xbx gc [--dry-run] [--kind KIND]",
		Help: `
xbx cleans its own outputs as it writes them (no script, no scheduled task): every command that writes an
output checks that output's caps, at most once a minute, and deletes the oldest first. This command runs
every kind now and prints what it freed. The caps are the table tools/xbx/data/gc.tsv (per kind: folder,
byte cap, age cap, newest-N kept). Kinds: shots (screenshots), telem and crash (pulls), ram (captures),
log (agent/xbx.log.tsv, rotated, 2 old copies kept), builds (every build tag but the proven ones, the newest
images on the console and the newest 10 per flavour), syms (the kept symbol copies, same rule).

Never deleted: anything outside those folders, anything under a keep/ folder, agent/scenes.local.tsv, the
owner log, anything in git. To keep a file as evidence: xbx keep PATH --note "why".

Arguments:
  --dry-run   list what would go, delete nothing
  --kind K    only this kind

Example:
  xbx gc --dry-run
  xbx --json gc --kind shots

Exit codes: 0 done (also when nothing was over a cap); 1 a rule table or folder could not be read, or a delete failed; 2 refused (unknown kind).`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			dry := fs.Bool("dry-run", false, "list, delete nothing")
			kind := fs.String("kind", "", "only this kind")
			return func(c *Ctx, _ []string) int {
				rules, err := loadGCRules()
				if err != nil {
					return c.Fail(err.Error())
				}
				if *kind != "" {
					found := false
					var names []string
					for _, r := range rules {
						names = append(names, r.Kind)
						found = found || r.Kind == *kind
					}
					if !found {
						return c.Refuse("bad-kind", fmt.Sprintf("no output kind %q (have: %s)", *kind, strings.Join(names, ", ")), nil)
					}
				}
				now := time.Now()
				rs := gcAll(rules, *kind, *dry, now)
				var kinds []string
				for _, r := range rs {
					kinds = append(kinds, r.Kind)
				}
				if !*dry {
					gcMark(kinds, now)
				}
				verb := "freed"
				if *dry {
					verb = "would free"
				}
				var b strings.Builder
				failed := 0
				var before, freed int64
				for _, r := range rs {
					failed += r.Failed
					before += r.BytesBefore
					freed += r.BytesFreed
					fmt.Fprintf(&b, "%-7s before %9s (%d items)   %s %9s (%d items)   after %9s   %s\n", r.Kind, humanSize(r.BytesBefore), r.UnitsBefore, verb, humanSize(r.BytesFreed), r.UnitsFreed, humanSize(r.BytesAfter), r.Dir)
					for _, n := range r.Notes {
						fmt.Fprintf(&b, "        %s\n", n)
					}
					if *dry {
						for i, n := range r.Names {
							if i == 8 {
								fmt.Fprintf(&b, "        ... and %d more\n", len(r.Names)-8)
								break
							}
							fmt.Fprintf(&b, "        %s\n", n)
						}
					}
				}
				if len(rs) == 0 {
					b.WriteString("no output folder to clean\n")
				}
				fmt.Fprintf(&b, "total: before %s, %s %s\n", humanSize(before), verb, humanSize(freed))
				c.Detail = fmt.Sprintf("%s %d bytes dry=%v", verb, freed, *dry)
				code := ExitOK
				if failed > 0 {
					code = ExitFailed
					fmt.Fprintf(&b, "%d item(s) could not be deleted (in use?)\n", failed)
				}
				c.Emit(map[string]any{"ok": code == ExitOK, "dry_run": *dry, "kinds": rs, "bytes_before": before, "bytes_freed": freed}, b.String())
				return code
			}
		},
	})

	register(&Cmd{
		Name:    "keep",
		Short:   "pin a file or folder as evidence: gc never touches it",
		Summary: "move PATH into agent/keep/ with a note; xbx gc never deletes there",
		Usage:   `xbx keep PATH --note "why"`,
		Help: `
Moves a screenshot, pull or capture (a file or a whole folder) out of the cleaned folders into agent/keep/
and records when, from where and why in agent/keep/keep.tsv. Use it for evidence a ticket needs.
PATH must be inside the project folder. The note is required.

Arguments:
  PATH      the file or folder to keep
  --note T  why it is kept (one line)

Example:
  xbx keep HaloCeHD/screenshots/xbx_651_20261208_101500_000_01.png --note "water pass visible"

Exit codes: 0 kept (the new path is printed); 1 the move failed; 2 refused (no note, not inside the project,
already under keep/, no such path).`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			note := fs.String("note", "", "why it is kept")
			return func(c *Ctx, pos []string) int {
				if len(pos) != 1 {
					return c.Refuse("usage", "want PATH (see: xbx keep --help)", nil)
				}
				if strings.TrimSpace(*note) == "" {
					return c.Refuse("no-note", `a kept file needs a reason: --note "why"`, nil)
				}
				src, err := filepath.Abs(pos[0])
				if err != nil {
					return c.Refuse("bad-path", err.Error(), nil)
				}
				if !exists(src) {
					return c.Refuse("no-such-path", src+" does not exist", nil)
				}
				root, err := projectRoot()
				if err != nil {
					return c.Fail(err.Error())
				}
				a, err := agentDir()
				if err != nil {
					return c.Fail(err.Error())
				}
				if !isUnder(root, src) && !isUnder(a, src) {
					return c.Refuse("outside", "PATH must be inside the project folder", nil)
				}
				kd := filepath.Join(a, "keep")
				if isUnder(kd, src) {
					return c.Refuse("already-kept", src+" is already under agent/keep", nil)
				}
				if err := os.MkdirAll(kd, 0o755); err != nil {
					return c.Fail(err.Error())
				}
				now := time.Now()
				dst := filepath.Join(kd, now.Format("20060102_150405")+"_"+filepath.Base(src))
				if err := os.Rename(src, dst); err != nil {
					return c.Fail("move failed: " + err.Error())
				}
				line := strings.Join([]string{now.Format(time.RFC3339), clean(c.Ticket), clean(src), clean(dst), clean(*note)}, "\t") + "\n"
				if f, err := os.OpenFile(filepath.Join(kd, "keep.tsv"), os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o644); err == nil {
					f.WriteString(line)
					f.Close()
				}
				c.Detail = "kept " + filepath.Base(src)
				c.Emit(map[string]any{"ok": true, "from": src, "kept": dst, "note": *note}, fmt.Sprintf("kept: %s\n(gc never deletes under agent/keep/)\n", dst))
				return ExitOK
			}
		},
	})
}
