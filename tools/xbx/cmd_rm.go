package main

import (
	"errors"
	"flag"
	"fmt"
	"sort"
	"strings"
)

func init() {
	register(&Cmd{
		Name:    "rm",
		Short:   "delete files or folders on the console disk",
		Summary: "delete files (or folders) on the console's disk; the boot chain and the game's own files are protected",
		Usage:   "xbx --ticket N rm [-d | -r] PATH...",
		Help: `
Deletes each PATH on the console. The console refuses (status "protected name") the game's own
folders and files (maps, bink, xdemos, _resources, default.*, test.xbe, fanart.jpg, icon.png) and,
for rm, the boot chain and its settings (dev.xbe, good.xbe, rescue.xbe, halo_hd.ini, ini.old,
h720boot.flg, crash.log) in the root folder. A delete cannot be undone.

Arguments:
  -d   PATH is an empty folder
  -r   PATH is a folder: delete everything below it (files, then folders, deepest first), then it
  --delete-saves  allow a delete in the saves folder (saves/, the player's profiles and campaign saves). Without it xbx refuses
                   any delete of saves or of anything inside it, here and in every cleanup (#778)

Example:
  xbx --ticket 630 rm xlt/old.bin
  xbx --ticket 630 rm -r xlt

The console runs ONE job at a time: this waits for a held transfer to end (60 s without progress).

A folder given without -d or -r fails with 0xc00000ba; the error then says "use -r for a folder".

Exit codes: 0 all deleted; 1 the console refused or failed one (the rest are still tried); 2 refused (bad name, no seat); 3 console down.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			dir := fs.Bool("d", false, "PATH is an empty folder")
			rec := fs.Bool("r", false, "delete a folder's contents too")
			saves := fs.Bool("delete-saves", false, "allow a delete in the saves folder (the player's saves)")
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, pos []string) int {
				if len(pos) == 0 {
					return c.Refuse("usage", "give at least one PATH (see: xbx rm --help)", nil)
				}
				var names []string
				for _, p := range pos {
					n := normRemote(p)
					if n == "" {
						return c.Refuse("bad-name", "refusing to delete the root of the disk", nil)
					}
					if err := checkRemoteName(n); err != nil {
						return c.Refuse("bad-name", err.Error(), nil)
					}
					if isSavesPath(n) && !*saves {
						return c.Refuse("saves-protected", errSavesProtected(n).Error(), nil)
					}
					names = append(names, n)
				}
				s, rc := c.Open(*bind)
				if s == nil {
					return rc
				}
				defer s.Close()
				s.AllowSaves = *saves
				code := ExitOK
				var b strings.Builder
				var rows []map[string]any
				del := func(path string, isDir bool) error {
					err := s.Rm(path, isDir, s.Soon())
					row := map[string]any{"path": path, "dir": isDir, "ok": err == nil}
					if err != nil {
						if errorsIsDown(err) {
							return err
						}
						code = ExitFailed
						msg := err.Error()
						if h := rmDirHint(err, isDir); h != "" {
							msg += " (" + h + ")"
						}
						row["error"] = msg
						fmt.Fprintf(&b, "%s: %s\n", path, msg)
					} else {
						fmt.Fprintf(&b, "deleted %s\n", path)
					}
					rows = append(rows, row)
					return nil
				}
				for _, n := range names {
					if *rec {
						es, err := s.Walk(n, s.Soon())
						if err != nil {
							if errorsIsDown(err) {
								return c.Fatal(s, err)
							}
							code = ExitFailed
							fmt.Fprintf(&b, "%s: %v\n", n, err)
							continue
						}
						var guard error
						for _, e := range es {
							if guard == nil && !*saves && isSavesPath(e.Path) {
								guard = errSavesProtected(e.Path)
							}
						}
						if guard != nil { // nothing of the tree is deleted: a half-deleted tree is worse than none
							code = ExitFailed
							fmt.Fprintf(&b, "%s: left alone, not deleted: %v\n", n, guard)
							continue
						}
						sort.Slice(es, func(i, j int) bool { return len(es[i].Path) > len(es[j].Path) }) // deepest first
						for _, e := range es {
							if err := del(e.Path, e.Dir); err != nil {
								return c.Fatal(s, err)
							}
						}
					}
					if err := del(n, *dir || *rec); err != nil {
						return c.Fatal(s, err)
					}
				}
				c.Detail = fmt.Sprintf("%d paths", len(names))
				c.Emit(map[string]any{"ok": code == ExitOK, "results": rows}, b.String())
				return code
			}
		},
	})
}

// stFileIsADirectory is the console's answer to a file delete aimed at a folder.
const stFileIsADirectory = 0xC00000BA

// rmDirHint is the hint for a delete of a folder without -d / -r ("" for any other failure).
func rmDirHint(err error, isDir bool) string {
	var je *JobError
	if !isDir && errors.As(err, &je) && je.Status == stFileIsADirectory {
		return "use -r for a folder (or -d for an empty one)"
	}
	return ""
}
