package main

import (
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

// The seat: agent/seat.lock, created exclusively (O_EXCL), never renamed. It holds
// who has the console, for which ticket, the holder's PID and when it expires.
// A lock is stale when it has expired or its PID (if given) is no longer a process.

const seatFile = "seat.lock"

// seatTimeCmd is the log command that carries console time per ticket: detail "secs=N".
const seatTimeCmd = "seat.time"

type Lock struct {
	Holder  string `json:"holder"`
	Ticket  string `json:"ticket"`
	PID     int    `json:"pid"` // 0 = no PID check, expiry only
	Taken   int64  `json:"taken"`
	Expires int64  `json:"expires"`
}

// seatEnv carries the folder, a clock and a process check, so tests can fake both.
type seatEnv struct {
	Dir   string
	Now   func() time.Time
	Alive func(pid int) bool
}

func (e seatEnv) path() string { return filepath.Join(e.Dir, seatFile) }

// StaleReason is "" while the lock is live, else why it is stale.
func (e seatEnv) StaleReason(l *Lock) string {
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
	var last error
	for i := 0; i < 3; i++ { // a taker may be mid-write
		b, err := os.ReadFile(e.path())
		if errors.Is(err, fs.ErrNotExist) {
			return nil, nil, errNoLock
		}
		if err != nil {
			return nil, nil, err
		}
		var l Lock
		if err := json.Unmarshal(b, &l); err == nil && l.Holder != "" {
			return &l, b, nil
		} else if err != nil {
			last = err
		} else {
			last = errors.New("no holder in lock")
		}
		time.Sleep(50 * time.Millisecond)
	}
	return nil, nil, fmt.Errorf("seat.lock is unreadable (%v): delete it by hand only if no one is on the console", last)
}

// Read returns the current lock or nil when the seat is free.
func (e seatEnv) Read() (*Lock, error) {
	l, _, err := e.read()
	if errors.Is(err, errNoLock) {
		return nil, nil
	}
	return l, err
}

type takeResult struct {
	Lock    Lock
	Renewed bool  // the same holder and ticket took again: expiry moved
	Evicted *Lock // a stale lock that was cleared to make room
	Reason  string
	Held    *Lock // set when refused: the live holder
}

// Take creates the lock exclusively. A live lock of someone else refuses (Held set).
func (e seatEnv) Take(want Lock) (takeResult, error) {
	var res takeResult
	if err := os.MkdirAll(e.Dir, 0o755); err != nil {
		return res, err
	}
	for attempt := 0; attempt < 3; attempt++ {
		f, err := os.OpenFile(e.path(), os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0o644)
		if err == nil {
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
		if cur.Holder == want.Holder && cur.Ticket == want.Ticket && e.StaleReason(cur) == "" {
			want.Taken = cur.Taken // renewing keeps the original start: console time is not reset
			b, _ := json.Marshal(want)
			if err := os.WriteFile(e.path(), append(b, '\n'), 0o644); err != nil {
				return res, err
			}
			res.Lock, res.Renewed = want, true
			return res, nil
		}
		if why := e.StaleReason(cur); why != "" {
			// Clear it only if it is still the same stale lock we read.
			if now, _ := os.ReadFile(e.path()); string(now) == string(raw) {
				if err := os.Remove(e.path()); err != nil && !errors.Is(err, fs.ErrNotExist) {
					return res, err
				}
				res.Evicted, res.Reason = cur, why
			}
			continue
		}
		res.Held = cur
		return res, nil
	}
	return res, errors.New("seat.lock keeps changing under us: try again")
}

// Release removes the lock. force releases someone else's.
func (e seatEnv) Release(holder, ticket string, force bool) (released *Lock, held *Lock, err error) {
	cur, rerr := e.Read()
	if rerr != nil {
		return nil, nil, rerr
	}
	if cur == nil {
		return nil, nil, nil
	}
	if !force && (cur.Holder != holder || cur.Ticket != ticket) && e.StaleReason(cur) == "" {
		return nil, cur, nil
	}
	if err := os.Remove(e.path()); err != nil && !errors.Is(err, fs.ErrNotExist) {
		return nil, nil, err
	}
	return cur, nil, nil
}

// consoleSeconds sums seat.time log lines per ticket.
func consoleSeconds(entries []logEntry) map[string]int64 {
	sum := map[string]int64{}
	for _, en := range entries {
		if en.Cmd != seatTimeCmd {
			continue
		}
		if v, ok := strings.CutPrefix(en.Detail, "secs="); ok {
			v, _, _ = strings.Cut(v, " ")
			if n, err := strconv.ParseInt(v, 10, 64); err == nil {
				sum[en.Ticket] += n
			}
		}
	}
	return sum
}

// capMinutes is the cap for a ticket: seat_cap_min unless data/seat_waivers.tsv raises it.
func capMinutes(t Timings, ticket string) (int, error) {
	capMin, err := t.Int("seat_cap_min")
	if err != nil {
		return 0, err
	}
	rows, err := loadDataTSV("seat_waivers.tsv")
	if err != nil {
		return 0, err
	}
	for _, r := range rows {
		if r["ticket"] == ticket {
			if n, err := strconv.Atoi(strings.TrimSpace(r["cap_min"])); err == nil && n > capMin {
				capMin = n
			}
		}
	}
	return capMin, nil
}

func realSeatEnv() (seatEnv, error) {
	d, err := agentDir()
	if err != nil {
		return seatEnv{}, err
	}
	return seatEnv{Dir: d, Now: time.Now, Alive: pidAlive}, nil
}

func logSeatTime(ticket string, secs int64, why string) {
	if secs <= 0 {
		return
	}
	e := nowEntry(ticket, seatTimeCmd, 0, 0, fmt.Sprintf("secs=%d %s", secs, why))
	if err := appendLog(e); err != nil {
		fmt.Fprintf(os.Stderr, "xbx: warning: console time not logged: %v\n", err)
	}
}
