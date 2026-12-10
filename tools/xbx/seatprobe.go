package main

import (
	"net"
	"time"
)

// consoleSilent is the real Silent of the seat: a quiet hello to the console. True when it does not
// answer, or answers with a boot id other than the one the last xbx command saw (it rebooted since
// the holder last looked). Anything unclear (no adapter, port busy because the holder's command is
// running, no earlier boot id) is "not silent": a holder is never evicted on a doubt.
func consoleSilent(_ *Lock) bool {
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
	h, _, err := x.Hello(time.Now().Add(3 * time.Second))
	if errorsIsDown(err) {
		return true
	}
	if err != nil {
		return false
	}
	last := readBootLast()
	return last != 0 && last != h.Boot
}
