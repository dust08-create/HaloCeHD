package main

import (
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

func TestRenewDoesNotStarveWaiter(t *testing.T) {
	e, ck := newEnv(t, map[int]bool{})
	ttl := 10 * time.Minute
	e.Take(lockFor(e, "a", "625", 0, ttl), noBook)
	w, err := e.enqueue("700") // request time = the fake clock now
	if err != nil {
		t.Fatal(err)
	}
	limit := w.Req/int64(time.Second) + int64(ttl/time.Second)
	for i := 0; i < 8; i++ {
		ck.t = ck.t.Add(4 * time.Minute)
		if e.Now().Unix() >= limit {
			break // lapsed: renew leaves a stale seat alone
		}
		if err := e.Renew("625", ttl); err != nil {
			t.Fatal(err)
		}
		l, _ := e.Read()
		if l == nil || l.Expires > limit {
			t.Fatalf("renew pushed expiry to %v past waiter request + ttl %v", l, limit)
		}
	}
	ck.t = time.Unix(limit, 0)
	if r, err := e.takeAs(lockFor(e, "b", "700", 0, ttl), noBook, w.Path); err != nil || r.Held != nil || r.Queue != nil || r.Evicted == nil {
		t.Fatalf("waiter should take over the lapsed seat within one TTL: %+v %v", r, err)
	}
	// without a waiter renew still extends as before
	e2, _ := newEnv(t, nil)
	e2.Take(lockFor(e2, "a", "625", 0, time.Minute), noBook)
	e2.Renew("625", ttl)
	if l, _ := e2.Read(); l.Expires != e2.Now().Add(ttl).Unix() {
		t.Fatalf("plain renew changed: %+v", l)
	}
}
