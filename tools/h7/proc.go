package main

import (
	"bytes"
	"context"
	"io"
	"os/exec"
	"path"
	"time"
)

func pathMatch(p, s string) (bool, error) { return path.Match(p, s) }

// killGrace is how long a cancelled command gets to be reaped before Wait gives up on its pipes.
const killGrace = 2 * time.Second

// runCmd runs a command under ctx and collects its output. stdin may be nil.
func runCmd(ctx context.Context, dir string, stdin []byte, name string, args ...string) (stdout, stderr []byte, err error) {
	var so bytes.Buffer
	se, err := runCmdTo(ctx, dir, stdin, &so, name, args...)
	return so.Bytes(), se, err
}

// runCmdTo is runCmd with a streaming stdout. When ctx ends it kills the whole process tree, not only the child
// (killTree), so a budget overrun leaves nothing running.
func runCmdTo(ctx context.Context, dir string, stdin []byte, stdout io.Writer, name string, args ...string) (stderr []byte, err error) {
	cmd := exec.CommandContext(ctx, name, args...)
	cmd.Dir = dir
	if stdin != nil {
		cmd.Stdin = bytes.NewReader(stdin)
	}
	var se bytes.Buffer
	cmd.Stdout, cmd.Stderr = stdout, &se
	cmd.Cancel = func() error { return killTree(cmd.Process.Pid) }
	cmd.WaitDelay = killGrace
	err = cmd.Run()
	return se.Bytes(), err
}
