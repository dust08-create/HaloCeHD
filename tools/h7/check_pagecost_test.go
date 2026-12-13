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
