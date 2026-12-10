package main

import (
	"flag"
	"fmt"
	"os"
)

func init() {
	register(&Cmd{
		Name:    "seat release",
		Short:   "give the seat back and book the console time",
		Summary: "give the console seat back and book the console time to the ticket",
		Usage:   "xbx --ticket N seat release [--holder NAME] [--no-console] [--force --why TEXT]",
		Help: `
Books the hold time (now minus the take time, never past the expiry) to agent/xbx.log.tsv as
console time for the lock's ticket, then removes agent/seat.lock. If the booking cannot be
written, the command fails and the lock stays. Releasing when nobody holds the seat is fine
(exit 0).

Before it lets go, release sweeps the console (#700, D-proc-216) while it still holds the seat: it empties the agent scratch folder
D:\h720dev\xbx, and checks the game root against the mirror and the allowlist, as xbx gc does. A stray there is listed and the exit
code is 1 (the seat is released all the same). A console that does not answer skips the sweep (said, exit 0). Releasing someone else's live seat is refused unless --force, which needs --why (a forced release does no sweep).

Arguments:
  --ticket N     the ticket you took the seat for, digits (global flag, or env XBX_TICKET)
  --holder NAME  must match the take (default: env XBX_HOLDER, else the holder of this ticket's seat)
  --no-console   skip the console sweep
  --force        release a live seat held by someone else (the PM only)
  --why TEXT     required with --force; written to the log with the booked time

Example:
  xbx --ticket 625 seat release --holder author-625
  xbx seat release --force --why "author session died, console idle"

Exit codes: 0 released (or nothing held), game root clean; 1 released but the game root holds a stray, or the release failed (log or lock could not be written); 2 refused (live seat of another holder, --force without
--why).`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			holder := fs.String("holder", "", "holder name")
			force := fs.Bool("force", false, "release someone else's live seat")
			noCon := fs.Bool("no-console", false, "skip the console sweep (game-root check and scratch wipe)")
			bind := fs.String("bind", "", "PC adapter address")
			why := fs.String("why", "", "reason, required with --force")
			return func(c *Ctx, _ []string) int {
				if *force && *why == "" {
					return c.Refuse("no-why", "--force needs --why TEXT: the reason is logged", nil)
				}
				if c.Ticket == "" && !*force {
					return c.Refuse("no-ticket", "seat release needs --ticket N (or env XBX_TICKET)", nil)
				}
				h := *holder
				if h == "" && os.Getenv("XBX_HOLDER") == "" && c.Ticket != "" { // default: the seat this ticket holds, whatever name took it
					if e0, err := realSeatEnv(); err == nil {
						if l0, err := e0.Read(); err == nil && l0 != nil && l0.Ticket == c.Ticket {
							h = l0.Holder
						}
					}
				}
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
				sweepCode := ExitOK
				if !*force && !*noCon {
					sweepCode = c.releaseSweep(*bind, h)
				}
				var secs int64
				book := func(l *Lock, w string) error {
					secs = env.HeldSeconds(l)
					if *force && *why != "" {
						w += " why=" + clean(*why)
					}
					return env.bookSeat(l, w)
				}
				freed, held, err := env.Release(h, c.Ticket, *force, book)
				if err != nil {
					return c.Fail(err.Error())
				}
				if held != nil {
					return c.Refuse("seat-held", fmt.Sprintf("the seat belongs to %q for ticket %s; only that holder (or --force --why) can release it", held.Holder, held.Ticket),
						map[string]any{"holder": held.Holder, "ticket": held.Ticket})
				}
				if freed == nil {
					c.Emit(map[string]any{"ok": true, "seat": "free"}, "seat was already free\n")
					return ExitOK
				}
				c.Detail = fmt.Sprintf("holder=%s", freed.Holder)
				if *force {
					c.Detail += " forced why=" + *why
				}
				c.Emit(map[string]any{"ok": true, "seat": "released", "holder": freed.Holder, "ticket": freed.Ticket, "held_s": secs},
					fmt.Sprintf("seat released: %s, ticket %s, held %d min %d s\n", freed.Holder, freed.Ticket, secs/60, secs%60))
				return sweepCode
			}
		},
	})
}
