package main

import (
	"net"
	"strings"
	"testing"
)

func ad(name, ip string, bits int) Adapter {
	return Adapter{name, net.ParseIP(ip).To4(), net.CIDRMask(bits, 32)}
}

func TestSelectLinkPicksConsoleSubnet(t *testing.T) {
	ads := []Adapter{ad("Ethernet 2", "192.168.56.1", 24), ad("Wi-Fi", "192.168.12.196", 24)}
	l, err := selectLink(ads, net.ParseIP("192.168.12.130"), "")
	if err != nil || l.Adapter != "Wi-Fi" || !l.Local.Equal(net.ParseIP("192.168.12.196")) || !l.Broadcast.Equal(net.ParseIP("192.168.12.255")) {
		t.Fatalf("%+v %v", l, err)
	}
}

func TestSelectLinkDirectedBroadcastOfWiderMask(t *testing.T) {
	l, err := selectLink([]Adapter{ad("Wi-Fi", "10.0.5.7", 20)}, net.ParseIP("10.0.1.9"), "")
	if err != nil || !l.Broadcast.Equal(net.ParseIP("10.0.15.255")) {
		t.Fatalf("%+v %v", l, err)
	}
}

func TestSelectLinkNoMatchRefusesAndNamesAdapters(t *testing.T) {
	ads := []Adapter{ad("Ethernet 2", "192.168.56.1", 24)}
	_, err := selectLink(ads, net.ParseIP("192.168.12.130"), "")
	if err == nil || !strings.Contains(err.Error(), "Ethernet 2") {
		t.Fatalf("want an error naming the adapters: %v", err)
	}
}

func TestSelectLinkExplicitBindOverrides(t *testing.T) {
	ads := []Adapter{ad("Ethernet 2", "192.168.56.1", 24), ad("Wi-Fi", "192.168.12.196", 24)}
	l, err := selectLink(ads, net.ParseIP("192.168.12.130"), "192.168.56.1")
	if err != nil || l.Adapter != "Ethernet 2" {
		t.Fatalf("%+v %v", l, err)
	}
	if _, err := selectLink(ads, net.ParseIP("192.168.12.130"), "1.2.3.4"); err == nil {
		t.Fatal("a bind that is no adapter's address must be refused")
	}
}
