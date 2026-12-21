package main

import "cmp"

func init() {
	register(&Cmd{
		Name:  "seat release",
		Short: "give the seat back and book the console time",
		Usage: "xbx --ticket N seat release [--holder NAME] [--no-console] [--force --why TEXT]",
		Help: `
Releases the console seat, sweeps h720dev/xbx scratch, checks game root cleanliness, and logs hold time.

Arguments:
  --ticket N     ticket number
  --holder NAME  seat holder name
  --no-console   skip console sweep
  --force --why  PM-only forced release with reason

Example:
  xbx --ticket 625 seat release

Exit codes: 0 released and clean; 1 stray/failed; 2 refused.`,
		Setup: func(fs xfs) xrun {
			holder := fs.String("holder", "", "holder name")
			force := fs.Bool("force", false, "release someone else's live seat")
			noCon := fs.Bool("no-console", false, "skip the console sweep (game-root check and scratch wipe)")
			why := fs.String("why", "", "reason, required with --force")
			return func(c *Ctx, _ xss) int {
				if *force && *why == "" {
					return c.Refuse("no-why", "--force needs --why TEXT: the reason is logged")
				}
				if c.Ticket == "" && !*force {
					return c.Refuse("no-ticket", "seat release needs --ticket N (or env XBX_TICKET)")
				}
				h := *holder
				if h == "" && xenv("XBX_HOLDER") == "" && c.Ticket != "" { // default: the seat this ticket holds, whatever name took it
					if e0, err := realSeatEnv(); err == nil {
						if l0, err := e0.Read(); err == nil && l0 != nil && l0.Ticket == c.Ticket {
							h = l0.Holder
						}
					}
				}
				h = cmp.Or(h, xenv("XBX_HOLDER"), "ticket-"+c.Ticket)
				env, err := realSeatEnv()
				if err != nil {
					return c.FailErr(err)
				}
				sweepCode := ExitOK
				if !*force && !*noCon {
					sweepCode = c.releaseSweep(h)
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
					return c.FailErr(err)
				}
				if held != nil {
					return c.Refuse("seat-held", xsp("the seat belongs to %q for ticket %s; only that holder (or --force --why) can release it", held.Holder, held.Ticket),
						M{"holder": held.Holder, "ticket": held.Ticket})
				}
				if freed == nil {
					c.Emit(M{"ok": true, "seat": "free"}, "seat was already free\n")
					return ExitOK
				}
				c.Detail = xsp("holder=%s", freed.Holder)
				if *force {
					c.Detail += " forced why=" + *why
				}
				c.Emit(M{"ok": true, "seat": "released", "holder": freed.Holder, "ticket": freed.Ticket, "held_s": secs},
					xsp("seat released: %s, ticket %s, held %d min %d s\n", freed.Holder, freed.Ticket, secs/60, secs%60))
				return sweepCode
			}
		},
	})
}
