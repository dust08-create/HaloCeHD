package main

import (
	"bytes"
	"encoding/binary"
	"fmt"
	"net"
	"sort"
	"strings"
	"time"
)

// The telem ping (UDP 7720): the PC sends "HTLM"+"H"+console IPv4 (hello,
// the console latches the sender as its client) and "HTLM"+"P" (ping). The console answers a ping
// with "HTLM"+"p" and a status block. The pong carries no sequence number, so replies are matched
// to pings in order; the console's own rx counter (offset 97) is what tells the two directions apart.

var telemMagic = []byte("HTLM")

type pongInfo struct {
	Client   string
	Build    string
	Presents uint32
	Rx       uint32
	Tx       uint32
	Ext      bool // the pong is long enough to carry build, presents, rx, tx
}

func cstr(b []byte) string {
	if i := bytes.IndexByte(b, 0); i >= 0 {
		b = b[:i]
	}
	return string(b)
}

// parsePong decodes a 'p' packet (offsets from the pong writer in src/dev/telem.c).
func parsePong(d []byte) (pongInfo, bool) {
	var p pongInfo
	if len(d) < 25 || string(d[:4]) != string(telemMagic) || d[4] != 'p' {
		return p, false
	}
	p.Client = net.IP(d[9:13]).String()
	if len(d) >= 105 {
		p.Ext = true
		p.Build = cstr(d[61:85])
		p.Presents = binary.LittleEndian.Uint32(d[85:])
		p.Rx = binary.LittleEndian.Uint32(d[97:])
		p.Tx = binary.LittleEndian.Uint32(d[101:])
	}
	return p, true
}

func helloPacket(ip net.IP) []byte {
	return append(append(append([]byte{}, telemMagic...), 'H'), ip.To4()...)
}

func pingPacket() []byte { return append(append([]byte{}, telemMagic...), 'P') }

type sentPing struct {
	T       time.Duration // since the probe start (first reply)
	Matched bool
}

type gotPong struct {
	T   time.Duration
	RTT time.Duration // -1: no ping was waiting for it (late)
	pongInfo
}

// matchPong gives a reply to the NEWEST unmatched ping that is still within wait; -1 if none.
// (Newest, not oldest: after a lost ping the next pong answers the next ping, not the lost one.)
func matchPong(sent []sentPing, t, wait time.Duration) int {
	for i := len(sent) - 1; i >= 0; i-- {
		if t-sent[i].T > wait {
			break // older pings are older still
		}
		if !sent[i].Matched {
			return i
		}
	}
	return -1
}

type Silence struct {
	StartS        float64 `json:"start_s"`
	LenS          float64 `json:"len_s"`
	PingsSent     int     `json:"pings_sent"`
	ConsoleRxPlus *int64  `json:"console_rx_delta,omitempty"`
	PresentsPlus  *int64  `json:"presents_delta,omitempty"`
	Verdict       string  `json:"verdict"`
}

type Report struct {
	DurationS      float64   `json:"duration_s"`
	Sent           int       `json:"pings_sent"`
	Replies        int       `json:"replies_matched"`
	Late           int       `json:"replies_late"`
	Lost           int       `json:"pings_unanswered"`
	LossPct        float64   `json:"loss_pct"`
	RTTMin         float64   `json:"rtt_min_ms"`
	RTTAvg         float64   `json:"rtt_avg_ms"`
	RTTP50         float64   `json:"rtt_p50_ms"`
	RTTP90         float64   `json:"rtt_p90_ms"`
	RTTP99         float64   `json:"rtt_p99_ms"`
	RTTMax         float64   `json:"rtt_max_ms"`
	Silences       []Silence `json:"silences"`
	LongestS       float64   `json:"longest_silence_s"`
	ConsoleRxDelta *int64    `json:"console_rx_delta,omitempty"`
	UpLossEst      *float64  `json:"up_loss_pct_est,omitempty"`
	DownLossEst    *float64  `json:"down_loss_pct_est,omitempty"`
	Build          string    `json:"console_build,omitempty"`
	Client         string    `json:"console_client_ip,omitempty"`
	Note           string    `json:"note,omitempty"`
}

func pct(sorted []float64, p float64) float64 {
	if len(sorted) == 0 {
		return 0
	}
	i := int(float64(len(sorted)-1)*p/100 + 0.5)
	return sorted[i]
}

