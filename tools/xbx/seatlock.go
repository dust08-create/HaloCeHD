package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"
)

// The seat: agent/seat.lock, created exclusively (O_EXCL). It holds who has the console,
// for which ticket, the holder's PID and when it expires. A lock is stale when it has
// expired, its PID (if given) is no longer a process, or it is empty/unparsable for longer
// than seat_junk_s. A stale or released lock is taken out of the way by renaming it to a
// unique name and checking the content is the one we read, so a lock someone else just
// created is never deleted by mistake. Renewal writes a temp file and renames it over.
//
// The lease follows activity (#689): every xbx command of the holder, and a take by the holder,
// moves Active to now and Expires to now + TTL, whoever waits. Another ticket never preempts a
// holder whose lease is live; it queues. A holder idle for IdleAfter whose console does not answer
// (Silent) is stale early (idleStale), so a dead console does not cost the full TTL. A console that
// answers keeps its holder, rebooted or not: a drill crash is the holder's own doing.
// Two live `take --wait` calls of one ticket are unsupported: the newer keeps the place.
// Run only the seat tests: go test -run 'Seat|Wait|Take|Renew' ./...

const seatFile = "seat.lock"

// seatTimeCmd is the log command that carries console time per ticket: detail "secs=N id=... why".
const seatTimeCmd = "seat.time"

const junkHolder = "(unreadable lock)"

type Lock struct {
	Holder  string `json:"holder"`
	Ticket  string `json:"ticket"`
	PID     int    `json:"pid"` // 0 = no PID check, expiry only
	Taken   int64  `json:"taken"`
	Expires int64  `json:"expires"`
	Active  int64  `json:"active,omitempty"` // the holder's last command (0: the take time)
}

// LastActive is when the holder last did something with the seat.
func (l *Lock) LastActive() int64 {
	if l.Active > l.Taken {
		return l.Active
	}
	return l.Taken
}

// ID names one hold. Its seat.time line carries it, so a booking that is written twice counts once.
func (l *Lock) ID() string { return fmt.Sprintf("%d-%s", l.Taken, l.Holder) }

// seatEnv carries the folder, a clock and a process check, so tests can fake them.
type seatEnv struct {
	Dir     string
	Now     func() time.Time
	Alive   func(pid int) bool
	JunkAge time.Duration // an empty/unparsable lock older than this is stale
	// IdleAfter and Silent: a holder with no command for IdleAfter is stale early when Silent(lock)
	// says the console does not answer. 0 / nil: off.
	IdleAfter time.Duration
	Silent    func(l *Lock) bool
}

func (e seatEnv) path() string { return filepath.Join(e.Dir, seatFile) }

// idleStale is "" or why a lock that is live by StaleReason is released early: the holder has done
// nothing for IdleAfter and the console is silent (a dead console, not the holder's thinking or drill).
func (e seatEnv) idleStale(l *Lock) string {
	if e.IdleAfter <= 0 || e.Silent == nil {
		return ""
	}
	idle := time.Duration(e.Now().Unix()-l.LastActive()) * time.Second
	if idle < e.IdleAfter || !e.Silent(l) {
		return ""
	}
	return fmt.Sprintf("holder idle %s and the console is silent", idle.Round(time.Second))
}

// StaleReason is "" while the lock is live, else why it is stale.
func (e seatEnv) StaleReason(l *Lock) string {
	if l.Holder == junkHolder {
		return "unreadable lock file"
	}
	if e.Now().Unix() >= l.Expires {
		return "expired"
	}
	if l.PID > 0 && !e.Alive(l.PID) {
		return fmt.Sprintf("holder process %d is gone", l.PID)
	}
	return ""
}

// HeldSeconds is the console time of a lock so far: until now, but never past its expiry.
func (e seatEnv) HeldSeconds(l *Lock) int64 {
	end := e.Now().Unix()
	if l.Expires < end {
		end = l.Expires
	}
	if end < l.Taken {
		return 0
	}
	return end - l.Taken
}

var errNoLock = errors.New("no seat lock")

