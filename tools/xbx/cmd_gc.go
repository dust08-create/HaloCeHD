package main

import (
	"bytes"
	"flag"
	"fmt"
	"os"
	"os/exec"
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
images on the console and the newest 10 per flavour), syms (the kept symbol copies: 200 MB / 90 days).

Never deleted: anything outside those folders (and outside the project and agent folders), any path with a
keep/, .git or .claude part (case-insensitive), a folder that holds a keep/ folder, agent/scenes.local.tsv,
the owner log, seat.lock, config.json, anything in git. Screenshots and builds are always HaloCeHD/screenshots
and HaloCeHD/builds (gitignored): XBX_SHOTS and XBX_BUILDS are not cleaned. Builds on the console (agent/xbx_console_tags.json:
dev, good, test, by build tag and by file name) and the proven tags are kept. Before a build that was ever
deployed is deleted its .nm and .map are copied to agent/syms/TAG/; a never-deployed build goes without a copy.
The syms rule then caps agent/syms by size (200 MB) and age (90 days); it never deletes the console and
proven tags, a copy made in the same run, or a deployed tag's symbols while they are the only copy (its build is gone). To keep a file as evidence: xbx keep PATH --note "why".

Console half (#700, D-proc-216): when this ticket holds the seat, gc also sweeps the console's disk (it needs a live link). It
lists the game root and flags every entry that is neither in the PC mirror (Halo 720p/) nor in the allowlist (boot chain, owned
folders): the strays are listed, never deleted, and the run exits 1. It moves the old dev writers' files (scene_NAME.bin,
telemNNNN.bin, recNNNN.inp, burst/, halo_hd.ini.old) into D:\h720dev\{scenes,telem,rec,burst,boot}, deletes orphan .tmp files,
holds every h720dev folder to its cap, oldest first (a scene named in data/scenes.tsv or agent/scenes.local.tsv is never rotated
away), and drops the oldest dev files while the disk has under 64 MiB free. Caps: scenes 32, telem 20, rec 20, burst 6 folders,
boot 4, xbx 64 entries / 256 MiB.

Arguments:
  --dry-run       list what would go or move, change nothing
  --kind K        only this PC kind (no console sweep unless --console)
  --console       sweep the console (refused without the seat); the default when the seat is held
  --no-console    PC outputs only
  --wipe-scratch  console sweep: empty h720dev/xbx too (seat release does)

Example:
  xbx gc --dry-run
  xbx --json gc --kind shots
  xbx --ticket 700 gc --console

Exit codes: 0 done (also when nothing was over a cap); 1 a rule table or folder could not be read, a delete failed, or the console's game root holds a stray; 2 refused (unknown kind, or --console without the seat); 3 console down (--console).`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			dry := fs.Bool("dry-run", false, "list, delete nothing")
			kind := fs.String("kind", "", "only this kind")
			con := fs.Bool("console", false, "also sweep the console's disk (needs the seat); the default does it when this ticket holds the seat")
			noCon := fs.Bool("no-console", false, "PC outputs only")
			wipe := fs.Bool("wipe-scratch", false, "with the console sweep: empty h720dev/xbx too (seat release does)")
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, _ []string) int {
				code := c.gcPC(*dry, *kind)
				if *noCon || (*kind != "" && !*con) {
					return code
				}
				if !*con {
					if _, ok := c.seatHeld(); !ok { // no seat: the PC part alone, said so
						c.Errorf("xbx: console sweep skipped (this ticket does not hold the seat); xbx --ticket N seat take, then xbx gc --console\n")
						return code
					}
				}
				s, rc := c.Open(*bind)
				if s == nil {
					if code == ExitOK {
						code = rc
					}
					return code
				}
				defer s.Close()
				if rc := c.consoleSweep(s, SweepOpts{Dry: *dry, Wipe: *wipe}); rc != ExitOK && code == ExitOK {
					code = rc
				}
				return code
			}
		},
	})
}

// gcPC is the PC half of xbx gc.
func (c *Ctx) gcPC(dryRun bool, kindName string) int {
	dry, kind := &dryRun, &kindName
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

func init() {
	register(&Cmd{
		Name:    "keep",
		Short:   "pin a file or folder as evidence: gc never touches it",
		Summary: "move PATH into agent/keep/ with a note; xbx gc never deletes there",
		Usage:   `xbx keep PATH --note "why"`,
		Help: `
Moves a screenshot, pull or capture (a file or a whole folder) out of the cleaned folders into agent/keep/
and records when, from where and why in agent/keep/keep.tsv. Use it for evidence a ticket needs.
PATH must be a file or folder inside an evidence folder: screenshots, telem, crash, ram or builds (never the
folder itself, never agent/ or the log, syms, a .git path, a git-tracked file, or a path git cannot be asked about); an existing kept file is never overwritten; if keep.tsv cannot be written nothing moves.
The note is required.

Arguments:
  PATH      the file or folder to keep
  --note T  why it is kept (one line)

Example:
  xbx keep HaloCeHD/screenshots/xbx_651_20261208_101500_000_01.png --note "water pass visible"

Exit codes: 0 kept (the new path is printed); 1 the move failed; 2 refused (no note, not inside a cleaned
output folder, tracked by git, already under keep/, no such path).`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			note := fs.String("note", "", "why it is kept")
			return func(c *Ctx, pos []string) int {
				if len(pos) != 1 {
					return c.Refuse("usage", "want PATH (see: xbx keep --help)", nil)
				}
				if strings.TrimSpace(*note) == "" {
					return c.Refuse("no-note", `a kept file needs a reason: --note "why"`, nil)
				}
				return c.keepPath(pos[0], *note)
			}
		},
	})
}

