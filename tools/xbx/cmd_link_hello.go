package main

import (
	"flag"
	"fmt"
	"strings"
)

func (s *Session) symsFor(specs ...string) (symLookup, error) {
	for _, sp := range specs {
		if needsSymbols(sp) {
			t, err := s.Symbols()
			if err != nil {
				return nil, err
			}
			return tableLookup(t), nil
		}
	}
	return nil, nil
}

func init() {
	register(&Cmd{
		Name:    "link hello",
		Summary: "open the xl link (UDP 7721) and show what the console says: build, boot id, ops, read-only ranges, unicast RTT",
		Usage:   "xbx --ticket N link hello [--bind IP]",
		Help: `
Takes the seat check, binds UDP 7721 on the PC adapter that is on the console's subnet and sends
the hello as the limited broadcast 255.255.255.255 (the PC cannot ARP for the console yet; XNet
answers only that form, sent from the socket bound to the Wi-Fi address). The reply carries the
console's build tag, boot id, protocol version, op names and read-only ranges. After the hello
the console announces itself by ARP, so the command then times a few unicast status requests.
It also says whether builds/<tag>.nm is here, i.e. whether symbol names can be used.

Needs the seat (xbx --ticket N seat take): without it the command is refused (exit 2) and
nothing is sent. UDP 7721 is bound by one xbx command at a time.

Arguments:
  --bind IP     the PC adapter address (default: agent/config.json "bind", else the adapter on the console's subnet)
  --timeout D   (global) give up after D with exit 3 (default 20 s)

Example:
  xbx --ticket 628 link hello --json

Exit codes: 0 console answered; 1 failed; 2 refused (no seat, seat held by another ticket, UDP 7721 busy, no adapter on the console's subnet); 3 console down.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			bind := fs.String("bind", "", "PC adapter address")
			return func(c *Ctx, _ []string) int {
				s, code := c.Open(*bind)
				if s == nil {
					return code
				}
				defer s.Close()
				n, err := s.Timings.Int("xl_hello_tries")
				if err != nil {
					return c.Fail(err.Error())
				}
				var rtts []float64
				var lastErr error
				for i := 0; i < n; i++ {
					_, res, err := s.X.Status(s.Deadline)
					if err != nil {
						lastErr = err
						break
					}
					rtts = append(rtts, ms(res.RTT))
				}
				symbols := "ok"
				if _, err := s.Symbols(); err != nil {
					symbols = err.Error()
				}
				h := s.Hello
				c.Detail = fmt.Sprintf("tag=%s boot=%08x rtt=%.1fms", h.Tag, h.Boot, ms(s.HelloRTT))
				var b strings.Builder
				fmt.Fprintf(&b, "hello: console %s build %q boot id %08x, protocol %d, max payload %d, caps %#x, tsc %d/us (broadcast RTT %.1f ms)\n",
					h.MyIP, h.Tag, h.Boot, h.Proto, h.MaxP, h.Caps, h.TscUS, ms(s.HelloRTT))
				var ops []string
				for _, o := range h.Ops {
					ops = append(ops, fmt.Sprintf("%d=%s", o.Op, o.Name))
				}
				fmt.Fprintf(&b, "ops: %s\n", strings.Join(ops, " "))
				for _, r := range h.RO {
					fmt.Fprintf(&b, "read-only (poke refused, use --code): %#08x..%#08x\n", r.Lo, r.Hi)
				}
				if len(rtts) > 0 {
					fmt.Fprintf(&b, "unicast status RTT ms: %s (resend timer now %.0f ms)\n", fmtFloats(rtts), ms(s.X.RTO()))
				}
				if lastErr != nil {
					fmt.Fprintf(&b, "unicast status: %v (the console's ARP announce may not have reached this PC yet)\n", lastErr)
				}
				fmt.Fprintf(&b, "symbols for build %q: %s\n", h.Tag, symbols)
				c.Emit(map[string]any{"ok": true, "hello": h, "hello_rtt_ms": ms(s.HelloRTT), "unicast_rtt_ms": rtts, "rto_ms": ms(s.X.RTO()),
					"local": s.Plan.Link.Local.String(), "adapter": s.Plan.Link.Adapter, "symbols": symbols}, b.String())
				if lastErr != nil && len(rtts) == 0 {
					return ExitFailed
				}
				return ExitOK
			}
		},
	})
}

func fmtFloats(v []float64) string {
	var s []string
	for _, f := range v {
		s = append(s, fmt.Sprintf("%.1f", f))
	}
	return strings.Join(s, " ")
}
