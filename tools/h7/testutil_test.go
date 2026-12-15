package main

import "testing"

// errIf fails the test when cond holds (the one-line form of `if cond { t.Errorf(...) }`).
func errIf(t *testing.T, cond bool, format string, a ...any) {
	t.Helper()
	if cond {
		t.Errorf(format, a...)
	}
}

// fatalIf is errIf that stops the test.
func fatalIf(t *testing.T, cond bool, format string, a ...any) {
	t.Helper()
	if cond {
		t.Fatalf(format, a...)
	}
}
