//go:build !windows

package main

import (
	"os"
	"time"
)

// killTree: h7 is a Windows tool (D-proc-119); elsewhere it kills the child only.
func killTree(pid int) error {
	p, err := os.FindProcess(pid)
	if err != nil {
		return err
	}
	return p.Kill()
}

// trackTree: elsewhere the CPU time is the child's own.
func trackTree(int) func(*os.ProcessState) time.Duration { return cpuOf }
