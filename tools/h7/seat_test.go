package main

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// The seat: a second run waits for the first, and the waiting message names the holder.
func TestSeatQueues(t *testing.T) {
	t.Setenv("H7_GATE_LOCK", filepath.Join(t.TempDir(), "gate.lock"))
	t.Setenv("H7_GATE_LOCKED", "")
	var e1, e2 bytes.Buffer
	rel1 := acquireGateLock(&e1, "check")
	os.Setenv("H7_GATE_LOCKED", "") // the first holder's marker is for its children, not for this test's second taker
	got := make(chan func(), 1)
	go func() { got <- acquireGateLock(&e2, "test") }()
	select {
	case <-got:
		t.Fatal("the second run took the seat while it was held")
	case <-time.After(300 * time.Millisecond): // real time: the lock uses real timers
	}
	rel1()
	rel2 := <-got
	rel2()
	if !strings.Contains(e2.String(), "held by [h7 check, pid ") {
		t.Fatalf("waiting message: %q", e2.String())
	}
}