func (e seatEnv) read() (*Lock, []byte, error) {
	for i := 0; i < 3; i++ { // a taker may be mid-write
		b, err := os.ReadFile(e.path())
		if errors.Is(err, fs.ErrNotExist) {
			return nil, nil, errNoLock
		}
		if err != nil {
			return nil, nil, err
		}
		var l Lock
		if json.Unmarshal(b, &l) == nil && l.Holder != "" {
			return &l, b, nil
		}
		if st, err := os.Stat(e.path()); err == nil && e.Now().Sub(st.ModTime()) >= e.JunkAge {
			return &Lock{Holder: junkHolder}, b, nil // stale: nobody finished writing it
		}
		time.Sleep(50 * time.Millisecond)
	}
	return nil, nil, errors.New("seat.lock is empty or unparsable but young: someone is writing it; try again in a few seconds")
}

// Read returns the current lock or nil when the seat is free.
func (e seatEnv) Read() (*Lock, error) {
	l, _, err := e.read()
	if errors.Is(err, errNoLock) {
		return nil, nil
	}
	return l, err
}

// claim moves the lock file (which must still hold raw) out of the way. ok=false: someone
// else changed or removed it first; nothing of theirs is lost.
func (e seatEnv) claim(raw []byte) (tmp string, ok bool, err error) {
	tmp = fmt.Sprintf("%s.claim.%d.%d", e.path(), os.Getpid(), time.Now().UnixNano())
	if err := os.Rename(e.path(), tmp); err != nil {
		if errors.Is(err, fs.ErrNotExist) {
			return "", false, nil
		}
		return "", false, err
	}
	got, err := os.ReadFile(tmp)
	if err == nil && bytes.Equal(got, raw) {
		return tmp, true, nil
	}
	e.restore(tmp) // we grabbed a lock that was just replaced: put it back
	return "", false, nil
}

// restore puts a claimed file back as the lock, unless a new lock has appeared meanwhile.
func (e seatEnv) restore(tmp string) {
	if os.Link(tmp, e.path()) == nil {
		os.Remove(tmp)
		return
	}
	if !exists(e.path()) && os.Rename(tmp, e.path()) == nil {
		return
	}
	os.Remove(tmp) // a new lock already stands; the displaced one is dropped
}

type takeResult struct {
	Lock    Lock
	Renewed bool  // the same holder and ticket took again: expiry moved
	Evicted *Lock // a stale lock that was cleared to make room
	Reason  string
	Held    *Lock   // set when refused: the live holder
	Queue   *waiter // set when refused only because an earlier waiter is first in line
	Pos     int     // TakeWait that ran out: the place in the queue (1 = next)
}

// BookFunc books the console time of a lock that is about to go. If it fails, the lock stays.
type BookFunc func(old *Lock, why string) error

// Take creates the lock exclusively. A live lock of someone else refuses (Held set). A stale
// lock is claimed (renamed away), booked by book, then deleted; only the claimer books it.
func (e seatEnv) Take(want Lock, book BookFunc) (takeResult, error) {
	return e.takeAs(want, book, "")
}

