//go:build !windows

package main

// isBusyErr is the Windows-only sharing violation check; elsewhere a file is never busy in that way.
func isBusyErr(error) bool { return false }
