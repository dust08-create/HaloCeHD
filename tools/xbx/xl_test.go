package main

import (
	"bytes"
	"encoding/binary"
	"errors"
	"net"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

// fakeXL is a console that speaks the xl wire format over loopback: the hello, status, peek,
// poke, cpoke and reboot ops, a per-session reply cache (a resent sequence is replayed, not
// executed again) and optional loss in both directions. The client under test is the real XL.
type fakeXL struct {
	conn     *net.UDPConn
	mu       sync.Mutex
	mem      []byte // base fakeBase
	cache    map[[2]uint32][]byte
	sessions map[uint32]bool
	execs    atomic.Int64 // ops executed (not replayed)
	pokes    atomic.Int64
	rx       atomic.Int64
	dropReq  func(n int64) bool // drop request number n
	dropRep  func(n int64) bool // drop reply number n
	sent     atomic.Int64
	reboots  atomic.Int64
	tag      string
}

const fakeBase = 0x10000

func newFakeXL(t *testing.T) *fakeXL {
	c, err := net.ListenUDP("udp4", &net.UDPAddr{IP: loop})
	if err != nil {
		t.Fatal(err)
	}
	f := &fakeXL{conn: c, mem: make([]byte, 0x1000), cache: map[[2]uint32][]byte{}, sessions: map[uint32]bool{}, tag: "tfake"}
	go f.serve()
	t.Cleanup(func() { c.Close() })
	return f
}

func (f *fakeXL) addr() *net.UDPAddr { return f.conn.LocalAddr().(*net.UDPAddr) }

func (f *fakeXL) inMem(a uint32, l int) bool {
	return a >= fakeBase && int(a-fakeBase)+l <= len(f.mem) && l >= 0
}

func (f *fakeXL) serve() {
	buf := make([]byte, 2048)
	for {
		n, from, err := f.conn.ReadFromUDP(buf)
		if err != nil {
			return
		}
		rn := f.rx.Add(1)
		if f.dropReq != nil && f.dropReq(rn) {
			continue
		}
		d := append([]byte(nil), buf[:n]...)
		if n < xlHdr || string(d[:4]) != "XLNK" {
			continue
		}
		op, session, seq := d[5], le32(d, 8), le32(d, 12)
		f.mu.Lock()
		rep := f.cache[[2]uint32{session, seq}]
		if rep == nil {
			rep = f.handle(op, session, seq, d[xlHdr:])
			if len(rep) <= 176 {
				f.cache[[2]uint32{session, seq}] = rep
			}
		}
		f.mu.Unlock()
		sn := f.sent.Add(1)
		if f.dropRep != nil && f.dropRep(sn) {
			continue
		}
		f.conn.WriteToUDP(rep, from)
	}
}

func (f *fakeXL) handle(op byte, session, seq uint32, q []byte) []byte {
	f.execs.Add(1)
	r := make([]byte, 4, 1400)
	put32 := func(b []byte, v uint32) []byte { return binary.LittleEndian.AppendUint32(b, v) }
	put16 := func(b []byte, v uint16) []byte { return binary.LittleEndian.AppendUint16(b, v) }
	reply := func(p []byte) []byte {
		h := buildPkt(op, session, seq, p)
		binary.LittleEndian.PutUint16(h[6:], 1)
		return h
	}
	if op == opHello {
		f.sessions[session] = true
	} else if !f.sessions[session] {
		return reply(put32(nil, xlENoSess))
	}
	switch op {
	case opHello:
		r = put32(r, 0xB007)
		r = put16(r, 1)
		r = put16(r, 1400)
		r = put32(r, 1400)
		r = append(r, q[:4]...)
		r = put32(r, 1)
		tag := make([]byte, 24)
		copy(tag, f.tag)
		r = append(r, tag...)
		names := "\x01hello\x00\x02status\x00\x03peek\x00\x04poke\x00\x05cpoke\x00\x06reboot\x00"
		r = put16(r, 6)
		r = append(r, names...)
		r = put16(r, 4)
		for _, v := range []uint32{fakeBase + 0x800, fakeBase + 0x900, 0, 0, 0, 0, 0, 0} {
			r = put32(r, v)
		}
	case opStatus:
		r = put32(r, 100)
		r = put32(r, 200)
		r = put32(r, 300)
		r = put32(r, 1)
		r = put32(r, 0xB007)
		m := make([]byte, 32)
		copy(m, "b30")
		r = append(r, m...)
		for i := uint32(0); i < 10; i++ {
			r = put32(r, 1000+i)
		}
	case opPeek:
		cnt := int(le16(q, 0))
		r = put16(r, uint16(cnt))
		r = put16(r, 0)
		for k := 0; k < cnt; k++ {
			a, l := le32(q, 4+8*k), int(le16(q, 8+8*k))
			if f.inMem(a, l) {
				r = put16(r, 0)
				r = put16(r, uint16(l))
				r = append(r, f.mem[a-fakeBase:int(a-fakeBase)+l]...)
			} else {
				r = put16(r, 1)
				r = put16(r, 0)
			}
		}
	case opPoke:
		cnt := int(le16(q, 0))
		r = put16(r, uint16(cnt))
		r = put16(r, 0)
		o := 4
		for k := 0; k < cnt; k++ {
			a, l := le32(q, o), int(le16(q, o+4))
			d := q[o+8 : o+8+l]
			o += 8 + l
			st := uint16(0)
			switch {
			case l == 0:
				st = 3
			case a < fakeBase+0x900 && a+uint32(l) > fakeBase+0x800:
				st = 1
			case !f.inMem(a, l):
				st = 2
			default:
				copy(f.mem[a-fakeBase:], d)
				f.pokes.Add(1)
			}
			r = put16(r, st)
		}
		for len(r)%4 != 0 {
			r = append(r, 0)
		}
	case opCpoke:
		a, l := le32(q, 0), int(le16(q, 4))
		st := uint32(0)
		if !f.inMem(a, l) {
			st = 2
		} else {
			copy(f.mem[a-fakeBase:], q[8:8+l])
		}
		r = r[:0]
		r = put32(r, st)
		r = put16(r, uint16(l))
		r = put16(r, 0)
		if st == 0 {
			r = append(r, f.mem[a-fakeBase:int(a-fakeBase)+l]...)
		}
	case opReboot:
		if string(q[:4]) != "BOOT" || (len(q) >= 8 && le32(q, 4) != 0) {
			return reply(put32(nil, xlEBad))
		}
		f.reboots.Add(1)
	default:
		return reply(put32(nil, xlEOp))
	}
	return reply(r)
}

func testXL(t *testing.T, f *fakeXL) *XL {
	conn, err := net.ListenPacket("udp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	cfg := rtoCfg{Init: 40 * time.Millisecond, Min: 10 * time.Millisecond, Max: 200 * time.Millisecond, K: 4}
	x := newXL(conn, loop.To4(), f.addr(), f.addr(), cfg)
	t.Cleanup(x.Close)
	return x
}

func dl(d time.Duration) time.Time { return time.Now().Add(d) }

func TestHelloStatusPeekPoke(t *testing.T) {
	f := newFakeXL(t)
	x := testXL(t, f)
	h, _, err := x.Hello(dl(2 * time.Second))
	if err != nil {
		t.Fatal(err)
	}
	if h.Tag != "tfake" || h.Boot != 0xB007 || len(h.Ops) != 6 || h.Ops[5].Name != "reboot" || len(h.RO) != 4 || h.RO[0].Lo != fakeBase+0x800 {
		t.Fatalf("hello parsed wrong: %+v", h)
	}
	st, _, err := x.Status(dl(2 * time.Second))
	if err != nil || st.Frame != 300 || st.Map != "b30" || st.NoSess != 1009 {
		t.Fatalf("status: %+v %v", st, err)
	}
	sts, err := x.Poke([]PokeReq{{fakeBase + 4, []byte{1, 2, 3, 4}}, {fakeBase + 0x800, []byte{9}}, {0x5, []byte{1}}}, dl(2*time.Second))
	if err != nil || sts[0] != 0 || sts[1] != 1 || sts[2] != 2 {
		t.Fatalf("poke statuses %v %v", sts, err)
	}
	res, err := x.Peek([]PeekReq{{fakeBase + 4, 4}, {0x5, 4}}, dl(2*time.Second))
	if err != nil || !bytes.Equal(res[0].Data, []byte{1, 2, 3, 4}) || res[1].Status != 1 || res[1].Data != nil {
		t.Fatalf("peek: %+v %v", res, err)
	}
	cs, rb, err := x.Cpoke(fakeBase+0x10, []byte{0xC3}, dl(2*time.Second))
	if err != nil || cs != 0 || !bytes.Equal(rb, []byte{0xC3}) {
		t.Fatalf("cpoke: %d %x %v", cs, rb, err)
	}
	if err := x.Reboot(dl(2 * time.Second)); err != nil || f.reboots.Load() != 1 {
		t.Fatalf("reboot: %v (%d)", err, f.reboots.Load())
	}
}

// A resent command executes once: the console replays its cached reply. Lose the first
// request and the first reply of every command.
func TestResendExecutesOnce(t *testing.T) {
	f := newFakeXL(t)
	x := testXL(t, f)
	if _, _, err := x.Hello(dl(2 * time.Second)); err != nil {
		t.Fatal(err)
	}
	// every second reply is lost: the client resends, the console must replay
	f.dropRep = func(n int64) bool { return n%2 == 0 }
	for i := 0; i < 20; i++ {
		sts, err := x.Poke([]PokeReq{{fakeBase + 0x20, []byte{byte(i)}}}, dl(3*time.Second))
		if err != nil || sts[0] != 0 {
			t.Fatalf("poke %d: %v %v", i, sts, err)
		}
	}
	if got := f.pokes.Load(); got != 20 {
		t.Fatalf("20 pokes executed %d times (a resend ran twice)", got)
	}
	if x.Resent.Load() == 0 {
		t.Fatal("no resend happened: the loss injection did not bite")
	}
}

func TestNoSessionRehello(t *testing.T) {
	f := newFakeXL(t)
	x := testXL(t, f)
	if _, _, err := x.Hello(dl(2 * time.Second)); err != nil {
		t.Fatal(err)
	}
	f.mu.Lock()
	f.sessions = map[uint32]bool{} // the console forgot us
	f.mu.Unlock()
	if _, _, err := x.Status(dl(2 * time.Second)); err != nil {
		t.Fatalf("status after a forgotten session: %v", err)
	}
}

func TestTimeoutDoesNotGiveUpEarly(t *testing.T) {
	f := newFakeXL(t)
	x := testXL(t, f)
	f.dropReq = func(int64) bool { return true } // silent console
	start := time.Now()
	_, _, err := x.Hello(dl(400 * time.Millisecond))
	if !errors.Is(err, errTimeout) {
		t.Fatalf("want errTimeout, got %v", err)
	}
	if el := time.Since(start); el < 380*time.Millisecond || el > 900*time.Millisecond {
		t.Fatalf("gave up after %v, the deadline was 400 ms", el)
	}
	if x.Resent.Load() < 3 {
		t.Fatalf("only %d resends in 400 ms", x.Resent.Load())
	}
}

func TestSilenceThenAnswer(t *testing.T) {
	f := newFakeXL(t)
	x := testXL(t, f)
	if _, _, err := x.Hello(dl(2 * time.Second)); err != nil {
		t.Fatal(err)
	}
	var silent atomic.Bool
	silent.Store(true)
	f.dropReq = func(int64) bool { return silent.Load() }
	go func() { time.Sleep(600 * time.Millisecond); silent.Store(false) }()
	if _, _, err := x.Status(dl(5 * time.Second)); err != nil {
		t.Fatalf("a 600 ms silence must be ridden out by the resend: %v", err)
	}
}

func TestPlanPeek(t *testing.T) {
	var reqs []PeekReq
	for i := 0; i < 150; i++ {
		reqs = append(reqs, PeekReq{uint32(i * 8), 4})
	}
	reqs = append(reqs, PeekReq{0x100000, 3000})
	plan := planPeek(reqs)
	total := 0
	for _, b := range plan {
		if len(b) > xlMaxEntries {
			t.Fatalf("batch of %d entries", len(b))
		}
		need := 8
		for _, p := range b {
			need += 4 + p.n
			total += p.n
		}
		if need > xlMaxP {
			t.Fatalf("batch reply would be %d bytes", need)
		}
	}
	if total != 150*4+3000 {
		t.Fatalf("pieces cover %d bytes", total)
	}
	// the long range is cut in pieces of at most xlMaxPiece, contiguous
	var last piece
	for _, b := range plan {
		for _, p := range b {
			if p.idx == 150 {
				if p.n > xlMaxPiece || (last.n != 0 && p.addr != last.addr+uint32(last.n)) {
					t.Fatalf("bad piece %+v after %+v", p, last)
				}
				last = p
			}
		}
	}
}

func TestPeekLongRangeAndBatches(t *testing.T) {
	f := newFakeXL(t)
	for i := range f.mem {
		f.mem[i] = byte(i * 7)
	}
	x := testXL(t, f)
	if _, _, err := x.Hello(dl(2 * time.Second)); err != nil {
		t.Fatal(err)
	}
	var reqs []PeekReq
	for i := 0; i < 100; i++ {
		reqs = append(reqs, PeekReq{fakeBase + uint32(i), 2})
	}
	reqs = append(reqs, PeekReq{fakeBase, 0x800})
	res, err := x.Peek(reqs, dl(3*time.Second))
	if err != nil {
		t.Fatal(err)
	}
	for i := 0; i < 100; i++ {
		if !bytes.Equal(res[i].Data, f.mem[i:i+2]) {
			t.Fatalf("entry %d: %x", i, res[i].Data)
		}
	}
	if !bytes.Equal(res[100].Data, f.mem[:0x800]) {
		t.Fatal("the 2 KiB range came back wrong")
	}
}

func TestPlanPokeLimits(t *testing.T) {
	if _, err := planPoke([]PokeReq{{0, make([]byte, 1400)}}); err == nil {
		t.Fatal("a poke over one datagram must be refused")
	}
	var reqs []PokeReq
	for i := 0; i < 130; i++ {
		reqs = append(reqs, PokeReq{uint32(i), []byte{1}})
	}
	plan, err := planPoke(reqs)
	if err != nil || len(plan) != 3 {
		t.Fatalf("plan %v %v", plan, err)
	}
}

func TestRTOClamp(t *testing.T) {
	e := &rttEst{cfg: rtoCfg{Init: 200 * time.Millisecond, Min: 30 * time.Millisecond, Max: 500 * time.Millisecond, K: 4}}
	if e.RTO() != 200*time.Millisecond {
		t.Fatalf("initial %v", e.RTO())
	}
	for i := 0; i < 50; i++ {
		e.sample(2 * time.Millisecond)
	}
	if e.RTO() != 30*time.Millisecond {
		t.Fatalf("fast link: %v, want the 30 ms floor", e.RTO())
	}
	for i := 0; i < 50; i++ {
		e.sample(time.Duration(100+(i%2)*400) * time.Millisecond)
	}
	if e.RTO() != 500*time.Millisecond {
		t.Fatalf("jittery slow link: %v, want the 500 ms ceiling", e.RTO())
	}
}

// 50 Hz soak against a console that loses a fifth of the requests and a fifth of the replies:
// every poll is answered after resend (0 lost).
func TestSoakWithLoss(t *testing.T) {
	f := newFakeXL(t)
	x := testXL(t, f)
	if _, _, err := x.Hello(dl(2 * time.Second)); err != nil {
		t.Fatal(err)
	}
	f.dropReq = func(n int64) bool { return n%5 == 0 }
	f.dropRep = func(n int64) bool { return n%5 == 3 }
	rep := runSoak(x, 50, time.Second, 5*time.Second, 50*time.Millisecond, nil)
	if rep.Sent < 45 || rep.Lost != 0 || rep.Answered != rep.Sent {
		t.Fatalf("soak: %+v", rep)
	}
	if rep.Resent == 0 {
		t.Fatalf("the loss injection did not cause a resend: %+v", rep)
	}
	if rep.Last == nil || rep.Last.Frame != 300 {
		t.Fatalf("last status %+v", rep.Last)
	}
}

func TestParseHelloShort(t *testing.T) {
	if _, err := parseHello(make([]byte, 20)); err == nil {
		t.Fatal("a short hello must be an error")
	}
	if _, err := parseStatus(make([]byte, 40)); err == nil {
		t.Fatal("a short status must be an error")
	}
}
