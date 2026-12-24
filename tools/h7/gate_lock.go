package main

import (
	"io"
	"os"
	"path/filepath"
	"strings"
	"time"
)

// The PC seat (#818, #866; h7 check, gate and test take it, queue, and say who holds it). The gate lock (#818): two gates at once (several agents, one machine) slow each other
// until the whole-gate limit (gateTimeout) can pass on a tree that passes alone. `h7 gate` therefore takes one lock per machine, a directory
// %LOCALAPPDATA%/h7/gate.lock (H7_GATE_LOCK overrides the path; "off" disables), made with os.Mkdir (atomic), and the
// run starts after it. A second gate waits and says whom. A lock older than gateLockStale is a crashed
// gate's and is taken over, and so is a lock whose recorded pid no longer runs (a killed build, #1222); a wait longer than gateLockWait goes on without the lock and says so. A nested
// h7 (a check's child) inherits H7_GATE_LOCKED and does not take it again. Only main() takes the lock, so tests never queue.

const (
	gateLockStale = 30 * time.Minute
	gateLockWait  = 3 * time.Hour // a queue of agents waits (#866); only a hung holder is gone past after this
	gateLockTell  = 30 * time.Second
)

func gateLockDir() string {
	if v := os.Getenv("H7_GATE_LOCK"); v != "" {
		return v
	}
	return h7Local("gate.lock")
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
			os.WriteFile(filepath.Join(dir, "owner"), []byte(xsp("h7 %s, pid %d, worktree %s, since %s\n", cmdName, os.Getpid(), worktreeName(cwd), time.Now().Format("15:04:05"))), 0o644)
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
		if pid := lockHolderPID(dir); pid > 0 && pid != os.Getpid() && !pidAlive(pid) && lockHolderPID(dir) == pid {
			xfp(errw, "h7 %s: the PC seat holder (pid %d) is gone; reclaiming the stale gate.lock\n", cmdName, pid)
			os.RemoveAll(dir) // a killed build leaves its lock behind (the second read narrows the race with a fresh taker)
			continue
		}
		if time.Now().After(deadline) {
			xfp(errw, "h7 %s: waited %v for the PC seat; going on without it, so the run may be slower than alone\n", cmdName, gateLockWait)
			return nop
		}
		if time.Since(lastTold) >= gateLockTell {
			who, _ := os.ReadFile(filepath.Join(dir, "owner"))
			xfp(errw, "h7 %s: the PC seat is held by [%s]; waiting %s so runs do not slow each other\n", cmdName, trimS(who), time.Since(waitStart).Round(time.Second))
			lastTold = time.Now()
		}
		t := time.NewTimer(2 * time.Second)
		<-t.C
	}
}

// heavyCmds take the seat: the commands that load the machine and whose wall time is measured.
var heavyCmds = setOf("check", "gate", "test", "merge")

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
