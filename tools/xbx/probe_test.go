package main

import (
	"encoding/binary"
	"testing"
	"time"
)

func mkPong(presents, rx uint32) []byte {
	d := make([]byte, 129)
	copy(d, "HTLM")
	d[4] = 'p'
	copy(d[9:], []byte{192, 168, 12, 5})
	copy(d[61:], "m1971pta")
	binary.LittleEndian.PutUint32(d[85:], presents)
	binary.LittleEndian.PutUint32(d[97:], rx)
	return d
}

func TestParsePong(t *testing.T) {
	p, ok := parsePong(mkPong(10, 20))
	if !ok || !p.Ext || p.Build != "m1971pta" || p.Presents != 10 || p.Rx != 20 || p.Client != "192.168.12.5" {
		t.Fatalf("%+v %v", p, ok)
	}
	if _, ok := parsePong([]byte("HTLMR")); ok {
		t.Fatal("a telem batch is not a pong")
	}
}

func TestMatchPongSkipsExpiredPings(t *testing.T) {
	sent := []sentPing{{T: 0}, {T: 200 * time.Millisecond}}
	if i := matchPong(sent, 1100*time.Millisecond, time.Second); i != 1 {
		t.Fatalf("ping 0 is older than the wait: want 1, got %d", i)
	}
	sent[1].Matched = true
	if i := matchPong(sent, 1100*time.Millisecond, time.Second); i != -1 {
		t.Fatalf("nothing waiting: got %d", i)
	}
}

func TestAnalyzeFindsSilenceAndDirection(t *testing.T) {
	// pings every 1 s; replies at 1 s, then a 5 s hole with the console still running its frames, then 7 s
	var sent []sentPing
	for i := 0; i <= 8; i++ {
		sent = append(sent, sentPing{T: time.Duration(i) * time.Second})
	}
	first := pongInfo{Ext: true, Presents: 100, Rx: 1000}
	pongs := []gotPong{
		{T: time.Second, RTT: 20 * time.Millisecond, pongInfo: pongInfo{Ext: true, Presents: 160, Rx: 1001}},
		{T: 7 * time.Second, RTT: 30 * time.Millisecond, pongInfo: pongInfo{Ext: true, Presents: 460, Rx: 1007}},
	}
	r := analyze(sent, pongs, 8*time.Second, 2*time.Second, first)
	if len(r.Silences) != 1 || r.Silences[0].LenS != 6 || r.LongestS != 6 {
		t.Fatalf("silences: %+v", r.Silences)
	}
	s := r.Silences[0]
	if *s.ConsoleRxPlus != 6 || *s.PresentsPlus != 300 {
		t.Fatalf("counters across the gap: rx %d presents %d", *s.ConsoleRxPlus, *s.PresentsPlus)
	}
	if r.RTTMin != 20 || r.RTTMax != 30 || r.Replies != 2 {
		t.Fatalf("rtt: %+v", r)
	}
	// 7 pings in the window (1..7), console saw 7: no loss going in; 2 pongs for 7 received: loss coming back
	if r.UpLossEst == nil || *r.UpLossEst != 0 || r.DownLossEst == nil || *r.DownLossEst < 70 {
		t.Fatalf("direction estimate: up %v down %v", r.UpLossEst, r.DownLossEst)
	}
}
