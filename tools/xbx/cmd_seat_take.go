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
		Summary: "take the single console seat (refuses at once if held; --wait N seconds queues, max 240)",
		Usage:   "xbx --ticket N seat take [--holder NAME] [--ttl-min M] [--pid PID] [--wait SECS]",
		Help: `
Takes the console seat for a ticket. Only one holder at a time. If another live holder has it,
xbx refuses at once (exit 2) and names the holder, the ticket and when the seat expires, unless
you pass --wait SECS: then it queues (first come, first served by request time), prints who holds
the seat, how long the holder has been idle, when the lease ends and your place in the queue every
30 s on stderr, and takes the seat when it is free. After SECS it exits by itself (exit 2) with the
holder, your queue place and an ETA. SECS is in SECONDS and capped at 240 so the call fits an
agent tool timeout: repeat the command to keep waiting (one queue entry per ticket; a repeat keeps
your place; entries of dead waiters are dropped). Do not background it.
Two live --wait calls of one ticket are unsupported: the newer keeps the place.
To run only the seat tests: go test -run 'Seat|Wait|Take|Renew' ./... in tools/xbx.

The seat is an activity lease: every xbx command by the holder, and a take by the holder, extends
the expiry to now + the TTL, so a working holder keeps the seat however many wait, and another
ticket never takes it from a live holder (it queues). A holder idle for the whole TTL loses it. A
holder idle for seat_idle_min (10 min) whose console does not ANSWER (silent) loses it early; a
console that answers keeps its holder even after a reboot (a drill crash or a boot loop is the
holder's own doing), until the normal TTL. A waiter probes at most once per 30 s.
A seat is also stale when the holder's PID is gone or the lock file is empty/unparsable for more
than a few seconds.

Console time is summed per ticket from the seat's hold times (written to agent/xbx.log.tsv when
the seat is released or taken over; a booking that fails to write fails the command and the old
lock stays), for information only: there is no cap on console time (D-proc-151).

Arguments:
  --ticket N     required, digits (global flag, or env XBX_TICKET)
  --holder NAME  who is taking it (default: env XBX_HOLDER, else "ticket-N")
  --ttl-min M    minutes until the seat expires, more than 0 (default: data/timings.tsv seat_ttl_min)
  --wait SECS    wait up to SECS seconds (max 240) for a held seat, in FIFO order (default 0: refuse at once)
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
			wait := fs.Int("wait", 0, "wait up to SECS seconds (max 240) for the seat (FIFO) instead of refusing at once")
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
				if *wait > seatWaitMax {
					fmt.Fprintf(os.Stderr, "xbx: note: --wait is in seconds and capped at %d; repeat the command to keep your place in the queue\n", seatWaitMax)
				}
				if *wait > 0 {
					res, err = env.TakeWait(want, env.bookSeat, waitCap(*wait), func(m string) { fmt.Fprintln(os.Stderr, "xbx: "+m) })
				} else {
					res, err = env.Take(want, env.bookSeat)
				}
				if err != nil {
					return c.Fail(err.Error())
				}
				if res.Queue != nil {
					return c.Refuse("seat-queued", fmt.Sprintf("ticket %s is waiting for the console seat and asked first; use --wait SECS to queue behind it", res.Queue.Ticket),
						map[string]any{"queued_ticket": res.Queue.Ticket})
				}
				if res.Held != nil {
					l := res.Held
					extra := map[string]any{"holder": l.Holder, "ticket": l.Ticket, "pid": l.PID, "expires": l.Expires, "idle_s": env.Now().Unix() - l.LastActive()}
					msg := fmt.Sprintf("the console seat is held by %q for ticket %s (pid %d), expires in %s; %s", l.Holder, l.Ticket, l.PID, time.Until(time.Unix(l.Expires, 0)).Round(time.Second), env.ETA(l))
					if res.Pos > 0 {
						msg += fmt.Sprintf("; you are number %d in the queue (repeat seat take --wait to keep your place)", res.Pos)
						extra["queue_pos"] = res.Pos
					}
					return c.Refuse("seat-held", msg, extra)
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
