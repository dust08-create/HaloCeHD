package main

import (
	"errors"
	"flag"
	"fmt"
	"strings"
	"time"
)

func init() {
	register(&Cmd{
		Name:    "fstest",
		Short:   "run the file-system test in a scratch folder (dev build)",
		Summary: "create, grow, overwrite, truncate, rename, move and delete in a scratch folder, every step checked by the console itself",
		Usage:   "xbx --ticket N fstest [--root PATH] [--keep] [--seed N] [--expect-refused | --cleanup] [--wait D]",
		Help: `
Starts the console's own file-system test (#780, dev build only: src/dev/xl/xf.c, a job of the worker thread that serves
xbx disk jobs, never run in the frame). It runs the steps of the level 2 review in ONE scratch folder and checks each
by itself: the status of every call, the size, every byte against a seeded pattern, and the folder listing. The first
unexpected result stops the run and leaves everything as it is. One line per step: status, time, ok / FAIL.

The steps: 1 create folders and an empty file; 2 write 5,000 bytes and read back; 3 append 40,000; 4 overwrite 3,000
bytes at two odd offsets across a cluster border; 5 truncate to one cluster, to 0, rewrite 100 bytes; 6 rename in place;
7 replace-rename (b over c, with the kernel's replace flag); 8 move a file to another folder; 9 rename a folder in place;
10 move a folder to another parent (0xC00000D4 on our kernel is right, success is right on another kernel); 11 directory
growth: enough empty files to pass one cluster of entries (300 at 16 KB clusters), listed, deleted; 12 (with --keep) two
small files stay; 13 delete all, listing empty.

Where: the console takes only a folder below h720dev/xbx/ of the game folder, or Z:/h720fs/ (the level 1 rehearsal on
the cache partition Z). Any other name is refused here and again by the console: never saves, default.xbe, C or E. The
scratch folder must not exist yet (only "file not found" / "path not found" count as not existing). Without --root the
folder is h720dev/xbx/fstest. Missing parent folders (h720dev, xbx, h720fs) are created and stay. Step 1 writes a marker
file (fstest.mrk, with the seed) into the folder: --cleanup needs it.

Write levels of the kernel under test: level 1 already allows the cache partitions X, Y and Z and refuses the game
partition; level 2 allows the game partition too. So the full list on Z runs at level 1 with no poke, and the refusal
(--expect-refused) can only be seen on the game partition (h720dev/xbx/...) at level 1. On Z at level 1 --expect-refused
fails (the create works): the folder it just made is removed again.

Arguments:
  --root PATH      the scratch folder (h720dev/xbx/NAME, or Z:/h720fs/NAME; at most three parts below the fixed folder)
  --keep           step 12: leave keep/k1 (6,000 bytes) and keep/k2 (700 bytes) and print their crc32, to read back after
                   a restart (xbx hash ROOT/keep/k1) and on the host kernel; delete the rest, not the folder
  --seed N         the pattern seed (default 1)
  --expect-refused the create of the scratch folder must FAIL and nothing may appear; passes when it does. The folder must
                   not exist first. Meaningful on the game partition at level 1 (see above)
  --cleanup        delete the scratch folder tree a stopped run left, also on Z:. Refused unless the marker file is there;
                   it deletes only names the test creates (s keep tmp a b c t u k1 k2 fstest.mrk fNNNN): any other name
                   stops it, is named, and nothing more is deleted
  --wait D         give up after D (default 10m; step 11 makes 300+ files, each with its flushes). Then the job is told to
                   end and the command says what to do next

Example:
  xbx --ticket 780 fstest --root Z:/h720fs/t1 --keep                  (whole list on Z, level 1, no poke)
  xbx --ticket 780 fstest --root h720dev/xbx/fstest --expect-refused  (at level 1: the game partition refuses)
  xbx --ticket 780 fstest --root h720dev/xbx/fstest --keep            (at level 2)
  xbx --ticket 780 fstest --root Z:/h720fs/t1 --cleanup               (after a stop, or to remove the kept files)

The console runs ONE job at a time: this waits for a held transfer to end (60 s without progress). The result of a
stopped run: the step lines up to the failure, the failing step with what was wrong, exit 1.

Exit codes: 0 every step passed (with --expect-refused: the create was refused); 1 a step failed or the console failed the job;
2 refused (bad scratch name, no seat); 3 console down.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			root := fs.String("root", "h720dev/xbx/fstest", "scratch folder")
			keep := fs.Bool("keep", false, "keep two small files")
			seed := fs.Uint("seed", 1, "pattern seed")
			refused := fs.Bool("expect-refused", false, "the create must be refused (write level 1)")
			clean := fs.Bool("cleanup", false, "delete the scratch folder tree")
			wait := fs.Duration("wait", 10*time.Minute, "give up after")
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, pos []string) int {
				if len(pos) != 0 {
					return c.Refuse("usage", "fstest takes no PATH argument (use --root); see: xbx fstest --help", nil)
				}
				if *refused && (*clean || *keep) {
					return c.Refuse("usage", "--expect-refused stands alone (it creates nothing)", nil)
				}
				name, err := fsTestRoot(*root)
				if err != nil {
					return c.Refuse("bad-root", err.Error(), nil)
				}
				s, rc := c.Open(*bind)
				if s == nil {
					return rc
				}
				defer s.Close()
				flags := uint32(0)
				if *refused {
					flags |= 1
				}
				if *keep {
					flags |= 2
				}
				if *clean {
					flags |= 4
				}
				id := jobID()
				deadline := time.Now().Add(*wait)
				err = s.X.Submit(id, jobFsTest, flags, uint32(*seed), []string{name}, s.Bulk, deadline)
				var r *JobRes
				if err == nil {
					r, err = s.X.WaitJob(id, false, s.Bulk, deadline)
				}
				var data []byte
				var je *JobError
				switch {
				case err == nil:
					data = r.Data
				case errors.As(err, &je):
					data = je.Data
				case errors.Is(err, errTimeout) && r == nil:
					// the wait ran out (or the console went away): ask once, then end the job properly
					if _, perr := s.X.Poll(id, time.Now().Add(5*time.Second)); perr != nil {
						return c.Fatal(s, err)
					}
					s.X.JobEnd(id, time.Now().Add(5*time.Second))
					return c.Fail(fmt.Sprintf("fstest: the job did not finish within %s; it was told to end (it stops at the next step or after the call in progress). "+
						"Next: wait about a minute, then look with `xbx ls %s` (folders on D: only) and clean up with `xbx fstest --root %s --cleanup` (it needs the marker and deletes only the test's own names); "+
						"use --wait to allow more time", *wait, name, name))
				default:
					return c.Fatal(s, err)
				}
				recs := decodeFsRecs(data)
				var b strings.Builder
				rows := []map[string]any{}
				failed := false
				var kept []string
				for _, rec := range recs {
					text, ok := fsKindText(rec)
					switch rec.Kind {
					case 10:
						fmt.Fprintf(&b, "        bytes per cluster: %d\n", rec.Det)
						continue
					case 8:
						k := fmt.Sprintf("%s/keep/k%d", name, rec.Step)
						kept = append(kept, fmt.Sprintf("%s crc32 %08x size %d", k, rec.NT, rec.Det))
						rows = append(rows, map[string]any{"kept": k, "crc32": fmt.Sprintf("%08x", rec.NT), "size": rec.Det})
						continue
					}
					if rec.Step == 1 && *refused && rec.Kind == 0 {
						text = fmt.Sprintf("ok (the create was refused with %s, nothing appeared)", stText(rec.NT))
					}
					note := ""
					if rec.Kind == 11 {
						note = fmt.Sprintf(" (stopped at: %q)", fsTrailName(data))
					}
					if rec.Kind == 0 && rec.Step == 10 {
						if rec.Det == 1 {
							note = " (the folder MOVED: this kernel allows it; it was moved back)"
						} else {
							note = " (refused as expected)"
						}
					}
					if rec.Kind == 0 && rec.Step == 11 {
						note = fmt.Sprintf(" (%d files)", rec.Det)
					}
					fmt.Fprintf(&b, "step %2d  %-38s status %#010x  %6d ms  %s%s\n", rec.Step, fsStepNames[rec.Step], rec.NT, rec.MS, text, note)
					rows = append(rows, map[string]any{"step": rec.Step, "name": fsStepNames[rec.Step], "status": rec.NT, "ms": rec.MS, "kind": rec.Kind, "detail": rec.Det, "ok": ok})
					if !ok {
						failed = true
					}
				}
				if je != nil && !failed {
					failed = true
					fmt.Fprintf(&b, "the console failed the job: %s (v0 %d v1 %d)\n", stText(je.Status), je.V0, je.V1)
				}
				pass := !failed && err == nil && len(recs) > 0
				if pass {
					fmt.Fprintf(&b, "PASS: %d steps in %s\n", len(rows)-len(kept), name)
					for _, k := range kept {
						fmt.Fprintf(&b, "kept: %s\n", k)
					}
					if len(kept) > 0 && !fsZRoot(name) {
						fmt.Fprintf(&b, "read back later with: xbx hash %s/keep/k1 %s/keep/k2\n", name, name)
					}
				} else {
					fmt.Fprintf(&b, "FAIL: everything is left as it is; clean with: xbx fstest --root %s --cleanup\n", name)
				}
				c.Detail = name
				c.Emit(map[string]any{"ok": pass, "root": name, "steps": rows}, b.String())
				if pass {
					return ExitOK
				}
				return ExitFailed
			}
		},
	})
}
