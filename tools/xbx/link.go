package main

import (
	"errors"
	"fmt"
	"net"
	"strconv"
	"strings"
	"syscall"
	"time"
)

// The PC end of both console links, shared by link probe (old telem, UDP 7720) and the xl
// commands (UDP 7721): the socket bind, the receive pump and the accepted-source rule.

var errPortBusy = errors.New("port busy")

func isAddrInUse(err error) bool {
	if errors.Is(err, syscall.EADDRINUSE) {
		return true
	}
	// Windows: WSAEADDRINUSE 10048 ("Only one usage of each socket address").
	s := err.Error()
	return strings.Contains(s, "Only one usage") || strings.Contains(s, "forbidden by its access permissions") || strings.Contains(s, "address already in use")
}

// bindUDP binds UDP port on the adapter address local. errPortBusy (wrapped) when it is taken.
func bindUDP(local net.IP, port int) (net.PacketConn, error) {
	conn, err := net.ListenPacket("udp4", net.JoinHostPort(local.String(), strconv.Itoa(port)))
	if err != nil {
		if isAddrInUse(err) {
			return nil, fmt.Errorf("UDP %d: %w", port, errPortBusy)
		}
		return nil, fmt.Errorf("cannot bind UDP port %d: %v", port, err)
	}
	return conn, nil
}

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

// startRx reads conn until it is closed and queues every datagram (dropping when the queue is full).
func startRx(conn net.PacketConn) <-chan rxPkt {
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
	return rxc
}

// linkPlan is what a console command needs to open a link: the adapter and the console address.
type linkPlan struct {
	Link Link
	CIP  net.IP
	Conf Config
}

// planLink reads agent/config.json and picks the adapter on the console's subnet.
// A refusal (bad ip, no adapter) comes back as refuseCode != "".
func planLink(bind string) (p linkPlan, refuseCode string, err error) {
	cfg, err := loadConfig()
	if err != nil {
		return p, "", err
	}
	cip := net.ParseIP(cfg.ConsoleIP).To4()
	if cip == nil {
		return p, "bad-ip", fmt.Errorf("console_ip %q is not an IPv4 address", cfg.ConsoleIP)
	}
	if bind == "" {
		bind = cfg.Bind
	}
	ads, err := listAdapters()
	if err != nil {
		return p, "", err
	}
	l, err := selectLink(ads, cip, bind)
	if err != nil {
		return p, "no-adapter", err
	}
	return linkPlan{Link: l, CIP: cip, Conf: cfg}, "", nil
}
