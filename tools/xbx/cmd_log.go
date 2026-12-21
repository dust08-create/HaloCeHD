package main

import "sort"

func init() {
	register(&Cmd{
		Name:  "log",
		Short: "show wall time per command and per ticket",
		Usage: "xbx [--ticket N] log [--tail N] [--sum]",
		Help: `
Shows recent lines or per-ticket totals (--sum) from agent/xbx.log.tsv.
Example: xbx log --sum
Exit codes: 0 ok; 1 failed.`,
		Setup: func(fs xfs) xrun {
			tail := fs.Int("tail", 20, "last N lines (0 = all)")
			sum := fs.Bool("sum", false, "per-ticket totals")
			return func(c *Ctx, _ xss) int {
				entries, err := readLog()
				if err != nil {
					return c.FailErr(err)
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
					var b xsb
					xfp(&b, "%-8s %9s %9s %12s\n", "ticket", "commands", "wall_s", "console_min")
					for _, t := range list {
						xfp(&b, "%-8s %9d %9d %12.1f\n", t.Ticket, t.Commands, t.WallS, float64(t.ConsoleS)/60)
					}
					c.Emit(M{"ok": true, "tickets": list}, b.String())
					return ExitOK
				}
				if *tail > 0 && len(entries) > *tail {
					entries = entries[len(entries)-*tail:]
				}
				var b xsb
				for _, e := range entries {
					b.WriteString(e.line())
				}
				if len(entries) == 0 {
					b.WriteString("(log is empty)\n")
				}
				c.Emit(M{"ok": true, "entries": entries}, b.String())
				return ExitOK
			}
		},
	})
}
