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
// nobody touched for waitStale, or whose process is gone, is dead and is dropped. One entry per
// ticket: a second take by the same ticket takes over the first entry (and its place in line).
// While a waiter exists, only the head waiter may take a free or stale seat. A live holder keeps
// the seat while it works (the lease follows its activity, seatlock.go).

const seatWaitPrefix = "seat.wait."

// seatWaitMax is the longest `seat take --wait`, in seconds: it must fit under an agent's tool
// timeout. A longer ask is capped; repeat the command to keep your place.
const seatWaitMax = 240

var (
	waitStale = 20 * time.Second // an untouched waiter file is dead after this
	waitPoll  = 2 * time.Second
	waitNote  = 30 * time.Second // how often the waiting message repeats
)

type waiter struct {
	Req    int64 // request time, unix nanoseconds
	Ticket string
	PID    int
	Path   string
}

func (e seatEnv) waitGlob() string { return filepath.Join(e.Dir, seatWaitPrefix+"*") }

func (e seatEnv) waitPath(req int64, ticket string, pid int) string {
	return filepath.Join(e.Dir, fmt.Sprintf("%s%019d.%s.%d", seatWaitPrefix, req, ticket, pid))
}

// waiters lists the live waiters oldest first, deleting dead ones (untouched, or process gone).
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
		pid, _ := strconv.Atoi(parts[2])
		st, err := os.Stat(p)
		if err != nil {
			continue
		}
		if time.Since(st.ModTime()) > waitStale || (pid > 0 && !e.Alive(pid)) {
			os.Remove(p)
			continue
		}
		out = append(out, waiter{Req: req, Ticket: parts[1], PID: pid, Path: p})
	}
	sort.Slice(out, func(i, j int) bool { return out[i].Path < out[j].Path })
	return out
}

// enqueue puts ticket in the queue. A ticket that already waits keeps its place: its entry is
// renamed to this process, so there is never more than one entry per ticket.
func (e seatEnv) enqueue(ticket string) (waiter, error) {
	if err := os.MkdirAll(e.Dir, 0o755); err != nil {
		return waiter{}, err
	}
	var mine []waiter
	for _, w := range e.waiters() {
		if w.Ticket == ticket {
			mine = append(mine, w)
		}
	}
	req := e.Now().UnixNano()
	if len(mine) > 0 {
		req = mine[0].Req // the oldest entry's place
	}
	p := e.waitPath(req, ticket, os.Getpid())
	if len(mine) > 0 && mine[0].Path != p {
		if err := os.Rename(mine[0].Path, p); err != nil {
			os.Remove(mine[0].Path)
			if err := os.WriteFile(p, []byte(ticket+"\n"), 0o644); err != nil {
				return waiter{}, err
			}
		}
	} else if len(mine) == 0 {
		if err := os.WriteFile(p, []byte(ticket+"\n"), 0o644); err != nil {
			return waiter{}, err
		}
	}
	for _, w := range mine[min(1, len(mine)):] {
		os.Remove(w.Path) // duplicates left by earlier calls
	}
	return waiter{Req: req, Ticket: ticket, PID: os.Getpid(), Path: p}, nil
}

func touchWaiter(w waiter) {
	now := time.Now()
	os.Chtimes(w.Path, now, now)
}

// position is the place of w in the queue (1 = first).
func (e seatEnv) position(w waiter) int {
	pos := 1
	for _, o := range e.waiters() {
		if o.Path == w.Path {
			break
		}
		pos++
	}
	return pos
}

// TakeWait takes the seat, waiting up to wait for it in FIFO order. progress is called at start and
// every waitNote with a one-line reason. res.Held or res.Queue set means the wait ran out; res.Pos
// is then the place in the queue.
func (e seatEnv) TakeWait(want Lock, book BookFunc, wait time.Duration, progress func(msg string)) (takeResult, error) {
	w, err := e.enqueue(want.Ticket)
	if err != nil {
		return takeResult{}, err
	}
	defer func() { os.Remove(w.Path) }()
	life := want.Expires - want.Taken
	deadline := time.Now().Add(wait)
	lastNote := time.Time{}
	busy := 0
	for {
		touchWaiter(w)
		cand := want
		cand.Taken = e.Now().Unix()
		cand.Expires = cand.Taken + life
		res, err := e.takeAs(cand, book, w.Path)
		if err != nil && isBusyErr(err) && busy < 20 && time.Now().Before(deadline) {
			// a persistent denial (ACL, not a passing handle) gives up after 20 polls and is reported
			busy++
			// the holder's release (or another waiter) has the file open this very moment: poll again (#860)
			time.Sleep(waitPoll)
			continue
		}
		if err != nil || (res.Held == nil && res.Queue == nil) {
			return res, err
		}
		if !time.Now().Before(deadline) {
			res.Pos = e.position(w)
			return res, nil
		}
		if time.Since(lastNote) >= waitNote {
			lastNote = time.Now()
			progress(e.waitMsg(res, w))
		}
		time.Sleep(waitPoll)
	}
}

// ETA says how long the holder may still keep the seat: the time it has been idle and when the
// lease runs out if it stays idle.
func (e seatEnv) ETA(l *Lock) string {
	idle := time.Duration(e.Now().Unix()-l.LastActive()) * time.Second
	left := time.Duration(l.Expires-e.Now().Unix()) * time.Second
	return fmt.Sprintf("holder idle %s, lease ends in %s if it stays idle (any command of the holder extends it)", idle.Round(time.Second), left.Round(time.Second))
}

func (e seatEnv) waitMsg(res takeResult, w waiter) string {
	pos := e.position(w)
	if res.Held != nil {
		l := res.Held
		return fmt.Sprintf("waiting for the console seat: held by %q for ticket %s; %s; you are number %d in the queue",
			l.Holder, l.Ticket, e.ETA(l), pos)
	}
	return fmt.Sprintf("waiting for the console seat: ticket %s asked first; you are number %d in the queue", res.Queue.Ticket, pos)
}

// waitCap is the wait of `seat take --wait SECS`: SECS seconds, at most seatWaitMax.
func waitCap(secs int) time.Duration {
	return time.Duration(min(secs, seatWaitMax)) * time.Second
}
