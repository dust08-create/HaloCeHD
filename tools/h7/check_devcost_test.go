package main

import (
	"fmt"
	"maps"
	"slices"
	"strconv"
	"strings"
	"testing"
)

var dcTestSyms = []fSym{{"hotf", 0x400000, 0x40, 2, 0, ".all", 0}, {"clk", 0x400040, 0x30, 2, 1, ".all", 0}, {"helper.constprop.0", 0x400070, 0x30, 2, 1, ".all", 0},
	{"alias_label", 0x400070, 0, 0, 0, ".all", 0}, {"ctr", 0x500000, 0x40, 1, 1, ".all", 0}, {"tab", 0x500040, 0x100, 1, 1, ".all", 0}}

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
	fns, syms := dcScanC(tFacts(dcTestSyms, dcTestDis, "", ""))
	fatalIf(t, fns["c:hotf"] == nil, "hotf not scanned: %v", fns)
	hot := *fns["c:hotf"]
	clock := (&dcFlavour{Fns: fns}).clocks()
	same(t, "instructions (nops left out), time-stamp reads, loops, indirect calls", []int{hot.Ins, hot.Tsc, hot.Loops, hot.Ind}, []int{15, 1, 1, 1},
		// to ctr movl and addl (at +4), to tab movntps, movaps, movq; cmpl and the loads are reads
		"stores", hot.Wr, map[string]int{"ctr": 2, "tab": 3},
		"reads: cmpl, mov and the slot of the indirect call", hot.Rd, map[string]int{"ctr": 3},
		"calls", hot.Calls, map[string]int{"c:clk": 1},
		"data symbols", syms, map[string]string{"ctr": "ctr", "tab": "tab"},
		"a clone folds into its function", slices.Sorted(maps.Keys(fns)), []string{"c:clk", "c:helper", "c:hotf"},
		"clock functions", clock, map[string]bool{"c:clk": true},
		"its own rdtsc plus the call of the bare clock", fns["c:hotf"].Tsc, 2)
}

func TestDevCostScanAsm(t *testing.T) {
	t.Parallel()
	mp := "          3B5000            3B5000  kernel_init\n          3B5010            3B5010  frame_hook\n          3B5010            3B5010  frame_hook.loop\n          3B5030            3B5030  dev_tick\n00000010  OCC_cnt\n"
	simd := "3b5000\t60\t<2>     pushad\n3b5001\tE8\t<2>     call    frame_hook\n3b5010\t0F31\t<1>     rdtsc\n3b5012\t8305\t<1>     add     dword [OCC_cnt], 1\n3b5019\t8B\t<1>     mov     eax, [OCC_cnt]\n3b5020\tE8\t<1>     call    OCC_work\n3b5025\tE8\t<1>     call    dev_tick\n3b5030\tC3\t<1>     ret\n"
	fns, labels, boot := dcScanAsm(tFacts(nil, "", simd, mp), 0x3B5000, 0x3B5100)
	one := map[string]int{"cnt": 1}
	same(t, "boot", boot, "a:kernel_init",
		"a hook", fns["a:frame_hook"], &dcFn{ID: "a:frame_hook", Ins: 5, Tsc: 1, Wr: one, Rd: one, Calls: map[string]int{"c:work": 1, "a:dev_tick": 1}, Refs: map[string]int{}},
		"the boot code's calls", fns["a:kernel_init"].Calls, map[string]int{"a:frame_hook": 1},
		"a label", labels["dev_tick"], true)
}

// dcFns are functions of one line each: the ID, its instructions, what it calls and (&) takes the address of.
func dcFns(lines ...string) map[string]*dcFn {
	out := map[string]*dcFn{}
	for _, l := range lines {
		w := strings.Fields(l)
		f := newDcFn(w[0])
		f.Ins, _ = strconv.Atoi(w[1])
		for _, n := range w[2:] {
			if x, ref := strings.CutPrefix(n, "&"); ref {
				f.Refs[x]++
			} else {
				f.Calls[n]++
			}
		}
		out[f.ID] = f
	}
	return out
}

func dcGraph() *dcFlavour {
	return &dcFlavour{Name: "dev", Boot: "a:boot", Hooks: setOf("OCC_hooked"), Syms: setOf("shared"),
		Fns: dcFns("a:boot 10 a:init2 c:bootonly &a:hook_lbl", "a:init2 10", "a:hook_lbl 10 &c:work", "c:work 10 c:leaf", "c:leaf 10", "c:bootonly 10", "c:hooked 10", "c:cold 10")}
}

func TestDevCostHot(t *testing.T) {
	t.Parallel()
	hot, boot := dcGraph().hot()
	same(t, "hot: a hook, what it reaches, a hook table entry; not boot code and what only boot reaches", hot, setOf("a:hook_lbl", "c:work", "c:leaf", "c:hooked"),
		"boot closure", boot, setOf("a:boot", "a:init2"))
}

