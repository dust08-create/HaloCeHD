package main

import "testing"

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
