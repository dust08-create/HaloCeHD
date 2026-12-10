package main

import (
	"net"
	"os"
	"strings"
	"testing"
	"time"
)

func fastWait(t *testing.T) {
	op, on := waitPoll, waitNote
	waitPoll, waitNote = 10*time.Millisecond, time.Hour
	t.Cleanup(func() { waitPoll, waitNote = op, on })
}

func realEnv(t *testing.T) seatEnv {
	return seatEnv{Dir: t.TempDir(), Now: time.Now, Alive: func(int) bool { return true }, JunkAge: 5 * time.Second}
}

func TestTakeWaitGetsSeatAfterRelease(t *testing.T) {
	fastWait(t)
	e := realEnv(t)
	if r, err := e.Take(lockFor(e, "a", "625", 0, time.Hour), noBook); err != nil || r.Held != nil {
		t.Fatalf("first take: %+v %v", r, err)
	}
	type out struct {
		r   takeResult
		err error
	}
	done := make(chan out, 1)
	notes := make(chan string, 8)
	go func() {
		r, err := e.TakeWait(lockFor(e, "b", "700", 0, time.Hour), noBook, 10*time.Second, func(m string) { notes <- m })
		done <- out{r, err}
	}()
	select {
	case o := <-done:
		t.Fatalf("second take returned while the seat was held: %+v", o)
	case <-time.After(150 * time.Millisecond):
	}
	if m := <-notes; m == "" {
		t.Fatal("no waiting message")
	}
	if _, held, err := e.Release("a", "625", false, noBook); err != nil || held != nil {
		t.Fatalf("release: %v %v", held, err)
	}
	o := <-done
	if o.err != nil || o.r.Held != nil || o.r.Queue != nil || o.r.Lock.Ticket != "700" {
		t.Fatalf("waiter did not get the seat: %+v %v", o.r, o.err)
	}
	if l, _ := e.Read(); l == nil || l.Ticket != "700" {
		t.Fatalf("lock is %+v", l)
	}
	if len(e.waiters()) != 0 {
		t.Fatal("wait file left behind")
	}
}

func TestTakeWaitTimesOutAndFIFO(t *testing.T) {
	fastWait(t)
	e := realEnv(t)
	e.Take(lockFor(e, "a", "625", 0, time.Hour), noBook)
	r, err := e.TakeWait(lockFor(e, "b", "700", 0, time.Hour), noBook, 60*time.Millisecond, func(string) {})
	if err != nil || r.Held == nil || r.Held.Ticket != "625" {
		t.Fatalf("timeout should report the holder: %+v %v", r, err)
	}
	if len(e.waiters()) != 0 {
		t.Fatal("wait file left behind after timeout")
	}
	// c queues first, d second; after release c wins, d and a plain take stay out.
	first, _ := e.enqueue("800")
	time.Sleep(2 * time.Millisecond)
	second, _ := e.enqueue("801")
	e.Release("a", "625", false, noBook)
	if r, _ := e.takeAs(lockFor(e, "x", "900", 0, time.Hour), noBook, ""); r.Queue == nil || r.Queue.Ticket != "800" {
		t.Fatalf("plain take must queue behind 800: %+v", r)
	}
	if r, _ := e.takeAs(lockFor(e, "d", "801", 0, time.Hour), noBook, second.Path); r.Queue == nil || r.Queue.Ticket != "800" {
		t.Fatalf("second waiter must not jump the queue: %+v", r)
	}
	if r, err := e.takeAs(lockFor(e, "c", "800", 0, time.Hour), noBook, first.Path); err != nil || r.Queue != nil || r.Held != nil {
		t.Fatalf("head waiter should get the seat: %+v %v", r, err)
	}
}

