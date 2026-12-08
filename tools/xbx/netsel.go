package main

import (
	"fmt"
	"net"
	"strings"
)

// Adapter selection, shared by every command that talks to the console (link probe on
// UDP 7720 now, the xl link on 7721 later). A PC with several adapters (Wi-Fi plus a
// host-only virtual one) sends a 255.255.255.255 broadcast out of one adapter only, and
// often the wrong one. So: pick the adapter whose subnet holds console_ip, bind the
// socket to its address, and broadcast to that subnet's directed broadcast address.

type Adapter struct {
	Name string
	IP   net.IP // IPv4
	Mask net.IPMask
}

func (a Adapter) String() string {
	ones, _ := a.Mask.Size()
	return fmt.Sprintf("%s %s/%d", a.Name, a.IP, ones)
}

// Link is the chosen way out to the console.
type Link struct {
	Adapter   string
	Local     net.IP // bind the UDP socket to this
	Broadcast net.IP // directed broadcast of the adapter's subnet
}

func directedBroadcast(ip net.IP, mask net.IPMask) net.IP {
	ip = ip.To4()
	out := make(net.IP, 4)
	for i := range out {
		out[i] = ip[i] | ^mask[i]
	}
	return out
}

func listAdapters() ([]Adapter, error) {
	ifs, err := net.Interfaces()
	if err != nil {
		return nil, err
	}
	var out []Adapter
	for _, ifc := range ifs {
		if ifc.Flags&net.FlagUp == 0 {
			continue
		}
		addrs, err := ifc.Addrs()
		if err != nil {
			continue
		}
		for _, a := range addrs {
			if n, ok := a.(*net.IPNet); ok && n.IP.To4() != nil && len(n.Mask) == net.IPv4len {
				out = append(out, Adapter{Name: ifc.Name, IP: n.IP.To4(), Mask: n.Mask})
			}
		}
	}
	return out, nil
}

// selectLink picks the adapter. bind (from --bind or config.json) overrides the subnet match
// but must still be an address of one of the adapters. Pure: the tests feed it adapter lists.
func selectLink(ads []Adapter, console net.IP, bind string) (Link, error) {
	console = console.To4()
	if bind != "" {
		b := net.ParseIP(bind).To4()
		for _, a := range ads {
			if b != nil && a.IP.Equal(b) {
				return Link{a.Name, a.IP, directedBroadcast(a.IP, a.Mask)}, nil
			}
		}
		return Link{}, fmt.Errorf("bind address %q is not an address of any adapter; adapters: %s", bind, describe(ads))
	}
	for _, a := range ads {
		if console != nil && (&net.IPNet{IP: a.IP.Mask(a.Mask), Mask: a.Mask}).Contains(console) {
			return Link{a.Name, a.IP, directedBroadcast(a.IP, a.Mask)}, nil
		}
	}
	return Link{}, fmt.Errorf("no adapter is on the console's subnet (console_ip %s); adapters: %s", console, describe(ads))
}

func describe(ads []Adapter) string {
	var s []string
	for _, a := range ads {
		s = append(s, a.String())
	}
	if len(s) == 0 {
		return "(none up)"
	}
	return strings.Join(s, ", ")
}
