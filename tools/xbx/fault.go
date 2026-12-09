package main

import (
	"errors"
	"fmt"
	"strconv"
	"strings"
)

// Fault injection for the hardware proofs of put and deploy (--fault on both): the two things
// the owner's done-when asks to see on the real console, a corrupt upload that the console must
// refuse and a put that is cut off in the middle and must resume. Off unless the flag is given.
//
//	--fault crc        the stream carries a wrong crc32 for the first file (the console must refuse)
//	--fault abort=N    stop after N blocks have been sent, as if this process had died (the console's
//	                   put job stays; the same command run again continues it)
var (
	faultCRC   bool
	faultAbort int
)

var errFault = errors.New("fault injection: stopped on purpose (run the same command again to resume)")

func parseFault(s string) error {
	faultCRC, faultAbort = false, 0
	switch {
	case s == "":
		return nil
	case s == "crc":
		faultCRC = true
		return nil
	case strings.HasPrefix(s, "abort="):
		n, err := strconv.Atoi(s[len("abort="):])
		if err != nil || n < 1 {
			return fmt.Errorf("--fault %q: want abort=N with N blocks, 1 or more", s)
		}
		faultAbort = n
		return nil
	}
	return fmt.Errorf("--fault %q: want crc or abort=N", s)
}
