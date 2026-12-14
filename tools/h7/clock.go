package main

import "time"

// Clock is the only source of time in h7: budgets and wall times read it, so tests inject a fake and
// never sleep or assert on wall time.
type Clock interface {
	Now() time.Time
	// After returns a channel that fires once, d from now.
	After(d time.Duration) <-chan time.Time
}

type realClock struct{}

func (realClock) Now() time.Time                         { return time.Now() }
func (realClock) After(d time.Duration) <-chan time.Time { return time.After(d) }
