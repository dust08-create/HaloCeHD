package main

import (
	"errors"
	"sort"
)

func init() {
	register(&Cmd{
		Name:  "rm",
		Short: "delete files or folders on the console disk",
		Usage: "xbx --ticket N rm [-d | -r] PATH...",
		Help: `
Deletes files or folders on the console (refuses protected stock/boot files; saves/ requires --delete-saves).

Arguments:
  -r              remove directory recursively
  --delete-saves  allow deleting under saves/

Example:
  xbx --ticket 630 rm h720dev/xbx/old.xbe

Exit codes: 0 deleted; 1 failed; 2 refused; 3 console down.`,
		Setup: func(fs xfs) xrun {
			dir := fs.Bool("d", false, "PATH is an empty folder")
			rec := fs.Bool("r", false, "delete a folder's contents too")
			saves := fs.Bool("delete-saves", false, "allow a delete in the saves folder (the player's saves)")
			return func(c *Ctx, pos xss) int {
				if len(pos) == 0 {
					return c.Refuse("usage", "give at least one PATH (see: xbx rm --help)")
				}
				var names xss
				for _, p := range pos {
					n := normRemote(p)
					if n == "" {
						return c.Refuse("bad-name", "refusing to delete the root of the disk")
					}
					if err := checkRemoteName(n); err != nil {
						return c.RefuseErr("bad-name", err)
					}
					if isSavesPath(n) && !*saves {
						return c.RefuseErr("saves-protected", errSavesProtected(n))
					}
					names = append(names, n)
				}
				return c.withSession(func(s *Session) int {
					s.AllowSaves = *saves
					code := ExitOK
					var b xsb
					var rows []M
					del := func(path string, isDir bool) error {
						err := s.Rm(path, isDir, s.Soon())
						row := M{"path": path, "dir": isDir, "ok": err == nil}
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
							xfp(&b, "%s: %s\n", path, msg)
						} else {
							xfp(&b, "deleted %s\n", path)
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
								xfp(&b, "%s: %v\n", n, err)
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
								xfp(&b, "%s: left alone, not deleted: %v\n", n, guard)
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
					c.Detail = xsp("%d paths", len(names))
					c.Emit(M{"ok": code == ExitOK, "results": rows}, b.String())
					return code
				})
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
