package main

import (
	"flag"
	"os"
)

func init() {
	regS("seat take", "take the single console seat", "xbx --ticket N seat take [--holder NAME] [--ttl-min M] [--pid PID] [--wait SECS]", `
Takes or renews the single console activity lease (FIFO queue with --wait).
Example:
  xbx --ticket 625 seat take

Exit codes: 0 taken; 1 failed; 2 refused.`, func(fs xfs) xrun {
		holder := fs.String("holder", "", "holder name")
		ttl := fs.Int("ttl-min", 0, "minutes until expiry (default from data)")
		pid := fs.Int("pid", 0, "PID of the holding process (0 = expiry only)")
		wait := fs.Int("wait", 0, "wait up to SECS seconds (max 240) for the seat (FIFO) instead of refusing at once")
		return func(c *Ctx, _ xss) int {
			if c.Ticket == "" {
				return c.Refuse("no-ticket", "seat take needs --ticket N (or env XBX_TICKET)")
			}
			ttlSet := false
			fs.Visit(func(f *flag.Flag) {
				if f.Name == "ttl-min" {
					ttlSet = true
				}
			})
			if ttlSet && *ttl <= 0 {
				return c.Refuse("bad-ttl", "--ttl-min must be more than 0")
			}
			h := xor(*holder, xenv("XBX_HOLDER"), "ticket-"+c.Ticket)
			c.Detail = "holder=" + h
			t := must(loadTimings())
			ttlMin := *ttl
			if !ttlSet {
				ttlMin = must(t.Int("seat_ttl_min"))
			}
			env := must(realSeatEnv())
			life := xdur(ttlMin) * xmin
			now := env.Now()
			want := Lock{Holder: h, Ticket: c.Ticket, PID: *pid, Taken: now.Unix(), Expires: now.Add(life).Unix()}
			var res takeResult
			if *wait > seatWaitMax {
				xfp(os.Stderr, "xbx: note: --wait is in seconds and capped at %d; repeat the command to keep your place in the queue\n", seatWaitMax)
			}
			if *wait > 0 {
				res = must(env.TakeWait(want, env.bookSeat, waitCap(*wait), func(m string) { xfp(os.Stderr, "xbx: %s\n", m) }))
			} else {
				res = must(env.Take(want, env.bookSeat))
			}
			if res.Queue != nil {
				return c.Refuse("seat-queued", xsp("ticket %s is waiting for the console seat and asked first; use --wait SECS to queue behind it", res.Queue.Ticket),
					M{"queued_ticket": res.Queue.Ticket})
			}
			if res.Held != nil {
				l := res.Held
				extra := M{"holder": l.Holder, "ticket": l.Ticket, "pid": l.PID, "expires": l.Expires, "idle_s": env.Now().Unix() - l.LastActive()}
				msg := xsp("the console seat is held by %q for ticket %s (pid %d), expires in %s; %s", l.Holder, l.Ticket, l.PID, xuntil(xunix(l.Expires, 0)).Round(xsec), env.ETA(l))
				if res.Pos > 0 {
					msg += xsp("; you are number %d in the queue (repeat seat take --wait to keep your place)", res.Pos)
					extra["queue_pos"] = res.Pos
				}
				return c.Refuse("seat-held", msg, extra)
			}
			verb := "taken"
			if res.Renewed {
				verb = "renewed"
			}
			return c.ok(M{"seat": verb, "holder": h, "ticket": c.Ticket, "pid": *pid, "expires": res.Lock.Expires}, xsp("seat %s: holder %s, ticket %s, expires %s\n", verb, h, c.Ticket, xunix(res.Lock.Expires, 0).Format("15:04:05")))
		}
	})
}
