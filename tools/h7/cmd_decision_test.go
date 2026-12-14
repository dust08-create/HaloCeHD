package main

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestDecisionExactMatch(t *testing.T) {
	t.Parallel()
	js := `[{"number":7,"title":"T","url":"u7","body":"x\nD-arch-16 holds here\nD-arch-160 other","comments":[{"body":"see D-arch-16-b and (D-arch-16).","url":"c1"},{"body":"D-arch-16","url":"c2"}]}]`
	p := filepath.Join(t.TempDir(), "i.json")
	if err := os.WriteFile(p, []byte(js), 0o644); err != nil {
		t.Fatal(err)
	}
	var o, e bytes.Buffer
	if rc := realMain([]string{"decision", "D-arch-16", "--json", p}, &o, &e); rc != ExitPass {
		t.Fatalf("rc %d %s", rc, e.String())
	}
	got := strings.Split(strings.TrimSpace(o.String()), "\n")
	want := []string{
		"#7 T (body u7): D-arch-16 holds here",
		"#7 T (comment c1): see D-arch-16-b and (D-arch-16).",
		"#7 T (comment c2): D-arch-16",
	}
	if len(got) != len(want) {
		t.Fatalf("got %q", got)
	}
	for i := range want {
		if got[i] != want[i] {
			t.Errorf("line %d: %q want %q", i, got[i], want[i])
		}
	}
	o.Reset()
	if rc := realMain([]string{"decision", "D-arch-1", "--json", p}, &o, &e); rc != ExitFail || !strings.Contains(o.String(), "no issue") {
		t.Errorf("no match: rc %d %s", rc, o.String())
	}
	if rc := realMain([]string{"decision", "arch-16", "--json", p}, &o, &e); rc != ExitRefused {
		t.Errorf("bad id: rc %d", rc)
	}
}
