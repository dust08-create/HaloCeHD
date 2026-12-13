//go:build !windows

package main

// lowerPriority: h7 is a Windows tool (D-proc-119); elsewhere nothing to do.
func lowerPriority() {}
