//go:build windows

package main

import (
	"errors"
	"syscall"
)

// isBusyErr says whether err is the moment of another process (or goroutine) holding the file: a sharing or lock
// violation, or the access-denied a delete-pending file gives. It passes at once; the next poll sees the real state.
func isBusyErr(err error) bool {
	var en syscall.Errno
	if !errors.As(err, &en) {
		return false
	}
	return en == 32 || en == 33 || en == 5 // ERROR_SHARING_VIOLATION, ERROR_LOCK_VIOLATION, ERROR_ACCESS_DENIED
}
