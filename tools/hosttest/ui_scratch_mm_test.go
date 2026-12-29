package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

const uiScratchDriver = `
#define H7_MEMORY_HOSTTEST 1
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include "memory.c"

static int fails;
static void eq(const char *n, u32 got, u32 want)
{
    if (got != want) { printf("FAIL %s got=%u want=%u\n", n, got, want); fails++; }
}

#define TEST_UI_SCRATCH 0x40000u
#define TEST_OWN_UI     0x4101u

MEM_CONTRACT_STATIC_CHECK(MEM_PROFILE_STEPPED, MEM_LIFE_PERM, 0u,
                          TEST_UI_SCRATCH, TEST_UI_SCRATCH, TEST_UI_SCRATCH, 90u);

int main(void)
{
    mem_contract_t c;
    mem_handle_t h;
    u32 cycle;

    memset(&c, 0, sizeof c);
    memset(&h, 0, sizeof h);
    c.req.owner_id     = TEST_OWN_UI;
    c.req.align        = 0x1000u;
    c.req.min_bytes    = 0u;
    c.req.target_bytes = TEST_UI_SCRATCH;
    c.req.max_bytes    = TEST_UI_SCRATCH;
    c.req.flags        = 90u;
    c.req.lifetime     = (uint8_t)MEM_LIFE_PERM;
    c.req.mem_class    = (uint8_t)MEM_CLASS_CPU;
    c.req.oom_policy   = (uint8_t)MEM_OOM_REFUSE;
    c.step_bytes       = TEST_UI_SCRATCH;
    c.profile          = (uint8_t)MEM_PROFILE_STEPPED;
    c.zone             = (uint8_t)MEM_ZONE_GENERAL;

    /* 1. Boot floor: 0 B resident before ui.map loads. */
    eq("boot_used", mem_stat_current()->used_bytes, 0u);
    eq("req_elastic", (u32)mem_req_is_elastic(&c.req), 1u);

    /* 2. Menu <-> gameplay transitions: 256 KB while ui.map resident, 0 B during gameplay, zero leak. */
    for (cycle = 0u; cycle < 4u; cycle++) {
        u32 st = mem_acquire(&c, &h);
        eq("ui_acquire_st", st, (u32)MEM_ST_GRANTED);
        eq("ui_acquire_bytes", h.granted_bytes, TEST_UI_SCRATCH);
        eq("ui_acquire_align", h.base_addr & 0xFFFu, 0u);
        eq("ui_acquire_used", mem_stat_current()->used_bytes, TEST_UI_SCRATCH);
        if (h.base_addr == 0u) { printf("FAIL ui_acquire_null cycle=%u\n", cycle); fails++; }

        /* Verify mem_map_end() does NOT yank cached ui.map handle prematurely (MEM_LIFE_PERM). */
        (void)mem_map_end();
        eq("ui_survives_map_end", mem_stat_current()->used_bytes, TEST_UI_SCRATCH);

        /* Gameplay map load calls ui_scratch_release() -> mem_release(&h): 0 B resident! */
        mem_release(&h);
        eq("gameplay_used_zero", mem_stat_current()->used_bytes, 0u);
        eq("gameplay_handle_id", h.id, 0u);
        eq("gameplay_base_zero", h.base_addr, 0u);
    }

    /* 3. Invalid contract & zero-size fail closed without partial grant. */
    {
        mem_contract_t bad = c;
        bad.req.max_bytes = 0u;
        eq("bad_refuse_st", mem_acquire(&bad, &h), (u32)MEM_ST_REFUSED);
        eq("bad_refuse_base", h.base_addr, 0u);
        eq("bad_refuse_used", mem_stat_current()->used_bytes, 0u);
    }

    if (fails) { printf("TOTAL FAILS=%d\n", fails); return 1; }
    printf("UI_SCRATCH_MM_OK\n");
    return 0;
}
`

func TestUiScratchLifecycleZeroGameplayAndContract(t *testing.T) {
	gcc, err := exec.LookPath("gcc")
	if err != nil {
		t.Skip("gcc not on PATH")
	}
	root := filepath.Join("..", "..")
	srcDir := filepath.Join(root, "src")

	// Verify production ui_inject.c retired raw MEM_KALLOC and uses mem_acquire/mem_release.
	uiSrcB, err := os.ReadFile(filepath.Join(srcDir, "ui_inject.c"))
	if err != nil {
		t.Fatalf("read src/ui_inject.c: %v", err)
	}
	uiSrc := string(uiSrcB)
	if strings.Contains(uiSrc, "MEM_KALLOC") || strings.Contains(uiSrc, "MmAllocateContiguousMemory") {
		t.Fatalf("src/ui_inject.c must not use raw MEM_KALLOC/MmAllocateContiguousMemory")
	}
	for _, want := range []string{"mem_acquire(&k_ui_scratch_c", "mem_release(&g_ui_scratch_h", "ui_scratch_release()", "ui_scratch_acquire()"} {
		if !strings.Contains(uiSrc, want) {
			t.Fatalf("src/ui_inject.c missing %q", want)
		}
	}

	// Verify mem_exceptions.tsv retired src/ui_inject.c and mem_contracts.tsv registered ui_scratch.
	excB, err := os.ReadFile(filepath.Join(root, "tools", "h7", "data", "mem_exceptions.tsv"))
	if err != nil {
		t.Fatalf("read mem_exceptions.tsv: %v", err)
	}
	if strings.Contains(string(excB), "src/ui_inject.c") {
		t.Fatalf("src/ui_inject.c must be removed from mem_exceptions.tsv")
	}
	conB, err := os.ReadFile(filepath.Join(root, "tools", "h7", "data", "mem_contracts.tsv"))
	if err != nil {
		t.Fatalf("read mem_contracts.tsv: %v", err)
	}
	if !strings.Contains(string(conB), "ui_scratch\tsrc/ui_inject.c\tSTEPPED\t0\t256\t256\tNONE\t0\t") {
		t.Fatalf("mem_contracts.tsv missing ui_scratch STEPPED 0..256 contract row")
	}

	// Compile & run real src/memory.c contract lifecycle test.
	tmp := t.TempDir()
	cPath := filepath.Join(tmp, "ui_scratch_driver.c")
	if err := os.WriteFile(cPath, []byte(uiScratchDriver), 0o644); err != nil {
		t.Fatal(err)
	}
	bin := filepath.Join(tmp, "ui_scratch_driver")
	if runtime.GOOS == "windows" {
		bin += ".exe"
	}
	cmd := exec.Command(gcc, "-O2", "-Wall", "-Wextra", "-Wno-unused-function", "-I", srcDir, cPath, "-o", bin)
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("gcc build failed: %v\n%s", err, out)
	}
	out, err := exec.Command(bin).CombinedOutput()
	if err != nil || !strings.Contains(string(out), "UI_SCRATCH_MM_OK") {
		t.Fatalf("driver failed: %v\n%s", err, out)
	}
}
