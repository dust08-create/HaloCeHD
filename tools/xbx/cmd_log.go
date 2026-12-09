package main

import (
	"flag"
	"fmt"
	"sort"
	"strings"
)

func init() {
	register(&Cmd{
		Name:    "log",
		Short:   "show wall time per command and per ticket",
		Summary: "show agent/xbx.log.tsv: wall time per command and per ticket",
		Usage:   "xbx [--ticket N] log [--tail N] [--sum]",
		Help: `
Every xbx command appends one line to agent/xbx.log.tsv (append-only, retried 3 times because
the folder is under OneDrive). Columns: time, ticket, command, exit, wall_ms, detail. Seat hold
times are lines with command "seat.time" and detail "secs=N"; they are the console time.

Arguments:
  --ticket N  only this ticket's lines (global flag)
  --tail N    show the last N lines (default 20; 0 = all)
  --sum       instead of lines: per ticket, the commands run, their summed wall time and the console time

Example:
  xbx --ticket 625 log --sum
  xbx log --tail 50 --json

Exit codes: 0 shown (an empty log is fine); 1 failed (cannot read the log).`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			tail := fs.Int("tail", 20, "last N lines (0 = all)")
			sum := fs.Bool("sum", false, "per-ticket totals")
			return func(c *Ctx, _ []string) int {
				entries, err := readLog()
				if err != nil {
					return c.Fail(err.Error())
				}
				if c.Ticket != "" {
					kept := entries[:0:0]
					for _, e := range entries {
						if e.Ticket == c.Ticket {
							kept = append(kept, e)
						}
					}
					entries = kept
				}
				if *sum {
					type tot struct {
						Ticket   string `json:"ticket"`
						Commands int    `json:"commands"`
						WallS    int64  `json:"wall_s"`
						ConsoleS int64  `json:"console_s"`
					}
					m := map[string]*tot{}
					for _, e := range entries {
						t := m[e.Ticket]
						if t == nil {
							t = &tot{Ticket: e.Ticket}
							m[e.Ticket] = t
						}
						if e.Cmd != seatTimeCmd {
							t.Commands++
							t.WallS += e.WallMS / 1000
						}
					}
					for k, v := range consoleSeconds(entries) {
						if m[k] != nil {
							m[k].ConsoleS = v
						}
					}
					var list []*tot
					for _, v := range m {
						list = append(list, v)
					}
					sort.Slice(list, func(i, j int) bool { return list[i].Ticket < list[j].Ticket })
					var b strings.Builder
					fmt.Fprintf(&b, "%-8s %9s %9s %12s\n", "ticket", "commands", "wall_s", "console_min")
					for _, t := range list {
						fmt.Fprintf(&b, "%-8s %9d %9d %12.1f\n", t.Ticket, t.Commands, t.WallS, float64(t.ConsoleS)/60)
					}
					c.Emit(map[string]any{"ok": true, "tickets": list}, b.String())
					return ExitOK
				}
				if *tail > 0 && len(entries) > *tail {
					entries = entries[len(entries)-*tail:]
				}
				var b strings.Builder
				for _, e := range entries {
					b.WriteString(e.line())
				}
				if len(entries) == 0 {
					b.WriteString("(log is empty)\n")
				}
				c.Emit(map[string]any{"ok": true, "entries": entries}, b.String())
				return ExitOK
			}
		},
	})
}
