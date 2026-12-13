package main

import (
	"strings"
	"testing"
)

func pcMsgs(fs []Finding) string {
	var b strings.Builder
	for _, f := range fs {
		b.WriteString(f.Msg + "\n")
	}
	return b.String()
}

func TestPcTable(t *testing.T) {
	objs := []dcSym{{0x1000, 4095, "small"}, {0x2000, 4096, "exact"}, {0x3000, 4097, "two"}}
	got := pcTable(0x20000, 0x10000, objs, 0, nil)
	want := map[string]int{"buf:exact": 1, "buf:two": 2, "cave:asm": 16, "cave:c-module": pcPages(0x10000 - 4096 - 4097)}
	if len(got) != len(want) {
		t.Fatalf("items %v", got)
	}
	for _, it := range got {
		if want[it.Name] != it.Pages {
			t.Errorf("%s: %d page(s), want %d", it.Name, it.Pages, want[it.Name])
		}
	}
	if k := pcTable(0x20000, 0x10000, nil, 52, nil); len(k) != 3 || k[2].Name != "kernel" || k[2].Pages != 52 {
		t.Errorf("kernel item: %v", k)
	}
}

func TestPcList(t *testing.T) {
	rows, bad := parsePcList("# c\nbuf:x\t2\t#808\tbecause\nbad line\nbuf:y\t2\t808\twhy\nbuf:z\t2\t#1\t \n")
	if len(rows) != 1 || len(bad) != 3 {
		t.Errorf("rows %v bad %d", rows, len(bad))
	}
}

func pcBase() ([]pcItem, []pcRow) {
	items := []pcItem{{"buf:a", 8192, 2}, {"cave:asm", 4096, 1}}
	return items, []pcRow{{"buf:a", 2, "#1", "x", 1}, {"cave:asm", 1, "#1", "y", 2}}
}

func TestJudgePagecost(t *testing.T) {
	base, list := pcBase()
	// main passes with itself
	if fs := judgePagecost(pcIn{head: base, base: base, hasBase: true, list: list, baseList: list, hasBaseLst: true}); len(fs) != 0 {
		t.Fatalf("main: %s", pcMsgs(fs))
	}
	// a buffer added without a line fails
	head := append(append([]pcItem(nil), base...), pcItem{"buf:new", 4096, 1})
	fs := judgePagecost(pcIn{head: head, base: base, hasBase: true, list: list, baseList: list, hasBaseLst: true})
	if len(fs) != 1 || !strings.Contains(fs[0].Msg, "buf:new") || !strings.Contains(fs[0].Msg, "no line") {
		t.Errorf("new buffer: %s", pcMsgs(fs))
	}
	// with a line and a new ticket it passes
	l2 := append(append([]pcRow(nil), list...), pcRow{"buf:new", 1, "#9", "z", 3})
	if fs := judgePagecost(pcIn{head: head, base: base, hasBase: true, list: l2, baseList: list, hasBaseLst: true}); len(fs) != 0 {
		t.Errorf("with a line: %s", pcMsgs(fs))
	}
	// growth above the line fails; growth with the line raised but the same ticket fails
	g := []pcItem{{"buf:a", 12288, 3}, base[1]}
	if fs := judgePagecost(pcIn{head: g, base: base, hasBase: true, list: list, baseList: list, hasBaseLst: true}); len(fs) != 1 || !strings.Contains(fs[0].Msg, "its line allows 2") {
		t.Errorf("above the line: %s", pcMsgs(fs))
	}
	l3 := []pcRow{{"buf:a", 3, "#1", "x", 1}, list[1]}
	if fs := judgePagecost(pcIn{head: g, base: base, hasBase: true, list: l3, baseList: list, hasBaseLst: true}); len(fs) != 1 || !strings.Contains(fs[0].Msg, "still carries ticket #1") {
		t.Errorf("same ticket: %s", pcMsgs(fs))
	}
	// shrinking without lowering the line: headroom
	s := []pcItem{{"buf:a", 4096, 1}, base[1]}
	if fs := judgePagecost(pcIn{head: s, base: base, hasBase: true, list: list, baseList: list, hasBaseLst: true}); len(fs) != 1 || !strings.Contains(fs[0].Msg, "headroom") {
		t.Errorf("headroom: %s", pcMsgs(fs))
	}
	// a line whose item is gone is stale
	if fs := judgePagecost(pcIn{head: base[:1], base: base, hasBase: true, list: list, baseList: list, hasBaseLst: true}); len(fs) != 1 || !strings.Contains(fs[0].Msg, "STALE: cave:asm") {
		t.Errorf("stale: %s", pcMsgs(fs))
	}
}

func TestPcDiag(t *testing.T) {
	list, bad := parsePcDiag("# c\nprefix\tdv_\tdev\nexact\tH720Stats\tk\nweird\n")
	if len(list) != 2 || len(bad) != 1 {
		t.Fatalf("list %v bad %v", list, bad)
	}
	hits := pcDiagHits([]string{"dv_img", "occ_x", "H720Stats", "H720StatsX", "xdv_"}, list)
	if strings.Join(hits, " ") != "H720Stats dv_img" {
		t.Errorf("hits %v", hits)
	}
	names := pcNames([]byte("003c5300 t pf_pre\n"), []byte("Value     Name\n003FEDB0  OCC_aa_i2p\n003C5300  dbg_x\n"))
	if strings.Join(names, " ") != "aa_i2p dbg_x pf_pre" {
		t.Errorf("names %v", names)
	}
}

