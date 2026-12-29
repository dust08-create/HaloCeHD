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
    /* col 0 (forward) */
    nd[1] = cy * cp;
    nd[2] = sy * cp;
    nd[3] = -sp;
    /* col 1 (left) */
    nd[4] = cy * sp * sr - sy * cr;
    nd[5] = sy * sp * sr + cy * cr;
    nd[6] = cp * sr;
    /* col 2 (up) */
    nd[7] = cy * sp * cr + sy * sr;
    nd[8] = sy * sp * cr - cy * sr;
    nd[9] = cp * cr;
    /* pos */
    nd[10] = px; nd[11] = py; nd[12] = pz;
}

/* Compose Halo column-major nodes: out = parent * rel (both scale=1). */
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

static float max_vec3_err(const float a[3], const float b[3])
{
    float e0 = fabsf(a[0] - b[0]), e1 = fabsf(a[1] - b[1]), e2 = fabsf(a[2] - b[2]);
    float m = e0 > e1 ? e0 : e1;
    return e2 > m ? e2 : m;
}

/* (a) Canonical alpha = frac monotonic across 37 / 45 / 53 / 60 / 24 FPS and exact 1.0f at locked 30 FPS. */
static void test_variable_fps_timeline(void)
{
    const float rates[5] = { 37.0f, 45.0f, 53.0f, 60.0f, 24.0f };
    int r, f;
    /* Locked 30 FPS: exact 1.0f bit-for-bit pass-through */
    {
        ip2_clock_t ck;
        memset(&ck, 0, sizeof ck);
        for (f = 0; f < 60; f++) {
            float a = ip2_step_alpha(&ck, 33333u, 1u, 1u);
            chk("locked30_exact_one", a == 1.0f);
        }
    }
    /* Unlocked 37 / 45 / 53 / 60 / 24 FPS: strictly non-decreasing t_render = (T-1) + alpha */
    for (r = 0; r < 5; r++) {
        ip2_clock_t ck;
        double sim_acc = 0.0;
        double prev_tr = -1.0;
        u32 dt_us = (u32)(1000000.0 / (double)rates[r] + 0.5);
        memset(&ck, 0, sizeof ck);
        ck.tick_seq = 100u;
        for (f = 0; f < 240; f++) {
            sim_acc += (double)dt_us / 33333.333333;
            u32 nticks = (u32)floor(sim_acc);
            sim_acc -= (double)nticks;
            float a = ip2_step_alpha(&ck, dt_us, nticks, 0u);
            double tr = (double)(ck.tick_seq - 1u) + (double)a;
            chk("alpha_bounds", a >= 0.0f && a <= 1.0f);
            if (f > 0) chk("t_render_monotonic", tr + 1e-5 >= prev_tr);
            prev_tr = tr;
        }
    }
    /* Same-tick downward jitter clamped monotonically; tick advance/reset resets cleanly */
    {
        ip2_clock_t ck;
        float a0, a1, a2, a3;
        memset(&ck, 0, sizeof ck);
        a0 = ip2_sync_alpha(&ck, 500u, 0.72f, 0u);
        a1 = ip2_sync_alpha(&ck, 500u, 0.40f, 0u); /* downward jitter on same tick */
        a2 = ip2_sync_alpha(&ck, 501u, 0.15f, 0u); /* next tick: t_render 500.15 >= 499.72 */
        a3 = ip2_sync_alpha(&ck, 10u,  0.25f, 0u); /* map load / checkpoint tick reset */
        chk("jitter_clamped", fabsf(a0 - 0.72f) < 1e-6f && fabsf(a1 - 0.72f) < 1e-6f);
        chk("tick_advance_clean", fabsf(a2 - 0.15f) < 1e-6f);
        chk("tick_reset_clean", fabsf(a3 - 0.25f) < 1e-6f);
    }
}

