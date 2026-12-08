package main

import (
	"bufio"
	"strings"
	"testing"
)

func sc(s string) *bufio.Scanner { return bufio.NewScanner(strings.NewReader(s)) }

func TestParseNMAndMapAndNames(t *testing.T) {
	nm := parseNM(sc("003d2000 t slw_nop\n003d2001 t fa_pre\nnot a line\n003d20ee T fa_s_tick\n"))
	if len(nm) != 3 || nm[1].Name != "fa_pre" || nm[1].Addr != 0x3d2001 || nm[2].Kind != "T" {
		t.Fatalf("nm: %+v", nm)
	}
	m := parseMap(sc("- NASM Map file ---\n\nSource file:  /tmp/x\n\n-- Symbols ---\n\n---- No Section ----\n\nValue     Name\n0001D000  OCC_OFF\n003D2000  OCC_VA\n"))
	if len(m) != 2 || m[0].Name != "OCC_OFF" || m[1].Addr != 0x3d2000 {
		t.Fatalf("map: %+v", m)
	}
	n, err := parseNames(sc("addr\tname\tsignature\tcomment\ttrust\tevidence\tkind\n0x000129b8\tUnhandledExceptionFilter\t\tc\treviewed\te\tfunc\n0x00011000\t\t\t\t\t\tlabel\n"))
	if err != nil || len(n) != 1 || n[0].Addr != 0x129b8 || n[0].Kind != "func" {
		t.Fatalf("names: %v %+v", err, n)
	}
}

func TestNearestAndLookup(t *testing.T) {
	tab := &SymTab{Syms: []Sym{
		{0x3d2000, "slw_nop", "nm", "t"},
		{0x3d2000, "OCC_VA", "map", ""},
		{0x3d2001, "fa_pre", "nm", "t"},
		{0x3d2001, "fa_pre", "names", "func"},
	}}
	tab.finish()
	if len(tab.Syms) != 3 {
		t.Fatalf("duplicate (addr,name) not dropped: %+v", tab.Syms)
	}
	s, off, ok := tab.Nearest(0x3d2010)
	if !ok || s.Name != "fa_pre" || off != 0xf {
		t.Fatalf("nearest: %+v %d %v", s, off, ok)
	}
	if s, _, _ := tab.Nearest(0x3d2000); s.Name != "slw_nop" {
		t.Fatalf("build symbol should win over map label at same address: %+v", s)
	}
	if _, _, ok := tab.Nearest(0x100); ok {
		t.Fatal("nothing below the first symbol")
	}
	if got := tab.Lookup("FA_", false); len(got) != 1 {
		t.Fatalf("substring lookup: %+v", got)
	}
	if got := tab.Lookup("FA_", true); len(got) != 0 {
		t.Fatalf("exact lookup must not substring: %+v", got)
	}
}
