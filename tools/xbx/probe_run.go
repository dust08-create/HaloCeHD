package main

import (
	"errors"
	"fmt"
	"net"
	"time"
)

type probeParams struct {
	Duration, Interval, Wait, Silence time.Duration
	HelloEvery, Drain, Timeout        time.Duration
	Unicast                           bool // after the first reply, send to console_ip
	Progress                          func(string)
}

var errConsoleDown = errors.New("console down")

// acceptSource: replies count only from console_ip, or from the 169.254.x link-local fallback
// address the old agent also accepts.
func acceptSource(from, console net.IP) bool {
	if from == nil {
		return false
	}
	if from.Equal(console) {
		return true
	}
	f := from.To4()
	return f != nil && f[0] == 169 && f[1] == 254
}

type rxPkt struct {
	at   time.Time
	data []byte
	from net.IP
}

// runProbe sends the hello and pings through conn to `to` and measures. The caller closes conn
// afterwards (that also ends the reader goroutine). errConsoleDown: no reply within Timeout.
func runProbe(conn net.PacketConn, to *net.UDPAddr, cip net.IP, p probeParams) (Report, error) {
	rxc := make(chan rxPkt, 4096)
	go func() {
		buf := make([]byte, 2048)
		for {
			n, from, err := conn.ReadFrom(buf)
			if err != nil {
				if errors.Is(err, net.ErrClosed) {
					return
				}
				continue // Windows reports ICMP port-unreachable here; keep reading
			}
			pkt := rxPkt{at: time.Now(), data: append([]byte(nil), buf[:n]...)}
			if ua, ok := from.(*net.UDPAddr); ok {
				pkt.from = ua.IP
			}
			select {
			case rxc <- pkt:
			default:
			}
		}
	}()
	send := func(b []byte) error { _, err := conn.WriteTo(b, to); return err }
	pongOf := func(r rxPkt) (pongInfo, bool) {
		if !acceptSource(r.from, cip) {
			return pongInfo{}, false
		}
		return parsePong(r.data)
	}

	// Phase 1: hello + ping until the first reply.
	var first pongInfo
	var t0 time.Time
	deadline := time.Now().Add(p.Timeout)
	tick := time.NewTicker(p.HelloEvery)
	defer tick.Stop()
	if err := errors.Join(send(helloPacket(cip)), send(pingPacket())); err != nil {
		return Report{}, fmt.Errorf("send: %w", err)
	}
phase1:
	for {
		select {
		case r := <-rxc:
			if info, ok := pongOf(r); ok {
				first, t0 = info, r.at
				break phase1
			}
		case <-tick.C:
			if time.Now().After(deadline) {
				return Report{}, errConsoleDown
			}
			_ = send(helloPacket(cip))
			_ = send(pingPacket())
		}
	}
	if p.Unicast {
		to.IP = cip
	}
	// Drain: replies to the opening hello and pings that are still on their way are not measured.
	// Measuring starts at the last of them, so the console's counters line up.
	for quiet := time.Now().Add(p.Drain); time.Now().Before(quiet); {
		select {
		case r := <-rxc:
			if info, ok := pongOf(r); ok {
				first, t0 = info, r.at
				quiet = time.Now().Add(p.Drain)
			}
		case <-time.After(time.Until(quiet)):
		}
	}

	// Phase 2: one ping per interval, a reply goes to the newest ping still waiting.
	var sent []sentPing
	var got []gotPong
	since := func(at time.Time) time.Duration { return at.Sub(t0) }
	pingT := time.NewTicker(p.Interval)
	defer pingT.Stop()
	end := t0.Add(p.Duration)
	drainUntil := end.Add(p.Wait)
	lastNote := t0
	if err := send(pingPacket()); err == nil {
		sent = append(sent, sentPing{T: since(time.Now())})
	}
	for done := false; !done; {
		select {
		case r := <-rxc:
			info, ok := pongOf(r)
			if !ok {
				continue
			}
			at := since(r.at)
			g := gotPong{T: at, RTT: -1, pongInfo: info}
			if i := matchPong(sent, at, p.Wait); i >= 0 {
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
				done = true
			}
			if p.Progress != nil && now.Sub(lastNote) >= time.Minute {
				lastNote = now
				p.Progress(fmt.Sprintf("probe %s: %d pings, %d replies", since(now).Round(time.Second), len(sent), len(got)))
			}
		}
	}
	return analyze(sent, got, p.Duration, p.Silence, first), nil
}
