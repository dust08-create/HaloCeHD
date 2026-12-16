package main

import (
	"reflect"
	"slices"
	"strings"
	"testing"
)

// The readers of the build facts (#913): one hand-made ELF and one map, listing and disassembly, every filter read from
// them. The checks' own tests build their facts with tFacts.

func tFacts(syms []fSym, dis, simd, mapText string) *cFacts {
	return newFacts(sortSyms(slices.Clone(syms)), dis, simd, mapText)
}

// wantFindings: one finding per |-part of want ("" = none), in order, holding each ;-part in its Msg or Fix.
func wantFindings(t *testing.T, what string, fs []Finding, want string) {
	t.Helper()
	ws := strings.Split(want, "|")
	ok := len(fs) == len(ws) || want == "" && len(fs) == 0
	for i := 0; ok && want != "" && i < len(ws); i++ {
		for _, p := range strings.Split(ws[i], ";") {
			ok = ok && strings.Contains(fs[i].Msg+"\n"+fs[i].Fix, p)
		}
	}
	if !ok {
		t.Errorf("%s: got %d finding(s), want %q:\n%v", what, len(fs), want, fs)
	}
}

func TestFactsReaders(t *testing.T) {
	t.Parallel()
	const fn, objL, objG, label = 0x12, 0x01, 0x11, 0x00
	b := tELF([]tSec{{name: ".all", typ: 1, flags: 7, data: make([]byte, 0x60)}, {name: ".bss", typ: 8, flags: 3}}, []tSym{
		{"occ.c", 0x04, 0xfff1, 0, 0}, {"fn_a", fn, 1, 0x3b5000, 0x20}, {"data", objL, 1, 0x3b5020, 4}, {"fn_b", fn, 1, 0x3b5030, 0x10},
		{"lbl", label, 1, 0x3b5040, 0}, {"alias_label", label, 1, 0x3b5000, 0}, {"counter.12", objL, 2, 0x401000, 4},
		{"plain", objG, 2, 0x401004, 4}, {"plain2", objG, 2, 0x401004, 8}})
	syms, err := elfSyms(b)
	if err != nil {
		t.Fatal(err)
	}
	cf := newFacts(syms, "\nDisassembly of section .all:\n\n00001000 <good>:\n    1000:\tpush   %ebp\r\n    1001:\trep stos %eax,%es:(%edi)\n00001010 <bad>:\n    1010:\t(bad)\n",
		"3b5000\t0F28C1\t<1> movaps xmm0, xmm1\nbroken line\n",
		"-- Symbols --\nValue Name\n0042BD3C  OCC_x\n00000005  GOR\nzzzz  nothex\n0042BD3C  two names\n3CC8C0 asm_end\nReal Virtual Name\n  3CC8C0  3CC8C0  asm_end\n")
	end, ok := cf.Map.asmEnd()
	in := cf.Ins
	for _, c := range []struct {
		what      string
		got, want any
	}{
		{"isa: the functions of .all", cf.funcs(".all"), []fSym{{"fn_a", 0x3b5000, 0x20, 2, 1, ".all", 0}, {"fn_b", 0x3b5030, 0x10, 2, 1, ".all", 0}}},
		{"a protected __stop_x is none of them", len(tFacts([]fSym{{"__stop_x", 1, 0, 0, 1, "x", 3}, {"f", 1, 1, 2, 1, ".all", 3}}, "", "", "").funcs(".all")), 0},
		{"only Value Name rows are equates", len(cf.Map.Equ), 2},
		{"asm_end is a Real Virtual Name row, two fields are not", [2]any{end, ok}, [2]any{int64(0x3CC8C0), true}},
		{"cave lines", cf.Asm, []caveLine{{0x3b5000, "0F28C1", "<1> movaps xmm0, xmm1"}}},
		{"instructions: va, text, prefixes", [][4]any{{in[0].VA, in[0].Text, in[0].Mn, in[0].Ops}, {in[1].VA, in[1].Text, in[1].Mn, in[1].Ops}},
			[][4]any{{int64(0x1000), "push   %ebp", "push", "%ebp"}, {int64(0x1001), "rep stos %eax,%es:(%edi)", "stos", "%eax,%es:(%edi)"}}},
	} {
		if !reflect.DeepEqual(c.got, c.want) {
			t.Errorf("%s: got %+v, want %+v", c.what, c.got, c.want)
		}
	}
	if _, ok := newFacts(nil, "", "", "Source file: x\n").Map.asmEnd(); ok {
		t.Error("a map without asm_end")
	}
	if _, err := elfSyms([]byte("elf")); err == nil {
		t.Error("not an ELF")
	}
}
