package main

import (
	"errors"
	"flag"
	"fmt"
	"net"
	"strconv"
	"strings"
	"syscall"
	"time"
)

func init() {
	register(&Cmd{
		Name:    "link probe",
		Summary: "measure the PC-console link with the old telem ping (UDP 7720): loss per direction, RTT spread, silences",
		Usage:   "xbx link probe [--duration D] [--interval D] [--dest IP] [--bind IP]",
		Help: `
Sends the old telem hello and then one ping per interval for the duration, and records every
reply. Reports: pings sent, replies, late replies, unanswered pings and loss percent; RTT min,
average, p50, p90, p99 and max; every silence (a gap between replies longer than the threshold,
so multi-second dropouts show up) with what the console's own counters say about it; and an
estimate of loss per direction from the console's rx counter (PC to console: pings that did not
arrive; console to PC: pongs that did not come back). The old pong has no sequence number, so
a reply is matched to the newest ping still waiting: a reply delayed past one interval can be credited to
a later ping and show a short RTT; the silence list is the evidence that does not depend on it.

It binds UDP 7720 on the PC. The old agent (tools/xbox_agent.py) holds that port while it runs:
stop it first, or xbx refuses (exit 2) with nothing sent. The PM does that; do not stop it yourself.

Arguments:
  --duration D   how long to probe after the first reply (default: data/timings.tsv probe_duration_s)
  --interval D   time between pings (default: probe_interval_ms)
  --wait D       a ping with no reply after this counts as unanswered (default: probe_reply_wait_ms)
  --silence D    gaps between replies longer than this are listed (default: probe_silence_ms)
  --dest IP      where to send (default: the directed broadcast of the console's subnet, e.g.
                 192.168.12.255: the console has not heard us yet, so no unicast)
  --unicast      after the first reply, send to console_ip instead of the broadcast
  --dest-port N  destination port if not the console_port (testing against a fake console)
  --bind IP      the PC adapter address to bind and send from. Default: agent/config.json "bind",
                 else the adapter whose subnet holds console_ip. No such adapter: refused (exit 2),
                 naming the adapters found.
  --timeout D    (global) how long to wait for the first reply before exiting 3

Example:
  xbx --ticket 625 link probe --duration 10m --json

Exit codes: 0 probe finished; 1 failed (socket error); 2 refused (port 7720 busy: old agent running);
3 console down (no reply within --timeout).`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			dur := fs.Duration("duration", 0, "probe length")
			iv := fs.Duration("interval", 0, "ping interval")
			wait := fs.Duration("wait", 0, "unanswered after")
			sil := fs.Duration("silence", 0, "silence threshold")
			dest := fs.String("dest", "", "destination IP (default: the adapter subnet's directed broadcast)")
			unicast := fs.Bool("unicast", false, "switch to unicast to console_ip after the first reply")
			bind := fs.String("bind", "", "local adapter IP")
			destPort := fs.Int("dest-port", 0, "destination port (default: the local port)")
			return func(c *Ctx, _ []string) int {
				t, err := loadTimings()
				if err != nil {
					return c.Fail(err.Error())
				}
				def := func(v *time.Duration, load func() (time.Duration, error)) error {
					if *v > 0 {
						return nil
					}
					d, err := load()
					*v = d
					return err
				}
				if err := errors.Join(
					def(dur, func() (time.Duration, error) { return t.Seconds("probe_duration_s") }),
					def(iv, func() (time.Duration, error) { return t.Millis("probe_interval_ms") }),
					def(wait, func() (time.Duration, error) { return t.Millis("probe_reply_wait_ms") }),
					def(sil, func() (time.Duration, error) { return t.Millis("probe_silence_ms") }),
				); err != nil {
					return c.Fail(err.Error())
				}
				helloEvery, err := t.Millis("probe_hello_ms")
				if err != nil {
					return c.Fail(err.Error())
				}
				port, err := t.Int("console_port")
				if err != nil {
					return c.Fail(err.Error())
				}
				timeout, err := c.DefaultTimeout()
				if err != nil {
					return c.Fail(err.Error())
				}
				cfg, err := loadConfig()
				if err != nil {
					return c.Fail(err.Error())
				}
				cip := net.ParseIP(cfg.ConsoleIP).To4()
				if cip == nil {
					return c.Refuse("bad-ip", fmt.Sprintf("console_ip %q is not an IPv4 address", cfg.ConsoleIP), nil)
				}
				b := *bind
				if b == "" {
					b = cfg.Bind
				}
				ads, err := listAdapters()
				if err != nil {
					return c.Fail(err.Error())
				}
				link, err := selectLink(ads, cip, b)
				if err != nil {
					return c.Refuse("no-adapter", err.Error(), nil)
				}
				dip := link.Broadcast
				if *dest != "" {
					if dip = net.ParseIP(*dest).To4(); dip == nil {
						return c.Refuse("bad-ip", fmt.Sprintf("--dest %q is not an IPv4 address", *dest), nil)
					}
				}
				b = link.Local.String()
				if *destPort == 0 {
					*destPort = port
				}
				conn, err := net.ListenPacket("udp4", net.JoinHostPort(b, strconv.Itoa(port)))
				if err != nil {
					if isAddrInUse(err) {
						return c.Refuse("port-busy", fmt.Sprintf("UDP %d is in use: the old agent (xbox_agent.py) is probably running; the PM stops it before a probe", port), nil)
					}
					return c.Fail("cannot bind UDP port: " + err.Error())
				}
				defer conn.Close()
				to := &net.UDPAddr{IP: dip, Port: *destPort}

				type rx struct {
					at   time.Time
					data []byte
					from net.IP
				}
				rxc := make(chan rx, 4096)
				go func() {
					buf := make([]byte, 2048)
					for {
						n, from, err := conn.ReadFrom(buf)
						if err != nil {
							if ne, ok := err.(net.Error); ok && ne.Timeout() {
								continue
							}
							if errors.Is(err, net.ErrClosed) {
								return
							}
							continue // Windows reports ICMP port-unreachable here; keep reading
						}
						pkt := rx{at: time.Now(), data: append([]byte(nil), buf[:n]...)}
						if ua, ok := from.(*net.UDPAddr); ok {
							pkt.from = ua.IP
						}
						select {
						case rxc <- pkt:
						default:
						}
					}
				}()
				send := func(p []byte) error { _, err := conn.WriteTo(p, to); return err }

				// Phase 1: hello + ping until the first pong.
				var first pongInfo
				var t0 time.Time
				deadline := time.Now().Add(timeout)
				tick := time.NewTicker(helloEvery)
				defer tick.Stop()
				if err := errors.Join(send(helloPacket(cip)), send(pingPacket())); err != nil {
					return c.Fail("send: " + err.Error())
				}
			phase1:
				for {
					select {
					case p := <-rxc:
						if info, ok := parsePong(p.data); ok {
							first, t0 = info, p.at
							if *unicast {
								to.IP = cip
							}
							break phase1
						}
					case <-tick.C:
						if time.Now().After(deadline) {
							c.Detail = "no reply"
							return c.downResult(timeout, cfg.ConsoleIP, fmt.Sprintf("%s:%d from %s (%s)", to.IP, *destPort, link.Local, link.Adapter))
						}
						_ = send(helloPacket(cip))
						_ = send(pingPacket())
					}
				}

				// Phase 2: one ping per interval, matched to replies in order.
				var sent []sentPing
				var got []gotPong
				since := func(at time.Time) time.Duration { return at.Sub(t0) }
				pingT := time.NewTicker(*iv)
				defer pingT.Stop()
				end := t0.Add(*dur)
				drainUntil := end.Add(*wait)
				lastNote := t0
				if err := send(pingPacket()); err == nil {
					sent = append(sent, sentPing{T: 0})
				}
				for {
					select {
					case p := <-rxc:
						info, ok := parsePong(p.data)
						if !ok {
							continue
						}
						at := since(p.at)
						g := gotPong{T: at, RTT: -1, pongInfo: info}
						if i := matchPong(sent, at, *wait); i >= 0 {
							sent[i].Matched = true
							g.RTT = at - sent[i].T
						}
						got = append(got, g)
					case now := <-pingT.C:
						if now.Before(end) {
							if err := send(pingPacket()); err == nil {
								sent = append(sent, sentPing{T: since(now)})
							}
						} else if now.After(drainUntil) {
							goto done
						}
						if !c.JSON && now.Sub(lastNote) >= time.Minute {
							lastNote = now
							c.Errorf("probe %s: %d pings, %d replies\n", since(now).Round(time.Second), len(sent), len(got))
						}
					}
				}
			done:
				rep := analyze(sent, got, *dur, *sil, first)
				c.Detail = fmt.Sprintf("sent=%d lost=%d longest_silence=%.1fs", rep.Sent, rep.Lost, rep.LongestS)
				c.Emit(map[string]any{"ok": true, "report": rep}, rep.text())
				return ExitOK
			}
		},
	})
}

