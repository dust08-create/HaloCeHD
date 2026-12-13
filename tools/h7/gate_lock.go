package main

import (
	"fmt"
	"io"
	"os"
	"path/filepath"
	"time"
)

// The gate lock (#818): the budgets are wall clocks, and two gates at once (several agents, one machine) slow each other
// until a check overruns (exit 3 on a tree that passes alone). `h7 gate` therefore takes one lock per machine, a directory
// %LOCALAPPDATA%/h7/gate.lock (H7_GATE_LOCK overrides the path; "off" disables), made with os.Mkdir (atomic), and the budget
// clock of every check starts after it. A second gate waits and says whom. A lock older than gateLockStale is a crashed
// gate's and is taken over; a wait longer than gateLockWait goes on without the lock and says so. `gate --self` runs a
// child h7 that inherits H7_GATE_LOCKED and does not take it again. Only main() takes the lock, so tests never queue.

const (
	gateLockStale = 30 * time.Minute
	gateLockWait  = 20 * time.Minute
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
func acquireGateLock(errw io.Writer) func() {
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
	told := false
	for {
		err := os.Mkdir(dir, 0o755)
		if err == nil {
			os.WriteFile(filepath.Join(dir, "owner"), []byte(fmt.Sprintf("pid %d in %s since %s\n", os.Getpid(), cwd, time.Now().Format("15:04:05"))), 0o644)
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
			fmt.Fprintf(errw, "h7 gate: waited %v for another gate; going on without the lock, so a BUDGET verdict may come from the load, rerun it\n", gateLockWait)
			return nop
		}
		if !told {
			who, _ := os.ReadFile(filepath.Join(dir, "owner"))
			fmt.Fprintf(errw, "h7 gate: another gate is running (%s); waiting so the two do not slow each other past their budgets\n", string(who[:len(who)-min(len(who), 1)]))
			told = true
		}
		t := time.NewTimer(2 * time.Second)
		<-t.C
	}
}
