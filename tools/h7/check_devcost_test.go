package main

import (
	"strings"
	"testing"
)

const dcTestSyms = `
SYMBOL TABLE:
00000000 l    df *ABS*	00000000 occ.c
00400000 l     F .all	00000040 hotf
00400040 g     F .all	00000030 clk
00400070 g     F .all	00000030 helper.constprop.0
00400070 l       .all	00000000 alias_label
00500000 g     O .all	00000040 ctr
00500040 g     O .all	00000100 tab
`

// objdump -d --no-show-raw-insn of the functions above: a counter, a time-stamp read, SSE and MMX stores to globals,
// a loop, a padding nop, an indirect call and a call.
const dcTestDis = `
00400000 <hotf>:
  400000:	push   %ebp
  400001:	rdtsc
  400003:	movl   $0x1,0x500000
  400010:	movntps %xmm0,0x500040(%edx)
  400014:	movaps %xmm1,0x500050
  400018:	movq   %mm0,0x500060
  40001c:	addl   $0x1,0x500004
  400020:	cmpl   $0x0,0x500008
  400024:	mov    0x500010,%eax
  400028:	mov    %eax,0x4(%esp)
  40002c:	nop
  40002d:	lea    0x0(%esi,%eiz,1),%esi
  400030:	dec    %ecx
  400031:	jne    400030 <hotf+0x30>
  400033:	call   *0x500020
  400039:	call   400040 <clk>
  40003e:	ret
00400040 <clk>:
  400040:	rdtsc
  400042:	ret
00400070 <helper.constprop.0>:
  400070:	ret
`

func TestDevCostScanC(t *testing.T) {
	t.Parallel()
	fns, syms := dcScanC(dcTestDis, dcTestSyms)
	f := fns["hotf"]
	if f == nil {
		t.Fatalf("hotf not scanned: %v", fns)
	}
	if f.Ins != 15 {
		t.Errorf("hotf has %d instructions, want 15 (nops left out)", f.Ins)
	}
	if f.Tsc != 1 || f.Loops != 1 || f.Ind != 1 {
		t.Errorf("tsc %d loops %d ind %d, want 1 1 1", f.Tsc, f.Loops, f.Ind)
	}
	// stores: movl, movntps, movaps, movq, addl = 5 (to ctr x3 incl. addl at +4, tab x2); cmpl and the loads are reads
	if f.writes() != 5 || f.Wr["ctr"] != 2 || f.Wr["tab"] != 3 {
		t.Errorf("stores %v, want ctr 2 and tab 3 (movntps, movaps, movq, movl, addl)", f.Wr)
	}
	if f.Rd["ctr"] != 2 { // cmpl $0,0x500008 and mov 0x500010,%eax; the indirect call reads 0x500020 in ctr as well
		t.Logf("reads %v", f.Rd)
	}
	if f.Rd["ctr"] < 2 {
		t.Errorf("reads of ctr %d, want at least 2 (cmpl and mov)", f.Rd["ctr"])
	}
	if f.Calls["clk"] != 1 {
		t.Errorf("calls %v, want clk once", f.Calls)
	}
	if !syms["ctr"] || !syms["tab"] {
		t.Errorf("data symbols %v", syms)
	}
	if fns["helper"] == nil || fns["helper.constprop.0"] != nil {
		t.Errorf("a clone folds into its function: %v", fns)
	}
}

func TestDevCostClockCall(t *testing.T) {
	t.Parallel()
	fns, syms := dcScanC(dcTestDis, dcTestSyms)
	fl := &dcFlavour{Name: "dev", C: fns, Syms: syms}
	clock := fl.clockFns()
	if !clock["clk"] || clock["hotf"] {
		t.Fatalf("clock functions %v", clock)
	}
	// hotf: its own rdtsc plus the call of the bare clock
	if got := fl.tsc(fns["hotf"], clock); got != 2 {
		t.Errorf("hotf reads the time stamp %d times, want 2", got)
	}
}