// #689 a: the lease follows the holder's activity. A renew (any command of the holder) extends it to
// now + ttl even while a waiter is queued, so a working holder keeps the seat for as long as it works.
func TestActiveHolderKeepsSeatWhileSomeoneWaits(t *testing.T) {
	e, ck := newEnv(t, map[int]bool{os.Getpid(): true})
	ttl := 20 * time.Minute
	e.Take(lockFor(e, "a", "625", 0, ttl), noBook)
	w, err := e.enqueue("700")
	if err != nil {
		t.Fatal(err)
	}
	for i := 0; i < 12; i++ { // 12 x 8 min = 96 min, far past the first 20-minute expiry
		ck.t = ck.t.Add(8 * time.Minute)
		if err := e.Renew("625", ttl); err != nil {
			t.Fatal(err)
		}
		l, _ := e.Read()
		if l == nil || l.Expires != e.Now().Add(ttl).Unix() || l.Active != e.Now().Unix() {
			t.Fatalf("round %d: a renew must set the lease to now+ttl: %+v", i, l)
		}
		r, err := e.takeAs(lockFor(e, "b", "700", 0, ttl), noBook, w.Path)
		if err != nil || r.Held == nil || r.Held.Ticket != "625" || r.Evicted != nil {
			t.Fatalf("round %d: another ticket must queue behind a live holder: %+v %v", i, r, err)
		}
	}
	// a take by the holder renews too, and never shortens the lease
	ck.t = ck.t.Add(5 * time.Minute)
	r, err := e.Take(lockFor(e, "a", "625", 0, time.Minute), noBook)
	l, _ := e.Read()
	if err != nil || !r.Renewed || l.Active != e.Now().Unix() || l.Expires < e.Now().Add(ttl-5*time.Minute).Unix() {
		t.Fatalf("take by the holder: %+v %v lock %+v", r, err, l)
	}
	// idle for the whole lease: the waiter gets it
	ck.t = ck.t.Add(ttl + time.Second)
	if r, err := e.takeAs(lockFor(e, "b", "700", 0, ttl), noBook, w.Path); err != nil || r.Held != nil || r.Evicted == nil || r.Reason != "expired" {
		t.Fatalf("an idle holder loses the seat after the lease: %+v %v", r, err)
	}
}

// #689 c: a holder idle for IdleAfter whose console is silent or rebooted is stale early; a quiet but
// healthy console, or a holder under IdleAfter, keeps the seat (and the probe is not even asked).
func TestIdleHolderWithSilentConsoleIsStaleEarly(t *testing.T) {
	e, ck := newEnv(t, nil)
	e.IdleAfter = 10 * time.Minute
	probes, silent := 0, false
	e.Silent = func(*Lock) bool { probes++; return silent }
	var b booked
	e.Take(lockFor(e, "a", "625", 0, 20*time.Minute), noBook)
	ck.t = ck.t.Add(9 * time.Minute)
	if r, _ := e.Take(lockFor(e, "b", "700", 0, time.Hour), b.book); r.Held == nil || probes != 0 {
		t.Fatalf("a holder idle under IdleAfter keeps the seat without a probe: %+v probes=%d", r, probes)
	}
	ck.t = ck.t.Add(2 * time.Minute) // idle 11 min
	if r, _ := e.Take(lockFor(e, "b", "700", 0, time.Hour), b.book); r.Held == nil || probes != 1 {
		t.Fatalf("idle but the console answers with the same boot: the holder keeps the seat: %+v probes=%d", r, probes)
	}
	silent = true
	r, err := e.Take(lockFor(e, "b", "700", 0, time.Hour), b.book)
	if err != nil || r.Held != nil || r.Evicted == nil || !strings.Contains(r.Reason, "idle") || !strings.Contains(r.Reason, "console is silent") {
		t.Fatalf("idle + silent console: stale early: %+v %v", r, err)
	}
	if len(b.ids) != 1 || !strings.Contains(b.ids[0], "taken-over:holder idle") {
		t.Fatalf("the early takeover is booked once: %v", b.ids)
	}
	// activity resets the idle clock
	e2, ck2 := newEnv(t, nil)
	e2.IdleAfter, e2.Silent = 10*time.Minute, func(*Lock) bool { return true }
	e2.Take(lockFor(e2, "a", "625", 0, 20*time.Minute), noBook)
	ck2.t = ck2.t.Add(9 * time.Minute)
	e2.Renew("625", 20*time.Minute)
	ck2.t = ck2.t.Add(9 * time.Minute)
	if r, _ := e2.Take(lockFor(e2, "b", "700", 0, time.Hour), noBook); r.Held == nil {
		t.Fatalf("a holder that ran a command 9 min ago is not idle: %+v", r)
	}
}

