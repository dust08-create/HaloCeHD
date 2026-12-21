package main

import (
	"path"
	"path/filepath"
)

func init() {
	register(&Cmd{
		Name:  "get",
		Short: "download files or a folder from the console disk",
		Usage: "xbx --ticket N get [--resume] REMOTE... LOCAL",
		Help: `
Downloads files or a folder from D:\ on the console to the PC.

Arguments:
  --resume   skip identical local files

Example:
  xbx --ticket 630 get h720dev/crash/CRASH.BIN crash.bin

Exit codes: 0 fetched; 1 failed; 2 refused; 3 console down.`,
		Setup: func(fs xfs) xrun {
			resume := fs.Bool("resume", false, "skip identical local files")
			return func(c *Ctx, pos xss) int {
				if len(pos) < 2 {
					return c.Refuse("usage", "want REMOTE... LOCAL (see: xbx get --help)")
				}
				remotes, local := pos[:len(pos)-1], pos[len(pos)-1]
				localDir := xsuf(local, "/") || xsuf(local, "\\")
				if fi, err := xst(local); err == nil && fi.IsDir() {
					localDir = true
				}
				var names xss
				for _, r := range remotes {
					if _, err := checkRemote(r, true); err != nil {
						return c.RefuseErr("bad-name", err)
					}
				}
				return c.withSession(func(s *Session) int {
					dest := map[string]string{}
					single := len(remotes) == 1 && !localDir
					for _, r := range remotes {
						n := normRemote(r)
						isDir, err := s.IsDir(n, s.Soon())
						if err != nil {
							return c.Fatal(s, err)
						}
						if isDir {
							es, err := s.Walk(n, s.Soon())
							if err != nil {
								return c.Fatal(s, err)
							}
							single = false
							for _, e := range es {
								if e.Dir {
									continue
								}
								rel := xtpre(xtpre(e.Path, n), "/")
								dest[e.Path] = pjoin(local, filepath.FromSlash(rel))
								names = append(names, e.Path)
							}
							continue
						}
						if n == "" {
							return c.Refuse("bad-name", "the root is a folder: name a file")
						}
						if single {
							dest[n] = local
						} else {
							dest[n] = pjoin(local, path.Base(n))
						}
						names = append(names, n)
					}
					if len(names) == 0 {
						return c.Fail("there is no file to fetch (empty folder?)")
					}
					res, err := s.GetFiles(names, dest, *resume)
					if err != nil {
						return c.TransferFail(s, err, "get")
					}
					var b xsb
					for _, k := range res.Skipped {
						xfp(&b, "skipped %s (the local copy is identical)\n", k)
					}
					if len(res.Files) > 0 {
						xfp(&b, "got %d files, %d bytes: %s\n", len(res.Files), res.Stats.Bytes, res.Stats.String())
					}
					return c.emitXfer(len(res.Files), res.Skipped, res.Stats, M{"files": res.Files}, &b)
				})
			}
		},
	})
}
