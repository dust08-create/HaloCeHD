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
	}
	sites, declFindings := bbMemCountSites(files)
	if sites["src/memory.c"] != 0 || sites["src/good_feat.c"] != 0 {
		t.Fatalf("unexpected sites in clean/exempt files: %v", sites)
	}
	if sites["src/bad_alloc.c"] != 1 || sites["src/bad_bss.c"] != 1 || sites["src/bad_pair.c"] != 1 {
		t.Fatalf("expected 1 site each in bad_alloc/bad_bss/bad_pair, got %v", sites)
	}
	if len(declFindings) != 1 || declFindings[0].File != "src/bad_decl.c" {
		t.Fatalf("expected 1 missing profile/lifetime finding, got %v", declFindings)
	}
	list, bad := parseBBMemList("src/bad_alloc.c\talloc\t1\nsrc/stale.c\tbss\t1\n")
	out := judgeBBMemory(sites, list, append(bad, declFindings...))
	if len(out) != 4 {
		t.Fatalf("expected 4 findings (bad_bss, bad_pair, bad_decl, stale), got %d: %v", len(out), out)
	}
}
