package main

import (
	"flag"
	"fmt"
	"os"
)

func init() {
	register(&Cmd{
		Name:    "seat release",
		Summary: "give the console seat back and book the console time to the ticket",
		Usage:   "xbx --ticket N seat release [--holder NAME] [--force]",
		Help: `
Removes agent/seat.lock and writes the hold time (now minus the take time, never past the expiry)
to agent/xbx.log.tsv as console time for the lock's ticket. Releasing when nobody holds the seat
is fine (exit 0). Releasing someone else's live seat is refused unless --force.

Arguments:
  --ticket N     the ticket you took the seat for (global flag, or env XBX_TICKET)
  --holder NAME  must match the take (default: env XBX_HOLDER, else "ticket-N")
  --force        release a live seat held by someone else (the PM only)

Example:
  xbx --ticket 625 seat release --holder author-625

Exit codes: 0 released (or nothing held); 2 refused (live seat of another holder); 1 failed.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			holder := fs.String("holder", "", "holder name")
			force := fs.Bool("force", false, "release someone else's live seat")
			return func(c *Ctx, _ []string) int {
				if c.Ticket == "" && !*force {
					return c.Refuse("no-ticket", "seat release needs --ticket N (or env XBX_TICKET)", nil)
				}
				h := *holder
				if h == "" {
					h = os.Getenv("XBX_HOLDER")
				}
				if h == "" {
					h = "ticket-" + c.Ticket
				}
				env, err := realSeatEnv()
				if err != nil {
					return c.Fail(err.Error())
				}
				freed, held, err := env.Release(h, c.Ticket, *force)
				if err != nil {
					return c.Fail(err.Error())
				}
				if held != nil {
					return c.Refuse("seat-held", fmt.Sprintf("the seat belongs to %q for ticket %s; only that holder (or --force) can release it", held.Holder, held.Ticket),
						map[string]any{"holder": held.Holder, "ticket": held.Ticket})
				}
				if freed == nil {
					c.Emit(map[string]any{"ok": true, "seat": "free"}, "seat was already free\n")
					return ExitOK
				}
				secs := env.HeldSeconds(freed)
				c.Detail = fmt.Sprintf("holder=%s", freed.Holder)
				logSeatTime(freed.Ticket, secs, "release")
				c.Emit(map[string]any{"ok": true, "seat": "released", "holder": freed.Holder, "ticket": freed.Ticket, "held_s": secs},
					fmt.Sprintf("seat released: %s, ticket %s, held %d min %d s\n", freed.Holder, freed.Ticket, secs/60, secs%60))
				return ExitOK
			}
		},
	})
}