// keepPath pins path: it must lie inside a cleaned folder (a gc rule's folder, below it, never the
// folder itself), pass the same safety rules as a delete, and not be tracked by git. It goes to
// agent/keep/ under a name that does not exist yet; keep.tsv is opened before the move and a
// failed write moves the file back.
func (c *Ctx) keepPath(arg, note string) int {
	src, err := filepath.Abs(arg)
	if err != nil {
		return c.Refuse("bad-path", err.Error(), nil)
	}
	fi, err := os.Lstat(src)
	if err != nil {
		return c.Refuse("no-such-path", src+" does not exist", nil)
	}
	a, err := agentDir()
	if err != nil {
		return c.Fail(err.Error())
	}
	kd := filepath.Join(a, "keep")
	if isUnder(kd, src) {
		return c.Refuse("already-kept", src+" is already under agent/keep", nil)
	}
	rules, err := loadGCRules()
	if err != nil {
		return c.Fail(err.Error())
	}
	roots := gcRoots()
	allowed := false
	for _, r := range rules {
		// only the evidence folders: never the log's agent/ folder, a rotate rule, or syms
		if keepKinds[r.Kind] && r.Mode != "rotate" && isUnder(r.Dir, src) && gcSafe(roots, r.Dir, src) {
			allowed = true
		}
	}
	if !allowed {
		return c.Refuse("not-an-output", "PATH must be a file or folder inside one of the cleaned output folders (see xbx gc --dry-run for the list); sources, roots, .git and anything else are never moved", nil)
	}
	if tracked, err := gitTracked(src, fi.IsDir()); err != nil {
		return c.Refuse("git-unknown", "cannot tell whether git tracks "+src+": "+err.Error(), nil)
	} else if tracked {
		return c.Refuse("tracked", src+" is tracked by git: not an output", nil)
	}
	if err := os.MkdirAll(kd, 0o755); err != nil {
		return c.Fail(err.Error())
	}
	f, err := os.OpenFile(filepath.Join(kd, "keep.tsv"), os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o644)
	if err != nil {
		return c.Fail("keep.tsv cannot be written, nothing was moved: " + err.Error())
	}
	defer f.Close()
	now := time.Now()
	stem := now.Format("20060102_150405.000") + "_" + filepath.Base(src)
	dst := filepath.Join(kd, stem)
	for i := 2; exists(dst); i++ { // never overwrite a kept file
		dst = filepath.Join(kd, fmt.Sprintf("%s_%d", stem, i))
	}
	if err := os.Rename(src, dst); err != nil {
		return c.Fail("move failed: " + err.Error())
	}
	line := strings.Join([]string{now.Format(time.RFC3339), clean(c.Ticket), clean(src), clean(dst), clean(note)}, "\t") + "\n"
	if _, err := f.WriteString(line); err != nil {
		if rerr := os.Rename(dst, src); rerr != nil {
			return c.Fail(fmt.Sprintf("keep.tsv write failed (%v) and the file could not be moved back: it is at %s", err, dst))
		}
		return c.Fail("keep.tsv cannot be written, the file was moved back: " + err.Error())
	}
	c.Detail = "kept " + filepath.Base(src)
	c.Emit(map[string]any{"ok": true, "from": src, "kept": dst, "note": note}, fmt.Sprintf("kept: %s\n(gc never deletes under agent/keep/)\n", dst))
	return ExitOK
}

// gitTracked says whether git tracks path (or, for a folder, anything in it). No git, or not in a
// repository, means not tracked.
// A path outside any repository (git says "not a git repository") cannot be tracked; any other git
// error (no git, a broken repo) is returned and keep refuses.
func gitTracked(path string, isDir bool) (bool, error) {
	dir := filepath.Dir(path)
	if isDir {
		dir = path
	}
	var errb bytes.Buffer
	cmd := exec.Command("git", "-C", dir, "rev-parse", "--is-inside-work-tree")
	cmd.Stderr = &errb
	if err := cmd.Run(); err != nil {
		if strings.Contains(errb.String(), "not a git repository") {
			return false, nil
		}
		return false, fmt.Errorf("git: %v %s", err, strings.TrimSpace(errb.String()))
	}
	out, err := exec.Command("git", "-C", dir, "ls-files", "--", path).Output()
	if err != nil {
		return false, err
	}
	return len(strings.TrimSpace(string(out))) > 0, nil
}

var keepKinds = map[string]bool{"shots": true, "telem": true, "crash": true, "ram": true, "builds": true}