func TestDevCostScanAsm(t *testing.T) {
	t.Parallel()
	mp := "          3B5000            3B5000  kernel_init\n          3B5010            3B5010  frame_hook\n          3B5010            3B5010  frame_hook.loop\n          3B5030            3B5030  dev_tick\n00000010  OCC_cnt\n"
	simd := "3b5000\t60\t<2>     pushad\n3b5001\tE8\t<2>     call    frame_hook\n3b5010\t0F31\t<1>     rdtsc\n3b5012\t8305\t<1>     add     dword [OCC_cnt], 1\n3b5019\t8B\t<1>     mov     eax, [OCC_cnt]\n3b5020\tE8\t<1>     call    OCC_work\n3b5025\tE8\t<1>     call    dev_tick\n3b5030\tC3\t<1>     ret\n"
	fns, labels, boot := dcScanAsm(simd, mp, 0x3B5000, 0x3B5100)
	if boot != "kernel_init" {
		t.Errorf("boot %q", boot)
	}
	h := fns["frame_hook"]
	if h == nil || h.Ins != 5 || h.Tsc != 1 || h.Wr["cnt"] != 1 || h.Rd["cnt"] != 1 || h.Calls["c:work"] != 1 || h.Calls["dev_tick"] != 1 {
		t.Errorf("frame_hook %+v", h)
	}
	if fns["kernel_init"].Calls["frame_hook"] != 1 || !labels["dev_tick"] {
		t.Errorf("kernel_init %+v labels %v", fns["kernel_init"], labels)
	}
}

func dcGraph() *dcFlavour {
	mk := func(name string, asm bool, calls, refs []string) *dcFn {
		f := newDcFn(name, asm, 10)
		f.Ins = 10
		for _, c := range calls {
			f.Calls[c]++
		}
		for _, r := range refs {
			f.Refs[r]++
		}
		return f
	}
	return &dcFlavour{Name: "dev", Boot: "boot", Hooks: map[string]bool{"OCC_hooked": true},
		Asm: map[string]*dcFn{
			"boot":     mk("boot", true, []string{"init2", "c:bootonly"}, []string{"hook_lbl"}),
			"init2":    mk("init2", true, nil, nil),
			"hook_lbl": mk("hook_lbl", true, nil, []string{"c:work"}),
		},
		C: map[string]*dcFn{
			"work":     mk("work", false, []string{"leaf"}, nil),
			"leaf":     mk("leaf", false, nil, nil),
			"bootonly": mk("bootonly", false, nil, nil),
			"hooked":   mk("hooked", false, nil, nil),
			"cold":     mk("cold", false, nil, nil),
		}}
}

func TestDevCostHot(t *testing.T) {
	t.Parallel()
	fl := dcGraph()
	hot, boot := fl.hot()
	for _, n := range []string{"a:hook_lbl", "c:work", "c:leaf", "c:hooked"} {
		if !hot[n] {
			t.Errorf("%s should be hot (a hook, what it reaches, a hook table entry)", n)
		}
	}
	for _, n := range []string{"a:boot", "a:init2", "c:bootonly", "c:cold"} {
		if hot[n] {
			t.Errorf("%s should be cold (boot code and what only boot reaches)", n)
		}
	}
	if !boot["boot"] || !boot["init2"] {
		t.Errorf("boot closure %v", boot)
	}
}

func TestDevCostMeasureAndEntries(t *testing.T) {
	t.Parallel()
	rel := dcGraph()
	rel.Syms = map[string]bool{"shared": true}
	dev := dcGraph()
	dev.Syms = map[string]bool{"shared": true, "ctr": true}
	// dev's work holds a counter, a timer and a loop that release's does not; a dev-only helper hangs below leaf
	w := dev.C["work"]
	w.Ins += 12
	w.Tsc++
	w.Loops++
	w.Wr["ctr"]++
	w.Rd["tunable"] += 2
	dev.C["devonly"] = newDcFn("devonly", false, 5)
	dev.C["devonly"].Ins = 7
	dev.C["devonly"].Wr["ctr"] = 2
	dev.C["leaf"].Calls["devonly"] = 1
	items, _, _ := dcItems(dev, rel)
	got := map[string]dcItem{}
	for _, it := range items {
		got[it.Fn] = it
	}
	if m := got["work"].M; m != (dcM{Ins: 12, Tsc: 1, Gw: 1, Gwd: 1, Vr: 2, Loops: 1}) {
		t.Errorf("work excess %+v", m)
	}
	if it, ok := got["devonly"]; !ok || !it.Only || it.M.Ins != 7 || it.M.Gwd != 2 {
		t.Errorf("devonly entry %+v", got["devonly"])
	}
	if _, ok := got["leaf"]; ok {
		t.Errorf("leaf only calls a dev-only function: that call is the entry's, not leaf's excess (its instruction count did not change)")
	}
}

