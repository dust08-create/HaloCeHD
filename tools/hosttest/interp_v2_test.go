package hosttest

import (
	"bytes"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
	"testing"
)

func TestInterpV2AllVehiclesVariableFPSAndISA(t *testing.T) {
	incDir := filepath.Join("..", "..", "src")
	driver := `
#define H7_INTERP_HOSTTEST 1
#define H7_MEMORY_HOSTTEST 1
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "memory.c"
#include "interp.c"

static int fails;
static void chk(const char *name, int cond)
{
    if (!cond) {
        fprintf(stderr, "FAIL %s\n", name);
        fails++;
    }
}

/* Build orthonormal column-major Halo node (scale=1, fwd=col0, left=col1, up=col2, pos) from Euler ZYX (yaw, pitch, roll). */
static void make_node(float nd[13], float yaw, float pitch, float roll, float px, float py, float pz)
{
    float cy = cosf(yaw),   sy = sinf(yaw);
    float cp = cosf(pitch), sp = sinf(pitch);
    float cr = cosf(roll),  sr = sinf(roll);
    nd[0] = 1.0f;
    nd[1] = cy * cp;  nd[2] = sy * cp;  nd[3] = -sp;
    nd[4] = cy * sp * sr - sy * cr; nd[5] = sy * sp * sr + cy * cr; nd[6] = cp * sr;
    nd[7] = cy * sp * cr + sy * sr; nd[8] = sy * sp * cr - cy * sr; nd[9] = cp * cr;
    nd[10] = px; nd[11] = py; nd[12] = pz;
}

static void mul_node(float out[13], const float p[13], const float rel[13])
{
    ip2_xform_t xp;
    ip2_node_to_xform(&xp, p);
    ip2_apply_node(out, &xp, rel);
}

static float max_node_err(const float a[13], const float b[13])
{
    float m = 0.0f;
    int i;
    for (i = 0; i < 13; i++) {
        float e = fabsf(a[i] - b[i]);
        if (e > m) m = e;
    }
    return m;
}

/* (a) Constant-lag alpha: locked 30 FPS exact 1.0f; 60 FPS 0.5/1.0; sub-60 & 1080I FIELD drops monotonic. */
static void test_constlag_alpha(void)
{
    ip2_lag_t lg;
    int f;
    /* Locked 30 FPS: exact 1.0f pass-through */
    memset(&lg, 0, sizeof lg);
    for (f = 0; f < 40; f++) {
        float a = ip2_constlag_alpha(&lg, 0.0f, 1.0f, 1u, 1u);
        chk("locked30_exact_one", a == 1.0f && lg.fmax == 0.0f);
    }

    /* 60 FPS steady (vblank = 0.5 ticks): frac alternates 0.0 / 0.5 -> alpha 0.5 / 1.0 (zero extra latency) */
    memset(&lg, 0, sizeof lg);
    /* Warm up fmax to 0.5 */
    (void)ip2_constlag_alpha(&lg, 0.5f, 0.5f, 1u, 0u);
    {
        double prev_tr = -1.0;
        u32 tick = 10u;
        for (f = 0; f < 60; f++) {
            float frac = (f & 1) ? 0.5f : 0.0f;
            if ((f & 1) == 0) tick++;
            float a = ip2_constlag_alpha(&lg, frac, 0.5f, 1u, 0u);
            double tr = (double)(tick - 1u) + (double)a;
            chk("fps60_exact_half_one", fabsf(a - ((f & 1) ? 1.0f : 0.5f)) < 1e-5f);
            if (f > 0) chk("fps60_uniform_step", fabs((tr - prev_tr) - 0.5) < 1e-4);
            prev_tr = tr;
        }
    }

    /* Mixed 60 / 45 / 30 / 24 FPS vblank drops (1, 2, 3 vblanks = 0.5, 1.0, 1.5 ticks): monotonic, zero bounce */
    {
        const u32 vbl_seq[12] = { 1, 1, 2, 1, 2, 3, 1, 1, 2, 1, 3, 1 };
        double gtime = 10.0, prev_tr = -1.0;
        memset(&lg, 0, sizeof lg);
        (void)ip2_constlag_alpha(&lg, 0.5f, 0.5f, 1u, 0u);
        for (f = 0; f < 48; f++) {
            double dt_t = 0.5 * (double)vbl_seq[f % 12];
            gtime += dt_t;
            u32 tick = (u32)floor(gtime);
            float frac = (float)(gtime - (double)tick);
            float a = ip2_constlag_alpha(&lg, frac, (float)dt_t, 1u, 0u);
            double tr = (double)(tick - 1u) + (double)a;
            chk("sub60_alpha_bounds", a >= 0.0f && a <= 1.0f);
            if (f > 0) chk("sub60_matches_display_dt", fabs((tr - prev_tr) - dt_t) < 1e-3);
            prev_tr = tr;
        }
    }
}

/* (b) Cutscene 30 Hz camera_set_animation (0x120A90 case 1) + Pelican sync: ZERO every-frame bounce! */
static void test_cutscene_pelican_camera_sync(void)
{
    ip2_lag_t lg;
    ip2_cam_slot_t cs;
    float pel_prev[13], pel_cur[13], pel_blend[13];
    float cam_off[3] = { -6.0f, 3.0f, 1.5f };
    int f;
    memset(&lg, 0, sizeof lg);
    memset(&cs, 0, sizeof cs);
    (void)ip2_constlag_alpha(&lg, 0.5f, 0.5f, 1u, 0u);

    /* Simulate 60 FPS over 30 Hz Pelican motion + integer-30 Hz camera_set_animation */
    make_node(pel_cur, 0.0f, 0.0f, 0.0f, 0.0f, 0.0f, 10.0f);
    for (f = 0; f < 40; f++) {
        u32 ticked = (u32)((f & 1) == 0);
        u32 nticks = ticked ? 1u : 0u;
        float frac = ticked ? 0.0f : 0.5f;
        float a = ip2_constlag_alpha(&lg, frac, 0.5f, 1u, 0u);
        float raw_cam[10], out_cam[10];
        if (ticked) {
            memcpy(pel_prev, pel_cur, sizeof pel_prev);
            make_node(pel_cur, 0.0f, 0.0f, 0.0f, pel_prev[10] + 1.2f, pel_prev[11] - 0.4f, pel_prev[12] - 0.1f);
        }
        /* 0x120A90 case 1 evaluates integer 30 Hz frame -> tracks pel_cur at 30 Hz */
        raw_cam[0] = pel_cur[10] + cam_off[0];
        raw_cam[1] = pel_cur[11] + cam_off[1];
        raw_cam[2] = pel_cur[12] + cam_off[2];
        raw_cam[3] = 1.0f; raw_cam[4] = 0.0f; raw_cam[5] = 0.0f;
        raw_cam[6] = 0.0f; raw_cam[7] = 0.0f; raw_cam[8] = 1.0f;
        raw_cam[9] = 1.22f;

        int blended_cam = ip2_cam_step(&cs, raw_cam, out_cam, a, ticked, nticks);
        const float *ren_cam = blended_cam ? out_cam : raw_cam;
        if (a < 1.0f) ip_node(pel_blend, pel_prev, pel_cur, a);
        else memcpy(pel_blend, pel_cur, sizeof pel_blend);

        /* After warmup tick (f >= 2), relative cam-to-Pelican offset must be IDENTICAL every frame (0.000 m bounce!) */
        if (f >= 2) {
            float ex = fabsf((ren_cam[0] - pel_blend[10]) - cam_off[0]);
            float ey = fabsf((ren_cam[1] - pel_blend[11]) - cam_off[1]);
            float ez = fabsf((ren_cam[2] - pel_blend[12]) - cam_off[2]);
            chk("cutscene_zero_pelican_bounce", ex < 1e-4f && ey < 1e-4f && ez < 1e-4f);
        }
    }

    /* Camera cut (> 4 wu jump) must suppress blending cleanly until next tick */
    {
        float cut_cam[10] = { 500.0f, 200.0f, 50.0f, 0.0f, 1.0f, 0.0f, 0.0f, 0.0f, 1.0f, 1.22f };
        float out_cam[10];
        int blended = ip2_cam_step(&cs, cut_cam, out_cam, 0.5f, 1u, 1u);
        chk("cutscene_cut_no_smear", blended == 0 && cs.cut == 1u);
    }
}

/* (c) 60 Hz gameplay observer stability (zero sawtooth shake) + (d) sub-60 FPS 2-tick span continuity. */
static void test_gameplay_observer_and_2tick_span(void)
{
    ip2_cam_slot_t cs;
    float prev_x = -1.0f;
    int f;
    memset(&cs, 0, sizeof cs);

    /* 60 Hz gameplay walking/driving: observer_update advances smoothly, ip2_cam_step must NEVER reverse */
    for (f = 0; f < 30; f++) {
        u32 ticked = (u32)((f & 1) == 0);
        float a = ticked ? 0.5f : 1.0f;
        float cam_x = (float)(f / 2) * 0.6f + (ticked ? 0.0f : 0.0f); /* 30 Hz step or smooth spring */
        float raw[10] = { cam_x, 0.0f, 1.7f, 1.0f, 0.0f, 0.0f, 0.0f, 0.0f, 1.0f, 1.22f };
        float out[10];
        int b = ip2_cam_step(&cs, raw, out, a, ticked, ticked ? 1u : 0u);
        float rx = b ? out[0] : raw[0];
        if (f >= 2) {
            chk("gameplay_cam_no_backward_shake", rx + 1e-5f >= prev_x);
            chk("gameplay_cam_uniform_step", fabsf((rx - prev_x) - 0.3f) < 1e-4f);
        }
        prev_x = rx;
    }

    /* 2-tick frame (20-29 FPS / 1080I FIELD hitch): camera spans [T-2, T], objects span [T-1, T].
     * With a = 0.5 (drawn time T - 0.5), camera fraction MUST be (0.5 + 2 - 1)/2 = 0.75 -> T - 0.5! */
    memset(&cs, 0, sizeof cs);
    {
        float c0[10] = { 10.0f, 0.0f, 0.0f, 1.0f, 0.0f, 0.0f, 0.0f, 0.0f, 1.0f, 1.22f }; /* T = 10 */
        float c2[10] = { 12.0f, 0.0f, 0.0f, 1.0f, 0.0f, 0.0f, 0.0f, 0.0f, 1.0f, 1.22f }; /* T = 12 (2 ticks: +2.0 wu) */
        float out[10];
        (void)ip2_cam_step(&cs, c0, out, 1.0f, 1u, 1u);
        /* Next frame ran 2 ticks (10 -> 11 -> 12): objects are at prev=11, cur=12, a=0.5 -> 11.5 wu. */
        int b = ip2_cam_step(&cs, c2, out, 0.5f, 1u, 2u);
        chk("two_tick_cam_matches_world", b == 1 && fabsf(out[0] - 11.5f) < 1e-4f);
    }
}

/* (e) 3D banking/pitching Pelican + Warthog SE(3) rigid parent delta (< 1e-4 pos & orientation). */
static void test_se3_pelican_and_warthog(void)
{
    const float alphas[4] = { 0.0f, 0.31f, 0.50f, 0.87f };
    int ai, s;
    for (ai = 0; ai < 4; ai++) {
        float a = alphas[ai];
        float pel_prev[13], pel_cur[13], pel_blend[13];
        ip2_xform_t xb, xc, dM;
        make_node(pel_prev, 0.20f,  0.10f, -0.35f, 120.0f, -45.0f, 38.0f);
        make_node(pel_cur,  0.72f,  0.54f,  0.44f, 121.4f, -43.9f, 36.8f);
        ip_node(pel_blend, pel_prev, pel_cur, a);
        ip2_node_to_xform(&xb, pel_blend);
        ip2_node_to_xform(&xc, pel_cur);
        ip2_se3_delta(&dM, &xb, &xc);

        for (s = 0; s < 4; s++) {
            float m_rel[13], m_child_cur[13], m_child_final[13], m_expected[13];
            make_node(m_rel, (s & 1) ? -1.5707963f : 1.5707963f, 0.08f * (float)s, -0.05f * (float)s,
                      -2.8f + (float)s * 0.75f, (s & 1) ? 1.15f : -1.15f, -0.65f);
            mul_node(m_child_cur, pel_cur, m_rel);
            mul_node(m_expected, pel_blend, m_rel);
            ip2_apply_node(m_child_final, &dM, m_child_cur);
            chk("pelican_child_se3_exact", max_node_err(m_child_final, m_expected) < 1e-4f);
        }

        {
            float hog_prev[13], hog_cur[13], hog_blend[13];
            float gun_rel[13], gun_cur[13], gun_final[13], gun_exp[13];
            make_node(hog_prev, -0.40f, 0.12f, -0.25f, 10.0f, 20.0f, 3.0f);
            make_node(hog_cur,   0.38f, 0.34f,  0.53f, 11.2f, 20.9f, 3.3f);
            ip_node(hog_blend, hog_prev, hog_cur, a);
            ip2_node_to_xform(&xb, hog_blend);
            ip2_node_to_xform(&xc, hog_cur);
            ip2_se3_delta(&dM, &xb, &xc);
            make_node(gun_rel, 0.90f, -0.15f, 0.0f, -1.45f, 0.0f, 1.35f);
            mul_node(gun_cur, hog_cur, gun_rel);
            mul_node(gun_exp, hog_blend, gun_rel);
            ip2_apply_node(gun_final, &dM, gun_cur);
            chk("warthog_gunner_se3_exact", max_node_err(gun_final, gun_exp) < 1e-4f);
        }
    }
}

/* (f) 0 B RAM allocated in main menu (map_type == 2) and locked 30 FPS (locked30 == 1). */
static void test_zero_ram_menu_and_30fps(void)
{
    mem_handle_t h = { 0 };
    mem_contract_t c;
    memset(&c, 0, sizeof c);
    c.req.owner_id = 0xC114u; c.req.align = 64u;
    c.req.min_bytes = 160u << 10; c.req.target_bytes = 160u << 10; c.req.max_bytes = 676u << 10;
    c.req.flags = (u16)(MEM_PRIO_DEFAULT | MEM_FLAG_USAGE_FLOOR);
    c.req.lifetime = (u8)MEM_LIFE_MAP; c.req.mem_class = (u8)MEM_CLASS_CPU;
    c.req.oom_policy = (u8)MEM_OOM_DEGRADE;
    c.profile = (u8)MEM_PROFILE_CONTINUOUS; c.zone = (u8)MEM_ZONE_GENERAL;

    chk("menu_inactive_60fps", ip2_want_active(1u, 2u, 0u) == 0u);
    chk("menu_inactive_30fps", ip2_want_active(1u, 2u, 1u) == 0u);
    chk("sp_inactive_30fps",   ip2_want_active(1u, 0u, 1u) == 0u);
    chk("mp_inactive_30fps",   ip2_want_active(1u, 1u, 1u) == 0u);
    chk("disabled_inactive",   ip2_want_active(0u, 0u, 0u) == 0u);
    chk("sp_active_60fps",     ip2_want_active(1u, 0u, 0u) == 1u);
    chk("mp_active_60fps",     ip2_want_active(1u, 1u, 0u) == 1u);

    chk("start_zero_bytes", mem_st_own.used_bytes == 0u);
    if (ip2_want_active(1u, 2u, 0u)) (void)mem_acquire(&c, &h);
    chk("menu_stays_zero_bytes", h.id == 0u && mem_st_own.used_bytes == 0u);
    if (ip2_want_active(1u, 0u, 0u)) chk("gameplay_acquires", mem_acquire(&c, &h) == (u32)MEM_ST_GRANTED);
    chk("gameplay_allocated", h.id != 0u && mem_st_own.used_bytes == (160u << 10));
    if (!ip2_want_active(1u, 0u, 1u) && h.id) mem_release(&h);
    chk("30fps_releases_to_zero", h.id == 0u && mem_st_own.used_bytes == 0u);
}

int main(void)
{
    test_constlag_alpha();
    test_cutscene_pelican_camera_sync();
    test_gameplay_observer_and_2tick_span();
    test_se3_pelican_and_warthog();
    test_zero_ram_menu_and_30fps();
    if (fails) return 1;
    printf("OK interp_v2\n");
    return 0;
}
`

	dir := t.TempDir()
	src := filepath.Join(dir, "interp_v2_driver.c")
	if err := os.WriteFile(src, []byte(driver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "interp_v2_driver")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	var tried strings.Builder
	built := ""
	for _, cc := range hostCCs() {
		env := append(os.Environ(), "PATH="+filepath.Dir(cc)+string(os.PathListSeparator)+os.Getenv("PATH"))
		args := []string{"-O2", "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", incDir, src, "-o", exe, "-lm"}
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
		t.Fatalf("host C compiler failed to build interp_v2 driver:\n%s", tried.String())
	}
	cmd := exec.Command(exe)
	var out, errb bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &errb
	if err := cmd.Run(); err != nil {
		t.Fatalf("driver (%s): %v\nstdout:\n%s\nstderr:\n%s", built, err, out.String(), errb.String())
	}
	if got := strings.TrimSpace(strings.ReplaceAll(out.String(), "\r\n", "\n")); got != "OK interp_v2" {
		t.Fatalf("output = %q, want %q", got, "OK interp_v2")
	}

	/* (g) Pentium III ISA verification: i686-elf-gcc -march=pentium3 -Os -mno-sse2 -> 0 __udivdi3, 0 SSE2. */
	crossCC, err := exec.LookPath("i686-elf-gcc")
	if err != nil {
		t.Skip("i686-elf-gcc not on PATH")
	}
	objdump, err := exec.LookPath("i686-elf-objdump")
	if err != nil {
		t.Skip("i686-elf-objdump not on PATH")
	}
	obj := filepath.Join(dir, "interp_p3.o")
	ccCmd := exec.Command(crossCC, "-m32", "-march=pentium3", "-Os", "-mno-sse2",
		"-DH7_INTERP_HOSTTEST", "-DH7_INTERP_ISA_CHECK", "-Wall", "-Wextra", "-Werror",
		"-I", incDir, "-c", filepath.Join(incDir, "interp.c"), "-o", obj)
	if cout, err := ccCmd.CombinedOutput(); err != nil {
		t.Fatalf("i686-elf-gcc failed: %v\n%s", err, cout)
	}
	disCmd := exec.Command(objdump, "-d", "-r", obj)
	disOut, err := disCmd.CombinedOutput()
	if err != nil {
		t.Fatalf("i686-elf-objdump failed: %v\n%s", err, disOut)
	}
	dis := string(disOut)
	for _, bad := range []string{"__udivdi3", "__divdi3", "__umoddi3", "__moddi3"} {
		if strings.Contains(dis, bad) {
			t.Fatalf("forbidden 64-bit libgcc helper %s found in interp.c PIII object", bad)
		}
	}
	sse2Re := regexp.MustCompile(`(?m)\b(addsd|subsd|mulsd|divsd|sqrtsd|movsd|movapd|movupd|movdqa|movdqu|cvtsi2sd|cvtsd2si|cvttsd2si|cvtss2sd|cvtsd2ss|ucomisd|comisd|xorpd|andpd|orpd|pxor\s+%xmm)\b`)
	if m := sse2Re.FindString(dis); m != "" {
		t.Fatalf("forbidden SSE2 instruction %q found in interp.c PIII object", m)
	}
}
