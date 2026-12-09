package main

import (
	"encoding/binary"
	"strings"
	"testing"
)

// F5 (#634): a report's tag becomes a file name, so a path cannot get through.
func TestReportTagIsAFileName(t *testing.T) {
	for in, want := range map[string]string{
		"BUG040 KBC build t633pta2 x":     "t633pta2",
		"HALO build=t647pta.r1)":          "t647pta.r1",
		"title build t1/../../secret":     "t1",
		"title build ..\\..\\secret":      "..",
		"title build ;rm":                 "",
		"no tag here":                     "",
		"title build t_1-a.b,build other": "t_1-a.b",
	} {
		if got := reportTag(in); got != want {
			t.Errorf("reportTag(%q) = %q, want %q", in, got, want)
		}
	}
	for _, bad := range []string{"a/b", "..\\x", "a b", "x:y", "a\x00b"} {
		if _, err := loadSymTab(bad); err == nil || !strings.Contains(err.Error(), "only letters") {
			t.Errorf("loadSymTab(%q) = %v, want the tag refused", bad, err)
		}
	}
}

// F6 (#634): several stack words that look like a trap context make the first one a candidate.
func TestSavedContextCandidate(t *testing.T) {
	mk := func(matches uint32) []byte {
		body := make([]byte, 256)
		copy(body, captureMagic)
		put := func(i int, v uint32) { binary.LittleEndian.PutUint32(body[i*4:], v) }
		put(6, 16)
		put(7, 0x1000)
		put(9, matches)
		put(12+7, 0x00123456) // eip
		return append(body, []byte("BUG040 KBC build t1\n")...)
	}
	one := decodeCrash(mk(1), nil)
	if len(one.Lines) == 0 || !strings.HasPrefix(one.Lines[0], "saved context: ") || strings.Contains(one.Lines[0], "candidate") {
		t.Errorf("one match: %q", one.Lines)
	}
	many := decodeCrash(mk(3), nil)
	if len(many.Lines) == 0 || !strings.HasPrefix(many.Lines[0], "saved context candidate (first of 3 matches): ") {
		t.Errorf("three matches: %q", many.Lines)
	}
}