// takeAs is Take for the waiter whose file is self ("" = not queued). While another waiter is
// at the head of the queue, only a live renewal by the current holder goes through; anything
// else comes back with Queue set.
func (e seatEnv) takeAs(want Lock, book BookFunc, self string) (takeResult, error) {
	var res takeResult
	if err := os.MkdirAll(e.Dir, 0o755); err != nil {
		return res, err
	}
	for attempt := 0; attempt < 4; attempt++ {
		if ws := e.waiters(); len(ws) > 0 && ws[0].Path != self {
			cur, _ := e.Read()
			if cur == nil || cur.Holder != want.Holder || cur.Ticket != want.Ticket || e.StaleReason(cur) != "" {
				res.Queue = &ws[0]
				if cur != nil && e.StaleReason(cur) == "" {
					res.Held = cur
					res.Queue = nil
				}
				return res, nil
			}
		}
		f, err := os.OpenFile(e.path(), os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0o644)
		if err == nil {
			want.Active = want.Taken
			b, _ := json.Marshal(want)
			_, err = f.Write(append(b, '\n'))
			if cerr := f.Close(); err == nil {
				err = cerr
			}
			res.Lock = want
			return res, err
		}
		if !errors.Is(err, fs.ErrExist) {
			return res, err
		}
		cur, raw, rerr := e.read()
		if errors.Is(rerr, errNoLock) {
			continue // released between our attempts
		}
		if rerr != nil {
			return res, rerr
		}
		why := e.StaleReason(cur)
		if why == "" && cur.Holder == want.Holder && cur.Ticket == want.Ticket {
			want.Taken = cur.Taken // renewing keeps the original start: console time is not reset
			want.Active = e.Now().Unix()
			if want.Expires < cur.Expires {
				want.Expires = cur.Expires // a take never shortens the lease
			}
			if err := e.rewrite(want); err != nil {
				return res, err
			}
			res.Lock, res.Renewed = want, true
			return res, nil
		}
		if why == "" {
			why = e.idleStale(cur)
		}
		if why == "" {
			res.Held = cur
			return res, nil
		}
		tmp, won, err := e.claim(raw)
		if err != nil {
			return res, err
		}
		if !won {
			continue
		}
		if err := book(cur, "taken-over:"+why); err != nil {
			e.restore(tmp)
			return res, err
		}
		os.Remove(tmp)
		res.Evicted, res.Reason = cur, why
	}
	return res, errors.New("seat.lock keeps changing under us: try again")
}

// rewrite replaces the lock with l by writing a temp file and renaming it over.
func (e seatEnv) rewrite(l Lock) error {
	tmp := fmt.Sprintf("%s.new.%d.%d", e.path(), os.Getpid(), time.Now().UnixNano())
	b, _ := json.Marshal(l)
	if err := os.WriteFile(tmp, append(b, '\n'), 0o644); err != nil {
		return err
	}
	if err := os.Rename(tmp, e.path()); err != nil {
		os.Remove(tmp)
		return err
	}
	return nil
}

// Release removes the lock. force releases someone else's live lock. The time is booked
// before the lock goes; if booking fails the lock stays and the error comes back.
func (e seatEnv) Release(holder, ticket string, force bool, book BookFunc) (released *Lock, held *Lock, err error) {
	cur, raw, rerr := e.read()
	if errors.Is(rerr, errNoLock) {
		return nil, nil, nil
	}
	if rerr != nil {
		return nil, nil, rerr
	}
	if !force && (cur.Holder != holder || cur.Ticket != ticket) && e.StaleReason(cur) == "" {
		return nil, cur, nil
	}
	tmp, won, err := e.claim(raw)
	if err != nil {
		return nil, nil, err
	}
	if !won {
		return nil, nil, errors.New("seat.lock changed while releasing: look at `xbx seat status` and try again")
	}
	why := "release"
	if r := e.StaleReason(cur); r != "" {
		why = "release-of-stale:" + r
	} else if force {
		why = "forced-release"
	}
	if err := book(cur, why); err != nil {
		e.restore(tmp)
		return nil, nil, err
	}
	os.Remove(tmp)
	return cur, nil, nil
}

// consoleSeconds sums seat.time log lines per ticket. A hold booked twice (same id=) counts once.
func consoleSeconds(entries []logEntry) map[string]int64 {
	sum := map[string]int64{}
	seen := map[string]bool{}
	for _, en := range entries {
		if en.Cmd != seatTimeCmd {
			continue
		}
		var secs int64 = -1
		id := ""
		for _, f := range strings.Fields(en.Detail) {
			if v, ok := strings.CutPrefix(f, "secs="); ok {
				if n, err := strconv.ParseInt(v, 10, 64); err == nil {
					secs = n
				}
			} else if v, ok := strings.CutPrefix(f, "id="); ok {
				id = v
			}
		}
		if secs < 0 {
			continue
		}
		if id != "" {
			if seen[en.Ticket+"/"+id] {
				continue
			}
			seen[en.Ticket+"/"+id] = true
		}
		sum[en.Ticket] += secs
	}
	return sum
}

