//go:build !windows

package main

import (
	"os"
	"time"
)

// ownCPU: h7 is a Windows tool; elsewhere its own CPU time is not counted.
func ownCPU() time.Duration { return 0 }

// killTree: h7 is a Windows tool (D-proc-119); elsewhere it kills the child only.
func killTree(pid int) error {
	p, err := os.FindProcess(pid)
	if err != nil {
		return err
	}
	return p.Kill()
}

// trackTree: elsewhere the CPU time is the child's own and there is nothing to close.
func trackTree(int) (func(*os.ProcessState) time.Duration, func()) { return cpuOf, func() {} }
