//go:build windows

package main

import (
	"context"
	"os"
	"os/exec"
	"os/signal"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"
)

// This test binary re-executes itself as a helper: "parent" starts a "child" and prints its pid, both then block.
func TestMain(m *testing.M) {
	switch os.Getenv("H7_HELPER") {
	case "parent":
		c := exec.Command(os.Args[0])
		c.Env = append(os.Environ(), "H7_HELPER=child")
		if err := c.Start(); err != nil {
			os.Exit(3)
		}
		os.Stdout.WriteString(strconv.Itoa(c.Process.Pid) + "\n")
		blockForever()
	case "child":
		blockForever()
	case "spin": // about 200 ms of CPU, for TestRunnerCPUSeconds
		for t0 := time.Now(); time.Since(t0) < 200*time.Millisecond; {
		}
		os.Exit(0)
	case "delegate-build":
		delegateBuildTestHelper(os.Args[1:])
		os.Exit(0)
	}
	state, err := os.MkdirTemp("", "h7-test-state-")
	if err != nil {
		os.Exit(2)
	}
	os.Setenv("H7_STATE", state)
	code := m.Run()
	os.RemoveAll(state)
	os.Exit(code)
}

// blockForever waits on a signal channel (a bare `select {}` would die at once of the deadlock detector).
func blockForever() {
	c := make(chan os.Signal, 1)
	signal.Notify(c, os.Interrupt)
	<-c
}

// pidWriter cancels the command's context as soon as the helper has printed its child's pid.
type pidWriter struct {
	mu     sync.Mutex
	buf    strings.Builder
	cancel context.CancelFunc
	pid    chan int
	sent   bool
}

func (w *pidWriter) Write(p []byte) (int, error) {
	w.mu.Lock()
	defer w.mu.Unlock()
	w.buf.Write(p)
	if s := w.buf.String(); !w.sent && strings.Contains(s, "\n") {
		pid, _ := strconv.Atoi(strings.TrimSpace(s))
		w.sent = true
		w.pid <- pid
		w.cancel()
	}
	return len(p), nil
}

// A cancelled command takes its grandchild with it (taskkill /T), not only itself.
func TestCancelKillsTheProcessTree(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	w := &pidWriter{cancel: cancel, pid: make(chan int, 1)}
	t.Setenv("H7_HELPER", "parent")
	exe, _ := os.Executable()
	if _, err := runCmdTo(ctx, "", nil, w, exe); err == nil {
		t.Fatal("a cancelled command must report an error")
	}
	pid := <-w.pid
	fatalIf(t, pid == 0, "helper did not print its child's pid")
	h, err := syscall.OpenProcess(syscall.SYNCHRONIZE, false, uint32(pid))
	if err != nil {
		if err == syscall.Errno(87) { // ERROR_INVALID_PARAMETER: no such process, the tree is gone
			return
		}
		t.Fatalf("OpenProcess(%d): %v", pid, err)
	}
	defer syscall.CloseHandle(h)
	// blocks in the OS until the process ends; the 10 s is a safety net, not an assertion on speed
	if ev, _ := syscall.WaitForSingleObject(h, 10000); ev != syscall.WAIT_OBJECT_0 {
		t.Fatalf("grandchild %d is still running after cancel", pid)
	}
}