func realSeatEnv() (seatEnv, error) {
	d, err := agentDir()
	if err != nil {
		return seatEnv{}, err
	}
	t, err := loadTimings()
	if err != nil {
		return seatEnv{}, err
	}
	j, err := t.Seconds("seat_junk_s")
	if err != nil {
		return seatEnv{}, err
	}
	idle, err := t.Int("seat_idle_min")
	if err != nil {
		return seatEnv{}, err
	}
	return seatEnv{Dir: d, Now: time.Now, Alive: pidAlive, JunkAge: j, IdleAfter: time.Duration(idle) * time.Minute, Silent: consoleSilent}, nil
}

// bookSeat writes the hold time of l to the log (error if the log cannot be written).
// why may carry a free-text reason (the PM's --why).
func (e seatEnv) bookSeat(l *Lock, why string) error {
	secs := e.HeldSeconds(l)
	if secs <= 0 || l.Ticket == "" {
		return nil
	}
	return appendLog(nowEntry(l.Ticket, seatTimeCmd, 0, 0, fmt.Sprintf("secs=%d id=%s %s", secs, l.ID(), clean(why))))
}

// seatTTL is the renew length: data/timings.tsv seat_ttl_min.
func seatTTL() (time.Duration, error) {
	t, err := loadTimings()
	if err != nil {
		return 0, err
	}
	m, err := t.Int("seat_ttl_min")
	return time.Duration(m) * time.Minute, err
}

// Renew pushes the expiry of the live lock of ticket to now + ttl (never earlier than it was).
// A seat that is stale, free or held for another ticket is left alone (nil, no error): renewing
// never revives a lapsed seat. The new lock is written to a temp file and renamed over the old
// one, so the seat is never free in between (another ticket's Take cannot slip in). Just before
// the rename the lock is read again; if it is no longer the bytes we renewed, the newer lock
// stands. (The window between that check and the rename is a few microseconds; a release in
// it is undone by the renew, which the holder, who is working, would do anyway.)
func (e seatEnv) Renew(ticket string, ttl time.Duration) error {
	cur, raw, err := e.read()
	if errors.Is(err, errNoLock) {
		return nil
	}
	if err != nil || cur.Ticket != ticket || e.StaleReason(cur) != "" {
		return err
	}
	n := *cur
	n.Active = e.Now().Unix() // the holder is working: the lease runs from now, whoever waits
	if x := e.Now().Add(ttl).Unix(); x > n.Expires {
		n.Expires = x
	}
	if again, err := os.ReadFile(e.path()); err != nil || !bytes.Equal(again, raw) {
		return nil // the lock changed under us: leave the newer one alone
	}
	var werr error
	for try := 0; try < 5; try++ {
		if werr = e.rewrite(n); werr == nil || !errors.Is(werr, fs.ErrPermission) {
			break
		}
		time.Sleep(20 * time.Millisecond) // Windows: a reader holds the lock file for a moment
	}
	return werr
}

// keepSeat renews the seat now (every console command does) and again every quarter of the ttl
// until stop is called; stop waits for the renewing goroutine to end.
func (c *Ctx) keepSeat() (stop func()) {
	env, err := realSeatEnv()
	ttl, err2 := seatTTL()
	if err != nil || err2 != nil || c.Ticket == "" {
		return func() {}
	}
	return env.keep(c.Ticket, ttl, ttl/4)
}

// seatTick is called by the keep goroutine at every tick, before the renew (a test counts ticks).
var seatTick func()

// keep renews now and then every `every` until stop. every <= 0 renews once and starts no ticker.
func (e seatEnv) keep(ticket string, ttl, every time.Duration) (stop func()) {
	e.Renew(ticket, ttl)
	if every <= 0 {
		return func() {}
	}
	done, ended := make(chan struct{}), make(chan struct{})
	go func() {
		defer close(ended)
		tk := time.NewTicker(every)
		defer tk.Stop()
		for {
			select {
			case <-tk.C:
				if seatTick != nil {
					seatTick()
				}
				e.Renew(ticket, ttl)
			case <-done:
				return
			}
		}
	}()
	return func() { close(done); <-ended }
}
