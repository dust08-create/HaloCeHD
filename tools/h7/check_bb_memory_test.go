package main

import (
	"bytes"
	"debug/elf"
	"encoding/binary"
	"os"
	"path/filepath"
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

func TestBBMemStaticGlobalAndMacroArrays(t *testing.T) {
	files := sxStrMap{
		"src/gp.h":     "#define GP_MAX_SLOTS 1024\n#define BUF_SZ (4*1024)\n",
		"src/gp.c":     "struct gp_slot gp_slots[GP_MAX_SLOTS];\nstatic uint8_t buf[BUF_SZ];\nchar ok[128];\nextern char ex[8192];\nconst char ro[8192];\n",
		"src/memory.c": "char pool[8192];\n",
		"src/dev/dv.c": "char dv[8192];\n",
	}
	sites := sxIntMap{}
	bbMemScanGlobals(files, sites)
	if sites["src/gp.c"] != 2 || sites["src/memory.c"] != 0 || sites["src/dev/dv.c"] != 0 {
		t.Fatalf("got %v", sites)
	}
}

func TestBBMemELFBssDataCheck(t *testing.T) {
	dir := t.TempDir()
	if got := bbMemScanELF(dir, nil, nil, nil); len(got) != 0 {
		t.Fatalf("expected graceful skip, got %v", got)
	}
	shstr, strs, syms := []byte("\x00.shstrtab\x00.strtab\x00.symtab\x00.bss\x00.data\x00.rodata\x00"), []byte{0}, []elf.Sym32{{}}
	add := func(n string, sz uint32, b elf.SymBind, tp elf.SymType, sh uint16) {
		syms = append(syms, elf.Sym32{Name: uint32(len(strs)), Size: sz, Info: elf.ST_INFO(b, tp), Shndx: sh})
		strs = append(strs, append([]byte(n), 0)...)
	}
	add("src/bad.c", 0, elf.STB_LOCAL, elf.STT_FILE, uint16(elf.SHN_ABS))
	add("big_bss", 4096, elf.STB_LOCAL, elf.STT_OBJECT, 4)
	add("big_data", 8192, elf.STB_LOCAL, elf.STT_OBJECT, 5)
	add("big_comm", 4096, elf.STB_GLOBAL, elf.STT_OBJECT, uint16(elf.SHN_COMMON))
	add("big_ro", 8192, elf.STB_LOCAL, elf.STT_OBJECT, 6)
	add("small", 4095, elf.STB_LOCAL, elf.STT_OBJECT, 4)
	add("src/memory.c", 0, elf.STB_LOCAL, elf.STT_FILE, uint16(elf.SHN_ABS))
	add("pool", 65536, elf.STB_LOCAL, elf.STT_OBJECT, 4)
	add("src/dev/dv.c", 0, elf.STB_LOCAL, elf.STT_FILE, uint16(elf.SHN_ABS))
	add("dv", 8192, elf.STB_LOCAL, elf.STT_OBJECT, 4)
	add("src/playtest/pt.c", 0, elf.STB_LOCAL, elf.STT_FILE, uint16(elf.SHN_ABS))
	add("pt", 8192, elf.STB_LOCAL, elf.STT_OBJECT, 4)
	add("src/occ.c", 0, elf.STB_LOCAL, elf.STT_FILE, uint16(elf.SHN_ABS))
	add("occ_buf", 4096, elf.STB_LOCAL, elf.STT_OBJECT, 4)
	var b bytes.Buffer
	o1, o2, o3 := uint32(52), uint32(52+len(shstr)), uint32(52+len(shstr)+len(strs))
	binary.Write(&b, binary.LittleEndian, elf.Header32{Ident: [16]byte{0x7f, 'E', 'L', 'F', 1, 1, 1}, Type: uint16(elf.ET_EXEC), Machine: uint16(elf.EM_386), Version: 1, Shoff: o3 + uint32(len(syms)*16), Ehsize: 52, Shentsize: 40, Shnum: 7, Shstrndx: 1})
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
	_ = os.MkdirAll(filepath.Join(dir, "build"), 0o755)
	_ = os.WriteFile(filepath.Join(dir, "build", "release.elf"), b.Bytes(), 0o644)
	if got := bbMemScanELF(dir, sxStrMap{"src/bad.c": "char big_comm[4096];"}, sxIntMap{}, sxIntMap{"src/occ.c": 1}); len(got) != 3 {
		t.Fatalf("want 3 ELF findings, got %d: %v", len(got), got)
	}
}

func TestBBMemTouchedFileRatchet(t *testing.T) {
	base, head := sxIntMap{"src/occ.c": 3, "src/tick.c": 2}, sxIntMap{"src/occ.c": 3, "src/tick.c": 2}
	if got := bbMemTouchedFindings([]string{"src/occ.c"}, base, head, ""); len(got) != 1 {
		t.Fatalf("want 1 fail, got %v", got)
	}
	if got := bbMemTouchedFindings([]string{"src/occ.c"}, base, sxIntMap{"src/tick.c": 2}, ""); len(got) != 0 {
		t.Fatalf("migrated should pass: %v", got)
	}
	if got := bbMemTouchedFindings([]string{"src/occ.c"}, base, head, "waive bb-memory/src/occ.c"); len(got) != 0 {
		t.Fatalf("waive grant should pass: %v", got)
	}
	if got := bbMemTouchedFindings([]string{"src/occ.c"}, base, head, "mem-exception-keep src/occ.c"); len(got) != 0 {
		t.Fatalf("keep grant should pass: %v", got)
	}
}