func TestDevCostInliningIsNotExcess(t *testing.T) {
	t.Parallel()
	// dev inlined `small` into f (f's call list lost it, its body grew by small's size); release did not
	mk := func(ins int, calls ...string) *dcFn {
		f := newDcFn("f", false, ins)
		f.Ins = ins
		for _, c := range calls {
			f.Calls[c]++
		}
		return f
	}
	small := func() *dcFn { f := newDcFn("small", false, 40); f.Ins = 40; return f }
	rel := &dcFlavour{Name: "release", C: map[string]*dcFn{"f": mk(100, "small"), "small": small()}, Syms: map[string]bool{}}
	dev := &dcFlavour{Name: "dev", C: map[string]*dcFn{"f": mk(140), "small": small()}, Syms: map[string]bool{}}
	m := dcMeasure(dev, rel, nil, nil, dev.C["f"], rel.C["f"], false)
	if !m.zero() {
		t.Errorf("an inlined callee counted as excess: %+v", m)
	}
	// the same growth with no call removed is a real addition
	dev2 := &dcFlavour{Name: "dev", C: map[string]*dcFn{"f": mk(140, "small"), "small": small()}, Syms: map[string]bool{}}
	if m := dcMeasure(dev2, rel, nil, nil, dev2.C["f"], rel.C["f"], false); m.Ins != 40 {
		t.Errorf("real growth: %+v, want +40 instructions", m)
	}
}

const dcListHead = "x\tdev\t0\t0\t0\t0\t0\t0\ttelem\t#1\tD-arch-1\twhy\n"

func dcRowsOf(t *testing.T, text string) []dcRow {
	t.Helper()
	rows, bad := parseDcList(text)
	if len(bad) != 0 {
		t.Fatalf("list does not parse: %v", bad)
	}
	return rows
}

func TestDevCostList(t *testing.T) {
	t.Parallel()
	_, bad := parseDcList("a\tdev\t1\t0\t0\t0\t0\t0\ttelem\t#1\tnot-an-id\twhy\n")
	if len(bad) != 1 || !strings.Contains(bad[0].Msg, "decision ID") {
		t.Errorf("a line without a decision ID: %v", bad)
	}
	_, bad = parseDcList("a\tdev\t1\n")
	if len(bad) != 1 {
		t.Errorf("a short line: %v", bad)
	}
	rows := dcRowsOf(t, "# c\na\tboth\t1\t2\t3\t4\t5\t6\toverlay\t#7\tD-arch-9\tbecause\n")
	if len(rows) != 1 || rows[0].Loops != 6 || rows[0].Gwd != 4 || rows[0].DID != "D-arch-9" {
		t.Errorf("row %+v", rows)
	}
}