// #689 d: one entry per ticket (a second wait keeps the first one's place), dead waiters are dropped,
// and a wait that runs out reports the queue place and the holder's idle time and expiry.
func TestWaiterEntryPerTicketAndDeadOnesDropped(t *testing.T) {
	e := realEnv(t)
	first, err := e.enqueue("700")
	if err != nil {
		t.Fatal(err)
	}
	time.Sleep(2 * time.Millisecond)
	other, _ := e.enqueue("800")
	again, err := e.enqueue("700") // the same ticket asks again (a second take --wait call)
	if err != nil {
		t.Fatal(err)
	}
	ws := e.waiters()
	if len(ws) != 2 || ws[0].Ticket != "700" || ws[1].Ticket != "800" || ws[0].Req != first.Req || again.Req != first.Req {
		t.Fatalf("one entry per ticket, the repeat keeps its place: %+v", ws)
	}
	if e.position(again) != 1 || e.position(other) != 2 {
		t.Fatalf("positions: %d %d", e.position(again), e.position(other))
	}
	// duplicates left behind by older calls (other pids) collapse into one
	dup := e.waitPath(first.Req+5, "700", 4242)
	os.WriteFile(dup, []byte("700\n"), 0o644)
	e.Alive = func(pid int) bool { return pid != 4242 && pid != 999999 }
	if ws := e.waiters(); len(ws) != 2 {
		t.Fatalf("an entry of a dead process is dropped: %+v", ws)
	}
	if _, err := os.Stat(dup); err == nil {
		t.Fatal("dead waiter file left behind")
	}
	live := e.waitPath(first.Req+7, "700", os.Getpid())
	os.WriteFile(live, []byte("700\n"), 0o644)
	if _, err := e.enqueue("700"); err != nil || len(e.waiters()) != 2 {
		t.Fatalf("a second entry of the same ticket must be replaced: %+v %v", e.waiters(), err)
	}
}

func TestTakeWaitTimeoutReportsPositionAndETA(t *testing.T) {
	fastWait(t)
	e := realEnv(t)
	e.Take(lockFor(e, "a", "625", 0, 20*time.Minute), noBook)
	e.enqueue("650") // someone is ahead of us
	r, err := e.TakeWait(lockFor(e, "b", "700", 0, time.Hour), noBook, 60*time.Millisecond, func(string) {})
	if err != nil || r.Held == nil || r.Held.Ticket != "625" || r.Pos != 2 {
		t.Fatalf("wait ran out: want holder 625 and place 2: %+v %v", r, err)
	}
	if m := e.ETA(r.Held); !strings.Contains(m, "idle") || !strings.Contains(m, "lease ends in") {
		t.Fatalf("ETA: %q", m)
	}
	if n := len(e.waiters()); n != 1 {
		t.Fatalf("our entry must go at the timeout, the other stays: %d", n)
	}
}

// #689 d: --wait is seconds, capped at seatWaitMax so one call fits an agent's tool timeout.
func TestWaitCapIsSecondsMax240(t *testing.T) {
	for in, want := range map[int]time.Duration{1: time.Second, 30: 30 * time.Second, 240: 240 * time.Second, 241: 240 * time.Second, 3600: 240 * time.Second} {
		if got := waitCap(in); got != want {
			t.Errorf("waitCap(%d) = %v, want %v", in, got, want)
		}
	}
}

// resetProbe gives a test a fresh probe throttle and clock.
func resetProbe(t *testing.T) *clock {
	ck := &clock{t: time.Unix(2_000_000, 0)}
	probeState.last = time.Time{}
	probeNow = ck.now
	op := probeWait
	probeWait = 300 * time.Millisecond
	t.Cleanup(func() { probeNow, probeWait = time.Now, op; probeState.last = time.Time{} })
	return ck
}

