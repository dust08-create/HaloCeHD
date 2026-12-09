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
		Short:   "take the single console seat",
		Summary: "take the single console seat (refuses at once if held; --wait N queues)",
		Usage:   "xbx --ticket N seat take [--holder NAME] [--ttl-min M] [--pid PID] [--wait N]",
		Help: `
Takes the console seat for a ticket. Only one holder at a time. If another live holder has it,
xbx refuses at once (exit 2) and names the holder, the ticket and when the seat expires, unless
you pass --wait N: then it queues (first come, first served by request time), prints who holds
the seat and your place in the queue every 30 s on stderr, and takes the seat when it is free,
or refuses after N minutes. A renew never extends the holder past the oldest waiter's request
plus one TTL, so the holder cannot starve the queue. A seat is stale, and is taken over, when it has expired, the holder's PID is
gone, or the lock file is empty/unparsable for more than a few seconds. Taking again with the
same holder and ticket renews the expiry.

Console time is summed per ticket from the seat's hold times (written to agent/xbx.log.tsv when
the seat is released or taken over; a booking that fails to write fails the command and the old
lock stays), for information only: there is no cap on console time (D-proc-151).

Arguments:
  --ticket N     required, digits (global flag, or env XBX_TICKET)
  --holder NAME  who is taking it (default: env XBX_HOLDER, else "ticket-N")
  --ttl-min M    minutes until the seat expires, more than 0 (default: data/timings.tsv seat_ttl_min)
  --wait N       wait up to N minutes for a held seat, in FIFO order (default 0: refuse at once)
  --pid PID      the long-lived process that holds the seat (your agent's PID). If given, the
                 seat counts as stale the moment that process is gone. Default 0: expiry only.
                 Do not pass xbx's own parent shell unless it lives as long as your work.

Example:
  xbx --ticket 625 seat take --holder author-625 --pid 12345

Exit codes: 0 taken or renewed; 2 refused (held by someone else, no ticket,
bad --ttl-min); 1 failed (cannot write agent/seat.lock or the log).`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			holder := fs.String("holder", "", "holder name")
			ttl := fs.Int("ttl-min", 0, "minutes until expiry (default from data)")
			pid := fs.Int("pid", 0, "PID of the holding process (0 = expiry only)")
			wait := fs.Int("wait", 0, "wait up to N minutes for the seat (FIFO) instead of refusing at once")
			return func(c *Ctx, _ []string) int {
				if c.Ticket == "" {
					return c.Refuse("no-ticket", "seat take needs --ticket N (or env XBX_TICKET)", nil)
				}
				ttlSet := false
				fs.Visit(func(f *flag.Flag) {
					if f.Name == "ttl-min" {
						ttlSet = true
					}
				})
				if ttlSet && *ttl <= 0 {
					return c.Refuse("bad-ttl", "--ttl-min must be more than 0", nil)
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
				if !ttlSet {
					if ttlMin, err = t.Int("seat_ttl_min"); err != nil {
						return c.Fail(err.Error())
					}
				}
				env, err := realSeatEnv()
				if err != nil {
					return c.Fail(err.Error())
				}
				life := time.Duration(ttlMin) * time.Minute
				now := env.Now()
				want := Lock{Holder: h, Ticket: c.Ticket, PID: *pid, Taken: now.Unix(), Expires: now.Add(life).Unix()}
				var res takeResult
				if *wait > 0 {
					res, err = env.TakeWait(want, env.bookSeat, time.Duration(*wait)*time.Minute, func(m string) { fmt.Fprintln(os.Stderr, "xbx: "+m) })
				} else {
					res, err = env.Take(want, env.bookSeat)
				}
				if err != nil {
					return c.Fail(err.Error())
				}
				if res.Queue != nil {
					return c.Refuse("seat-queued", fmt.Sprintf("ticket %s is waiting for the console seat and asked first; use --wait N to queue behind it", res.Queue.Ticket),
						map[string]any{"queued_ticket": res.Queue.Ticket})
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
				c.Emit(map[string]any{"ok": true, "seat": verb, "holder": h, "ticket": c.Ticket, "pid": *pid, "expires": res.Lock.Expires},
					fmt.Sprintf("seat %s: holder %s, ticket %s, expires %s\n", verb, h, c.Ticket, time.Unix(res.Lock.Expires, 0).Format("15:04:05")))
				return ExitOK
			}
		},
	})
}
