package hosttest

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

const memIoCDriver = `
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

static void *cb_base;
static u32   cb_bytes, cb_calls;
static void test_rebind(void *base, uint32_t granted, void *ctx)
{
    (void)ctx;
    cb_base = base;
    cb_bytes = granted;
    cb_calls++;
}

MEM_CLIENT_CHECK(MEM_PROFILE_CONTINUOUS, MEM_LIFE_MAP, 4096u, 4096u, 32768u, 0u,
                 MEM_PRIO_DEFAULT | MEM_FLAG_USAGE_FLOOR, 1024u, 7u);

int main(void)
{
    mem_handle_t h;
    mem_client_desc_t d;
    mem_elastic_stat_t st[8];
    u32 i, n;
    u8 *p;

    memset(&h, 0, sizeof h);
    memset(&d, 0, sizeof d);
    d.contract.req.owner_id = 0xC199u;
    d.contract.req.align = 64u;
    d.contract.req.min_bytes = 4096u;
    d.contract.req.target_bytes = 4096u;
    d.contract.req.max_bytes = 32768u;
    d.contract.req.flags = (u16)(MEM_PRIO_DEFAULT | MEM_FLAG_USAGE_FLOOR);
    d.contract.req.lifetime = (u8)MEM_LIFE_MAP;
    d.contract.req.mem_class = (u8)MEM_CLASS_CPU;
    d.contract.req.oom_policy = (u8)MEM_OOM_DEGRADE;
    d.contract.profile = (u8)MEM_PROFILE_CONTINUOUS;
    d.contract.zone = (u8)MEM_ZONE_GENERAL;
    d.fixed_hdr_bytes = 1024u;
    d.elem_bytes = 64u;
    d.grow_quantum = 4096u;
    d.on_rebind = test_rebind;
    d.client_id = 0xC199u;
    d.pf_stage = 7u;
    d.base_prio = (u8)MEM_PRIO_DEFAULT;

    /* 1. Bind at floor (4 KB) */
    eq("bind_ok", mem_bind_client(&h, &d), MEM_ST_GRANTED);
    eq("bind_cb", cb_calls, 1u);
    eq("bind_sz", cb_bytes, 4096u);
    eq("bind_ptr", cb_base == (void *)(uintptr_t)h.base_addr, 1u);
    p = (u8 *)mem_need(&h, 16u);
    eq("need_floor_ok", p == (u8 *)(uintptr_t)h.base_addr && h.base_addr != 0u, 1u);
    eq("need_floor_sz", h.granted_bytes, 4096u);

    /* 2. Spike to 256 elems (1024 + 16384 = 17408 B) -> inflate + rebind */
    p = (u8 *)mem_need(&h, 256u);
    eq("spike_ok", p == (u8 *)(uintptr_t)h.base_addr && h.base_addr != 0u, 1u);
    eq("spike_grew", h.granted_bytes >= 17408u, 1u);
    eq("spike_cb", cb_calls, 2u);
    eq("spike_cb_sz", cb_bytes, h.granted_bytes);

    /* 3. mem_miss() exported in mem_elastic_snapshot() */
    mem_miss(&h); mem_miss(&h); mem_miss(&h); mem_miss(&h);
    n = mem_elastic_snapshot(st, 8u);
    eq("snap_n", n >= 1u, 1u);
    eq("snap_miss", st[0].miss_count, 4u);

    /* 4. Centralized decay via mem_frame_tick() shrinks back toward floor after dwell + 2 windows */
    for (i = 0u; i < 125u; i++) {
        (void)mem_need(&h, 16u);
        mem_frame_tick();
    }
    eq("decay_shrunk", h.granted_bytes < 16384u, 1u);
    eq("decay_cb", cb_calls >= 3u, 1u);
    eq("decay_cb_sz", cb_bytes, h.granted_bytes);
    eq("decay_cb_ptr", cb_base == (void *)(uintptr_t)h.base_addr, 1u);

    /* 5. mem_map_end() fires on_rebind(NULL, 0) and zeroes handle */
    eq("map_end_swept", mem_map_end() >= 1u, 1u);
    eq("map_end_null", cb_base == 0 && cb_bytes == 0u, 1u);
    eq("map_end_hid0", h.id, 0u);

    /* 6. MEM_FLAG_FENCE_DEFER prevents synchronous decay in mem_frame_tick() */
    d.contract.req.flags = (u16)(MEM_PRIO_DEFAULT | MEM_FLAG_FENCE_DEFER);
    d.contract.req.target_bytes = 16384u;
    cb_calls = 0u;
    eq("fd_bind", mem_bind_client(&h, &d), MEM_ST_GRANTED);
    eq("fd_sz0", h.granted_bytes, 16384u);
    for (i = 0u; i < 125u; i++) mem_frame_tick();
    eq("fd_kept", h.granted_bytes, 16384u);
    eq("fd_nocb", cb_calls, 1u);
    mem_release(&h);

    if (fails) return 1;
    printf("OK mem_ioc_hosttest\n");
    return 0;
}
`

func TestMemIoCContract(t *testing.T) {
	dir := t.TempDir()
	src := filepath.Join(dir, "mem_ioc_driver.c")
	if err := os.WriteFile(src, []byte(memIoCDriver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "mem_ioc_driver")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	var tried strings.Builder
	built := ""
	for _, cc := range hostCCs() {
		env := append(os.Environ(), "PATH="+filepath.Dir(cc)+string(os.PathListSeparator)+os.Getenv("PATH"))
		cmd := exec.Command(cc, "-O2", "-std=c11", "-Wall", "-Wextra", "-Wno-unused-function", "-I"+filepath.Join("..", "..", "src"), src, "-o", exe)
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
		t.Skipf("no working host C compiler found:\n%s", tried.String())
	}
	out, err := exec.Command(exe).CombinedOutput()
	if err != nil {
		t.Fatalf("mem_ioc_driver failed (%v):\n%s", err, out)
	}
	if !strings.Contains(string(out), "OK mem_ioc_hosttest") {
		t.Fatalf("unexpected output:\n%s", out)
	}
}
