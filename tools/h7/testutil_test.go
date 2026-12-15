package main

import (
	"context"
	"fmt"
	"reflect"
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

// same takes rows of three: what, got, want.
func same(t *testing.T, rows ...any) {
	t.Helper()
	for ; len(rows) > 0; rows = rows[3:] {
		errIf(t, !reflect.DeepEqual(rows[1], rows[2]), "%v: got %+v, want %+v", rows[0], rows[1], rows[2])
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
