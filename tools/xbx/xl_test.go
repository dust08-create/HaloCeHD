package main

import (
	"bytes"
	"errors"
	"net"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

func testXL(t *testing.T, f *fakeXL) *XL {
	conn, err := net.ListenPacket("udp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	cfg := testRTO(t)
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
	if h.Tag != "tfake" || h.Boot != 0xB007 || len(h.Ops) != 14 || h.Ops[5].Name != "reboot" || h.Ops[12].Name != "putsync" || h.BulkBS != fakeBS || h.BulkRB != fakeRB || len(h.RO) != 4 || h.RO[0].Lo != fakeBase+0x800 {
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
	f.sess = map[uint32]*fakeSess{} // the console forgot us
	f.mu.Unlock()
	if _, _, err := x.Status(dl(2 * time.Second)); err != nil {
		t.Fatalf("status after a forgotten session: %v", err)
	}
	// and a poke after the console forgot us again executes exactly once (new hello, retry)
	f.mu.Lock()
	f.sess = map[uint32]*fakeSess{}
	f.mu.Unlock()
	sts, err := x.Poke([]PokeReq{{fakeBase + 8, []byte{7}}}, dl(2*time.Second))
	if err != nil || sts[0] != 0 || f.pokes.Load() != 1 || f.mem[8] != 7 {
		t.Fatalf("poke after re-hello: %v %v (executed %d times)", sts, err, f.pokes.Load())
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
	plan := planPeek(reqs, 1024)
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
	// the long range is cut in pieces of at most 1024, contiguous
	var last piece
	for _, b := range plan {
		for _, p := range b {
			if p.idx == 150 {
				if p.n > 1024 || (last.n != 0 && p.addr != last.addr+uint32(last.n)) {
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
	e := &rttEst{cfg: rtoCfg{Init: 200 * time.Millisecond, Min: 30 * time.Millisecond, Max: 500 * time.Millisecond, K: 4, MaxPiece: 1024, Rehello: 2}}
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

// testRTO is the real timings.tsv with the timers shortened for loopback.
func testRTO(t *testing.T) rtoCfg {
	tm, err := loadTimings()
	if err != nil {
		t.Fatal(err)
	}
	cfg, err := loadRTOCfg(tm)
	if err != nil {
		t.Fatal(err)
	}
	cfg.Init, cfg.Min, cfg.Max = 40*time.Millisecond, 10*time.Millisecond, 200*time.Millisecond
	return cfg
}

func testBulkCfg(t *testing.T) bulkCfg {
	tm, err := loadTimings()
	if err != nil {
		t.Fatal(err)
	}
	c, err := loadBulkCfg(tm)
	if err != nil {
		t.Fatal(err)
	}
	c.Round, c.Quiet, c.SyncWait = 120*time.Millisecond, 40*time.Millisecond, 120*time.Millisecond
	return c
}

// The op table comes from the hello: an op the console does not list is a clear error, and a
// protocol version other than ours fails the hello.
func TestOpTableFromHello(t *testing.T) {
	f := newFakeXL(t)
	x := testXL(t, f)
	if _, err := x.op("peek"); err == nil {
		t.Fatal("before the hello there is no op table")
	}
	if _, _, err := x.Hello(dl(2 * time.Second)); err != nil {
		t.Fatal(err)
	}
	if n, err := x.op("putsync"); err != nil || n != 13 {
		t.Fatalf("putsync = %d %v", n, err)
	}
	if _, err := x.op("frobnicate"); err == nil || !strings.Contains(err.Error(), "has no \"frobnicate\" op") || !strings.Contains(err.Error(), "putsync") {
		t.Fatalf("a missing op must say what the console has: %v", err)
	}
	// an older console that lacks the bulk ops: peek still works, job refuses by name
	f2 := newFakeXL(t)
	old := fakeOps
	fakeOps = fakeOps[:6]
	defer func() { fakeOps = old }()
	x2 := testXL(t, f2)
	if _, _, err := x2.Hello(dl(2 * time.Second)); err != nil {
		t.Fatal(err)
	}
	if err := x2.Submit(1, jobLs, 0, 0, []string{""}, testBulkCfg(t), dl(time.Second)); err == nil || !strings.Contains(err.Error(), `no "job" op`) {
		t.Fatalf("submit on a console without the op: %v", err)
	}
}

func TestHelloProtocolMismatch(t *testing.T) {
	f := newFakeXL(t)
	x := testXL(t, f)
	h := f.protoHello(2)
	_ = h
	if _, _, err := x.Hello(dl(2 * time.Second)); err == nil || !strings.Contains(err.Error(), "protocol 2") {
		t.Fatalf("a hello with another protocol must fail clearly: %v", err)
	}
}

// Karn: after a resend the backed-off timer stays until a reply to a first send samples again.
func TestKarnKeepsBackoff(t *testing.T) {
	e := &rttEst{cfg: rtoCfg{Init: 100 * time.Millisecond, Min: 10 * time.Millisecond, Max: 800 * time.Millisecond, K: 4}}
	for i := 0; i < 10; i++ {
		e.sample(5 * time.Millisecond)
	}
	fast := e.RTO()
	e.backoff(400 * time.Millisecond)
	if got := e.RTO(); got != 400*time.Millisecond {
		t.Fatalf("after a backoff the timer must stay at 400 ms (was %v), got %v", fast, got)
	}
	e.backoff(100 * time.Millisecond) // a smaller one does not lower it
	if e.RTO() != 400*time.Millisecond {
		t.Fatalf("backoff lowered: %v", e.RTO())
	}
	e.sample(5 * time.Millisecond) // a clean exchange
	if e.RTO() >= 400*time.Millisecond {
		t.Fatalf("a clean sample must end the backoff: %v", e.RTO())
	}
}

// The command that had to resend leaves the timer backed off for the next one (through the real Do).
func TestKarnThroughDo(t *testing.T) {
	f := newFakeXL(t)
	x := testXL(t, f)
	if _, _, err := x.Hello(dl(2 * time.Second)); err != nil {
		t.Fatal(err)
	}
	var drop atomic.Int64
	drop.Store(1)
	f.dropReq = func(int64) bool { return drop.Add(-1) >= 0 } // the first send of the next command is lost
	before := x.RTO()
	if _, _, err := x.Status(dl(3 * time.Second)); err != nil {
		t.Fatal(err)
	}
	if after := x.RTO(); after <= before {
		t.Fatalf("RTO %v before, %v after a resent command: the backoff was thrown away", before, after)
	}
}

// A poke that times out in the middle reports the statuses of the datagrams already applied.
func TestPokePartialOnTimeout(t *testing.T) {
	f := newFakeXL(t)
	x := testXL(t, f)
	if _, _, err := x.Hello(dl(2 * time.Second)); err != nil {
		t.Fatal(err)
	}
	var reqs []PokeReq
	for i := 0; i < 100; i++ { // 2 datagrams of 64 + 36 entries
		reqs = append(reqs, PokeReq{fakeBase + uint32(i), []byte{byte(i + 1)}})
	}
	var seen atomic.Int64
	f.dropReq = func(int64) bool { return seen.Add(1) > 1 } // the second datagram never arrives
	sts, err := x.Poke(reqs, dl(600*time.Millisecond))
	if !errors.Is(err, errTimeout) {
		t.Fatalf("want a timeout, got %v", err)
	}
	if len(sts) != 100 || sts[0] != 0 || sts[63] != 0 || sts[64] != pokeUnknown || sts[99] != pokeUnknown {
		t.Fatalf("statuses %v", sts)
	}
	if f.mem[0] != 1 || f.mem[63] != 64 || f.mem[64] != 0 {
		t.Fatal("the first datagram must be applied and the second not")
	}
}
