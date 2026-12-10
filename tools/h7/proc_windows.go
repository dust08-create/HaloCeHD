//go:build windows

package main

import (
	"os"
	"os/exec"
	"strconv"
)

// killTree ends pid and every process it started (taskkill /T /F); Process.Kill alone would leave grandchildren
// such as the git or sh a check spawned.
func killTree(pid int) error {
	err := exec.Command("taskkill", "/T", "/F", "/PID", strconv.Itoa(pid)).Run()
	if err != nil {
		if p, e := os.FindProcess(pid); e == nil {
			return p.Kill()
		}
	}
	return err
}
