package main

import (
	"maps"
	"os"
	"reflect"
	"slices"
	"strings"
	"testing"
)

func TestPagecostTable(t *testing.T) {
	t.Parallel()
	objs := []fSym{{Name: "small", Size: 4095}, {Name: "exact", Size: 4096}, {Name: "two", Size: 4097}}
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

func TestPagecostLists(t *testing.T) {
	t.Parallel()
	rows, bad := parsePcList("# c\nbuf:x\t2\t#808\tbecause\nbad line\nbuf:y\t2\t808\twhy\nbuf:z\t2\t#1\t \n")
	diag, dbad := parsePcDiag("# c\nprefix\tdv_\tdev\nexact\tH720Stats\tk\nweird\n")
	if len(rows) != 1 || len(bad) != 3 || len(diag) != 2 || len(dbad) != 1 {
		t.Fatalf("rows %v bad %d, diag %v bad %v", rows, len(bad), diag, dbad)
	}
	if hits := pcDiagHits([]string{"dv_img", "occ_x", "H720Stats", "H720StatsX", "xdv_"}, diag); strings.Join(hits, " ") != "H720Stats dv_img" {
		t.Errorf("hits %v", hits)
	}
}

func TestJudgePagecost(t *testing.T) {
	t.Parallel()
	base := []pcItem{{Name: "buf:a", Bytes: 8192, Pages: 2}, {Name: "cave:asm", Bytes: 4096, Pages: 1}}
	list := []pcRow{{"buf:a", 2, "#1", "x", 1}, {"cave:asm", 1, "#1", "y", 2}}
	added := append(slices.Clone(base), pcItem{Name: "buf:new", Bytes: 4096, Pages: 1})
	for _, c := range []struct {
		what string
		head []pcItem
		list []pcRow
		want string
	}{
		{"main passes with itself", base, list, ""},
		{"a buffer added without a line", added, list, "buf:new;no line"},
		{"with a line and a new ticket", added, append(slices.Clone(list), pcRow{"buf:new", 1, "#9", "z", 3}), ""},
		{"growth above the line", []pcItem{{Name: "buf:a", Bytes: 12288, Pages: 3}, base[1]}, list, "its line allows 2"},
		{"shrinking without lowering the line", []pcItem{{Name: "buf:a", Bytes: 4096, Pages: 1}, base[1]}, list, "headroom"},
		{"a line whose item is gone", base[:1], list, "STALE: cave:asm"},
	} {
		wantFindings(t, c.what, judgePagecost(pcIn{head: c.head, base: base, hasBase: true, list: c.list}), c.want)
	}
}

func pcTestAlloc() *allocList {
	return &allocList{
		names:    map[string]allocRow{"se_kalloc": {"wrapper", "seam"}, "MmAllocateContiguous": {"kernel", "Mm"}, "fb_pool_alloc": {"wrapper", "fb"}},
		slotVals: map[uint64]allocRow{0x1d6728: {"kernel", "Ex slot"}},
		addrVals: map[uint64]allocRow{0x1565a: {"wrapper", "XPhysicalAlloc"}},
		ordVals:  map[uint64]allocRow{166: {"kernel", "MmEx"}},
		ordcalls: map[string]bool{"kx_export": true},
	}
}

const pcTestDis = `
00400000 <fn_slot>:
  400000:	push   %ebp
  400001:	push   $0x4
  400003:	push   $0x8000
  400008:	call   *0x1d6728
  40000e:	ret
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
00400060 <fn_tail>:
  400060:	movl   $0x10000,(%esp)
  400067:	jmp    400100 <se_kalloc>
00400070 <fn_tail_slot>:
  400070:	jmp    *0x1d6728
00400080 <fn_addr>:
  400080:	call   1565a
  400085:	jmp    400080 <fn_addr>
  40008a:	jmp    400090 <fn_addr+0x10>
00400090 <fn_ind>:
  400090:	call   *%eax
  400092:	jmp    *0x400000(,%eax,4)
  400099:	call   *0x2e2d18
`

const pcTestSimd = "3b5000\t90\t<1> start:\n3b5001\t68 00 00 10 00\t<1> push 0x100000\n3b5006\te8\t<1> call fb_pool_alloc\n" +
	"3b5010\t90\t<1> mov [ptr_MmAllocateContiguous], eax\n3b5020\t6a 08\t<1> push 8\n3b5022\tff\t<1> jmp OCC_se_kalloc\n3b5030\tff\t<1> call [ptr_MmAllocateContiguous]\n" +
	"3b5040\tff\t<1> call [0x1D6728]\n3b5050\tff\t<1> call eax\n3b5052\tff\t<1> jmp [table+eax*4]\n3b5060\tff\t<1> call 0x1565A\n"

const pcTestMap = "\nValue     Name\n  00000000  003B5000  start\n  00000010  003B5010  stor\n  00000020  003B5020  tail\n  00000030  003B5030  caller\n  00000040  003B5040  slot\n  00000050  003B5050  ind\n  00000060  003B5060  addr\n"

// The allocation sites of the C module and of the asm, read from the same facts: which functions, the size of each call,
// why, and the indirect calls and jumps.
func TestPagecostSites(t *testing.T) {
	t.Parallel()
	c, cind := pcSitesC(tFacts(nil, pcTestDis, "", "").Ins, pcTestAlloc())
	a, aind := pcSitesAsm(tFacts(nil, "", pcTestSimd, pcTestMap), 0x3b5000, 0x3b5100, pcTestAlloc())
	size := func(s *pcSite) int64 {
		if s == nil || len(s.Sizes) != 1 || !s.Sizes[0].Known {
			return -1
		}
		return s.Sizes[0].Imm
	}
	for _, x := range []struct {
		what      string
		got, want any
	}{
		{"C sites", strings.Join(slices.Sorted(maps.Keys(c)), " "), "clone fn_addr fn_ord fn_slot fn_tail fn_tail_slot fn_wrap"},
		{"fn_slot: the last push before the call", size(c["fn_slot"]), int64(0x8000)},
		{"a tail call (jmp) is a site and its size is read", size(c["fn_tail"]), int64(0x10000)},
		{"jmp through a slot", c["fn_tail_slot"] != nil && strings.Contains(c["fn_tail_slot"].Why, "slot"), true},
		{"a stock function by address", c["fn_addr"] != nil && strings.Contains(c["fn_addr"].Why, "XPhysicalAlloc"), true},
		{"C indirect", cind, map[string]int{"fn_ind": 3}},
		{"asm sites", strings.Join(slices.Sorted(maps.Keys(a)), " "), "asm:addr asm:caller asm:slot asm:start asm:tail"},
		{"push imm32 size", size(a["asm:start"]), int64(0x100000)},
		{"a jmp is a site, push imm8 size", size(a["asm:tail"]), int64(8)},
		{"asm indirect", aind, map[string]int{"asm:ind": 2}},
	} {
		if !reflect.DeepEqual(x.got, x.want) {
			t.Errorf("%s: got %v, want %v", x.what, x.got, x.want)
		}
	}
}

func pcTestCtx() *pcCtx {
	return &pcCtx{
		objs:  []fSym{{Name: "tab", Size: 77}},
		equ:   map[string]int64{"OCC_SIZE": 0x5C680},
		sites: map[string]*pcSite{"fn_a": {Sizes: []pcCallSize{{0x2000, true}, {0, false}}}, "fn_b": {Sizes: []pcCallSize{{0x1000, true}}}},
		file: func(p string) (string, bool) {
			switch p {
			case "src/x.c":
				return "#define A 0x10u\n#ifdef TELEM\n#define SE (12u << 20)\n#else\n#define SE (6u << 20)\n#endif\n#define B (A * 2 + 1)\n", true
			case "src/gpu_arena.c":
				return "#define AR_R6_BYTES 87040u\nu8 ar_qbpp[3] = { 4u, 4u, 4u };\n", true
			case "src/asm/30_res_modes.asm":
				return "res_modes:\n    dd  640,  480, 0x41, 0, 0,  640,  480, 0, 0x80000, 0\n    dd 1920, 1080, 0x31, 1, 4, 1920, 1080, 0, 0x40000, 0\n", true
			}
			return "", false
		},
	}
}

func TestPagecostBuffers(t *testing.T) {
	t.Parallel()
	rows, bad := parsePcBuffers("# c\nb1\tfn_a,asm:x\timm:fn_b*2\trelease\t#1\twhy\nb2\tfn_b\tsym:tab\tdev\t#1\twhy\nb3\tfn_c\t0\trelease,dev\t#1\tfree\nb4\tfn_d\t1\tbogus\t#1\tw\nb5\tfn_a\timm:fn_a\trelease,floor\t#1\tx\n")
	if len(rows) != 4 || len(bad) != 1 {
		t.Fatalf("rows %d bad %d", len(rows), len(bad))
	}
	items, bad := pcBufItems(rows, pcTestCtx())
	if len(bad) != 0 || len(items) != 2 || items[0].Name != "rt:b1" || items[0].Bytes != 0x2000 || items[0].Pages != 2 || items[0].Floor {
		t.Errorf("items %v bad %v", items, bad)
	}
	if items[1].Name != "rt:b5" || !items[1].Floor || items[1].Bytes != 0x2000 {
		t.Errorf("a call without a size immediate makes a floor: %v", items[1])
	}
	c := pcTestCtx()
	for expr, want := range map[string]int64{"sym:tab*2": 154, "equ:SIZE": 0x5c680, "def:src/x.c:A": 16, "def:src/x.c:SE": 6 << 20, "def:src/x.c:B*2+1": 67, "imm:fn_b+4096": 8192, "arena:": 2166784,
		"nope": -1, "imm:fn_zzz": -1, "def:src/x.c:NOPE": -1, "sym:nope": -1} {
		if sz, err := c.size(expr); (err != nil) != (want < 0) || err == nil && sz.Bytes != want {
			t.Errorf("%s = %d %v, want %d (-1: refused)", expr, sz.Bytes, err, want)
		}
	}
	// the size follows the source: a changed constant changes the row
	c.file = func(p string) (string, bool) { return "#define A 0x20u\n", p == "src/x.c" }
	if sz, _ := c.size("def:src/x.c:A"); sz.Bytes != 32 {
		t.Errorf("a changed #define must change the size: %d", sz.Bytes)
	}
	rows[1].Release = false
	for _, x := range []struct {
		what  string
		sites map[string]*pcSite
		rows  []pcBuf
		want  string
	}{
		{"every site named", map[string]*pcSite{"fn_a": {Why: "slot"}, "asm:x": {Why: "call"}}, rows[:1], ""},
		{"a new allocation site without a row", map[string]*pcSite{"fn_a": {Why: "slot"}, "asm:x": {Why: "call"}, "fn_new": {Why: "slot"}}, rows[:1], "fn_new"},
		{"a row naming a gone site is stale", map[string]*pcSite{"fn_a": {Why: "slot"}}, rows[:1], "STALE"},
		{"a dev-only row covers no release site", map[string]*pcSite{"fn_b": {Why: "slot"}}, rows[1:2], "fn_b"},
	} {
		wantFindings(t, x.what, judgePcSites(x.sites, x.rows), x.want)
	}
}

func TestPagecostIndirect(t *testing.T) {
	t.Parallel()
	base, rows := map[string]int{"f": 1, "g": 2}, []pcIndRow{{"h", 3, "#9", "new", 1}}
	for _, c := range []struct {
		what       string
		head       map[string]int
		rows, brow []pcIndRow
		want       string
	}{
		{"no growth", map[string]int{"f": 1, "g": 1}, nil, nil, ""},
		{"growth without a line", map[string]int{"f": 2, "g": 2}, nil, nil, "f holds 2"},
		{"growth with a line", map[string]int{"h": 3}, rows, nil, ""},
		{"the same ticket as the merge base", map[string]int{"h": 3}, rows, []pcIndRow{{"h", 1, "#9", "old", 1}}, "ticket #9 of the merge base"},
	} {
		wantFindings(t, c.what, pcIndirectJudge(c.head, base, true, c.rows, c.brow), c.want)
	}
}

func TestPagecostDiagDerived(t *testing.T) {
	t.Parallel()
	files := map[string]string{
		"src/dev/a.c":   "u32 dv_only;\nstatic u32 hidden;\nvoid dv_fn(void) { }\nvoid shared_fn(void) { }\n",
		"src/occ.c":     "void shared_fn(void) { }\nvoid rel_fn(void) { }\n",
		"src/asm/x.asm": "rel_label:\n    ret\n",
	}
	d := pcDiagDerived(files)
	if d["dv_only"] == "" || d["dv_fn"] == "" || d["shared_fn"] != "" || d["rel_fn"] != "" || d["hidden"] != "" {
		t.Errorf("derived %v", d)
	}
}

func TestAllocDevAddrKind(t *testing.T) {
	t.Parallel()
	base := "# kind\ttoken\tclass\twhat\nregion-setup\tsrc/dev/dv_mem.c:dv_kmem\t-\tr\nname\tse_kalloc\twrapper\tw\n"
	l, err := parseAllocators(base + "addr\t0x0001565A\twrapper\tstock XPhysicalAlloc\n")
	if err != nil || l.addrVals[0x1565a].What != "stock XPhysicalAlloc" || len(l.slotVals) != 0 {
		t.Fatalf("addr row: %v %v", l, err)
	}
	if _, err := parseAllocators(base + "addr\t0x1565A\tkernel\tx\n"); err == nil {
		t.Errorf("an addr row of class kernel must be refused")
	}
	if _, err := parseAllocators(base + "addr\tzz\twrapper\tx\n"); err == nil {
		t.Errorf("an addr row with no number must be refused")
	}
	// the real files: the allocator list and the stock-function rows parse together
	for _, p := range []string{"data/allocators.tsv", "data/pagecost_addr.tsv"} {
		if _, err := os.Stat(p); err != nil {
			t.Fatalf("%s: %v", p, err)
		}
	}
	a, _ := os.ReadFile("data/allocators.tsv")
	b, _ := os.ReadFile("data/pagecost_addr.tsv")
	if l, err := parseAllocators(string(a) + "\n" + string(b)); err != nil || len(l.addrVals) != 5 {
		t.Errorf("real files: %v %v", len(l.addrVals), err)
	}
}
