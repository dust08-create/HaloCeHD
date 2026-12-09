package main

import (
	"flag"
	"fmt"
	"strings"
)

func init() {
	register(&Cmd{
		Name:    "ls",
		Short:   "list a folder on the console disk",
		Summary: "list a folder on the console's disk (D:), optionally with everything below it",
		Usage:   "xbx --ticket N ls [-R] [PATH]",
		Help: `
Lists PATH on the console (names are relative to D:\ with / as separator; no PATH is the root).
Each line shows the size in bytes, the time of the last write (UTC), a d for a folder and the name.
Served by the console's worker thread, so a listing waits for Halo's own core save or load.

Arguments:
  -R    list every folder below PATH too (one job per folder)

Example:
  xbx --ticket 630 ls
  xbx --ticket 630 ls -R maps

The console runs ONE job at a time (ls, rm, df, hash, put, get share its slot): while an earlier
transfer is still held (it ends after 60 s without progress) this waits, then says the slot stayed busy.

Exit codes: 0 listed; 1 the console failed the job (no such folder, not a folder); 2 refused (bad name, no seat); 3 console down.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			rec := fs.Bool("R", false, "recurse")
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, pos []string) int {
				if len(pos) > 1 {
					return c.Refuse("usage", "ls takes one PATH (see: xbx ls --help)", nil)
				}
				path := ""
				if len(pos) == 1 {
					path = normRemote(pos[0])
					if path != "" {
						if err := checkRemoteName(path); err != nil {
							return c.Refuse("bad-name", err.Error(), nil)
						}
					}
				}
				s, rc := c.Open(*bind)
				if s == nil {
					return rc
				}
				defer s.Close()
				var es []LsEntry
				var err error
				if *rec {
					es, err = s.Walk(path, s.Soon())
				} else {
					es, err = s.Ls(path, s.Soon())
				}
				if err != nil {
					return c.Fatal(s, err)
				}
				var b strings.Builder
				for _, e := range es {
					d := " "
					if e.Dir {
						d = "d"
					}
					fmt.Fprintf(&b, "%10d  %-19s %s %s\n", e.Size, e.MTime, d, e.Path)
				}
				fmt.Fprintf(&b, "%d entries\n", len(es))
				c.Detail = fmt.Sprintf("%d entries", len(es))
				c.Emit(map[string]any{"ok": true, "path": path, "entries": es}, b.String())
				return ExitOK
			}
		},
	})
}
