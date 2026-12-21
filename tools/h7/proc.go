package main

import (
	"bytes"
	"context"
	"io"
	"os"
	"os/exec"
	"path"
	"sync/atomic"
	"time"
)

func pathMatch(p, s string) (bool, error) { return path.Match(p, s) }

// killGrace is how long a cancelled command gets to be reaped before Wait gives up on its pipes.
const killGrace = 2 * time.Second

// cpuMeter adds up the CPU time (user + kernel) and tracks peak RSS KB of the process trees a check started.
type cpuMeter struct {
	ns    atomic.Int64
	rssKB atomic.Int64
}

type meterKey struct{}

func withMeter(ctx context.Context, m *cpuMeter) context.Context {
	return context.WithValue(ctx, meterKey{}, m)
}

func (m *cpuMeter) seconds() float64 { return float64(m.ns.Load()) / 1e9 }

// cpuOf is the CPU time of the child alone: what trackTree falls back to where a job object is not available.
func cpuOf(ps *os.ProcessState) time.Duration { return ps.UserTime() + ps.SystemTime() }

// runTracked runs cmd and, when ctx carries a meter, adds the CPU time of cmd's whole process tree to it. When ctx
// ends it kills the whole tree (killTree), so an abandoned check leaves nothing running.
func runTracked(ctx context.Context, cmd *exec.Cmd) error {
	cmd.Cancel = func() error { return killTree(cmd.Process.Pid) }
	cmd.WaitDelay = killGrace
	if err := cmd.Start(); err != nil {
		return err
	}
	stats, done := trackTree(cmd.Process.Pid)
	defer done() // after the time is read
	err := cmd.Wait()
	if m, ok := ctx.Value(meterKey{}).(*cpuMeter); ok && cmd.ProcessState != nil {
		d, kb := stats(cmd.ProcessState)
		m.ns.Add(int64(d))
		for cur := m.rssKB.Load(); kb > cur && !m.rssKB.CompareAndSwap(cur, kb); cur = m.rssKB.Load() {
		}
	}
	return err
}

// runCmd runs a command under ctx and collects its output. stdin may be nil.
func runCmd(ctx context.Context, dir string, stdin []byte, name string, args ...string) (stdout, stderr []byte, err error) {
	var so bytes.Buffer
	se, err := runCmdTo(ctx, dir, stdin, &so, name, args...)
	return so.Bytes(), se, err
}

// runCmdTo is runCmd with a streaming stdout.
func runCmdTo(ctx context.Context, dir string, stdin []byte, stdout io.Writer, name string, args ...string) (stderr []byte, err error) {
	cmd := exec.CommandContext(ctx, name, args...)
	cmd.Dir = dir
	if stdin != nil {
		cmd.Stdin = bytes.NewReader(stdin)
	}
	var se bytes.Buffer
	cmd.Stdout, cmd.Stderr = stdout, &se
	err = runTracked(ctx, cmd)
	return se.Bytes(), err
}