func isAddrInUse(err error) bool {
	if errors.Is(err, syscall.EADDRINUSE) {
		return true
	}
	// Windows: WSAEADDRINUSE 10048 ("Only one usage of each socket address").
	s := err.Error()
	return strings.Contains(s, "Only one usage") || strings.Contains(s, "forbidden by its access permissions") || strings.Contains(s, "address already in use")
}

func (c *Ctx) downResult(timeout time.Duration, consoleIP, dest string) int {
	msg := fmt.Sprintf("no reply from the console in %s (console_ip %s, sent to %s). Check: console on and in the game, same Wi-Fi, firewall rule for inbound UDP 7720", timeout, consoleIP, dest)
	if c.JSON {
		c.Emit(map[string]any{"ok": false, "console_down": true, "message": msg}, "")
	} else {
		c.Errorf("xbx: %s\n", msg)
	}
	return ExitDown
}

func (r Report) text() string {
	var b strings.Builder
	fmt.Fprintf(&b, "link probe: %.0f s, console build %q, console's client %s\n", r.DurationS, r.Build, r.Client)
	fmt.Fprintf(&b, "pings sent %d, replies %d, late replies %d, unanswered %d (%.1f%% loss)\n", r.Sent, r.Replies, r.Late, r.Lost, r.LossPct)
	fmt.Fprintf(&b, "RTT ms: min %.1f  avg %.1f  p50 %.1f  p90 %.1f  p99 %.1f  max %.1f\n", r.RTTMin, r.RTTAvg, r.RTTP50, r.RTTP90, r.RTTP99, r.RTTMax)
	if r.ConsoleRxDelta != nil {
		fmt.Fprintf(&b, "console rx counter moved by %d\n", *r.ConsoleRxDelta)
	}
	if r.UpLossEst != nil && r.DownLossEst != nil {
		fmt.Fprintf(&b, "loss estimate: PC->console %.1f%%, console->PC %.1f%%\n", *r.UpLossEst, *r.DownLossEst)
	}
	if len(r.Silences) == 0 {
		b.WriteString("silences: none\n")
	} else {
		fmt.Fprintf(&b, "silences: %d, longest %.1f s\n", len(r.Silences), r.LongestS)
		for _, s := range r.Silences {
			fmt.Fprintf(&b, "  at %.1f s for %.1f s (%d pings sent): %s\n", s.StartS, s.LenS, s.PingsSent, s.Verdict)
		}
	}
	if r.Note != "" {
		fmt.Fprintf(&b, "note: %s\n", r.Note)
	}
	return b.String()
}
