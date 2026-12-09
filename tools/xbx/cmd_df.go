package main

import (
	"flag"
	"fmt"
)

func init() {
	register(&Cmd{
		Name:    "df",
		Short:   "free and total space of the console disk",
		Summary: "free and total space of the console's disk",
		Usage:   "xbx --ticket N df",
		Help: `
Shows the free and total bytes of the console's D: drive. The console refuses a put or copy that
would leave less than 64 MiB free (D-proc-139), so the free figure minus 64 MiB is what a put may use.

Example:
  xbx --ticket 630 df

The console runs ONE job at a time: this waits for a held transfer to end (60 s without progress).

Exit codes: 0 shown; 1 the console failed the job; 2 refused (no seat); 3 console down.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, _ []string) int {
				s, rc := c.Open(*bind)
				if s == nil {
					return rc
				}
				defer s.Close()
				free, total, err := s.Df(s.Soon())
				if err != nil {
					return c.Fatal(s, err)
				}
				c.Detail = fmt.Sprintf("free=%dMiB", free>>20)
				c.Emit(map[string]any{"ok": true, "free": free, "total": total}, fmt.Sprintf("free %.1f MiB of %.1f MiB (%d of %d bytes)\n", float64(free)/1048576, float64(total)/1048576, free, total))
				return ExitOK
			}
		},
	})
}
