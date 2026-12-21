package main

import (
	"maps"
	"slices"
	"time"
)

func init() {
	register(&Cmd{
		Name:  "seat status",
		Short: "show who holds the seat and time used per ticket",
		Usage: "xbx seat status [--all]",
		Help: `
Shows console seat state (free/held/stale) and logged console time (--all for all tickets).
Example: xbx seat status --all
Exit codes: 0 ok; 1 failed.`,
		Setup: func(fs xfs) xrun {
			all := fs.Bool("all", false, "every ticket")
			return func(c *Ctx, _ xss) int {
				env, err := realSeatEnv()
				if err != nil {
					return c.FailErr(err)
				}
				entries, err := readLog()
				if err != nil {
					return c.FailErr(err)
				}
				cur, err := env.Read()
				if err != nil {
					return c.FailErr(err)
				}
				used := consoleSeconds(entries)
				state := "free"
				var b xsb
				res := M{"ok": true}
				if cur != nil {
					why := env.StaleReason(cur)
					state = "held"
					if why != "" {
						state = "stale"
						res["stale_reason"] = why
					}
					left := time.Until(time.Unix(cur.Expires, 0)).Round(xsec)
					res["holder"], res["ticket"], res["pid"], res["expires"] = cur.Holder, cur.Ticket, cur.PID, cur.Expires
					xfp(&b, "seat: %s by %q for ticket %s (pid %d), expires in %s", state, cur.Holder, cur.Ticket, cur.PID, left)
					if why != "" {
						xfp(&b, " [%s: the next take replaces it]", why)
					}
					b.WriteString("\n")
					if state == "held" {
						used[cur.Ticket] += env.HeldSeconds(cur) // running, not logged yet
					}
				} else {
					b.WriteString("seat: free\n")
				}
				res["state"] = state
				tickets := xss{}
				if *all {
					tickets = slices.Sorted(maps.Keys(used))
				} else if c.Ticket != "" {
					tickets = xss{c.Ticket}
				} else if cur != nil {
					tickets = xss{cur.Ticket}
				}
				per := []M{}
				for _, tk := range tickets {
					u := used[tk]
					per = append(per, M{"ticket": tk, "used_s": u})
					xfp(&b, "ticket %s: console time %d min %d s\n", tk, u/60, u%60)
				}
				res["tickets"] = per
				c.Emit(res, b.String())
				return ExitOK
			}
		},
	})
}