func TestDevCostMeasureAndEntries(t *testing.T) {
	t.Parallel()
	// dev's work holds a counter, a timer and a loop that release's does not; a dev-only helper hangs below leaf
	dev := dcGraph()
	maps.Copy(dev.Fns, dcFns("c:work 22 c:leaf", "c:devonly 7", "c:leaf 10 c:devonly"))
	w := dev.Fns["c:work"]
	w.Tsc, w.Loops, w.Wr["ctr"], w.Rd["tunable"] = 1, 1, 1, 2
	dev.Fns["c:devonly"].Wr["ctr"] = 2
	items, _ := dcItems(dev, dcGraph())
	same(t, "work's excess and the dev-only entry; leaf only calls it: that call is the entry's, not leaf's excess", items,
		[]dcItem{{"devonly", "dev", dcM{mIns: 7, mGw: 2, mGwd: 2}, 1}, {"work", "dev", dcM{12, 1, 1, 1, 2, 1}, 0}})
}

func TestDevCostInliningIsNotExcess(t *testing.T) {
	t.Parallel()
	// dev inlined `small` into f (f's call list lost it, its body grew by small's size); release did not
	rel := &dcFlavour{Fns: dcFns("c:f 100 c:small", "c:small 40")}
	for body, want := range map[string]dcM{"c:f 140": {}, "c:f 140 c:small": {mIns: 40}} { // no call removed: a real addition
		dev := &dcFlavour{Fns: dcFns(body, "c:small 40")}
		same(t, body, dcMeasure(dev, rel, dev.Fns["c:f"], rel.Fns["c:f"], false), want)
	}
}

func dcRowsOf(t *testing.T, text string) []dcRow {
	t.Helper()
	rows, bad := parseDcList(text)
	fatalIf(t, len(bad) != 0, "list does not parse: %v", bad)
	return rows
}

func TestDevCostList(t *testing.T) {
	t.Parallel()
	_, bad := parseDcList("a\tdev\t1\t0\t0\t0\t0\t0\ttelem\t#1\tnot-an-id\twhy\na\tdev\t1\n")
	wantFindings(t, "a line without a decision ID, a short line", bad, "decision ID|column(s), want 12")
	same(t, "row", dcRowsOf(t, "# c\na\tboth\t1\t2\t3\t4\t5\t6\toverlay\t#7\tD-arch-9\tbecause\n"),
		[]dcRow{{"a", "both", dcM{1, 2, 3, 4, 5, 6}, []string{"overlay", "#7", "D-arch-9", "because"}, 2}})
}

func TestDevCostJudge(t *testing.T) {
	t.Parallel()
	row := func(fn string, ins, tsc, gw int) string {
		return fmt.Sprintf("%s\tdev\t%d\t%d\t%d\t0\t0\t0\ttelem\t#1\tD-arch-1\twhy\n", fn, ins, tsc, gw)
	}
	f, g := row("f", 10, 0, 2), "g\tboth\t0\t1\t0\t0\t0\t0\toverlay\t#1\tD-arch-1\twhy\n"
	f10, g1 := dcItem{"f", "dev", dcM{10, 0, 2}, 0}, dcItem{"g", "dev", dcM{0, 1}, 0}
	for _, c := range []struct {
		what             string
		items            []dcItem
		list, base, want string // base "": no merge base; want: a finding per |, each holding its ; parts (Msg or Fix)
	}{
		{"within the line", []dcItem{f10, {"g", "playtest", dcM{0, 1}, 0}}, f + g, "", ""},
		{"more than the line allows, an item with no line", []dcItem{{"f", "dev", dcM{mIns: 30, mGw: 2, mLoops: 1}, 0}, {"h", "dev", dcM{0, 1}, 0}, g1}, f + g, "", "dev: f holds;--det-ctr|dev: h holds;--det-ctr"},
		{"a line with no excess any more is stale", nil, f + g, "", "STALE|STALE"},
		{"a new line with an old decision ID", []dcItem{f10, g1}, f + "g\tdev\t0\t1\t0\t0\t0\t0\toverlay\t#1\tD-arch-1\treused id\n", f, "not new in this diff"},
		{"a new line with a new decision ID", []dcItem{f10, g1}, f + "g\tdev\t0\t1\t0\t0\t0\t0\toverlay\t#2\tD-proc-300\tnew decision\n", f, ""},
		{"a raised number with the old decision ID", []dcItem{{"f", "dev", dcM{10, 1, 2}, 0}}, row("f", 10, 1, 2), f, "a raised number"},
		{"a rename with equal numbers and the same decision", []dcItem{{"f2", "dev", dcM{10, 0, 2}, 0}}, row("f2", 10, 0, 2), f, ""},
		{"a rename that raises a number is a new line", []dcItem{{"f2", "dev", dcM{11, 0, 2}, 0}}, row("f2", 11, 0, 2), f, "not new in this diff"},
		{"a line never keeps headroom: the fix is the line cut down", []dcItem{{"f", "dev", dcM{4, 0, 1}, 0}}, f, "", "f\tdev\t4\t0\t1\t0\t0\t0\ttelem\t#1\tD-arch-1\twhy"},
		{"headroom inside the tolerance of 3", []dcItem{{"f", "dev", dcM{8, 0, 2}, 0}}, f, "", ""},
		{"a lowered number is the shrink the list wants", []dcItem{{"f", "dev", dcM{5, 0, 1}, 0}}, row("f", 5, 0, 1), f, ""},
	} {
		wantFindings(t, c.what, judgeDevcost(dcIn{items: c.items, list: dcRowsOf(t, c.list), hasBs: c.base != "", base: dcRowsOf(t, c.base)}), c.want)
	}
}
