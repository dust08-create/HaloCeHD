package main

import (
	"bytes"
	"debug/elf"
	"encoding/binary"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestBBMemoryScanner(t *testing.T) {
	files := map[string]string{
		"src/memory.c":    "void *p = ExAllocatePool(0, 64);\nstatic u8 buf[8192];\n",
		"src/good_feat.c": "mem_contract_t c = { .profile = MEM_PROFILE_STEPPED, .lifetime = MEM_LIFE_FRAME };\nvoid f(void) { mem_acquire(&c); mem_release(h); }\n",
		"src/bad_alloc.c": "void *p = MmAllocateContiguousMemory(128);\n",
		"src/bad_bss.c":   "static unsigned char arena[4096];\n",
		"src/bad_decl.c":  "mem_contract_t c = { .min_bytes = 64 };\n",
		"src/bad_pair.c":  "void f(void) { mem_acquire(&c); }\n",
		"src/bad_mix.c":   "void f(void) { mem_contract_t a = { .profile = MEM_PROFILE_FIXED, .lifetime = MEM_LIFE_PERM }; mem_contract_t b = { .profile = MEM_PROFILE_ARENA, .lifetime = MEM_LIFE_FRAME }; mem_acquire(&a); mem_acquire(&b); }\n",
	}
	sites, ctFiles, declFindings := bbMemCountSites(files)
	if sites["src/memory.c"] != 0 || sites["src/good_feat.c"] != 0 {
		t.Fatalf("unexpected sites in clean/exempt files: %v", sites)
	}
	if sites["src/bad_alloc.c"] != 1 || sites["src/bad_bss.c"] != 1 || sites["src/bad_pair.c"] != 1 || sites["src/bad_mix.c"] != 1 {
		t.Fatalf("expected 1 site each in bad_alloc/bad_bss/bad_pair/bad_mix, got %v", sites)
	}
	if len(declFindings) != 1 || declFindings[0].File != "src/bad_decl.c" {
		t.Fatalf("expected 1 missing profile/lifetime finding, got %v", declFindings)
	}
	if !ctFiles["src/good_feat.c"] || !ctFiles["src/bad_pair.c"] || ctFiles["src/memory.c"] {
		t.Fatalf("unexpected contractFiles: %v", ctFiles)
	}
	list, bad := parseBBMemList("src/bad_alloc.c\talloc\t1\nsrc/stale.c\tbss\t1\n")
	out := judgeBBMemory(sites, list, append(bad, declFindings...))
	if len(out) != 5 {
		t.Fatalf("expected 5 findings (bad_bss, bad_pair, bad_mix, bad_decl, stale), got %d: %v", len(out), out)
	}
	// Legacy wrapper, raw import slot, and direct pushbuffer size write must be caught in diff guard too.
	diff := "" +
		"+++ b/src/feat.c\n" +
		"@@ -1,0 +1,2 @@\n" +
		"+void *p = EXALLOC_OCC(64);\n" +
		"+*(volatile u32 *)0x1923A0u = 0x200000u;\n" +
		"+++ b/src/comment_only.c\n" +
		"@@ -1,0 +2,1 @@\n" +
		"+ * EXALLOC_OCC(64) mentioned in multiline block comment\n" +
		"+++ b/src/memory.c\n" +
		"+void *p = EXALLOC_OCC(64);\n" +
		"+++ b/src/dev/dbg.c\n" +
		"+void *p = EXALLOC_OCC(64);\n" +
		"+++ b/src/asm/foo.asm\n" +
		"+    call [0x1D66A0]\n" +
		"+    ; call [0x1D66A0]\n"
	df := bbMemDiffFindings(diff, sxStrMap{
		"src/comment_only.c": "/*\n * EXALLOC_OCC(64) mentioned in multiline block comment\n */\n",
	})
	if len(df) != 3 {
		t.Fatalf("expected 3 diff findings (2 in feat.c, 1 in foo.asm), got %d: %v", len(df), df)
	}
	// Contract registry: validates bounds, HW evidence, unregistered callers, and owner approval on changes.
	ctRaw := "" +
		"good_feat\tsrc/good_feat.c\tSTEPPED\t256\t512\t1024\tNONE\t0\thw_b30_peak=412KB;pf_cost=380us\tD-mem-1\n" +
		"good_disk\tsrc/good_disk.c\tCONTINUOUS\t64\t240\t384\tZ_LRU\t768\thw_b30_peak=142KB;206_wipes\tD-mem-2\n" +
		"bad_fixed\tsrc/a.c\tFIXED\t64\t128\t256\tNONE\t0\thw_peak=64KB\tD-mem-3\n" +
		"bad_elastic\tsrc/b.c\tSTEPPED\t128\t128\t128\tNONE\t0\thw_peak=128KB\tD-mem-4\n" +
		"bad_ev\tsrc/c.c\tFIXED\t64\t64\t64\tNONE\t0\tTBD\tD-mem-5\n" +
		"bad_disk_fixed\tsrc/d.c\tFIXED\t64\t64\t64\tZ_LRU\t128\thw_peak=64KB\tD-mem-6\n" +
		"bad_disk_zero\tsrc/e.c\tCONTINUOUS\t64\t128\t256\tZ_LRU\t0\thw_peak=128KB\tD-mem-7\n" +
		"bad_none_disk\tsrc/f.c\tSTEPPED\t64\t128\t256\tNONE\t128\thw_peak=128KB\tD-mem-8\n"
	headCt, ctBad := parseBBMemContracts(ctRaw)
	if len(headCt) != 2 || len(ctBad) != 6 {
		t.Fatalf("expected 2 valid contracts and 6 parse findings, got %d / %d: %v", len(headCt), len(ctBad), ctBad)
	}
	need := judgeBBMemContracts(sxSet{"src/good_feat.c": true, "src/good_disk.c": true, "src/unreg.c": true}, map[string]bbMemContract{}, headCt, "")
	if len(need) != 3 {
		t.Fatalf("expected 3 findings (unreg file + 2 missing owner approvals), got %d: %v", len(need), need)
	}
	approved := judgeBBMemContracts(sxSet{"src/good_feat.c": true, "src/good_disk.c": true}, map[string]bbMemContract{}, headCt, "mem-contract-ok good_feat\nmem-contract-ok good_disk\n")
	if len(approved) != 0 {
		t.Fatalf("expected 0 findings with owner mem-contract-ok approval, got %v", approved)
	}
}

type testELFSym struct {
	name string
	sz   uint32
	bind elf.SymBind
	typ  elf.SymType
	sh   uint16
}

func makeTestELF(entries []testELFSym) []byte {
	shstr := []byte("\x00.shstrtab\x00.strtab\x00.symtab\x00.bss\x00.data\x00.rodata\x00")
	strs, syms := []byte{0}, []elf.Sym32{{}}
	for _, e := range entries {
		syms = append(syms, elf.Sym32{Name: uint32(len(strs)), Size: e.sz, Info: elf.ST_INFO(e.bind, e.typ), Shndx: e.sh})
		strs = append(strs, append([]byte(e.name), 0)...)
	}
	var b bytes.Buffer
	o1, o2, o3 := uint32(52), uint32(52+len(shstr)), uint32(52+len(shstr)+len(strs))
	binary.Write(&b, binary.LittleEndian, elf.Header32{
		Ident: [16]byte{0x7f, 'E', 'L', 'F', 1, 1, 1}, Type: uint16(elf.ET_EXEC), Machine: uint16(elf.EM_386),
		Version: 1, Shoff: o3 + uint32(len(syms)*16), Ehsize: 52, Shentsize: 40, Shnum: 7, Shstrndx: 1,
	})
	b.Write(shstr)
	b.Write(strs)
	binary.Write(&b, binary.LittleEndian, syms)
	binary.Write(&b, binary.LittleEndian, []elf.Section32{
		{},
		{Name: 1, Type: uint32(elf.SHT_STRTAB), Off: o1, Size: uint32(len(shstr))},
		{Name: 11, Type: uint32(elf.SHT_STRTAB), Off: o2, Size: uint32(len(strs))},
		{Name: 19, Type: uint32(elf.SHT_SYMTAB), Off: o3, Size: uint32(len(syms) * 16), Link: 2, Entsize: 16},
		{Name: 27, Type: uint32(elf.SHT_NOBITS), Flags: uint32(elf.SHF_WRITE | elf.SHF_ALLOC), Size: 8192},
		{Name: 32, Type: uint32(elf.SHT_PROGBITS), Flags: uint32(elf.SHF_WRITE | elf.SHF_ALLOC), Off: o1},
		{Name: 38, Type: uint32(elf.SHT_PROGBITS), Flags: uint32(elf.SHF_ALLOC), Off: o1},
	})
	return b.Bytes()
}

func TestBBMemStaticGlobalAndMacroArrays(t *testing.T) {
	// Confirm bbMemGlobRe actually matches extern/const/typedef so filters are exercised.
	for _, decl := range []string{"extern char ex[8192];", "const char ro[8192];", "char const ro2[8192];", "typedef char td[8192];"} {
		if !bbMemGlobRe.MatchString(decl) {
			t.Fatalf("bbMemGlobRe must match %q to exercise filter", decl)
		}
	}
	files := sxStrMap{
		"src/a.h":       "#define DUP_SZ 16\n#define BAD_DIV (1024 / 2)\n",
		"src/b.h":       "#define DUP_SZ 4096\n#define GOOD_MUL (1u * 4096)\n#define GOOD_SH (1UL << 12u)\n",
		"src/gp.h":      "#define GP_MAX_SLOTS 1024\n#define BUF_SZ (4*1024)\n",
		"src/dev/dv.h":  "#define DUP_SZ 8\n#define GOOD_MUL 8\n",
		"src/asm/a.asm": "#define DUP_SZ 8\n",
		"src/memory.c":  "char pool[8192];\n",
		"src/dev/dv.c":  "char dv[8192];\n",
		"src/gp.c": strings.Join([]string{
			"struct gp_slot gp_slots[GP_MAX_SLOTS];",
			"static uint8_t buf[BUF_SZ];",
			"char suff[4096U];",
			"uint32_t suff_w[1024UL];",
			"static char st_dec[4096U];",
			"static char st_hex[0x1000u];",
			"char dup_b[DUP_SZ];",
			"char mul_b[GOOD_MUL];",
			"char sh_b[GOOD_SH];",
			"uint32_t char_tbl[2048];",
			"static uint32_t st_char_tbl[2048];",
			"my_const mc_tbl[2048];",
			"uint32_t ok_div[BAD_DIV];",
			"char ok[128];",
			"extern char ex[8192];",
			"const char ro[8192];",
			"char const ro2[8192];",
			"static const char sro[8192];",
			"typedef char td[8192];",
		}, "\n") + "\n",
	}
	for range 20 {
		sites, _, _, counted := bbMemCountSitesTracked(files)
		bbMemScanGlobals(files, sites, counted)
		if sites["src/gp.c"] != 12 || sites["src/memory.c"] != 0 || sites["src/dev/dv.c"] != 0 {
			t.Fatalf("expected src/gp.c=12, got %v", sites)
		}
		if counted["src/gp.c\x00st_dec"] != 1 || counted["src/gp.c\x00suff"] != 1 {
			t.Fatalf("unexpected counted map: %v", counted)
		}
	}
}

func TestBBMemELFBssDataCheck(t *testing.T) {
	dir := t.TempDir()
	if got, scanned := bbMemScanELF(dir, nil, nil, nil, nil); len(got) != 0 || scanned {
		t.Fatalf("expected graceful skip, got %v scanned=%v", got, scanned)
	}
	elfRaw := makeTestELF([]testELFSym{
		{"src/bad.c", 0, elf.STB_LOCAL, elf.STT_FILE, uint16(elf.SHN_ABS)},
		{"big_bss", 4096, elf.STB_LOCAL, elf.STT_OBJECT, 4},
		{"big_data", 8192, elf.STB_LOCAL, elf.STT_OBJECT, 5},
		{"big_ro", 8192, elf.STB_LOCAL, elf.STT_OBJECT, 6},
		{"small", 4095, elf.STB_LOCAL, elf.STT_OBJECT, 4},
		{"dv.c", 0, elf.STB_LOCAL, elf.STT_FILE, uint16(elf.SHN_ABS)},
		{"dv_buf", 8192, elf.STB_LOCAL, elf.STT_OBJECT, 4},
		{"pt.c", 0, elf.STB_LOCAL, elf.STT_FILE, uint16(elf.SHN_ABS)},
		{"pt_buf", 8192, elf.STB_LOCAL, elf.STT_OBJECT, 4},
		{"src/occ.c", 0, elf.STB_LOCAL, elf.STT_FILE, uint16(elf.SHN_ABS)},
		{"occ_sneaky", 4096, elf.STB_LOCAL, elf.STT_OBJECT, 4},
		{"c_buf.0", 4096, elf.STB_LOCAL, elf.STT_OBJECT, 4},
		{"src/elfonly.c", 0, elf.STB_LOCAL, elf.STT_FILE, uint16(elf.SHN_ABS)},
		{"eo1", 4096, elf.STB_LOCAL, elf.STT_OBJECT, 4},
		{"eo2", 4096, elf.STB_LOCAL, elf.STT_OBJECT, 4},
		{"src/memory.c", 0, elf.STB_LOCAL, elf.STT_FILE, uint16(elf.SHN_ABS)},
		{"pool", 65536, elf.STB_LOCAL, elf.STT_OBJECT, 4},
		{"big_comm", 4096, elf.STB_GLOBAL, elf.STT_OBJECT, uint16(elf.SHN_COMMON)},
		{"unmatched_asm_global", 4096, elf.STB_GLOBAL, elf.STT_OBJECT, 4},
	})
	files := sxStrMap{
		"src/dev/a.c":       "extern char big_comm[4096];\nstatic char big_comm[4096];\nvoid f(void) {\n\tbig_comm[0] = 1;\n}\n",
		"src/a_exc.c":       "extern char big_comm[4096];\nvoid g(void) {\n\tbig_comm[1] = 2;\n}\n",
		"src/bad.c":         "char big_comm[4096];\n",
		"src/dev/dv.c":      "static char dv_buf[8192];\n",
		"src/playtest/pt.c": "static char pt_buf[8192];\n",
		"src/counted.c":     "static char c_buf[4096];\n",
		"src/elfonly.c":     "/* 2 ELF-only symbols */\n",
		"src/occ.c":         "/* 3 alloc exceptions */\n",
		"src/memory.c":      "static char pool[65536];\n",
	}

	for _, sub := range []string{"dev", "playtest"} {
		_ = os.MkdirAll(filepath.Join(dir, "build", sub), 0o755)
		_ = os.WriteFile(filepath.Join(dir, "build", sub, "occ.elf"), elfRaw, 0o644)
	}
	if got, scanned := bbMemScanELF(dir, files, sxIntMap{}, sxIntMap{}, nil); len(got) != 0 || scanned {
		t.Fatalf("dev/playtest dirs must be skipped, got %v scanned=%v", got, scanned)
	}

	_ = os.WriteFile(filepath.Join(dir, "build", "release.elf"), elfRaw, 0o644)
	sites := sxIntMap{"src/occ.c": 3, "src/counted.c": 1, "src/a_exc.c": 1}
	list := sxIntMap{"src/occ.c": 3, "src/counted.c": 1, "src/a_exc.c": 1, "src/elfonly.c": 2}
	counted := sxIntMap{"src/counted.c\x00c_buf": 1}
	got, scanned := bbMemScanELF(dir, files, sites, list, counted)
	if !scanned || len(got) != 4 {
		t.Fatalf("want scanned=true and 4 findings, got scanned=%v len=%d: %v", scanned, len(got), got)
	}
	byFile := map[string]int{}
	for _, f := range got {
		byFile[f.File]++
	}
	if byFile["src/bad.c"] != 3 || byFile["build/release.elf"] != 1 {
		t.Fatalf("unexpected attribution: %v (%v)", byFile, got)
	}
	if sites["src/occ.c"] != 4 || sites["src/counted.c"] != 1 || sites["src/elfonly.c"] != 2 {
		t.Fatalf("unexpected sites counts: %v", sites)
	}
	judged := judgeBBMemory(sites, list, nil)
	if len(judged) != 1 || judged[0].File != "src/occ.c" || !sxContains(judged[0].Msg, "GREW") {
		t.Fatalf("want single GREW finding on src/occ.c, got %v", judged)
	}

	elf3 := makeTestELF([]testELFSym{
		{"src/elfonly.c", 0, elf.STB_LOCAL, elf.STT_FILE, uint16(elf.SHN_ABS)},
		{"eo1", 4096, elf.STB_LOCAL, elf.STT_OBJECT, 4},
		{"eo2", 4096, elf.STB_LOCAL, elf.STT_OBJECT, 4},
		{"eo3", 4096, elf.STB_LOCAL, elf.STT_OBJECT, 4},
	})
	s3 := sxIntMap{}
	if _, ok := bbMemScanStageOrDisk(elf3, true, dir, files, s3, sxIntMap{"src/elfonly.c": 2}, nil); !ok || s3["src/elfonly.c"] != 3 {
		t.Fatalf("want stage ELF to count 3 sites on src/elfonly.c, got ok=%v sites=%v", ok, s3)
	}
	if j := judgeBBMemory(s3, sxIntMap{"src/elfonly.c": 2}, nil); len(j) != 1 || !sxContains(j[0].Msg, "GREW") {
		t.Fatalf("want GREW on 3rd elfonly symbol, got %v", j)
	}
	if j := judgeBBMemory(sxIntMap{}, sxIntMap{"src/elfonly.c": 2}, nil); len(j) != 1 || !sxContains(j[0].Msg, "STALE") {
		t.Fatalf("want STALE when 0 elfonly symbols remain with ELF scanned, got %v", j)
	}

	if f, ok := bbMemScanStageOrDisk(nil, true, dir, files, sxIntMap{}, sxIntMap{}, nil); ok || len(f) != 0 {
		t.Fatalf("hasStage=true with nil ELF must not scan disk, got ok=%v f=%v", ok, f)
	}
	if f, ok := bbMemScanStageOrDisk(elfRaw, true, t.TempDir(), files, sxIntMap{}, list, sxIntMap{"src/counted.c\x00c_buf": 1}); !ok || len(f) != 4 {
		t.Fatalf("stage ELF scan failed: ok=%v f=%v", ok, f)
	} else {
		sawStageLabel := false
		for _, x := range f {
			if x.File == "release/occ.elf" {
				sawStageLabel = true
			}
		}
		if !sawStageLabel {
			t.Fatalf("expected unmatched global attributed to release/occ.elf, got %v", f)
		}
	}

	listText := "src/elfonly.c\tbss\t2\nsrc/occ.c\talloc\t3\n"
	noElfList, _ := parseBBMemList(listText)
	noElfSites := sxIntMap{}
	for p := range bbMemBssFiles(listText) {
		if noElfSites[p] == 0 && noElfList[p] > 0 {
			noElfSites[p] = noElfList[p]
		}
	}
	if j := judgeBBMemory(noElfSites, noElfList, nil); len(j) != 1 || !sxContains(j[0].Msg, "STALE src/occ.c") {
		t.Fatalf("want only alloc STALE without ELF, got %v", j)
	}
}

func TestBBMemTouchedFileRatchet(t *testing.T) {
	base := sxIntMap{"src/occ.c": 3, "src/tick.c": 2, "src/asm/80_data.asm": 1, "src/foo.h": 1}
	head := sxIntMap{"src/occ.c": 3, "src/tick.c": 2, "src/asm/80_data.asm": 1, "src/foo.h": 1}
	if got := bbMemTouchedFindings([]string{"src/occ.c"}, base, head, ""); len(got) != 1 {
		t.Fatalf("want 1 fail, got %v", got)
	}
	for _, bogus := range []string{
		"migrate into src/memory.c (mem_acquire()) or add standalone grant line: waive bb-memory/src/occ.c",
		"add grant: waive bb-memory/src/occ.c",
		"do not waive bb-memory/src/occ.c",
		"> waive bb-memory/src/occ.c",
		"waive bb-memory/src/occ.c extra",
	} {
		if got := bbMemTouchedFindings([]string{"src/occ.c"}, base, head, bogus); len(got) != 1 {
			t.Fatalf("bogus approval %q must not waive: %v", bogus, got)
		}
	}
	if got := bbMemTouchedFindings([]string{"src/occ.c"}, base, sxIntMap{"src/tick.c": 2}, ""); len(got) != 0 {
		t.Fatalf("migrated should pass: %v", got)
	}
	if got := bbMemTouchedFindings([]string{"src/occ.c"}, base, head, "LGTM\n  waive bb-memory/src/occ.c  \n"); len(got) != 0 {
		t.Fatalf("standalone waive grant should pass: %v", got)
	}
	if got := bbMemTouchedFindings([]string{"src/occ.c"}, base, head, "mem-exception-keep src/occ.c"); len(got) != 0 {
		t.Fatalf("standalone keep grant should pass: %v", got)
	}
	if got := bbMemTouchedFindings([]string{"M\tsrc/asm/80_data.asm", "M\tsrc/foo.h"}, base, head, ""); len(got) != 2 {
		t.Fatalf("want 2 fails for .asm/.h, got %v", got)
	}
	renHead := sxIntMap{"src/occ_renamed.c": 3}
	if got := bbMemTouchedFindings([]string{"R100\tsrc/occ.c\tsrc/occ_renamed.c"}, base, renHead, ""); len(got) != 1 || got[0].File != "src/occ_renamed.c" {
		t.Fatalf("rename bypass not caught: %v", got)
	}
	if got := bbMemTouchedFindings([]string{"R100\tsrc/occ.c\tsrc/occ_renamed.c"}, base, renHead, "waive bb-memory/src/occ_renamed.c"); len(got) != 0 {
		t.Fatalf("waived rename should pass: %v", got)
	}
}

func TestBBMemoryR1ToR5(t *testing.T) {
	okTSV := strings.Join([]string{
		"fx\tsrc/fx.c\tFIXED\tMAP\t64\t64\t64\t0\tNONE\t0\tFIXED_RT\tNONE\t255\t64KB fixed\t#1243",
		"st\tsrc/st.c\tSTEPPED\tMAP\t16\t16\t64\t16\tZ_LRU\t64\t-\tCULL\t110\t16KB peak\t#1243",
		"ar\tsrc/ar.c\tARENA\tFRAME\t16\t32\t64\t0\tNONE\t0\tFRAME_SCRATCH\tNONE\t200\t32KB peak\t#1243",
	}, "\n")
	ct, bad := parseBBMemContracts(okTSV)
	if len(bad) != 0 || len(ct) != 3 {
		t.Fatalf("expected valid 15-col TSV, got bad=%v len=%d", bad, len(ct))
	}
	badTSV := strings.Join([]string{
		"bad_step\tsrc/a.c\tSTEPPED\tMAP\t16\t16\t50\t16\tZ_LRU\t64\t-\tCULL\t110\t16KB\t#1243",
		"bad_arena\tsrc/b.c\tARENA\tMAP\t16\t32\t64\t0\tNONE\t0\tFRAME_SCRATCH\tNONE\t200\t16KB\t#1243",
		"bad_nodisk\tsrc/c.c\tCONTINUOUS\tMAP\t16\t32\t64\t0\tNONE\t0\t-\tCULL\t120\t16KB\t#1243",
	}, "\n")
	if _, errs := parseBBMemContracts(badTSV); len(errs) != 3 {
		t.Fatalf("expected 3 R1/R5 errors, got %d: %v", len(errs), errs)
	}
	files := sxStrMap{
		"src/fx.c": "mem_contract_t c = { .profile = MEM_PROFILE_FIXED }; mem_acquire(&c,&h); mem_release(&h);",
		"src/st.c": "mem_contract_t c = { .profile = MEM_PROFILE_STEPPED }; mem_acquire(&c,&h); mem_elastic_bind(&h,1,1,110); mem_ensure(&h,32); mem_release(&h);",
		"src/ar.c": "mem_contract_t c = { .profile = MEM_PROFILE_ARENA }; mem_acquire(&c,&h); mem_release(&h);",
	}
	if f := judgeBBMemRules(files, ct, ""); len(f) != 0 {
		t.Fatalf("expected 0 R2-R5 findings on valid files, got %v", f)
	}
	broken := sxStrMap{
		"src/st.c": "mem_contract_t c = { .profile = MEM_PROFILE_FIXED }; mem_acquire(&c,&h); mem_elastic_bind(&h,1,1,110);",
	}
	if f := judgeBBMemRules(broken, ct, ""); len(f) < 4 {
		t.Fatalf("expected R2+R3(release)+R3(unbind)+R4 findings, got %v", f)
	}
	// R5: NONE-backed elastic cache with non-(LOW_DMA|HOT_NO_SPILL) none_reason requires owner mem-nodisk-ok.
	r5TSV := "nd\tsrc/nd.c\tCONTINUOUS\tMAP\t16\t32\t64\t0\tNONE\t0\tFRAME_SCRATCH\tCULL\t120\t32KB peak\t#1243\n"
	r5Ct, r5Bad := parseBBMemContracts(r5TSV)
	if len(r5Bad) != 0 || len(r5Ct) != 1 {
		t.Fatalf("expected R5 test row to parse, got bad=%v", r5Bad)
	}
	r5Files := sxStrMap{"src/nd.c": "mem_contract_t c = { .profile = MEM_PROFILE_CONTINUOUS }; mem_acquire(&c,&h); mem_ensure(&h,32); mem_release(&h);"}
	if f := judgeBBMemRules(r5Files, r5Ct, ""); len(f) != 1 || !sxContains(f[0].Msg, "R5") {
		t.Fatalf("expected 1 R5 finding without mem-nodisk-ok, got %v", f)
	}
	if f := judgeBBMemRules(r5Files, r5Ct, "mem-nodisk-ok nd\n"); len(f) != 0 {
		t.Fatalf("expected 0 findings with mem-nodisk-ok nd, got %v", f)
	}
}

func TestBBMemFakeNeedRepoWide(t *testing.T) {
	files := sxStrMap{
		"src/occ_level.c":   "void f(void){ mem_need(&occ_h_rbc, occ_h_rbc.granted_bytes); }\n",
		"src/occ_scenery.c": "void g(void){ mem_need(&sc_h_dch, occ_dch_live_need(dch_frame_seen)); }\n",
		"src/comment.c":     "/* mem_need(&h, h.granted_bytes); */\nvoid h(void){ mem_need(&h, live_cnt); }\n",
		"src/memory.c":      "void m(void){ mem_need(&h, h.granted_bytes); }\n",
	}
	got := judgeBBMemFakeNeed(files)
	if len(got) != 1 || got[0].File != "src/occ_level.c" || got[0].Rule != "bb-memory/fake-need" {
		t.Fatalf("expected single repo-wide fake-need finding on src/occ_level.c, got %+v", got)
	}
}

func TestBBMemZeroVetoAndShrinkOnly(t *testing.T) {
	diff := "+++ b/src/feat.c\n@@ -10,0 +11,1 @@\n+    mem_settle_shrink(&h);\n" +
		"+++ b/tools/h7/data/mem_exceptions.tsv\n@@ -5,0 +6,2 @@\n+# comment is fine\n+src/foo.c\talloc\t1\n"
	got := bbMemDiffFindings(diff, nil)
	if len(got) != 2 {
		t.Fatalf("want 2 findings (settle_shrink + new exception row), got %d: %+v", len(got), got)
	}
	if clean := bbMemDiffFindings("+++ b/src/feat.c\n@@ -1,0 +1,1 @@\n+int x = 1; /* mem_settle_shrink removed */\n", nil); len(clean) != 0 {
		t.Fatalf("comment mention must not trip the veto: %+v", clean)
	}
}

func TestBBMemRejectsStaticPerfConstants(t *testing.T) {
	bad := sxStrMap{
		"oxos/kernel/modules/mm_v2/oxos_mm_v2.h":      "typedef struct { uint16_t perf_us_per_mb; } c_t;\n",
		"oxos/kernel/modules/mm_v2/oxos_mm_v2_core.c": "uint32_t f(void){ return s->pf_cost_us ? s->pf_cost_us : s->c.perf_us_per_mb; }\n",
	}
	src := sxStrMap{"src/memory.c": "static u32 mem_perf_weight_default;\n", "src/memory.h": "/* perf_us_per_mb was deleted */\n", "src/other.c": "u32 perf_us_per_mb;\n"}
	got := judgeBBMemStaticPerf(src, bad)
	want := map[string]bool{"oxos/kernel/modules/mm_v2/oxos_mm_v2.h": true, "oxos/kernel/modules/mm_v2/oxos_mm_v2_core.c": true, "src/memory.c": true}
	if len(got) != len(want) {
		t.Fatalf("want %d static-perf findings, got %d: %+v", len(want), len(got), got)
	}
	for _, f := range got {
		if !want[f.File] || f.Rule != "bb-memory/static-perf" {
			t.Fatalf("unexpected finding %+v", f)
		}
	}
	clean := sxStrMap{"oxos/kernel/modules/mm_v2/oxos_mm_v2_core.c": "uint32_t f(void){ return s->pf_cost_us; } /* no perf_us_per_mb */\n"}
	if got := judgeBBMemStaticPerf(sxStrMap{"src/memory.c": "u32 x = pf_us[PQ_SEAM];\n"}, clean); len(got) != 0 {
		t.Fatalf("live-profiler-only code must pass, got %+v", got)
	}
}

func TestBBMemRejectsStaticPriorities(t *testing.T) {
	badMM := sxStrMap{
		"oxos/kernel/modules/mm_v2/oxos_mm_v2.h":      "typedef struct { uint8_t base_prio; } c_t;\n",
		"oxos/kernel/modules/mm_v2/oxos_mm_v2_core.c": "uint32_t x = OXOS_MM_PRIO_DYNRES;\n",
	}
	badSrc := sxStrMap{
		"src/memory.c":   "sl->eff_prio = MEM_PRIO_DEFAULT;\n",
		"src/occ_cull.c": "d.base_prio = 120u;\n",
		"src/memory.h":   "/* base_prio was deleted */\n",
	}
	got := judgeBBMemStaticPrio(badSrc, badMM)
	want := map[string]bool{
		"oxos/kernel/modules/mm_v2/oxos_mm_v2.h":      true,
		"oxos/kernel/modules/mm_v2/oxos_mm_v2_core.c": true,
		"src/memory.c":                                true,
		"src/occ_cull.c":                              true,
	}
	if len(got) != len(want) {
		t.Fatalf("want %d static-prio findings, got %d: %+v", len(want), len(got), got)
	}
	for _, f := range got {
		if !want[f.File] || f.Rule != "bb-memory/static-prio" {
			t.Fatalf("unexpected finding %+v", f)
		}
	}
	cleanMM := sxStrMap{"oxos/kernel/modules/mm_v2/oxos_mm_v2_core.c": "uint32_t f(void){ return mm_feat_imp[pf].vis + mm_feat_imp[pf].play; }\n"}
	cleanSrc := sxStrMap{"src/occ_cull.c": "d.parent_feat = MM_FEAT_CULLER; d.pf_stage = PQ_CULL;\n"}
	if got := judgeBBMemStaticPrio(cleanSrc, cleanMM); len(got) != 0 {
		t.Fatalf("clean parent_feat + pf_stage code must pass, got %+v", got)
	}
}