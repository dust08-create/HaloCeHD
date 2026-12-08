package main

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

type clock struct{ t time.Time }

func (c *clock) now() time.Time { return c.t }

func newEnv(t *testing.T, alive map[int]bool) (seatEnv, *clock) {
	ck := &clock{t: time.Unix(1_000_000, 0)}
	return seatEnv{Dir: t.TempDir(), Now: ck.now, Alive: func(p int) bool { return alive[p] }, JunkAge: 5 * time.Second}, ck
}

func lockFor(e seatEnv, holder, ticket string, pid int, ttl time.Duration) Lock {
	n := e.Now()
	return Lock{Holder: holder, Ticket: ticket, PID: pid, Taken: n.Unix(), Expires: n.Add(ttl).Unix()}
}

type booked struct{ ids []string }

func (b *booked) book(old *Lock, why string) error { b.ids = append(b.ids, old.ID()+" "+why); return nil }

func noBook(*Lock, string) error { return nil }

func TestTakeRefusesLiveHolderAtOnce(t *testing.T) {
	e, _ := newEnv(t, map[int]bool{7: true})
	if r, err := e.Take(lockFor(e, "a", "625", 7, time.Minute), noBook); err != nil || r.Held != nil {
		t.Fatalf("first take: %v %+v", err, r)
	}
	r, err := e.Take(lockFor(e, "b", "700", 0, time.Minute), noBook)
	if err != nil || r.Held == nil || r.Held.Holder != "a" || r.Held.Ticket != "625" {
		t.Fatalf("second take should be refused naming a: %v %+v", err, r)
	}
}

func TestExpiredLockIsTakenOverAndBookedOnce(t *testing.T) {
	e, ck := newEnv(t, map[int]bool{7: true})
	e.Take(lockFor(e, "a", "625", 7, time.Minute), noBook)
	ck.t = ck.t.Add(2 * time.Minute)
	var b booked
	r, err := e.Take(lockFor(e, "b", "700", 0, time.Minute), b.book)
	if err != nil || r.Held != nil || r.Evicted == nil || r.Evicted.Holder != "a" || r.Reason != "expired" {
		t.Fatalf("expired lock must be evicted: %v %+v", err, r)
	}
	if len(b.ids) != 1 || !strings.Contains(b.ids[0], "taken-over:expired") {
		t.Fatalf("stale time must be booked exactly once by the winner: %v", b.ids)
	}
	if got := e.HeldSeconds(r.Evicted); got != 60 {
		t.Fatalf("an expired seat counts only until its expiry: got %d s, want 60", got)
	}
	if l, _ := e.Read(); l == nil || l.Holder != "b" {
		t.Fatalf("seat should now be b's: %+v", l)
	}
	if m, _ := filepath.Glob(filepath.Join(e.Dir, "seat.lock.*")); len(m) != 0 {
		t.Fatalf("claim leftovers: %v", m)
	}
}

func TestClaimLosesWhenLockWasReplacedAfterReading(t *testing.T) {
	e, ck := newEnv(t, map[int]bool{})
	e.Take(lockFor(e, "a", "625", 0, time.Minute), noBook)
	_, raw, _ := e.read() // B reads A's lock...
	ck.t = ck.t.Add(2 * time.Minute)
	os.Remove(e.path()) // ...C clears the stale lock and takes the seat before B acts
	e.Take(lockFor(e, "c", "700", 0, time.Hour), noBook)
	if _, won, err := e.claim(raw); won || err != nil {
		t.Fatalf("B must not win a claim on a lock it did not read: won=%v err=%v", won, err)
	}
	if l, _ := e.Read(); l == nil || l.Holder != "c" {
		t.Fatalf("C's live lock must survive B's failed claim: %+v", l)
	}
}

func TestBookingFailureKeepsTheLock(t *testing.T) {
	e, ck := newEnv(t, map[int]bool{})
	e.Take(lockFor(e, "a", "625", 0, time.Minute), noBook)
	fail := func(*Lock, string) error { return errors.New("log stalled") }
	ck.t = ck.t.Add(2 * time.Minute)
	if _, err := e.Take(lockFor(e, "b", "700", 0, time.Minute), fail); err == nil {
		t.Fatal("take must fail when the booking fails")
	}
	if l, _ := e.Read(); l == nil || l.Holder != "a" {
		t.Fatalf("A's lock must still be there: %+v", l)
	}
	if _, _, err := e.Release("a", "625", false, fail); err == nil {
		t.Fatal("release must fail when the booking fails")
	}
	if l, _ := e.Read(); l == nil || l.Holder != "a" {
		t.Fatalf("lock must stay after a failed release: %+v", l)
	}
}

