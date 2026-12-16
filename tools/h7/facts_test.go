package main

import (
	"fmt"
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

func tBranches(text ...string) (out []string) {
	for _, s := range text {
		mn, ops := isaSplit(s)
		b, ok := fIns{Text: s, Mn: mn, Ops: ops}.branch()
		out = append(out, fmt.Sprintf("%+v %v", b, ok))
	}
	return out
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
	code, data, alias := cf.codeAndData()
	end, ok := cf.Map.asmEnd()
	in := cf.Ins
	for _, c := range []struct {
		what      string
		got, want any
	}{
		{"isa: the functions of .all", cf.funcs(".all"), []fSym{{"fn_a", 0x3b5000, 0x20, 2, 1, ".all", 0}, {"fn_b", 0x3b5030, 0x10, 2, 1, ".all", 0}}},
		{"codeAndData: a label runs to the next symbol, one at a function's address is its name", code[2], fSym{"lbl", 0x3b5040, 0x401000 - 0x3b5040, 0, 0, ".all", 0}},
		{"codeAndData: functions and labels", len(code), 3},
		{"a local static loses its .N; two names of one address are one, the larger size", data[1:], []fSym{{"counter", 0x401000, 4, 1, 0, ".bss", 0}, {"plain", 0x401004, 8, 1, 1, ".bss", 0}}},
		{"a protected __stop_x is none of them", len(tFacts([]fSym{{"__stop_x", 1, 0, 0, 1, "x", 3}, {"f", 1, 1, 2, 1, ".all", 3}}, "", "", "").funcs(".all")), 0},
		{"alias", [3]string{alias["counter"], alias["plain"], alias["plain2"]}, [3]string{"counter", "plain", "plain"}},
		{"nm's names (no file symbol) and the map's equates without OCC_", strings.Join(cf.names(), " "), "GOR alias_label counter.12 data fn_a fn_b lbl plain plain2 x"},
		{"only Value Name rows are equates", len(cf.Map.Equ), 2},
		{"asm_end is a Real Virtual Name row, two fields are not", [2]any{end, ok}, [2]any{int64(0x3CC8C0), true}},
		{"cave lines", cf.Asm, []caveLine{{0x3b5000, "0F28C1", "<1> movaps xmm0, xmm1"}}},
		{"instructions: section, heading, prefixes", [][5]any{{in[0].VA, in[0].Sec, in[0].Fn, in[0].Head, in[0].Mn}, {in[1].VA, in[1].Text, in[1].Mn, in[1].Ops, in[2].Head}},
			[][5]any{{int64(0x1000), ".all", "good", 1, "push"}, {int64(0x1001), "rep stos %eax,%es:(%edi)", "stos", "%eax,%es:(%edi)", 2}}},
		{"branches: a slot, a table, a register, a direct one, a loop, not one", tBranches("call *0x1d6728", "notrack jmp *0x400000(,%eax,4)", "call *%eax", "jne 1010 <f+0x10>", "loop zz", "mov %eax,%ebx"),
			[]string{"{Call:true Ind:true Mem:true Slot:true At:1926952 Name:} true", "{Call:false Ind:true Mem:true Slot:false At:4194304 Name:} true",
				"{Call:true Ind:true Mem:false Slot:false At:0 Name:} true", "{Call:false Ind:false Mem:false Slot:false At:4112 Name:f+0x10} true",
				"{Call:false Ind:false Mem:false Slot:false At:-1 Name:} true", "{Call:false Ind:false Mem:false Slot:false At:0 Name:} false"}},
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
