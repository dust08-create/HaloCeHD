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
		"title build ..\\..\\secret":      "",
		"title build ..":                  "",
		"title build .":                   "",
		"title build ;rm":                 "",
		"no tag here":                     "",
		"title build t_1-a.b,build other": "t_1-a.b",
	} {
		if got := reportTag(in); got != want {
			t.Errorf("reportTag(%q) = %q, want %q", in, got, want)
		}
	}
	for _, bad := range []string{"a/b", "..\\x", "a b", "x:y", "a\x00b", "..", ".", "...", ".x"} {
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
	st := &SymTab{Tag: "t1", Syms: []Sym{{Addr: 0x123400, Name: "fn", Src: "nm", Kind: "T"}}}
	one := decodeCrash(mk(1), st)
	if len(one.Lines) == 0 || !strings.HasPrefix(one.Lines[0], "saved context: ") || strings.Contains(one.Lines[0], "candidate") {
		t.Errorf("one match: %q", one.Lines)
	}
	if one.Why != "eip of the saved trap context" || one.Site != "fn+0x56" {
		t.Errorf("one match site: %q why %q", one.Site, one.Why)
	}
	many := decodeCrash(mk(3), st)
	if len(many.Lines) == 0 || !strings.HasPrefix(many.Lines[0], "saved context candidate (first of 3 matches): ") {
		t.Errorf("three matches: %q", many.Lines)
	}
	if many.Why != "eip of the first of 3 saved-context candidates" {
		t.Errorf("three matches why: %q", many.Why)
	}
}