// #689 review: the real probe over the link seam. Only silence is "silent"; an answering console
// (even with a boot id other than the last one seen), a busy port or a failed bind is not.
func TestConsoleSilentBranches(t *testing.T) {
	e := newCmdEnv(t)
	ck := resetProbe(t)
	l := &Lock{Holder: "a", Ticket: "625"}
	next := func() { ck.t = ck.t.Add(time.Minute) } // past the probe throttle

	if consoleSilent(l) {
		t.Fatal("an answering console is not silent")
	}
	next()
	writeBootLast(e.f.boot + 7) // the holder last saw another boot id: the console rebooted since
	if consoleSilent(l) {
		t.Fatal("a rebooted console that answers keeps its holder (a drill crash is the holder's doing)")
	}
	next()
	good := linkOverride
	linkOverride = func(port int) (net.PacketConn, linkPlan, *net.UDPAddr, *net.UDPAddr, error) {
		return nil, linkPlan{}, nil, nil, errPortBusy // the holder's command owns UDP 7721
	}
	if consoleSilent(l) {
		t.Fatal("a busy port is not silence")
	}
	next()
	dead, err := net.ListenPacket("udp4", "127.0.0.1:0") // bound, never answers
	if err != nil {
		t.Fatal(err)
	}
	defer dead.Close()
	linkOverride = func(port int) (net.PacketConn, linkPlan, *net.UDPAddr, *net.UDPAddr, error) {
		c, err := net.ListenPacket("udp4", "127.0.0.1:0")
		a := dead.LocalAddr().(*net.UDPAddr)
		return c, linkPlan{CIP: loop.To4(), Conf: Config{ConsoleIP: "127.0.0.1"}}, a, a, err
	}
	if !consoleSilent(l) {
		t.Fatal("a console that does not answer is silent")
	}
	// the throttle: a second probe inside probeEvery does not touch the port, whatever it would say
	calls := 0
	linkOverride = func(port int) (net.PacketConn, linkPlan, *net.UDPAddr, *net.UDPAddr, error) {
		calls++
		return good(port)
	}
	if consoleSilent(l) || calls != 0 {
		t.Fatalf("a probe 0 s after the last must not run: calls=%d", calls)
	}
	ck.t = ck.t.Add(probeEvery - time.Second)
	if consoleSilent(l) || calls != 0 {
		t.Fatalf("a probe 29 s after the last must not run: calls=%d", calls)
	}
	ck.t = ck.t.Add(2 * time.Second)
	consoleSilent(l)
	if calls != 1 {
		t.Fatalf("a probe 31 s after the last must run once: calls=%d", calls)
	}
}

// #689 review: the head waiter takes a seat whose holder is idle-stale (silent console); a waiter
// behind it does not, and the holder keeps it while the console answers.
func TestHeadWaiterTakesIdleStaleSeat(t *testing.T) {
	e, ck := newEnv(t, nil)
	e.Alive = func(int) bool { return true }
	e.IdleAfter = 10 * time.Minute
	silent := false
	e.Silent = func(*Lock) bool { return silent }
	e.Take(lockFor(e, "a", "625", 0, 20*time.Minute), noBook)
	head, err := e.enqueue("700")
	if err != nil {
		t.Fatal(err)
	}
	time.Sleep(2 * time.Millisecond)
	back, _ := e.enqueue("800")
	ck.t = ck.t.Add(11 * time.Minute)
	var b booked
	if r, _ := e.takeAs(lockFor(e, "h", "700", 0, time.Hour), b.book, head.Path); r.Held == nil || r.Evicted != nil {
		t.Fatalf("an answering console keeps the idle holder: %+v", r)
	}
	silent = true
	if r, _ := e.takeAs(lockFor(e, "w", "800", 0, time.Hour), b.book, back.Path); r.Evicted != nil || (r.Queue == nil && r.Held == nil) {
		t.Fatalf("the second waiter must not take it: %+v", r)
	}
	r, err := e.takeAs(lockFor(e, "h", "700", 0, time.Hour), b.book, head.Path)
	if err != nil || r.Evicted == nil || r.Held != nil || !strings.Contains(r.Reason, "console is silent") || r.Lock.Ticket != "700" {
		t.Fatalf("the head waiter takes the idle-stale seat: %+v %v", r, err)
	}
	if len(b.ids) != 1 {
		t.Fatalf("booked once: %v", b.ids)
	}
}

// #689 review: Renew replaces the lock in place (temp + rename), so another ticket's Take never
// finds the seat free while the holder renews.
func TestRenewNeverFreesTheSeat(t *testing.T) {
	e := realEnv(t)
	if r, err := e.Take(lockFor(e, "a", "625", 0, time.Hour), noBook); err != nil || r.Held != nil {
		t.Fatalf("take: %+v %v", r, err)
	}
	stop := make(chan struct{})
	stolen := make(chan string, 1)
	go func() {
		defer close(stolen)
		for {
			select {
			case <-stop:
				return
			default:
			}
			if r, err := e.Take(lockFor(e, "b", "700", 0, time.Hour), noBook); err == nil && r.Held == nil {
				stolen <- "another ticket took the seat during a renew"
				return
			}
		}
	}()
	for i := 0; i < 300; i++ {
		if err := e.Renew("625", time.Hour); err != nil {
			close(stop)
			t.Fatalf("renew %d: %v", i, err)
		}
	}
	close(stop)
	if msg := <-stolen; msg != "" {
		t.Fatal(msg)
	}
	if l, _ := e.Read(); l == nil || l.Ticket != "625" {
		t.Fatalf("the holder still holds: %+v", l)
	}
}
