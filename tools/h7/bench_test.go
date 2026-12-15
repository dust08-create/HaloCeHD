package main

import (
	"context"
	"os"
	"strings"
	"testing"

	"halo720/tools/ratchet"
)

// The bench row is judged only when h7 or its ratchet changed, and as a step row: head above base minus 1 % FAILs, a missing head value
// on an h7 change is UNMEASURED.
func TestBenchRow(t *testing.T) {
	dir := fixture(t)
	write(t, dir, "tools/h7/x.go", "package main\n")
	git(t, dir, okEmail, "add", "-A")
	commit(t, dir, okEmail, "h7")
	e, _, err := prepare(context.Background(), dir, "main", ModeGate, realClock{})
	if err != nil || !benchWanted(context.Background(), e) {
		t.Fatalf("an h7 change did not select the bench: %v", err)
	}
	write(t, dir, "README.md", "other\n")
	git(t, dir, okEmail, "checkout", "-q", "main")
	git(t, dir, okEmail, "checkout", "-q", "-b", "docs")
	git(t, dir, okEmail, "commit", "-q", "-a", "-m", "docs")
	if e, _, _ = prepare(context.Background(), dir, "main", ModeGate, realClock{}); benchWanted(context.Background(), e) {
		t.Error("a change outside h7 selected the bench")
	}
	b, _ := os.ReadFile("data/targets.tsv")
	rows := strings.Replace(string(b), "\treport\t#874 #913", "\ton\t#874 #913", 1)
	in := ratchet.Input{Head: []byte(rows), Base: []byte(rows), BaseVal: map[string]int64{benchKey: 1000}, Added: map[string]int64{benchKey: 1000}}
	for _, c := range []struct {
		head map[string]int64
		want string
	}{{map[string]int64{benchKey: 990}, "PASS"}, {map[string]int64{benchKey: 991}, "FAIL"}, {nil, "UNMEASURED"}} {
		in.HeadVal = c.head
		r, err := ratchet.Judge(in)
		if err != nil {
			t.Fatal(err)
		}
		for _, x := range r.Rows {
			if x.Key == benchKey && x.Verdict != c.want {
				t.Errorf("head %v: %s, want %s", c.head, x.Verdict, c.want)
			}
		}
	}
}
