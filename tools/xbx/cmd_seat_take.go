package main

import (
	"flag"
	"fmt"
	"os"
	"time"
)

func init() {
	register(&Cmd{
		Name:    "seat take",
		Summary: "take the single console seat (refuses at once if someone holds it)",
		Usage:   "xbx --ticket N seat take [--holder NAME] [--ttl-min M] [--pid PID]",
		Help: `
Takes the console seat for a ticket. Only one holder at a time. If another live holder has it,
xbx refuses at once (exit 2) and names the holder, the ticket and when the seat expires; it
never waits. A seat is stale, and is taken over, when it has expired or the holder's PID is
gone. Taking again with the same holder and ticket renews the expiry.

Console time is summed per ticket from the seat's hold times (written to agent/xbx.log.tsv when
the seat is released or taken over). At the cap (data/timings.tsv seat_cap_min, 30 min; raised only
by a line in data/seat_waivers.tsv) a take is refused.

Arguments:
  --ticket N     required (global flag, or env XBX_TICKET)
  --holder NAME  who is taking it (default: env XBX_HOLDER, else "ticket-N")
  --ttl-min M    minutes until the seat expires (default: data/timings.tsv seat_ttl_min)
  --pid PID      the long-lived process that holds the seat (your agent's PID). If given, the
                 seat counts as stale the moment that process is gone. Default 0: expiry only.
                 Do not pass xbx's own parent shell unless it lives as long as your work.

Example:
  xbx --ticket 625 seat take --holder author-625 --pid 12345

Exit codes: 0 taken or renewed; 2 refused (held by someone else, time cap reached, no ticket);
1 failed (cannot write agent/seat.lock).`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			holder := fs.String("holder", "", "holder name")
			ttl := fs.Int("ttl-min", 0, "minutes until expiry (default from data)")
			pid := fs.Int("pid", 0, "PID of the holding process (0 = expiry only)")
			return func(c *Ctx, _ []string) int {
				if c.Ticket == "" {
					return c.Refuse("no-ticket", "seat take needs --ticket N (or env XBX_TICKET)", nil)
				}
				h := *holder
				if h == "" {
					h = os.Getenv("XBX_HOLDER")
				}
				if h == "" {
					h = "ticket-" + c.Ticket
				}
				c.Detail = "holder=" + h
				t, err := loadTimings()
				if err != nil {
					return c.Fail(err.Error())
				}
				ttlMin := *ttl
				if ttlMin == 0 {
					if ttlMin, err = t.Int("seat_ttl_min"); err != nil {
						return c.Fail(err.Error())
					}
				}
				capMin, err := capMinutes(t, c.Ticket)
				if err != nil {
					return c.Fail(err.Error())
				}
				env, err := realSeatEnv()
				if err != nil {
					return c.Fail(err.Error())
				}
				entries, err := readLog()
				if err != nil {
					return c.Fail(err.Error())
				}
				used := consoleSeconds(entries)[c.Ticket]
				// Current seat of this ticket (if the same holder renews) counts too: it is not logged yet.
				if cur, _ := env.Read(); cur != nil && cur.Ticket == c.Ticket && cur.Holder == h && env.StaleReason(cur) == "" {
					used += env.HeldSeconds(cur)
				}
				if used >= int64(capMin)*60 {
					return c.Refuse("time-cap", fmt.Sprintf("ticket %s has used %d min of console time, cap %d min (a waiver is a line the owner writes on the ticket; the PM adds it to data/seat_waivers.tsv)", c.Ticket, used/60, capMin),
						map[string]any{"ticket": c.Ticket, "used_s": used, "cap_min": capMin})
				}
				now := env.Now()
				res, err := env.Take(Lock{Holder: h, Ticket: c.Ticket, PID: *pid, Taken: now.Unix(), Expires: now.Add(time.Duration(ttlMin) * time.Minute).Unix()})
				if err != nil {
					return c.Fail(err.Error())
				}
				if res.Evicted != nil {
					logSeatTime(res.Evicted.Ticket, env.HeldSeconds(res.Evicted), "taken-over:"+res.Reason)
				}
				if res.Held != nil {
					l := res.Held
					return c.Refuse("seat-held", fmt.Sprintf("the console seat is held by %q for ticket %s (pid %d), expires in %s", l.Holder, l.Ticket, l.PID, time.Until(time.Unix(l.Expires, 0)).Round(time.Second)),
						map[string]any{"holder": l.Holder, "ticket": l.Ticket, "pid": l.PID, "expires": l.Expires})
				}
				verb := "taken"
				if res.Renewed {
					verb = "renewed"
				}
				left := int64(capMin)*60 - used
				c.Emit(map[string]any{"ok": true, "seat": verb, "holder": h, "ticket": c.Ticket, "pid": *pid, "expires": res.Lock.Expires, "ticket_budget_left_s": left},
					fmt.Sprintf("seat %s: holder %s, ticket %s, expires %s, ticket budget left %d min\n", verb, h, c.Ticket, time.Unix(res.Lock.Expires, 0).Format("15:04:05"), left/60))
				return ExitOK
			}
		},
	})
}
