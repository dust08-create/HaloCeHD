package main

import (
	"encoding/binary"
	"errors"
	"net"
	"testing"
	"time"
)

var loop = net.IPv4(127, 0, 0, 1)

func testParams() probeParams {
	return probeParams{Duration: time.Second, Interval: 20 * time.Millisecond, Wait: 200 * time.Millisecond, Silence: time.Second,
		HelloEvery: 50 * time.Millisecond, Drain: 100 * time.Millisecond, Timeout: 500 * time.Millisecond}
}

// fakeConsole answers pings like the old telem: pong with the rx counter. It drops every 4th ping's reply.
func fakeConsole(t *testing.T) *net.UDPConn {
	c, err := net.ListenUDP("udp4", &net.UDPAddr{IP: loop})
	if err != nil {
		t.Fatal(err)
	}
	go func() {
		buf := make([]byte, 100)
		var rx, n uint32
		for {
			k, from, err := c.ReadFromUDP(buf)
			if err != nil {
				return
			}
			rx++
			if k < 5 || buf[4] != 'P' {
				continue
			}
			n++
			if n%4 == 0 {
				continue
			}
			d := make([]byte, 129)
			copy(d, "HTLMp")
			copy(d[61:], "fake")
			binary.LittleEndian.PutUint32(d[85:], rx)
			binary.LittleEndian.PutUint32(d[97:], rx)
			c.WriteToUDP(d, from)
		}
	}()
	return c
}

func TestRunProbeOverLoopbackSeesLossPerDirection(t *testing.T) {
	fake := fakeConsole(t)
	defer fake.Close()
	conn, err := net.ListenPacket("udp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	rep, err := runProbe(conn, fake.LocalAddr().(*net.UDPAddr), loop, testParams())
	if err != nil {
		t.Fatal(err)
	}
	if rep.Sent < 30 || rep.Replies < 20 || rep.Lost < 5 || rep.Build != "fake" {
		t.Fatalf("%+v", rep)
	}
	if rep.UpLossEst == nil || *rep.UpLossEst > 5 || *rep.DownLossEst < 15 || *rep.DownLossEst > 35 {
		t.Fatalf("every ping reached the fake and a quarter of the replies were dropped: up %v down %v", rep.UpLossEst, rep.DownLossEst)
	}
}

func TestRunProbeNoConsoleIsDown(t *testing.T) {
	conn, err := net.ListenPacket("udp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	dead, _ := net.ListenUDP("udp4", &net.UDPAddr{IP: loop})
	addr := dead.LocalAddr().(*net.UDPAddr) // nobody reads it
	defer dead.Close()
	if _, err := runProbe(conn, addr, loop, testParams()); !errors.Is(err, errConsoleDown) {
		t.Fatalf("want console down, got %v", err)
	}
}

func TestAcceptSource(t *testing.T) {
	c := net.IPv4(192, 168, 12, 130)
	for from, want := range map[string]bool{"192.168.12.130": true, "169.254.7.7": true, "192.168.12.9": false, "192.168.56.1": false} {
		if got := acceptSource(net.ParseIP(from), c); got != want {
			t.Errorf("%s: got %v", from, got)
		}
	}
	if acceptSource(nil, c) {
		t.Error("nil source accepted")
	}
}
