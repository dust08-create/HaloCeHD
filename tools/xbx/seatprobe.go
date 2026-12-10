package main

import (
	"net"
	"sync"
	"time"
)

// probeEvery is the least time between two probes of one waiter process: the probe binds UDP 7721
// for up to 3 s, and the holder's own next command needs that port.
var probeEvery = 30 * time.Second

var probeState struct {
	mu   sync.Mutex
	last time.Time
}

// probeNow is the clock of the probe throttle (a test moves it).
var probeNow = time.Now

// probeWait is how long the probe waits for the console's hello answer.
var probeWait = 3 * time.Second

// consoleSilent is the real Silent of the seat: a quiet hello to the console. True only when the
// console does not answer. A console that answers keeps its holder, rebooted or not: a drill crash
// or a boot loop that the holder arranged on purpose looks the same as a dead holder's reboot, so
// only silence ends the lease early. Anything unclear (no adapter, port busy because the holder's
// command is running, a hello error other than silence) is "not silent": a holder is never evicted
// on a doubt. A waiter probes at most once per probeEvery. The holder's lock carries no "command
// running" flag, but a running command renews the lock every ttl/4 (keepSeat), so a holder idle
// for seat_idle_min (10 min) has no command running while the ttl is under 40 min.
func consoleSilent(_ *Lock) bool {
	probeState.mu.Lock()
	if n := probeNow(); !probeState.last.IsZero() && n.Sub(probeState.last) < probeEvery {
		probeState.mu.Unlock()
		return false
	} else {
		probeState.last = n
	}
	probeState.mu.Unlock()
	t, err := loadTimings()
	if err != nil {
		return false
	}
	rc, err := loadRTOCfg(t)
	if err != nil {
		return false
	}
	port, err := t.Int("xl_port")
	if err != nil {
		return false
	}
	var (
		conn     net.PacketConn
		plan     linkPlan
		uni, bcA *net.UDPAddr
	)
	if linkOverride != nil {
		var lerr error
		if conn, plan, uni, bcA, lerr = linkOverride(port); lerr != nil {
			return false
		}
	} else {
		var refusal string
		if plan, refusal, err = planLink(""); refusal != "" || err != nil {
			return false
		}
		if conn, err = bindUDP(plan.Link.Local, port); err != nil {
			return false
		}
		uni, bcA = &net.UDPAddr{IP: plan.CIP, Port: port}, &net.UDPAddr{IP: net.IPv4bcast, Port: port}
	}
	x := newXL(conn, plan.CIP, uni, bcA, rc)
	defer x.Close()
	_, _, err = x.Hello(time.Now().Add(probeWait))
	return errorsIsDown(err)
}
