package main

import (
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"time"
)

// The seat queue: `seat take --wait N` leaves a file agent/seat.wait.<request-nanos>.<ticket>.<pid>
// and touches it every poll. Names sort by request time, so the queue is FIFO. A waiter file
// nobody touched for waitStale is dead (its xbx was killed) and is dropped. While a waiter exists,
// only the head waiter may take a free or stale seat, and a renew never pushes the expiry past the
// oldest waiter's request time plus one TTL, so a busy holder cannot starve the queue.

const seatWaitPrefix = "seat.wait."

var (
	waitStale = 20 * time.Second // an untouched waiter file is dead after this
	waitPoll  = 2 * time.Second
	waitNote  = 30 * time.Second // how often the waiting message repeats
)

type waiter struct {
	Req    int64 // request time, unix nanoseconds
	Ticket string
	Path   string
}

func (e seatEnv) waitGlob() string { return filepath.Join(e.Dir, seatWaitPrefix+"*") }

// waiters lists the live waiters oldest first, deleting dead ones.
func (e seatEnv) waiters() []waiter {
	names, _ := filepath.Glob(e.waitGlob())
	var out []waiter
	for _, p := range names {
		parts := strings.Split(strings.TrimPrefix(filepath.Base(p), seatWaitPrefix), ".")
		if len(parts) != 3 {
			continue
		}
		req, err := strconv.ParseInt(parts[0], 10, 64)
		if err != nil {
			continue
		}
		st, err := os.Stat(p)
		if err != nil {
			continue
		}
		if time.Since(st.ModTime()) > waitStale {
			os.Remove(p)
			continue
		}
		out = append(out, waiter{Req: req, Ticket: parts[1], Path: p})
	}
	sort.Slice(out, func(i, j int) bool { return out[i].Path < out[j].Path })
	return out
}

func (e seatEnv) enqueue(ticket string) (waiter, error) {
	if err := os.MkdirAll(e.Dir, 0o755); err != nil {
		return waiter{}, err
	}
	req := e.Now().UnixNano()
	p := filepath.Join(e.Dir, fmt.Sprintf("%s%019d.%s.%d", seatWaitPrefix, req, ticket, os.Getpid()))
	if err := os.WriteFile(p, []byte(ticket+"\n"), 0o644); err != nil {
		return waiter{}, err
	}
	return waiter{Req: req, Ticket: ticket, Path: p}, nil
}

func touchWaiter(w waiter) {
	now := time.Now()
	os.Chtimes(w.Path, now, now)
}

// capForWaiters limits a new expiry x (unix s) to the oldest waiter's request plus ttl.
// It never goes below floor (the expiry the lock already has).
func (e seatEnv) capForWaiters(x, floor int64, ttl time.Duration) int64 {
	ws := e.waiters()
	if len(ws) == 0 {
		return x
	}
	c := ws[0].Req/int64(time.Second) + int64(ttl/time.Second)
	if x > c {
		x = c
	}
	if x < floor {
		x = floor
	}
	return x
}

// TakeWait takes the seat, waiting up to wait for it in FIFO order. progress is called at start and
// every waitNote with a one-line reason. res.Held or res.Queue set means the wait ran out.
func (e seatEnv) TakeWait(want Lock, book BookFunc, wait time.Duration, progress func(msg string)) (takeResult, error) {
	w, err := e.enqueue(want.Ticket)
	if err != nil {
		return takeResult{}, err
	}
	defer os.Remove(w.Path)
	life := want.Expires - want.Taken
	deadline := time.Now().Add(wait)
	lastNote := time.Time{}
	for {
		touchWaiter(w)
		cand := want
		cand.Taken = e.Now().Unix()
		cand.Expires = cand.Taken + life
		res, err := e.takeAs(cand, book, w.Path)
		if err != nil || (res.Held == nil && res.Queue == nil) {
			return res, err
		}
		if !time.Now().Before(deadline) {
			return res, nil
		}
		if time.Since(lastNote) >= waitNote {
			lastNote = time.Now()
			progress(e.waitMsg(res, w))
		}
		time.Sleep(waitPoll)
	}
}

func (e seatEnv) waitMsg(res takeResult, w waiter) string {
	pos := 1
	for _, o := range e.waiters() {
		if o.Path == w.Path {
			break
		}
		pos++
	}
	if res.Held != nil {
		l := res.Held
		return fmt.Sprintf("waiting for the console seat: held by %q for ticket %s, expires in %s; you are number %d in the queue",
			l.Holder, l.Ticket, time.Until(time.Unix(l.Expires, 0)).Round(time.Second), pos)
	}
	return fmt.Sprintf("waiting for the console seat: ticket %s asked first; you are number %d in the queue", res.Queue.Ticket, pos)
}
