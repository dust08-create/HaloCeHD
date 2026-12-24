package main

func init() {
	register(&Cmd{
		Name:  "ls",
		Short: "list a folder on the console disk",
		Usage: "xbx --ticket N ls [-R] [PATH]",
		Help: `
Lists a console directory under D:\ (-R recurses).
Example: xbx --ticket 630 ls -R h720dev
Exit codes: 0 listed; 1 failed; 2 refused; 3 console down.`,
		Setup: func(fs xfs) xrun {
			rec := fs.Bool("R", false, "recurse")
			return func(c *Ctx, pos xss) int {
				if len(pos) > 1 {
					return c.Refuse("usage", "ls takes one PATH (see: xbx ls --help)")
				}
				path, err := checkRemote(xjoin(pos, ""), true)
				if err != nil {
					return c.RefuseErr("bad-name", err)
				}
				return c.withSession(func(s *Session) int {
					ls := s.Ls
					if *rec {
						ls = s.Walk
					}
					es, err := ls(path, s.Soon())
					if err != nil {
						return c.Fatal(s, err)
					}
					var b xsb
					for _, e := range es {
						d := " "
						if e.Dir {
							d = "d"
						}
						xfp(&b, "%10d  %-19s %s %s\n", e.Size, e.MTime, d, e.Path)
					}
					xfp(&b, "%d entries\n", len(es))
					c.Detail = xsp("%d entries", len(es))
					c.Emit(M{"ok": true, "path": path, "entries": es}, b.String())
					return ExitOK
				})
			}
		},
	})
}