/* (b) 3D banking/pitching Pelican + Warthog SE(3) rigid parent delta & 4P observer camera lock. */
static void test_se3_pelican_and_warthog(void)
{
    const float alphas[4] = { 0.0f, 0.31f, 0.50f, 0.87f };
    int ai, s;
    for (ai = 0; ai < 4; ai++) {
        float a = alphas[ai];
        /* Case 1: b30 Pelican swooping, 45 deg banking + 25 deg pitch + 30 deg yaw + fast translation */
        float pel_prev[13], pel_cur[13], pel_blend[13];
        ip2_xform_t xb, xc, dM;
        make_node(pel_prev, 0.20f,  0.10f, -0.35f, 120.0f, -45.0f, 38.0f);
        make_node(pel_cur,  0.72f,  0.54f,  0.44f, 121.4f, -43.9f, 36.8f);
        ip_node(pel_blend, pel_prev, pel_cur, a);
        ip2_node_to_xform(&xb, pel_blend);
        ip2_node_to_xform(&xc, pel_cur);
        ip2_se3_delta(&dM, &xb, &xc);

        /* 4 seated passengers in Pelican troop bay at large 3D lever arms + rotated seat orientations */
        for (s = 0; s < 4; s++) {
            float m_rel[13], m_child_cur[13], m_child_final[13], m_expected[13];
            float sx = -2.8f + (float)s * 0.75f;
            float sy = (s & 1) ? 1.15f : -1.15f;
            float sz = -0.65f;
            make_node(m_rel, (s & 1) ? -1.5707963f : 1.5707963f, 0.08f * (float)s, -0.05f * (float)s, sx, sy, sz);
            mul_node(m_child_cur, pel_cur, m_rel);
            mul_node(m_expected, pel_blend, m_rel);
            ip2_apply_node(m_child_final, &dM, m_child_cur);
            chk("pelican_child_se3_exact", max_node_err(m_child_final, m_expected) < 1e-4f);

            /* Observer camera rigidly anchored to each seated passenger */
            {
                float local_pos[3] = { sx + 0.1f, sy, sz + 0.55f };
                float local_fwd[3] = { 0.8f, 0.6f, 0.0f };
                float local_up[3]  = { 0.0f, 0.0f, 1.0f };
                ip2_cam_t cam_cur, cam_exp;
                ip2_apply_vec3(cam_cur.pos, xc.r, local_pos);
                cam_cur.pos[0] += xc.p[0]; cam_cur.pos[1] += xc.p[1]; cam_cur.pos[2] += xc.p[2];
                ip2_apply_vec3(cam_cur.fwd, xc.r, local_fwd);
                ip2_apply_vec3(cam_cur.up,  xc.r, local_up);

                ip2_apply_vec3(cam_exp.pos, xb.r, local_pos);
                cam_exp.pos[0] += xb.p[0]; cam_exp.pos[1] += xb.p[1]; cam_exp.pos[2] += xb.p[2];
                ip2_apply_vec3(cam_exp.fwd, xb.r, local_fwd);
                ip2_apply_vec3(cam_exp.up,  xb.r, local_up);

                ip2_reanchor_cam(&cam_cur, &dM);
                chk("pelican_cam_pos_exact", max_vec3_err(cam_cur.pos, cam_exp.pos) < 1e-4f);
                chk("pelican_cam_fwd_exact", max_vec3_err(cam_cur.fwd, cam_exp.fwd) < 1e-4f);
                chk("pelican_cam_up_exact",  max_vec3_err(cam_cur.up,  cam_exp.up)  < 1e-4f);
            }
        }

        /* Case 2: Warthog high-speed 45 deg banking turn + hill pitch with driver, gunner & turret */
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

/* (c) 0 B RAM allocated in main menu (map_type == 2) and locked 30 FPS (locked30 == 1). */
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

    /* Lifecycle: menu (0 B) -> 60 FPS gameplay (allocated) -> 30 FPS toggle (released -> 0 B) -> menu (0 B) */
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
    test_variable_fps_timeline();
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

	/* (d) Pentium III ISA verification: i686-elf-gcc -march=pentium3 -Os -mno-sse2 -> 0 __udivdi3, 0 SSE2. */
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