func sampleStats(vals []float64) (mn, avg, p50, p90, p99, mx float64) {
	if len(vals) == 0 {
		return
	}
	s := append([]float64(nil), vals...)
	sort.Float64s(s)
	sum := 0.0
	for _, v := range s {
		sum += v
	}
	return s[0], sum / float64(len(s)), pct(s, 50), pct(s, 90), pct(s, 99), s[len(s)-1]
}

func ms(d time.Duration) float64 { return float64(d) / float64(time.Millisecond) }

// analyze turns the recorded pings and replies into the report. first is the anchor reply (time 0).
func analyze(sent []sentPing, pongs []gotPong, total, silenceMin time.Duration, first pongInfo) Report {
	r := Report{DurationS: total.Seconds(), Sent: len(sent), Silences: []Silence{}, Build: first.Build, Client: first.Client}
	var rtts []float64
	for _, p := range pongs {
		if p.RTT >= 0 {
			rtts = append(rtts, ms(p.RTT))
			r.Replies++
		} else {
			r.Late++
		}
	}
	for _, s := range sent {
		if !s.Matched {
			r.Lost++
		}
	}
	if r.Sent > 0 {
		r.LossPct = 100 * float64(r.Lost) / float64(r.Sent)
	}
	r.RTTMin, r.RTTAvg, r.RTTP50, r.RTTP90, r.RTTP99, r.RTTMax = sampleStats(rtts)
	// Silences: gaps between consecutive replies (the anchor reply is time 0) and the tail.
	type pt struct {
		T time.Duration
		pongInfo
	}
	pts := []pt{{0, first}}
	for _, p := range pongs {
		pts = append(pts, pt{p.T, p.pongInfo})
	}
	pingsIn := func(a, b time.Duration) int {
		n := 0
		for _, s := range sent {
			if s.T > a && s.T <= b {
				n++
			}
		}
		return n
	}
	addGap := func(a pt, b *pt) {
		end := total
		if b != nil {
			end = b.T
		}
		gap := end - a.T
		if gap <= silenceMin {
			return
		}
		s := Silence{StartS: a.T.Seconds(), LenS: gap.Seconds(), PingsSent: pingsIn(a.T, end)}
		if b != nil && a.Ext && b.Ext {
			rx := int64(int32(b.Rx - a.Rx))
			pr := int64(int32(b.Presents - a.Presents))
			s.ConsoleRxPlus, s.PresentsPlus = &rx, &pr
			var v []string
			switch {
			case rx <= 0:
				v = append(v, "pings did not reach the console")
			case int(rx) < s.PingsSent:
				v = append(v, fmt.Sprintf("console saw %d of %d pings: some lost on the way in, the rest answered late or lost on the way back", rx, s.PingsSent))
			default:
				v = append(v, "console saw every ping: replies were lost or held on the way back")
			}
			if pr == 0 {
				v = append(v, "game frame counter did not move (console stalled)")
			} else {
				v = append(v, "game kept running (presents moved): a network gap")
			}
			s.Verdict = strings.Join(v, "; ")
		} else if b == nil {
			s.Verdict = "no reply until the end of the probe"
		} else {
			s.Verdict = "no console counters in the replies"
		}
		r.Silences = append(r.Silences, s)
		if s.LenS > r.LongestS {
			r.LongestS = s.LenS
		}
	}
	for i := range pts {
		if i+1 < len(pts) {
			addGap(pts[i], &pts[i+1])
		} else {
			addGap(pts[i], nil)
		}
	}
	// Per-direction loss, from the console's own rx counter between the first and last reply.
	if n := len(pts); n >= 2 && pts[0].Ext && pts[n-1].Ext {
		rx := int64(int32(pts[n-1].Rx - pts[0].Rx))
		window := pingsIn(0, pts[n-1].T)
		r.ConsoleRxDelta = &rx
		if window > 0 && rx > 0 {
			up := 100 * (1 - float64(rx)/float64(window))
			if up < 0 {
				up = 0
			}
			r.UpLossEst = &up
			down := 100 * (1 - float64(n-1)/float64(rx))
			if down < 0 {
				down = 0
			}
			r.DownLossEst = &down
		}
		r.Note = "per-direction figures are estimates from the console's rx counter, which counts everything the console receives: other traffic to it inflates it"
	}
	return r
}
