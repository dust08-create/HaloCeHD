package hosttest

import (
	"bytes"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

func extractIPBlock(t *testing.T, relPath, begin, end string) string {
	t.Helper()
	raw, err := os.ReadFile(filepath.Join("..", "..", relPath))
	if err != nil {
		t.Fatal(err)
	}
	s := string(raw)
	i := strings.Index(s, begin)
	j := strings.Index(s, end)
	if i < 0 || j < 0 || j <= i {
		t.Fatalf("%s missing markers %q .. %q", relPath, begin, end)
	}
	return s[i : j+len(end)]
}

func TestIPPoolsAndTightMemoryContract(t *testing.T) {
	ipBlock := extractIPBlock(t, "src/present_pacing.c", "/* IP_CONT_BEGIN", "/* IP_CONT_END */")
	incDir := filepath.Join("..", "..", "src")
	driver := fmt.Sprintf(`
#define H7_MEMORY_HOSTTEST 1
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include "memory.c"

#define PP_IP_MAXOBJ      2048u
#define PP_IP_SEEN_BYTES  (8u << 11)
#define PP_IP_FIXED_B     (PP_IP_MAXOBJ * (24u + 16u + 16u + 4u + 1u) + PP_IP_SEEN_BYTES)
#define PP_IP_MIN_BYTES   (160u << 10)
#define PP_IP_MAX_BYTES   (676u << 10)
#define PP_IP_MAX_FLOATS  65536u
%s

static int fails;
static void chk(const char *name, int cond)
{
    if (!cond) { printf("FAIL %%s\n", name); fails++; }
}

static u8 g_refill_slab[2u * 1024u * 1024u];
static u32 g_refill_calls, g_refill_off;
static u32 mock_chunk_refill(u8 zone, u32 need_bytes, u32 low64)
{
    u32 sz = need_bytes < (512u << 10) ? (512u << 10) : ((need_bytes + 4095u) & ~4095u);
    (void)low64;
    if (g_refill_calls++ > 0u || g_refill_off + sz > sizeof g_refill_slab) return 0u;
    {
        u32 va = (u32)(uintptr_t)(g_refill_slab + g_refill_off);
        g_refill_off += sz;
        return (mem_chunk_add(va, sz, zone) >= 0) ? 1u : 0u;
    }
}

int main(void)
{
    u32 g, k;
    mem_contract_t c;
    mem_handle_t hbad, hc, hbig;

    /* 1. Continuous ip_pools byte-fit sweep across [160 KB .. 676 KB] */
    chk("ip_under_min", pp_ip_floats_for_bytes(PP_IP_FIXED_B) == 0u);
    for (g = PP_IP_MIN_BYTES; g <= PP_IP_MAX_BYTES; g += 4096u) {
        u32 nf = pp_ip_floats_for_bytes(g);
        u32 hn = nf / 13u + 1u;
        u32 total = PP_IP_FIXED_B + nf * 8u + hn * 8u;
        chk("ip_nf_nz", nf > 0u);
        chk("ip_fit", total <= g);
    }
    chk("ip_b30_fits_min", pp_ip_bytes_for_nodes(184u) <= PP_IP_MIN_BYTES);

    /* 2. MEM_FLAG_USAGE_FLOOR contract validation */
    memset(&c, 0, sizeof c);
    c.req.owner_id = 0xC114u; c.req.align = 64u;
    c.req.min_bytes = 4096u; c.req.target_bytes = 4096u; c.req.max_bytes = 4096u;
    c.req.lifetime = (u8)MEM_LIFE_MAP; c.req.mem_class = (u8)MEM_CLASS_CPU;
    c.req.oom_policy = (u8)MEM_OOM_DEGRADE;
    c.req.flags = (u16)(MEM_PRIO_DEFAULT | MEM_FLAG_USAGE_FLOOR);
    c.profile = (u8)MEM_PROFILE_FIXED; c.zone = (u8)MEM_ZONE_GENERAL;
    chk("uf_reject_fixed", mem_acquire(&c, &hbad) == (u32)MEM_ST_REFUSED);

    c.req.min_bytes = 4096u; c.req.target_bytes = 8192u; c.req.max_bytes = 16384u;
    c.step_bytes = 4096u; c.profile = (u8)MEM_PROFILE_STEPPED;
    chk("uf_reject_stepped", mem_acquire(&c, &hbad) == (u32)MEM_ST_REFUSED);
    mem_press_latch = 0u; /* clear refusal pressure latch before steady-state rolling_max test */

    /* 3. CONTINUOUS + MEM_FLAG_USAGE_FLOOR: tight inflate (1KB gran < 64KB), 15/30-fr rolling_max, 0%% pressure */
    c.req.min_bytes = 4096u; c.req.target_bytes = 4096u; c.req.max_bytes = 32768u;
    c.step_bytes = 0u; c.profile = (u8)MEM_PROFILE_CONTINUOUS;
    chk("uf_accept_cont", mem_acquire(&c, &hc) == (u32)MEM_ST_GRANTED && hc.granted_bytes == 4096u);
    chk("uf_bind", mem_elastic_bind(&hc, 0xC114u, 0u, (u8)MEM_PRIO_DEFAULT) == 1u);

    /* Tight inflate: need 16000 -> +1000 pad = 17000 -> ceil 1KB = 17408 */
    chk("cont_tight_grow", mem_ensure(&hc, 16000u) == (u32)MEM_ST_GRANTED && hc.granted_bytes == 17408u);

    /* Reclaim floor pin: victim used=16000 cannot be shrunk below 16000 by higher-prio reclaim */
    chk("reclaim_floor_pin", mem_reclaim_for((u8)MEM_ZONE_GENERAL, 8192u, 200u, 0x9999u) == 1u);
    chk("reclaim_want_ge_used", mem_pending_shrink(&hc) >= 16000u && mem_pending_shrink(&hc) < 17408u);
    chk("reclaim_ack", mem_ack_shrink(&hc, (u16)MEM_REPORT_NONE) == (u32)MEM_ST_DEGRADED && hc.granted_bytes >= 16000u);

    /* Clear dwell and verify 15/30-frame double-buffered rolling_max 1-shot shrink to 6KB + 1KB = 7168 */
    mem_frame_seq += 200u;
    /* First 15-frame window holds 16000 in win_prev after flip; second 15-frame window at 6000 flips win_prev=6000 -> rmax=6000 -> 7168 */
    for (k = 0u; k < 15u; k++) (void)mem_hwm_tick(&hc, 6000u, 15u);
    for (k = 0u; k < 15u; k++) (void)mem_hwm_tick(&hc, 6000u, 15u);
    chk("rolling_max_1shot", hc.granted_bytes == 7168u);

    /* Under mem_pressure_active(): 0%% idle margin -> shrinks immediately to ceil_64B(6000) = 6016 */
    mem_press_latch = 4u;
    chk("pressure_zero_margin", mem_hwm_tick(&hc, 6000u, 15u) == 1u && hc.granted_bytes == 6016u);
    mem_press_latch = 0u;
    mem_release(&hc);

    /* 4. >=64KB buffer uses 4KB granularity (ip_pools scale) */
    c.req.min_bytes = PP_IP_MIN_BYTES; c.req.target_bytes = PP_IP_MIN_BYTES; c.req.max_bytes = PP_IP_MAX_BYTES;
    chk("big_acquire", mem_acquire(&c, &hbig) == (u32)MEM_ST_GRANTED);
    chk("big_grow_4kb", mem_ensure(&hbig, 200000u) == (u32)MEM_ST_GRANTED && (hbig.granted_bytes & 4095u) == 0u && hbig.granted_bytes <= 212992u);

    /* 5. #1351: on-demand mem_chunk_refill recovers mem_ensure() and MEM_PROFILE_ARENA after trim */
    mem_host_refill_cb = mock_chunk_refill;
    {
        mem_contract_t cf = c, ca = c;
        mem_handle_t hfill, ha;
        cf.req.min_bytes = 700u << 10; cf.req.target_bytes = 700u << 10; cf.req.max_bytes = 700u << 10;
        cf.profile = (u8)MEM_PROFILE_FIXED; cf.req.flags = (u16)MEM_PRIO_FIXED;
        chk("fill_chunk0", mem_acquire(&cf, &hfill) == (u32)MEM_ST_GRANTED);
        chk("refill_on_ensure", mem_ensure(&hbig, 320000u) == (u32)MEM_ST_GRANTED && g_refill_calls == 1u);
        mem_release(&hfill);
        /* Simulate mem_trim_all_idle() clearing mem_frame_chunk -> ARENA refills cleanly */
        g_refill_calls = 0u;
        mem_frame_chunk = 0xFFu;
        ca.req.min_bytes = 64u << 10; ca.req.target_bytes = 128u << 10; ca.req.max_bytes = 384u << 10;
        ca.req.lifetime = (u8)MEM_LIFE_FRAME; ca.req.mem_class = (u8)MEM_CLASS_ARENA;
        ca.req.flags = 0u; ca.profile = (u8)MEM_PROFILE_ARENA;
        chk("refill_on_arena", mem_acquire(&ca, &ha) == (u32)MEM_ST_GRANTED && g_refill_calls == 1u);
        mem_release(&ha);
    }
    mem_host_refill_cb = 0;
    mem_release(&hbig);

    if (fails) return 1;
    printf("OK ip_pools_and_tight_mem\n");
    return 0;
}
`, ipBlock)

	dir := t.TempDir()
	src := filepath.Join(dir, "ip_pools_driver.c")
	if err := os.WriteFile(src, []byte(driver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "ip_pools_driver")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	var tried strings.Builder
	built := ""
	for _, cc := range hostCCs() {
		env := append(os.Environ(), "PATH="+filepath.Dir(cc)+string(os.PathListSeparator)+os.Getenv("PATH"))
		args := []string{"-O2", "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", incDir, src, "-o", exe}
		cmd := exec.Command(cc, args...)
		cmd.Env = env
		out, err := cmd.CombinedOutput()
		if err != nil {
			fmt.Fprintf(&tried, "%s: %v\n%s\n", cc, err, out)
			continue
		}
		built = cc
		break
	}
	if built == "" {
		t.Skipf("no host C compiler available:\n%s", tried.String())
	}
	cmd := exec.Command(exe)
	var out, errb bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &errb
	if err := cmd.Run(); err != nil {
		t.Fatalf("driver (%s): %v\nstdout:\n%s\nstderr:\n%s", built, err, out.String(), errb.String())
	}
	if got := strings.TrimSpace(strings.ReplaceAll(out.String(), "\r\n", "\n")); got != "OK ip_pools_and_tight_mem" {
		t.Fatalf("output = %q, want %q", got, "OK ip_pools_and_tight_mem")
	}
}
