package main

import (
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"time"
)

// The PC seat (#818, #866; h7 check, gate and test take it, queue, and say who holds it). The gate lock (#818): the budgets are wall clocks, and two gates at once (several agents, one machine) slow each other
// until a check overruns (exit 3 on a tree that passes alone). `h7 gate` therefore takes one lock per machine, a directory
// %LOCALAPPDATA%/h7/gate.lock (H7_GATE_LOCK overrides the path; "off" disables), made with os.Mkdir (atomic), and the budget
// clock of every check starts after it. A second gate waits and says whom. A lock older than gateLockStale is a crashed
// gate's and is taken over; a wait longer than gateLockWait goes on without the lock and says so. `gate --self` runs a
// child h7 that inherits H7_GATE_LOCKED and does not take it again. Only main() takes the lock, so tests never queue.

const (
	gateLockStale = 30 * time.Minute
	gateLockWait  = 3 * time.Hour // a queue of agents waits (#866); only a hung holder is gone past after this
	gateLockTell  = 30 * time.Second
)

func gateLockDir() string {
	if v := os.Getenv("H7_GATE_LOCK"); v != "" {
		return v
	}
	base := os.Getenv("LOCALAPPDATA")
	if base == "" {
		var err error
		if base, err = os.UserCacheDir(); err != nil {
			return ""
		}
	}
	return filepath.Join(base, "h7", "gate.lock")
}

// acquireGateLock returns the release function (never nil).
func acquireGateLock(errw io.Writer, cmdName string) func() {
	nop := func() {}
	dir := gateLockDir()
	if dir == "" || dir == "off" || os.Getenv("H7_GATE_LOCKED") != "" {
		return nop
	}
	if err := os.MkdirAll(filepath.Dir(dir), 0o755); err != nil {
		return nop
	}
	cwd, _ := os.Getwd()
	deadline := time.Now().Add(gateLockWait)
	lastTold := time.Time{}
	waitStart := time.Now()
	for {
		err := os.Mkdir(dir, 0o755)
		if err == nil {
			os.WriteFile(filepath.Join(dir, "owner"), []byte(fmt.Sprintf("h7 %s, pid %d, worktree %s, since %s\n", cmdName, os.Getpid(), worktreeName(cwd), time.Now().Format("15:04:05"))), 0o644)
			os.Setenv("H7_GATE_LOCKED", "1")
			return func() { os.RemoveAll(dir) }
		}
		st, serr := os.Stat(dir)
		if serr != nil {
			continue // released between the Mkdir and the Stat
		}
		if time.Since(st.ModTime()) > gateLockStale {
			os.RemoveAll(dir)
			continue
		}
		if time.Now().After(deadline) {
			fmt.Fprintf(errw, "h7 %s: waited %v for the PC seat; going on without it, so a BUDGET verdict may come from the load, rerun it\n", cmdName, gateLockWait)
			return nop
		}
		if time.Since(lastTold) >= gateLockTell {
			who, _ := os.ReadFile(filepath.Join(dir, "owner"))
			fmt.Fprintf(errw, "h7 %s: the PC seat is held by [%s]; waiting %s so runs do not slow each other past their budgets\n", cmdName, strings.TrimSpace(string(who)), time.Since(waitStart).Round(time.Second))
			lastTold = time.Now()
		}
		t := time.NewTimer(2 * time.Second)
		<-t.C
	}
}

// heavyCmds take the seat: the commands whose wall time the budgets judge or that load the machine.
var heavyCmds = map[string]bool{"check": true, "gate": true, "test": true}

// worktreeName is the ticket worktree (wt/<n>) the directory is in, else its last element.
func worktreeName(dir string) string {
	p := strings.Split(filepath.ToSlash(dir), "/")
	for i, s := range p {
		if s == "wt" && i+1 < len(p) {
			return "wt/" + p[i+1]
		}
	}
	return filepath.Base(dir)
}
