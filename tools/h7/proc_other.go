//go:build !windows

package main

import "os"

// killTree: h7 is a Windows tool (D-proc-119); elsewhere it kills the child only.
func killTree(pid int) error {
	p, err := os.FindProcess(pid)
	if err != nil {
		return err
	}
	return p.Kill()
}
