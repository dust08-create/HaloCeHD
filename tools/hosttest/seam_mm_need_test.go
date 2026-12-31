package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"testing"
)

func TestSeamMMLiveNeedNotGrantedBytes(t *testing.T) {
	slice := extractMarkedSlice(t, "src/seam.c", "/* SEAM_MM_SLICE_BEGIN */", "/* SEAM_MM_SLICE_END */")
	driver := `
#include <stdio.h>
#include <stdint.h>
#include <string.h>
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32; typedef int32_t s32;
#define SE_NI static __attribute__((unused))
#define PQ_SEAM 8
#include "memory.h"

static u32 mock_next_id = 1u, mock_next_va = 0x20000000u;
static u32 mock_last_need[64], mock_need_calls[64], mock_rel_calls[64];
u32 mem_acquire(const mem_contract_t *c, mem_handle_t *h) {
    u32 sz = c->req.target_bytes ? c->req.target_bytes : (256u << 10);
    memset(h, 0, sizeof(*h));
    h->id = mock_next_id++; h->base_addr = mock_next_va; h->granted_bytes = sz;
    mock_next_va += sz;
    return 0u;
}
void *mem_need(mem_handle_t *h, uint32_t bytes) {
    if (h && h->id < 64u) { mock_last_need[h->id] = bytes; mock_need_calls[h->id]++; }
    return (void *)(uintptr_t)(h ? h->base_addr : 0u);
}
void mem_release(mem_handle_t *h) {
    if (h && h->id < 64u) { mock_rel_calls[h->id]++; h->id = 0u; h->base_addr = 0u; h->granted_bytes = 0u; }
}
uint32_t mem_elastic_bind(const mem_handle_t *h, uint16_t cid, uint8_t pq, uint8_t prio) { (void)h; (void)cid; (void)pq; (void)prio; return 0u; }
u32 mem_ensure(mem_handle_t *h, u32 need) { (void)h; (void)need; return 0u; }
u32 mem_pending_shrink(const mem_handle_t *h) { (void)h; return 0u; }
u32 mem_ack_shrink(mem_handle_t *h, u16 rpt) { (void)h; (void)rpt; return 0u; }
void mem_settle_shrink(const mem_handle_t *h) { (void)h; }
` + slice + `
int main(void) {
    u32 a = se_mm_alloc(4096u, 0x004u);
    if (!a) return 1;
    u32 id = se_mm_exts[0].h.id;
    if (!id || se_mm_exts[0].h.granted_bytes < (256u << 10)) return 2;
    if (mock_last_need[id] != 4096u || mock_last_need[id] == se_mm_exts[0].h.granted_bytes) return 3;

    u32 b = se_mm_alloc(8192u, 0x004u);
    if (!b || mock_last_need[id] != 12288u) return 4;

    se_mm_free(a);
    if (mock_last_need[id] != 8192u) return 5;

    u32 before = mock_need_calls[id];
    seam_mm_frame_touch();
    if (mock_need_calls[id] != before + 1u || mock_last_need[id] != 8192u) return 6;

    se_mm_free(b);
    if (mock_rel_calls[id] != 1u || seam_mm_bytes[0] != 0u) return 7;
    u32 after_rel = mock_need_calls[id];
    seam_mm_frame_touch();
    if (mock_need_calls[id] != after_rel) return 8;

    puts("OK");
    return 0;
}
`
	dir := t.TempDir()
	src, bin := filepath.Join(dir, "seam_mm_need.c"), filepath.Join(dir, "seam_mm_need")
	if err := os.WriteFile(src, []byte(driver), 0644); err != nil {
		t.Fatal(err)
	}
	inc := filepath.Join("..", "..", "src")
	if out, err := exec.Command("gcc", "-std=c99", "-O2", "-Wall", "-Wextra", "-Werror", "-I", inc, src, "-o", bin).CombinedOutput(); err != nil {
		t.Fatalf("gcc: %v\n%s", err, out)
	}
	if out, err := exec.Command(bin).CombinedOutput(); err != nil {
		t.Fatalf("run: %v\n%s", err, out)
	}
}
