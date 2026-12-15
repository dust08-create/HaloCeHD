package main

import (
	"context"
	"fmt"
	"testing"
)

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

// newMemTree builds a tree from file contents.
func newMemTree(files map[string]string) *fileTree {
	paths := make([]string, 0, len(files))
	for p := range files {
		paths = append(paths, p)
	}
	return newTree(paths, func(_ context.Context, rels []string) ([][]byte, error) {
		out := make([][]byte, len(rels))
		for i, r := range rels {
			s, ok := files[r]
			if !ok {
				return nil, fmt.Errorf("read %s: no such file", r)
			}
			out[i] = []byte(s)
		}
		return out, nil
	})
}

func localPathHits(body []byte, denyText string) (lines []int, kinds []string) {
	return localPathHitsWith(body, parseAllow(denyText), map[string]bool{})
}