func pcTestAlloc() *allocList {
	return &allocList{
		names:    map[string]allocRow{"se_kalloc": {"wrapper", "seam"}, "ptr_x": {"kernel", "k"}, "MmAllocateContiguous": {"kernel", "Mm"}},
		slotVals: map[uint64]allocRow{0x1d6728: {"kernel", "Ex slot"}},
		ordVals:  map[uint64]allocRow{166: {"kernel", "MmEx"}},
		ordcalls: map[string]bool{"kx_export": true},
	}
}

const pcTestDis = `
00400000 <fn_slot>:
  400000:	push   %ebp
  400001:	call   *0x1d6728
  400007:	ret
00400010 <fn_wrap>:
  400010:	call   400100 <se_kalloc>
  400015:	ret
00400020 <fn_ord>:
  400020:	push   $0xa6
  400022:	call   400200 <kx_export>
  400027:	ret
00400030 <fn_none>:
  400030:	push   $0x5
  400032:	call   400200 <kx_export>
  400037:	ret
00400040 <se_kalloc>:
  400040:	call   *0x1d6728
00400050 <clone.constprop.0.isra.0>:
  400050:	call   400100 <se_kalloc>
`

func TestPcSites(t *testing.T) {
	got := pcSitesC(pcTestDis, pcTestAlloc())
	var names []string
	for n := range got {
		names = append(names, n)
	}
	sortStrings(names)
	if strings.Join(names, " ") != "clone fn_ord fn_slot fn_wrap" {
		t.Errorf("sites %v", got)
	}
	simd := "3b5000\t90\t<1> start:\n3b5001\te8\t<1> call fb_pool_alloc\n3b5010\t90\t<1> mov [ptr_MmAllocateContiguous], eax\n3b5020\te8\t<1> call [ptr_MmAllocateContiguous]\n"
	m := "\nValue     Name\n  00000000  003B5000  start\n  00000010  003B5010  stor\n  00000020  003B5020  caller\n"
	al := pcTestAlloc()
	al.names["fb_pool_alloc"] = allocRow{"wrapper", "fb"}
	as := pcSitesAsm(simd, m, 0x3b5000, 0x3b5100, al)
	if len(as) != 2 || as["asm:start"] == "" || as["asm:caller"] == "" {
		t.Errorf("asm sites %v", as)
	}
}

func sortStrings(s []string) {
	for i := range s {
		for j := i + 1; j < len(s); j++ {
			if s[j] < s[i] {
				s[i], s[j] = s[j], s[i]
			}
		}
	}
}

func TestPcBuffers(t *testing.T) {
	rows, bad := parsePcBuffers("# c\nb1\tfn_a,asm:x\t0x2000*2\trelease\t#1\twhy\nb2\tfn_b\tsym:tab\tdev\t#1\twhy\nb3\tfn_c\t0\trelease,dev\t#1\tfree\nb4\tfn_d\t1\tbogus\t#1\tw\n")
	if len(rows) != 3 || len(bad) != 1 {
		t.Fatalf("rows %d bad %d", len(rows), len(bad))
	}
	objs := []dcSym{{0, 77, "tab"}}
	items, bad := pcBufItems(rows, objs, "")
	if len(bad) != 0 || len(items) != 1 || items[0].Name != "rt:b1" || items[0].Bytes != 0x4000 || items[0].Pages != 4 {
		t.Errorf("items %v bad %v", items, bad)
	}
	if n, err := pcSize("sym:tab*2", objs, ""); err != nil || n != 154 {
		t.Errorf("sym size %d %v", n, err)
	}
	if n, err := pcSize("equ:SIZE", nil, "Value Name\n0005C680  OCC_SIZE\n"); err != nil || n != 0x5c680 {
		t.Errorf("equ size %d %v", n, err)
	}
	if _, err := pcSize("nope", nil, ""); err == nil {
		t.Errorf("a bad size must be refused")
	}
	// every site named; a new allocation site without a row fails; a row naming a gone site is stale; a dev-only row covers nothing
	rows[1].Release = false
	sites := map[string]string{"fn_a": "slot", "asm:x": "call"}
	if fs := judgePcSites(sites, rows[:1]); len(fs) != 0 {
		t.Errorf("covered: %s", pcMsgs(fs))
	}
	sites["fn_new"] = "slot"
	if fs := judgePcSites(sites, rows[:1]); len(fs) != 1 || !strings.Contains(fs[0].Msg, "fn_new") {
		t.Errorf("new site: %s", pcMsgs(fs))
	}
	delete(sites, "asm:x")
	delete(sites, "fn_new")
	if fs := judgePcSites(sites, rows[:1]); len(fs) != 1 || !strings.Contains(fs[0].Msg, "STALE") {
		t.Errorf("stale: %s", pcMsgs(fs))
	}
	if fs := judgePcSites(map[string]string{"fn_b": "slot"}, rows[1:2]); len(fs) != 1 {
		t.Errorf("a dev-only row must not cover a release site: %s", pcMsgs(fs))
	}
}
