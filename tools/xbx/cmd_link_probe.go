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
		Usage:   "xbx link probe [--duration D] [--interval D] [--dest IP] [--unicast] [--bind IP]",
		Help: `
Sends the old telem hello and then one ping per interval for the duration, and records every
reply. Reports: pings sent, replies, late replies, unanswered pings and loss percent; RTT min,
average, p50, p90, p99 and max; every silence (a gap between replies longer than the threshold,
so multi-second dropouts show up) with what the console's own counters say about it; and an
estimate of loss per direction from the console's rx counter (PC to console: pings that did not
arrive; console to PC: pongs that did not come back). The old pong has no sequence number, so
a reply is matched to the newest ping still waiting: a reply delayed past one interval can be
credited to a later ping and show a short RTT; the silence list is the evidence that does not
depend on it. Replies from any address other than console_ip (or 169.254.x) are ignored.

It binds UDP 7720 on the PC, on the adapter whose subnet holds console_ip (so a virtual
adapter is never used). The old agent (tools/xbox_agent.py) holds that port while it runs:
stop it first, or xbx refuses (exit 2) with nothing sent. The PM does that; do not stop it yourself.

Arguments:
  --duration D   how long to probe after the first reply (default: data/timings.tsv probe_duration_s)
  --interval D   time between pings (default: probe_interval_ms)
  --wait D       a ping with no reply after this counts as unanswered (default: probe_reply_wait_ms)
  --silence D    gaps between replies longer than this are listed (default: probe_silence_ms)
  --dest IP      where to send (default: data/timings.tsv probe_dest, 255.255.255.255: XNet answers
                 only the limited broadcast, not the subnet's directed one)
  --unicast      after the first reply, send to console_ip instead of the broadcast
  --dest-port N  destination port, only to test against a fake console (default: the console_port, 7720)
  --bind IP      the PC adapter address to bind and send from. Default: agent/config.json "bind",
                 else the adapter whose subnet holds console_ip. No such adapter: refused (exit 2),
                 naming the adapters found.
  --timeout D    (global) how long to wait for the first reply before exiting 3

Example:
  xbx --ticket 625 link probe --duration 10m --json

Exit codes: 0 probe finished; 1 failed (socket error); 2 refused (port 7720 busy: old agent running;
no adapter on the console's subnet); 3 console down (no reply within --timeout).`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, []string) int {
			dur := fs.Duration("duration", 0, "probe length")
			iv := fs.Duration("interval", 0, "ping interval")
			wait := fs.Duration("wait", 0, "unanswered after")
			sil := fs.Duration("silence", 0, "silence threshold")
			dest := fs.String("dest", "", "destination IP (default: data probe_dest)")
			unicast := fs.Bool("unicast", false, "switch to unicast to console_ip after the first reply")
			bind := fs.String("bind", "", "local adapter IP")
			destPort := fs.Int("dest-port", 0, "destination port (default: the console_port; for tests against a fake console)")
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
				p := probeParams{Duration: *dur, Interval: *iv, Wait: *wait, Silence: *sil, Unicast: *unicast}
				if err := errors.Join(
					def(&p.Duration, func() (time.Duration, error) { return t.Seconds("probe_duration_s") }),
					def(&p.Interval, func() (time.Duration, error) { return t.Millis("probe_interval_ms") }),
					def(&p.Wait, func() (time.Duration, error) { return t.Millis("probe_reply_wait_ms") }),
					def(&p.Silence, func() (time.Duration, error) { return t.Millis("probe_silence_ms") }),
					def(&p.HelloEvery, func() (time.Duration, error) { return t.Millis("probe_hello_ms") }),
					def(&p.Drain, func() (time.Duration, error) { return t.Millis("probe_drain_ms") }),
				); err != nil {
					return c.Fail(err.Error())
				}
				port, err := t.Int("console_port")
				if err != nil {
					return c.Fail(err.Error())
				}
				if p.Timeout, err = c.DefaultTimeout(); err != nil {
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
				d := *dest
				if d == "" {
					d = t["probe_dest"]
				}
				var dip net.IP
				switch d {
				case "console":
					dip = cip
				case "directed":
					dip = link.Broadcast
				default:
					if dip = net.ParseIP(d).To4(); dip == nil {
						return c.Refuse("bad-ip", fmt.Sprintf("destination %q is not an IPv4 address (data probe_dest or --dest)", d), nil)
					}
				}
				if *destPort == 0 {
					*destPort = port
				}
				conn, err := net.ListenPacket("udp4", net.JoinHostPort(link.Local.String(), strconv.Itoa(port)))
				if err != nil {
					if isAddrInUse(err) {
						return c.Refuse("port-busy", fmt.Sprintf("UDP %d is in use: the old agent (xbox_agent.py) is probably running; the PM stops it before a probe", port), nil)
					}
					return c.Fail("cannot bind UDP port: " + err.Error())
				}
				defer conn.Close()
				to := &net.UDPAddr{IP: dip, Port: *destPort}
				if !c.JSON {
					p.Progress = func(s string) { c.Errorf("%s\n", s) }
				}
				rep, err := runProbe(conn, to, cip, p)
				if errors.Is(err, errConsoleDown) {
					c.Detail = "no reply"
					return c.downResult(p.Timeout, cfg.ConsoleIP, fmt.Sprintf("%s:%d from %s (%s)", dip, *destPort, link.Local, link.Adapter))
				}
				if err != nil {
					return c.Fail(err.Error())
				}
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
