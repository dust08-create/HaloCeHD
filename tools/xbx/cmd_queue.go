package main

import (
	"flag"
	"fmt"
)

func init() {
	register(&Cmd{
		Name:    "queue",
		Short:   "show or flush the console's frame queue",
		Summary: "the console's frame queue: depth, running scene or map job, last results; --flush drops what waits",
		Usage:   "xbx --ticket N queue [--flush]",
		Help: `
Shows the frame queue of the console (xq.c): the Present counter, how many entries wait, the running
scene or map job (kind and phase), the attract patch state and the last results (entry id, status,
value, frame). --flush queues a FLUSH entry: it drops every other entry still waiting, ends the pad
holds and stops waiting for a scene or map job (a load Halo was already asked for is not cancelled).
Use it when a step or shot gets no reply: a due entry that has to wait holds every later one back.

Exit codes: 0 shown; 1 the console refused; 2 refused (no seat); 3 console down.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			flush := fs.Bool("flush", false, "drop every waiting entry")
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, _ []string) int {
				s, rc := c.Open(*bind)
				if s == nil {
					return rc
				}
				defer s.Close()
				if *flush {
					id := nextQID()
					if _, err := s.X.Queue([]qEntry{{Frame: 0, ID: id, Kind: qkFlush, Fl: qfRel}}, s.Soon()); err != nil {
						return c.Fatal(s, err)
					}
				}
				q, err := s.X.Qstat(0, s.Soon())
				if err != nil {
					return c.Fatal(s, err)
				}
				text := fmt.Sprintf("presents %d, depth %d, job kind %d phase %d, attract patch %d, grab id %d (%dx%d)\n", q.Presents, q.Depth, q.Act&0xFF, q.Act>>8, q.Attr, q.GID, q.GW, q.GH)
				for _, r := range q.Res {
					text += fmt.Sprintf("  result #%d id %d status %#x value %d frame %d\n", r.Serial, r.ID, r.St, r.Val, r.Frame)
				}
				c.Emit(map[string]any{"ok": true, "queue": q}, text)
				return ExitOK
			}
		},
	})
}