func TestDevCostJudge(t *testing.T) {
	t.Parallel()
	item := func(fn, fl string, m dcM) dcItem { return dcItem{Fn: fn, Flav: fl, M: m} }
	count := func(fs []Finding, sub string) int {
		n := 0
		for _, f := range fs {
			if strings.Contains(f.Msg, sub) {
				n++
			}
		}
		return n
	}
	list := dcRowsOf(t, "f\tdev\t10\t0\t2\t0\t0\t0\ttelem\t#1\tD-arch-1\twhy\ng\tboth\t0\t1\t0\t0\t0\t0\toverlay\t#1\tD-arch-1\twhy\n")
	// within the line: pass
	fs := judgeDevcost(dcIn{items: []dcItem{item("f", "dev", dcM{Ins: 10, Gw: 2}), item("g", "playtest", dcM{Tsc: 1})}, list: list})
	if len(fs) != 0 {
		t.Errorf("within the list: %v", fs)
	}
	// more than the line allows, and an item with no line
	fs = judgeDevcost(dcIn{items: []dcItem{item("f", "dev", dcM{Ins: 30, Gw: 2, Loops: 1}), item("h", "dev", dcM{Tsc: 1}), item("g", "dev", dcM{Tsc: 1})}, list: list})
	if count(fs, "dev: f holds") != 1 || count(fs, "dev: h holds") != 1 || len(fs) != 2 {
		t.Errorf("over the line / unlisted: %v", fs)
	}
	for _, f := range fs {
		if !strings.Contains(f.Fix, "--det-ctr") {
			t.Errorf("the fix must say --det-ctr: %v", f)
		}
	}
	// a line whose function has no excess any more is stale
	fs = judgeDevcost(dcIn{items: nil, list: list})
	if count(fs, "STALE") != 2 {
		t.Errorf("stale lines: %v", fs)
	}
	// shrink-only against the merge base: a new line or a raised number needs a decision that is new
	base := dcRowsOf(t, "f\tdev\t10\t0\t2\t0\t0\t0\ttelem\t#1\tD-arch-1\twhy\n")
	head := dcRowsOf(t, "f\tdev\t10\t0\t2\t0\t0\t0\ttelem\t#1\tD-arch-1\twhy\ng\tdev\t0\t1\t0\t0\t0\t0\toverlay\t#1\tD-arch-1\treused id\n")
	fs = judgeDevcost(dcIn{items: []dcItem{item("f", "dev", dcM{Ins: 10, Gw: 2}), item("g", "dev", dcM{Tsc: 1})}, list: head, base: base, hasBs: true})
	if count(fs, "not new in this diff") != 1 {
		t.Errorf("a new line with an old decision ID: %v", fs)
	}
	head = dcRowsOf(t, "f\tdev\t10\t0\t2\t0\t0\t0\ttelem\t#1\tD-arch-1\twhy\ng\tdev\t0\t1\t0\t0\t0\t0\toverlay\t#2\tD-proc-300\tnew decision\n")
	fs = judgeDevcost(dcIn{items: []dcItem{item("f", "dev", dcM{Ins: 10, Gw: 2}), item("g", "dev", dcM{Tsc: 1})}, list: head, base: base, hasBs: true})
	if len(fs) != 0 {
		t.Errorf("a new line with a new decision ID must pass: %v", fs)
	}
	raised := dcRowsOf(t, "f\tdev\t10\t1\t2\t0\t0\t0\ttelem\t#1\tD-arch-1\twhy\n")
	fs = judgeDevcost(dcIn{items: []dcItem{item("f", "dev", dcM{Ins: 10, Tsc: 1, Gw: 2})}, list: raised, base: base, hasBs: true})
	if count(fs, "a raised number") != 1 {
		t.Errorf("a raised number with the old decision ID: %v", fs)
	}
	// a rename: the old line is gone, the new name carries the same numbers and the same decision ID
	renamed := dcRowsOf(t, "f2\tdev\t10\t0\t2\t0\t0\t0\ttelem\t#1\tD-arch-1\twhy\n")
	fs = judgeDevcost(dcIn{items: []dcItem{item("f2", "dev", dcM{Ins: 10, Gw: 2})}, list: renamed, base: base, hasBs: true})
	if len(fs) != 0 {
		t.Errorf("a rename with equal numbers and the same decision must pass: %v", fs)
	}
	bigger := dcRowsOf(t, "f2\tdev\t11\t0\t2\t0\t0\t0\ttelem\t#1\tD-arch-1\twhy\n")
	fs = judgeDevcost(dcIn{items: []dcItem{item("f2", "dev", dcM{Ins: 11, Gw: 2})}, list: bigger, base: base, hasBs: true})
	if count(fs, "not new in this diff") != 1 {
		t.Errorf("a rename that raises a number is a new line: %v", fs)
	}
	// a line never keeps headroom: it must be cut down to what is measured, and the finding carries the new line
	fs = judgeDevcost(dcIn{items: []dcItem{item("f", "dev", dcM{Ins: 4, Gw: 1})}, list: base})
	if len(fs) != 1 || !strings.Contains(fs[0].Fix, "f\tdev\t4\t0\t1\t0\t0\t0\ttelem\t#1\tD-arch-1\twhy") {
		t.Errorf("a line that allows more than is measured: %v", fs)
	}
	fs = judgeDevcost(dcIn{items: []dcItem{item("f", "dev", dcM{Ins: 8, Gw: 2})}, list: base}) // within the tolerance of 3
	if len(fs) != 0 {
		t.Errorf("headroom inside the tolerance: %v", fs)
	}
	lowered := dcRowsOf(t, "f\tdev\t5\t0\t1\t0\t0\t0\ttelem\t#1\tD-arch-1\twhy\n")
	fs = judgeDevcost(dcIn{items: []dcItem{item("f", "dev", dcM{Ins: 5, Gw: 1})}, list: lowered, base: base, hasBs: true})
	if len(fs) != 0 {
		t.Errorf("a lowered number is the shrink the list wants: %v", fs)
	}
}

func TestDevCostLocalStaticSuffix(t *testing.T) {
	t.Parallel()
	// gcc names a function-local static name.N; N differs per flavour, so the same static must get the same name
	_, data, alias := dcSymtab("00401000 l     O .bss\t00000004 counter.12\n00401004 g     O .bss\t00000004 plain\n")
	if len(data) != 2 || data[0].name != "counter" || alias["counter"] != "counter" || data[1].name != "plain" {
		t.Errorf("local static suffix not normalised: %+v %v", data, alias)
	}
}
