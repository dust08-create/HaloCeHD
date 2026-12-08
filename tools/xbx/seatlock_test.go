package main

import (
	"os"
	"testing"
	"time"
)

type clock struct{ t time.Time }

func (c *clock) now() time.Time { return c.t }

func newEnv(t *testing.T, alive map[int]bool) (seatEnv, *clock) {
	ck := &clock{t: time.Unix(1_000_000, 0)}
	return seatEnv{Dir: t.TempDir(), Now: ck.now, Alive: func(p int) bool { return alive[p] }}, ck
}

func lockFor(e seatEnv, holder, ticket string, pid int, ttl time.Duration) Lock {
	n := e.Now()
	return Lock{Holder: holder, Ticket: ticket, PID: pid, Taken: n.Unix(), Expires: n.Add(ttl).Unix()}
}

func TestTakeRefusesLiveHolderAtOnce(t *testing.T) {
	e, _ := newEnv(t, map[int]bool{7: true})
	if r, err := e.Take(lockFor(e, "a", "625", 7, time.Minute)); err != nil || r.Held != nil {
		t.Fatalf("first take: %v %+v", err, r)
	}
	r, err := e.Take(lockFor(e, "b", "700", 0, time.Minute))
	if err != nil || r.Held == nil || r.Held.Holder != "a" || r.Held.Ticket != "625" {
		t.Fatalf("second take should be refused naming a: %v %+v", err, r)
	}
}

func TestExpiredLockIsTakenOverAndReturnedForBooking(t *testing.T) {
	e, ck := newEnv(t, map[int]bool{7: true})
	e.Take(lockFor(e, "a", "625", 7, time.Minute))
	ck.t = ck.t.Add(2 * time.Minute)
	r, err := e.Take(lockFor(e, "b", "700", 0, time.Minute))
	if err != nil || r.Held != nil || r.Evicted == nil || r.Evicted.Holder != "a" || r.Reason != "expired" {
		t.Fatalf("expired lock must be evicted: %v %+v", err, r)
	}
	if got := e.HeldSeconds(r.Evicted); got != 60 {
		t.Fatalf("an expired seat counts only until its expiry: got %d s, want 60", got)
	}
	if l, _ := e.Read(); l == nil || l.Holder != "b" {
		t.Fatalf("seat should now be b's: %+v", l)
	}
}

func TestDeadPIDMakesLockStaleBeforeExpiry(t *testing.T) {
	alive := map[int]bool{7: true}
	e, _ := newEnv(t, alive)
	e.Take(lockFor(e, "a", "625", 7, time.Hour))
	if r, _ := e.Take(lockFor(e, "b", "700", 0, time.Hour)); r.Held == nil {
		t.Fatal("holder process alive: must refuse")
	}
	alive[7] = false
	r, err := e.Take(lockFor(e, "b", "700", 0, time.Hour))
	if err != nil || r.Held != nil || r.Evicted == nil || r.Reason == "" {
		t.Fatalf("dead holder pid must free the seat: %v %+v", err, r)
	}
}

func TestPIDZeroMeansExpiryOnly(t *testing.T) {
	e, _ := newEnv(t, map[int]bool{})
	e.Take(lockFor(e, "a", "625", 0, time.Hour))
	if r, _ := e.Take(lockFor(e, "b", "700", 0, time.Hour)); r.Held == nil {
		t.Fatal("pid 0 must not be treated as a dead process")
	}
}

func TestSameHolderRenewsAndKeepsStart(t *testing.T) {
	e, ck := newEnv(t, map[int]bool{})
	e.Take(lockFor(e, "a", "625", 0, time.Minute))
	ck.t = ck.t.Add(30 * time.Second)
	r, err := e.Take(lockFor(e, "a", "625", 0, time.Minute))
	if err != nil || !r.Renewed || r.Lock.Taken != 1_000_000 || r.Lock.Expires != 1_000_090 {
		t.Fatalf("renew: %v %+v", err, r)
	}
}

func TestReleaseOnlyByHolderUnlessForced(t *testing.T) {
	e, _ := newEnv(t, map[int]bool{})
	e.Take(lockFor(e, "a", "625", 0, time.Hour))
	if freed, held, _ := e.Release("b", "700", false); freed != nil || held == nil {
		t.Fatal("another holder must not release a live seat")
	}
	if freed, _, _ := e.Release("b", "700", true); freed == nil {
		t.Fatal("force must release")
	}
	if _, err := os.Stat(e.path()); !os.IsNotExist(err) {
		t.Fatal("lock file should be gone")
	}
}

func TestConsoleSecondsSumPerTicket(t *testing.T) {
	es := []logEntry{
		{Ticket: "625", Cmd: seatTimeCmd, Detail: "secs=120 release"},
		{Ticket: "625", Cmd: seatTimeCmd, Detail: "secs=60 taken-over:expired"},
		{Ticket: "700", Cmd: seatTimeCmd, Detail: "secs=5 release"},
		{Ticket: "625", Cmd: "sym", Detail: "secs=999"},
	}
	m := consoleSeconds(es)
	if m["625"] != 180 || m["700"] != 5 {
		t.Fatalf("got %v", m)
	}
}
