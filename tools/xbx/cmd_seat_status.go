package main

import (
	"flag"
	"fmt"
	"sort"
	"strings"
	"time"
)

func init() {
	register(&Cmd{
		Name:    "seat status",
		Summary: "who holds the console seat, and console time used per ticket",
		Usage:   "xbx seat status [--all]",
		Help: `
Shows the seat (free, held, or stale with the reason) and the console time used against the cap
for the --ticket (or, with --all, for every ticket in the log). Always exits 0 when it can read
the state; the answer is in the output (JSON: "state": "free" | "held" | "stale").

Arguments:
  --all   list every ticket's console time, not just one

Example:
  xbx --ticket 625 seat status
  xbx --json seat status --all

Exit codes: 0 state shown; 1 failed (cannot read agent/ or the data files).`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			all := fs.Bool("all", false, "every ticket")
			return func(c *Ctx, _ []string) int {
				env, err := realSeatEnv()
				if err != nil {
					return c.Fail(err.Error())
				}
				t, err := loadTimings()
				if err != nil {
					return c.Fail(err.Error())
				}
				entries, err := readLog()
				if err != nil {
					return c.Fail(err.Error())
				}
				cur, err := env.Read()
				if err != nil {
					return c.Fail(err.Error())
				}
				used := consoleSeconds(entries)
				state := "free"
				var b strings.Builder
				res := map[string]any{"ok": true}
				if cur != nil {
					why := env.StaleReason(cur)
					state = "held"
					if why != "" {
						state = "stale"
						res["stale_reason"] = why
					}
					left := time.Until(time.Unix(cur.Expires, 0)).Round(time.Second)
					res["holder"], res["ticket"], res["pid"], res["expires"] = cur.Holder, cur.Ticket, cur.PID, cur.Expires
					fmt.Fprintf(&b, "seat: %s by %q for ticket %s (pid %d), expires in %s", state, cur.Holder, cur.Ticket, cur.PID, left)
					if why != "" {
						fmt.Fprintf(&b, " [%s: the next take replaces it]", why)
					}
					b.WriteString("\n")
					if state == "held" {
						used[cur.Ticket] += env.HeldSeconds(cur) // running, not logged yet
					}
				} else {
					b.WriteString("seat: free\n")
				}
				res["state"] = state
				tickets := []string{}
				if *all {
					for k := range used {
						tickets = append(tickets, k)
					}
					sort.Strings(tickets)
				} else if c.Ticket != "" {
					tickets = []string{c.Ticket}
				} else if cur != nil {
					tickets = []string{cur.Ticket}
				}
				per := []map[string]any{}
				for _, tk := range tickets {
					capMin, err := capMinutes(t, tk)
					if err != nil {
						return c.Fail(err.Error())
					}
					u := used[tk]
					per = append(per, map[string]any{"ticket": tk, "used_s": u, "cap_min": capMin, "left_s": int64(capMin)*60 - u})
					fmt.Fprintf(&b, "ticket %s: console time %d min %d s of %d min (left %d min)\n", tk, u/60, u%60, capMin, (int64(capMin)*60-u)/60)
				}
				res["tickets"] = per
				c.Emit(res, b.String())
				return ExitOK
			}
		},
	})
}