func TestDeadPIDMakesLockStaleBeforeExpiry(t *testing.T) {
	alive := map[int]bool{7: true}
	e, _ := newEnv(t, alive)
	e.Take(lockFor(e, "a", "625", 7, time.Hour), noBook)
	if r, _ := e.Take(lockFor(e, "b", "700", 0, time.Hour), noBook); r.Held == nil {
		t.Fatal("holder process alive: must refuse")
	}
	alive[7] = false
	r, err := e.Take(lockFor(e, "b", "700", 0, time.Hour), noBook)
	if err != nil || r.Held != nil || r.Evicted == nil || r.Reason == "" {
		t.Fatalf("dead holder pid must free the seat: %v %+v", err, r)
	}
}

func TestPIDZeroMeansExpiryOnly(t *testing.T) {
	e, _ := newEnv(t, map[int]bool{})
	e.Take(lockFor(e, "a", "625", 0, time.Hour), noBook)
	if r, _ := e.Take(lockFor(e, "b", "700", 0, time.Hour), noBook); r.Held == nil {
		t.Fatal("pid 0 must not be treated as a dead process")
	}
}

func TestRenewKeepsStartAndLeavesNoTempFiles(t *testing.T) {
	e, ck := newEnv(t, map[int]bool{})
	e.Take(lockFor(e, "a", "625", 0, time.Minute), noBook)
	ck.t = ck.t.Add(30 * time.Second)
	r, err := e.Take(lockFor(e, "a", "625", 0, time.Minute), noBook)
	if err != nil || !r.Renewed || r.Lock.Taken != 1_000_000 || r.Lock.Expires != 1_000_090 {
		t.Fatalf("renew: %v %+v", err, r)
	}
	if l, _ := e.Read(); l == nil || l.Expires != 1_000_090 {
		t.Fatalf("renewed lock on disk: %+v", l)
	}
	if m, _ := filepath.Glob(filepath.Join(e.Dir, "seat.lock.*")); len(m) != 0 {
		t.Fatalf("temp leftovers: %v", m)
	}
}

func TestJunkLockIsStaleOnlyWhenOld(t *testing.T) {
	for _, content := range []string{"", "{not json"} {
		e, ck := newEnv(t, map[int]bool{})
		os.WriteFile(e.path(), []byte(content), 0o644)
		os.Chtimes(e.path(), ck.t, ck.t) // young: someone may be writing it
		if r, err := e.Take(lockFor(e, "b", "700", 0, time.Hour), noBook); err == nil && r.Evicted != nil {
			t.Fatalf("a young junk lock must not be taken over (%q)", content)
		}
		old := ck.t.Add(-10 * time.Second)
		os.Chtimes(e.path(), old, old)
		var b booked
		r, err := e.Take(lockFor(e, "b", "700", 0, time.Hour), b.book)
		if err != nil || r.Held != nil || r.Evicted == nil || !strings.Contains(r.Reason, "unreadable") {
			t.Fatalf("an old junk lock is stale (%q): %v %+v", content, err, r)
		}
		if l, _ := e.Read(); l == nil || l.Holder != "b" {
			t.Fatalf("b should hold the seat: %+v", l)
		}
	}
}

func TestReleaseOnlyByHolderUnlessForced(t *testing.T) {
	e, _ := newEnv(t, map[int]bool{})
	e.Take(lockFor(e, "a", "625", 0, time.Hour), noBook)
	if freed, held, _ := e.Release("b", "700", false, noBook); freed != nil || held == nil {
		t.Fatal("another holder must not release a live seat")
	}
	var b booked
	if freed, _, _ := e.Release("b", "700", true, b.book); freed == nil || len(b.ids) != 1 || !strings.Contains(b.ids[0], "forced-release") {
		t.Fatalf("force must release and book: %v", b.ids)
	}
	if _, err := os.Stat(e.path()); !os.IsNotExist(err) {
		t.Fatal("lock file should be gone")
	}
}

func TestConsoleSecondsSumPerTicketAndCountADuplicateBookingOnce(t *testing.T) {
	// A stalled append can be written late AND retried: the same hold then appears twice.
	es := []logEntry{
		{Ticket: "625", Cmd: seatTimeCmd, Detail: "secs=120 id=1000-a release"},
		{Ticket: "625", Cmd: seatTimeCmd, Detail: "secs=120 id=1000-a release"},
		{Ticket: "625", Cmd: seatTimeCmd, Detail: "secs=60 id=2000-a taken-over:expired"},
		{Ticket: "700", Cmd: seatTimeCmd, Detail: "secs=5 id=1000-a release"},
		{Ticket: "625", Cmd: "sym", Detail: "secs=999"},
	}
	m := consoleSeconds(es)
	if m["625"] != 180 || m["700"] != 5 {
		t.Fatalf("got %v", m)
	}
}
