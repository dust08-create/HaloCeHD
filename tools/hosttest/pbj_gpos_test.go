package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func extractMarkedBlock(t *testing.T, relPath, beg, end string) string {
	t.Helper()
	raw, err := os.ReadFile(filepath.Join("..", "..", relPath))
	if err != nil {
		t.Fatalf("read %s: %v", relPath, err)
	}
	s := string(raw)
	i0 := strings.Index(s, beg)
	i1 := strings.Index(s, end)
	if i0 < 0 || i1 < 0 || i1 <= i0 {
		t.Fatalf("markers %q..%q not found in %s", beg, end, relPath)
	}
	return s[i0 : i1+len(end)]
}

func TestPBJGposCheckedAndLapProgress(t *testing.T) {
	if _, err := exec.LookPath("gcc"); err != nil {
		t.Skip("gcc not on PATH")
	}
	pbjBlock := extractMarkedBlock(t, filepath.Join("src", "occ_pbj.c"), "/* PBJ_GPOS_BEGIN", "/* PBJ_GPOS_END */")
	pbjFreeBlock := extractMarkedBlock(t, filepath.Join("src", "occ_pbj.c"), "/* PBJ_FREE_BEGIN", "/* PBJ_FREE_END */")
	glinBlock := extractMarkedBlock(t, filepath.Join("src", "gpu_preempt.c"), "/* GP_GLIN_BEGIN", "/* GP_GLIN_END */")
	gmapBlock := extractMarkedBlock(t, filepath.Join("src", "gpu_preempt.c"), "/* GP_GMAP_BEGIN", "/* GP_GMAP_END */")
	armGuardBlock := extractMarkedBlock(t, filepath.Join("src", "gpu_preempt.c"), "/* GP_ARM_GUARD_BEGIN", "/* GP_ARM_GUARD_END */")

	harness := `
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef uint32_t u32;
typedef uint16_t u16;
typedef uint8_t  u8;
typedef int32_t  s32;

#define OCC_HYB 1
#define GP_MAX_ACTIVE 4u
#define PBJ_GR

struct pbj_cp { u32 va, end, rva, rlin; };

static u32 fake_dev[0x400];
static u32 fake_mmio_get;
static u32 fake_mmio_sub;
static struct pbj_cp fake_c[4];
static struct pbj_cp *pbj_c = fake_c;
static u32 pbj_nc;
static u32 pbj_gin, pbj_gout, pbj_wraps;
static u32 pbj_wlast, pbj_lap, pbj_lapprev, pbj_plast, pbj_wrap_gap;
static u32 pbj_rgn[GP_MAX_ACTIVE][3];
static u32 gp_rgn_lin[GP_MAX_ACTIVE];

#define PBJ_DEV           ((const u32 *)fake_dev)
#define PBJ_MMIO_GET(dev) ((void)(dev), fake_mmio_get)
#define PBJ_MMIO_SUB(dev) ((void)(dev), fake_mmio_sub)

` + pbjBlock + `
static u32 fake_glin_val;
static u32 pbj_glin(const u32 *dev) { (void)dev; return fake_glin_val; }
` + pbjFreeBlock + `
` + gmapBlock + `
` + glinBlock + `
` + armGuardBlock + `

static void reset_state(u32 ring_base, u32 ring_sz, u32 put) {
    memset(fake_dev, 0, sizeof fake_dev);
    memset(fake_c, 0, sizeof fake_c);
    memset(pbj_rgn, 0, sizeof pbj_rgn);
    memset(gp_rgn_lin, 0, sizeof gp_rgn_lin);
    fake_dev[0] = put;
    fake_dev[4] = ring_base;
    fake_dev[5] = ring_base + ring_sz;
    fake_dev[0x3E8u / 4u] = ring_sz;
    pbj_nc = 0;
    pbj_gin = pbj_gout = pbj_wraps = 0;
    pbj_wlast = put;
    pbj_lap = pbj_lapprev = pbj_plast = pbj_wrap_gap = 0;
    fake_mmio_get = put & 0x0FFFFFFFu;
    fake_mmio_sub = 0;
}

static void fail(const char *msg, u32 got, u32 want) {
    fprintf(stderr, "FAIL: %s (got=0x%08x want=0x%08x)\n", msg, got, want);
    exit(1);
}

int main(void) {
    const u32 RING = 0x81000000u;
    const u32 RSZ  = 0x00010000u;

    /* 1. Stale inactive 0x324C (bit 0 == 0) rejected by pbj_gpos_checked() & gp_glin() (hs_glin).
     * PUT > GET (no wrap): GPU previously at 0x1000, live hy_body_rlin = 0x5000.
     * Stale 0x324C holds ring VA RING + 0x8000 (<= PUT, past hy_body_rlin) with bit 0 == 0. */
    reset_state(RING, RSZ, RING + 0x9000u);
    pbj_plast = 0x1000u;
    fake_mmio_get = 0x02500000u;           /* outside ring, outside pbj_c / pbj_rgn */
    fake_mmio_sub = 0x01008000u;           /* bit 0 == 0: stale inactive DMA_SUBROUTINE */
    {
        const u32 hy_body_rlin = 0x5000u;
        u32 g = pbj_gpos_checked();
        if (g != 0u) fail("stale 0x324C must return 0 from pbj_gpos_checked", g, 0u);
        if (pbj_plast != 0x1000u) fail("stale 0x324C must not advance pbj_plast", pbj_plast, 0x1000u);
        u32 gl = gp_glin();
        if (gl != 0x1000u) fail("gp_glin must hold pbj_plast on stale 0x324C", gl, 0x1000u);
        if ((s32)(gl - hy_body_rlin) >= 0) fail("stale 0x324C falsely passed hy_body_rlin", gl, hy_body_rlin);
    }

    /* 2. Active 0x324C (bit 0 == 1) accepted by pbj_gpos_checked() & advances gp_glin(). */
    fake_mmio_sub = 0x01006001u;           /* bit 0 == 1: active subroutine at RING + 0x6000 */
    {
        u32 g = pbj_gpos_checked();
        if (g != RING + 0x6000u) fail("active 0x324C ring VA mismatch", g, RING + 0x6000u);
        if (pbj_plast != 0x6000u) fail("active 0x324C must advance pbj_plast", pbj_plast, 0x6000u);
        u32 gl = gp_glin();
        if (gl != 0x6000u) fail("gp_glin on active 0x324C mismatch", gl, 0x6000u);
    }

    /* 3. pbj_gpos_at() & gp_glin() inside a previous-lap pbj_c[lo] copy after PUT wrapped past rva.
     * Must advance pbj_plast using pbj_c[lo].rlin - 4u (previous lap), NOT +1 lap! */
    reset_state(RING, RSZ, RING + 0x2004u);
    pbj_c[0].va   = 0x82000000u;
    pbj_c[0].end  = 0x82000400u;
    pbj_c[0].rva  = RING + 0x2004u;        /* JUMP word at RING + 0x2000 */
    pbj_c[0].rlin = 0x00002004u;           /* lap 0 linear return point */
    pbj_nc = 1u;
    pbj_plast = 0x1800u;

    /* CPU advances PUT near end of ring, then wraps past rva (RING + 0x3000 > rva). */
    fake_dev[0] = RING + 0xF000u;
    pbj_track(PBJ_DEV);
    fake_dev[0] = RING + 0x3000u;          /* wrap -> pbj_lapprev = 0, pbj_lap = 0x10000 */
    pbj_track(PBJ_DEV);
    if (pbj_lap != RSZ || pbj_lapprev != 0u) fail("expected wrap to lap 1", pbj_lap, RSZ);

    /* GPU GET is still inside pbj_c[0] from lap 0 while PUT is ahead of rva in lap 1. */
    fake_mmio_get = (pbj_c[0].va + 0x40u) & 0x0FFFFFFFu;
    {
        u32 r = pbj_gpos_at(pbj_c[0].va + 0x40u);
        if (r != RING + 0x2000u) fail("pbj_gpos_at copy return ring VA", r, RING + 0x2000u);
        if (pbj_plast != 0x2000u) fail("pbj_gpos_at jumped pbj_plast by +1 lap", pbj_plast, 0x2000u);
        /* Copy must still NOT be considered free (pbj_plast - rlin == -4 < 0). */
        if ((s32)(pbj_plast - pbj_c[0].rlin) >= 0) fail("active pbj_c copy prematurely freed", pbj_plast, pbj_c[0].rlin);
        /* gp_glin() must ALSO return lap 0 (0x2000), not lap 1 (0x12000). */
        u32 gl = gp_glin();
        if (gl != 0x2000u) fail("gp_glin jumped +1 lap on previous-lap pbj_c copy", gl, 0x2000u);
    }

    /* 4. Same previous-lap wrap hazard for active preemption body in pbj_rgn[0] (hs_gmap_lin). */
    pbj_rgn[0][0] = 0x82100000u;
    pbj_rgn[0][1] = 0x82101000u;
    pbj_rgn[0][2] = RING + 0x2404u;        /* slot JUMP word at RING + 0x2400 */
    gp_rgn_lin[0] = 0x00002400u;           /* lap 0 linear position */
    fake_mmio_get = 0x02100200u;
    {
        u32 r = pbj_gpos_at(0x82100200u);
        if (r != RING + 0x2400u) fail("pbj_gpos_at hs_gmap return ring VA", r, RING + 0x2400u);
        if (pbj_plast != 0x2400u) fail("pbj_gpos_at jumped pbj_plast by +1 lap on pbj_rgn", pbj_plast, 0x2400u);
        u32 gl = gp_glin();
        if (gl != 0x2400u) fail("gp_glin jumped +1 lap on previous-lap pbj_rgn", gl, 0x2400u);
        /* Body return lin is 0x2404; must not be considered idle yet. */
        if ((s32)(gl - 0x2404u) >= 0) fail("active hy_body prematurely idle", gl, 0x2404u);
    }

    /* 5. Normal in-ring GET progress in previous lap (> PUT) and current lap (<= PUT). */
    /* 5a. #1323 (#1206): 1080i lagging GPU still on previous lap behind wrapped PUT (g <= PUT, lp >= pbj_plast).
     * PUT wrapped to 0x3000 (lap 1); pbj_plast = 0x2400 (lap 0); GPU GET advances to 0x2800 (still lap 0).
     * Must NOT jump pbj_plast by +1 full ring lap to 0x12800! */
    fake_mmio_get = (RING + 0x2800u) & 0x0FFFFFFFu;
    {
        u32 gl = gp_glin();
        if (gl != 0x2800u) fail("#1323 lagging previous-lap GET jumped +1 lap", gl, 0x2800u);
    }
    fake_mmio_get = (RING + 0x8000u) & 0x0FFFFFFFu; /* > PUT (0x3000) -> previous lap 0x8000 */
    {
        u32 gl = gp_glin();
        if (gl != 0x8000u) fail("in-ring previous-lap progress mismatch", gl, 0x8000u);
    }
    fake_mmio_get = (RING + 0x1000u) & 0x0FFFFFFFu; /* <= PUT (0x3000) -> current lap 0x11000 */
    {
        u32 gl = gp_glin();
        if (gl != 0x11000u) fail("in-ring current-lap progress mismatch", gl, 0x11000u);
    }

    /* 6. #1285: gp_margin_ok() fail-closed on gok==0, 4 GB u32 wraparound, 8 KB margin & ring guard. */
    {
        const u32 M8K = 8192u;
        /* (a) gok == 0 (pbj_gpos_checked() failed) -> MUST fail closed even with ample margin */
        if (gp_margin_ok(0x00004000u, 0x00008000u, 0x00001000u, RSZ, M8K, 0u, 0u) != 0u)
            fail("gok==0 must fail closed", 1u, 0u);
        /* (b) 4 GB wrap: glin=0xFFFFF000, slin=0x00002000 (+12 KB >= 8 KB), put=0x00005000 -> PASS */
        if (gp_margin_ok(0x00002000u, 0x00005000u, 0xFFFFF000u, RSZ, M8K, 0u, 1u) != 1u)
            fail("4GB wrap +12KB margin should pass", 0u, 1u);
        /* (c) 4 GB wrap: glin=0xFFFFF000, slin=0x00000800 (+6 KB < 8 KB) -> FAIL */
        if (gp_margin_ok(0x00000800u, 0x00005000u, 0xFFFFF000u, RSZ, M8K, 0u, 1u) != 0u)
            fail("4GB wrap +6KB < 8KB margin must fail", 1u, 0u);
        /* (d) GPU already passed slot: glin=0x00002000, slin=0x00001000 (-4 KB) -> FAIL */
        if (gp_margin_ok(0x00001000u, 0x00005000u, 0x00002000u, RSZ, M8K, 0u, 1u) != 0u)
            fail("passed slot must fail", 1u, 0u);
        /* (e) 4 GB wrap ring overflow: put_lin - slin + margin >= RSZ -> FAIL */
        if (gp_margin_ok(0xFFFF8000u, 0x00007000u, 0xFFFF0000u, RSZ, M8K, 0u, 1u) != 0u)
            fail("4GB wrap ring-full guard must fail", 1u, 0u);
    }

    /* 7. #1381: pbj_seen() must never advance pbj_plast past put_lin under heavy wraps (GET > PUT). */
    reset_state(RING, RSZ, RING + 0x2000u);
    for (u32 w = 0; w < 5u; w++) {
        fake_dev[0] = RING + 0xF000u; pbj_track(PBJ_DEV);
        fake_dev[0] = RING + 0x1000u; pbj_track(PBJ_DEV);
    }
    {
        u32 put_lin = pbj_lap + (fake_dev[0] - fake_dev[4]);
        pbj_plast = put_lin - 0x400u;
        pbj_seen(PBJ_DEV, RING + 0xF800u);
        if ((s32)(pbj_plast - put_lin) > 0)
            fail("#1381 pbj_seen advanced pbj_plast past put_lin (GET > PUT)", pbj_plast, put_lin);
        pbj_seen(PBJ_DEV, RING + 0x1400u);
        if ((s32)(pbj_plast - put_lin) > 0)
            fail("#1381 pbj_seen overshot put_lin on wrapped ring", pbj_plast, put_lin);
    }

    /* 8. #1381: pbj_free() enforces >= 16-byte safety margin past c->rlin (0 for 0..15, 1 for >= 16). */
    reset_state(RING, RSZ, RING + 0x4000u);
    pbj_c[0].rva  = RING + 0x2000u;
    pbj_c[0].rlin = 0x00002000u;
    for (u32 d = 0u; d < 16u; d++) {
        pbj_plast = pbj_c[0].rlin + d;
        fake_glin_val = pbj_plast;
        if (pbj_free(PBJ_DEV, 0u) != 0u)
            fail("#1381 pbj_free allowed reuse with delta < 16", d, 0u);
    }
    pbj_plast = pbj_c[0].rlin + 16u;
    fake_glin_val = pbj_plast;
    if (pbj_free(PBJ_DEV, 0u) != 1u)
        fail("#1381 pbj_free rejected reuse at delta == 16", 0u, 1u);

    /* 9. #1381: pbj_commit_rlin() assigns pbj_lap when rva is within 64 B ahead of dev[0]. */
    reset_state(RING, RSZ, RING + 0xF000u);
    fake_dev[0] = RING + 0x1000u; pbj_track(PBJ_DEV);
    for (u32 ahead = 4u; ahead <= 64u; ahead += 4u) {
        u32 rva = fake_dev[0] + ahead;
        u32 got = pbj_commit_rlin(PBJ_DEV, rva);
        u32 want = pbj_lap + (rva - fake_dev[4]);
        if (got != want)
            fail("#1381 pbj_commit_rlin wrong lap for rva ahead of dev[0]", got, want);
    }
    {
        u32 far_rva = fake_dev[0] + 0x2000u;
        u32 got = pbj_commit_rlin(PBJ_DEV, far_rva);
        u32 want = pbj_lapprev + (far_rva - fake_dev[4]);
        if (got != want)
            fail("#1381 pbj_commit_rlin should use pbj_lapprev for far >dev[0] rva", got, want);
    }

    /* 10. #1382: branchless gp_arm_state_ok() & gp_arm_vp_ok() reject dirty/in-draw/bad-VS/stride/OOB viewport. */
    if (gp_arm_state_ok(0u, 0u, 2, 1u, 12u) != 1u) fail("#1382 valid state rejected", 0u, 1u);
    if (gp_arm_state_ok(0x47Fu, 0u, 2, 1u, 12u) != 0u) fail("#1382 dirty D8 not rejected", 1u, 0u);
    if (gp_arm_state_ok(0u, 0x800u, 2, 1u, 12u) != 0u) fail("#1382 in-draw DC not rejected", 1u, 0u);
    if (gp_arm_state_ok(0u, 0u, -1, 1u, 12u) != 0u) fail("#1382 cur_vs<0 not rejected", 1u, 0u);
    if (gp_arm_state_ok(0u, 0u, 2, 0u, 12u) != 0u) fail("#1382 uncached VS not rejected", 1u, 0u);
    if (gp_arm_state_ok(0u, 0u, 2, 1u, 8u) != 0u) fail("#1382 stride<12 not rejected", 1u, 0u);
    if (gp_arm_vp_ok(0u, 0u, 1280u, 720u, 1280u, 720u, 1280u, 720u) != 1u) fail("#1382 valid vp rejected", 0u, 1u);
    if (gp_arm_vp_ok(100u, 0u, 1200u, 720u, 1280u, 720u, 1280u, 720u) != 0u) fail("#1382 vp>cw not rejected", 1u, 0u);
    if (gp_arm_vp_ok(0u, 100u, 1280u, 700u, 1280u, 720u, 1280u, 720u) != 0u) fail("#1382 vp>ch not rejected", 1u, 0u);
    if (gp_arm_vp_ok(0u, 0u, 1280u, 720u, 1280u, 720u, 640u, 720u) != 0u) fail("#1382 vp>zw not rejected", 1u, 0u);
    if (gp_arm_vp_ok(0u, 0u, 1280u, 720u, 1280u, 720u, 1280u, 480u) != 0u) fail("#1382 vp>zh not rejected", 1u, 0u);

    return 0;
}
`
	tmp := t.TempDir()
	cpath := filepath.Join(tmp, "pbj_gpos_test.c")
	epath := filepath.Join(tmp, "pbj_gpos_test.exe")
	if err := os.WriteFile(cpath, []byte(harness), 0o644); err != nil {
		t.Fatal(err)
	}
	if out, err := exec.Command("gcc", "-O2", "-Wall", "-Wextra", "-Werror", cpath, "-o", epath).CombinedOutput(); err != nil {
		t.Fatalf("gcc failed: %v\n%s", err, out)
	}
	if out, err := exec.Command(epath).CombinedOutput(); err != nil {
		t.Fatalf("pbj_gpos_test failed: %v\n%s", err, out)
	}
}
