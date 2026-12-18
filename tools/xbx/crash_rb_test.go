package main

import (
	"strings"
	"testing"
)

func TestDecodeRB(t *testing.T) {
	cases := []struct {
		w    [rbWords]uint32
		want RBInfo
	}{
		{[rbWords]uint32{}, RBInfo{L5: "normal"}},
		{[rbWords]uint32{0x12345678, 9, 9, 1}, RBInfo{L5: "normal"}}, // a wrong magic reads as no history
		{[rbWords]uint32{rbMagic, 2, 0x00030007, 0}, RBInfo{Valid: true, Fails: 2, Cause: 7, Stage: 3, L5: "normal"}},
		{[rbWords]uint32{rbMagic, 3, 0, 0}, RBInfo{Valid: true, Fails: 3, L5: "shell"}},
		{[rbWords]uint32{rbMagic, 0, 0, 1}, RBInfo{Valid: true, Healthy: true, L5: "normal"}},
		{[rbWords]uint32{rbMagic, 1, 0, 2}, RBInfo{Valid: true, Fails: 1, L5: "normal"}}, // healthy means exactly 1
	}
	for i, c := range cases {
		if got := decodeRB(c.w); got != c.want {
			t.Errorf("case %d: got %+v, want %+v", i, got, c.want)
		}
	}
}

func TestDecodeCrash(t *testing.T) {
	live := [rbWords]uint32{rbMagic, 0, 0, 1}
	// rl_stk_in[4], stk_st, stk_adr, stk_room, shell_mode, shell_ticks, settled, rl_st, rl_err
	w := []uint32{rbMagic, 4, 0x00010002, 0, 4, 0x80048dc4, 28, 2, 50, 0, 2, 3}
	r := decodeCrash(w, &live)
	if r.Carrier != "ok" || r.CellAddr != "0x80048dc4" || r.CellRoom != 28 || r.Boot.L5 != "shell" || r.Live == nil || !r.Live.Healthy {
		t.Fatalf("bad report %+v", r)
	}
	if r.Request != "refused: profiler hook installed" || r.Shell != "parked in the recovery shell" {
		t.Fatalf("bad names %q / %q", r.Request, r.Shell)
	}
	txt := r.text()
	for _, s := range []string{"cell 0x80048dc4", "fails 4, cause 2, stage 1", "next dev boot: shell", "now:     fails 0", "(50 ticks)"} {
		if !strings.Contains(txt, s) {
			t.Errorf("text lacks %q:\n%s", s, txt)
		}
	}
	if r := decodeCrash(make([]uint32, 12), nil); r.Carrier != "not read yet" || r.Request != "idle" || r.CellAddr != "" || r.Live != nil {
		t.Fatalf("zero words: %+v", r)
	}
	w[4], w[10] = 9, 6
	if r := decodeCrash(w, nil); r.Carrier != "unknown (9)" || r.Request != "unknown (6)" {
		t.Fatalf("unknown values: %+v", r)
	}
	if !strings.Contains(decodeCrash(make([]uint32, 12), nil).text(), "no history") {
		t.Fatal("empty block must read as no history")
	}
}
