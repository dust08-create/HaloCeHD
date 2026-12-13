//go:build windows

package main

import "syscall"

// lowerPriority puts this process (and the git, gh and xbx children it starts) below normal, so a tidy in the
// background never slows a build or the console work.
func lowerPriority() {
	k := syscall.NewLazyDLL("kernel32.dll")
	h, _ := syscall.GetCurrentProcess()
	k.NewProc("SetPriorityClass").Call(uintptr(h), 0x00004000) // BELOW_NORMAL_PRIORITY_CLASS
}
