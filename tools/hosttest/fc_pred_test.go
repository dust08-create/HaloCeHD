package hosttest

import (
	"bytes"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

// #1206 Slice 6a: host unit test compiling the real src/fctx.c runtime
// (with H7_FCTX_HOSTTEST) to verify fc_pred multi-horizon camera & player-movement
// prediction, rotation/teleport/frame-gap cut suppression, mirror/split isolation,
// recovery after cut, and fc_pred_extrap_rows() delegation for seam_pf.c.
const fcPredDriver = `
#define H7_FCTX_HOSTTEST 1
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include <math.h>
#include "hal/proj.h"

static uint16_t host_players;
static uint32_t host_win_words, host_frame_no;
static float host_cam[9];   /* pos[3], fwd[3], up[3] */
static float host_fr[15];   /* 5 frustum corners */
static proj_view_t host_pv;
static uint32_t host_pv_ok;

#define FC_RD16(a) (((a) == 0x24u || (a) == 0x1024u) ? host_players : (uint16_t)0u)
#define FC_RD32(a) ((a) == 0x2FC6C0u ? host_win_words : (a) == 0x1F8C70u ? host_frame_no : (a) == 0x2FAD20u ? 0x1000u : 0u)
#define FC_F(a)    ((a) == 0x2FC6C8u ? host_cam : host_fr)

uint32_t proj_view(proj_view_t *out) {
	*out = host_pv;
	return host_pv_ok;
}

#include "fctx.c"

static int fails;
static void check_i(const char *n, uint32_t got, uint32_t want) {
	if (got != want) { printf("FAIL %s got=%u want=%u\n", n, got, want); fails++; }
}
static void check_f(const char *n, float got, float want, float eps) {
	float d = got - want;
	if (d < 0.0f) d = -d;
	if (d > eps) { printf("FAIL %s got=%f want=%f\n", n, (double)got, (double)want); fails++; }
}

static void step_win(uint32_t frame, uint16_t mirror, uint16_t idx, float px, float py, float pz, float fx, float fy, float fz) {
	host_frame_no = frame;
	host_win_words = ((uint32_t)idx << 16) | (uint32_t)mirror;
	host_cam[0] = px; host_cam[1] = py; host_cam[2] = pz;
	host_cam[3] = fx; host_cam[4] = fy; host_cam[5] = fz;
	host_cam[6] = 0.0f; host_cam[7] = 0.0f; host_cam[8] = 1.0f;
	host_pv.pos[0] = px; host_pv.pos[1] = py; host_pv.pos[2] = pz;
	host_pv.fwd[0] = fx; host_pv.fwd[1] = fy; host_pv.fwd[2] = fz;
	host_pv.up[0] = 0.0f; host_pv.up[1] = 0.0f; host_pv.up[2] = 1.0f;
	host_pv.right[0] = fy; host_pv.right[1] = -fx; host_pv.right[2] = 0.0f;
	host_pv_ok = mirror ? 0 : 1;
	fc_window();
}

static void mk_R(float R[4][4], float fx, float fy, float fz, float tx) {
	memset(R, 0, 16 * sizeof(float));
	R[0][0] = 1.0f; R[1][1] = 1.0f; R[2][2] = 1.0f;
	R[3][0] = fx; R[3][1] = fy; R[3][2] = fz; R[3][3] = tx;
}

int main(void) {
	float R0[4][4], R1[4][4], Rout[4][4];
	float a = 0.2f; /* ~11.46 deg */
	float ca = (float)cos((double)a), sa = (float)sin((double)a);
	float c45 = 0.70710678f, s45 = 0.70710678f;

	host_players = 1u;
	/* Frustum corners in front along +X for fc_half_tan() */
	host_fr[0] = 0.0f; host_fr[1] = 0.0f; host_fr[2] = 0.0f;
	host_fr[3] = 10.0f; host_fr[4] =  5.0f; host_fr[5] =  3.0f;
	host_fr[6] = 10.0f; host_fr[7] = -5.0f; host_fr[8] =  3.0f;
	host_fr[9] = 10.0f; host_fr[10] =  5.0f; host_fr[11] = -3.0f;
	host_fr[12] = 10.0f; host_fr[13] = -5.0f; host_fr[14] = -3.0f;

	/* Frame 1: initial sample (valid=0, cut=0) */
	step_win(1u, 0u, 0u, 0.0f, 0.0f, 0.0f, 1.0f, 0.0f, 0.0f);
	check_i("f1_valid", fc_pred.valid, 0u);
	check_i("f1_cut", fc_pred.cut, 0u);
	mk_R(R0, 1.0f, 0.0f, 0.0f, 0.0f);
	check_i("r0_first", fc_pred_extrap_rows(R0, 1u, 33333u, Rout), 0u);
	check_f("r0_tx", Rout[3][3], 0.0f, 1e-4f);

	/* 1. Player translation (+0.2 X, +0.1 Y per frame) */
	step_win(2u, 0u, 0u, 0.2f, 0.1f, 0.0f, 1.0f, 0.0f, 0.0f);
	check_i("f2_valid", fc_pred.valid, 1u);
	check_i("f2_cut", fc_pred.cut, 0u);
	check_f("f2_vx", fc_pred.vel_pos[0], 0.2f, 1e-4f);
	check_f("f2_vy", fc_pred.vel_pos[1], 0.1f, 1e-4f);
	check_f("f2_n1x", fc_pred.pos_n1[0], 0.4f, 1e-4f);
	check_f("f2_n2x", fc_pred.pos_n2[0], 0.6f, 1e-4f);
	check_f("f2_kf", fc_pred.kf_med, 250000.0f / 33333.0f, 1e-3f);
	check_f("f2_medx", fc_pred.pos_med[0], 0.2f + (250000.0f / 33333.0f) * 0.2f, 1e-3f);

	/* 2. Combined rotation + movement + fc_pred_extrap_rows (and kf cap at <= 12.0f) */
	step_win(3u, 0u, 0u, 0.4f, 0.2f, 0.0f, ca, sa, 0.0f);
	check_i("f3_valid", fc_pred.valid, 1u);
	check_i("f3_cut", fc_pred.cut, 0u);
	check_f("f3_vx", fc_pred.vel_pos[0], 0.2f, 1e-4f);
	check_f("f3_vf_y", fc_pred.vel_fwd[1], sa, 1e-4f);
	mk_R(R1, ca, sa, 0.0f, 1.0f);
	check_i("r1_cont", fc_pred_extrap_rows(R1, 2u, 10000u, Rout), 1u);
	check_f("r1_kf_cap", fc_pred.kf_med, 12.0f, 1e-4f);
	check_f("r1_tx", Rout[3][3], 13.0f, 1e-3f); /* 1.0 + 12 * (1.0 - 0.0) */

	/* 5. Mirror window & split-screen idx > 0 must NOT corrupt primary history */
	step_win(3u, 1u, 0u, 99.0f, 99.0f, 0.0f, -1.0f, 0.0f, 0.0f);
	step_win(3u, 0u, 1u, 88.0f, 88.0f, 0.0f, -1.0f, 0.0f, 0.0f);
	check_f("mirror_keep_x", fc_pred.pos[0], 0.4f, 1e-4f);
	check_i("mirror_keep_valid", fc_pred.valid, 1u);

	/* 3. Angular cut (> 25.8 deg: 45 deg turn in 1 frame) */
	step_win(4u, 0u, 0u, 0.6f, 0.3f, 0.0f, c45, -s45, 0.0f);
	check_i("cut_ang_valid", fc_pred.valid, 0u);
	check_i("cut_ang_flag", fc_pred.cut, 1u);
	check_f("cut_ang_kf", fc_pred.kf_med, 0.0f, 1e-4f);
	check_f("cut_ang_vx", fc_pred.vel_pos[0], 0.0f, 1e-4f);
	mk_R(R0, c45, -s45, 0.0f, 5.0f);
	check_i("r_cut_ret", fc_pred_extrap_rows(R0, 3u, 33333u, Rout), 0u);
	check_f("r_cut_tx", Rout[3][3], 5.0f, 1e-4f);

	/* 6. Recovery after angular cut */
	step_win(5u, 0u, 0u, 0.8f, 0.3f, 0.0f, c45, -s45, 0.0f);
	check_i("recov_valid", fc_pred.valid, 1u);
	check_i("recov_cut", fc_pred.cut, 0u);
	check_f("recov_vx", fc_pred.vel_pos[0], 0.2f, 1e-4f);

	/* 4. Position teleport (> 4.0 world units in 1 frame, unchanged fwd) */
	step_win(6u, 0u, 0u, 10.0f, 0.3f, 0.0f, c45, -s45, 0.0f);
	check_i("tele_valid", fc_pred.valid, 0u);
	check_i("tele_cut", fc_pred.cut, 1u);
	check_f("tele_kf", fc_pred.kf_med, 0.0f, 1e-4f);
	check_f("tele_vx", fc_pred.vel_pos[0], 0.0f, 1e-4f);

	/* Recovery after teleport */
	step_win(7u, 0u, 0u, 10.2f, 0.3f, 0.0f, c45, -s45, 0.0f);
	check_i("tele_recov_valid", fc_pred.valid, 1u);
	check_i("tele_recov_cut", fc_pred.cut, 0u);

	/* 7. Frame-skip df == 2 must halve row delta so out_R does not double-extrapolate */
	mk_R(R1, c45, -s45, 0.0f, 7.0f);
	check_i("r_df2_cont", fc_pred_extrap_rows(R1, 5u, 10000u, Rout), 1u);
	/* prev tx=5.0 at frame 3, cur tx=7.0 at frame 5 -> 1.0/frame * kf(12.0) = +12.0 -> 19.0 */
	check_f("r_df2_tx", Rout[3][3], 19.0f, 1e-3f);

	if (fails) return 1;
	puts("ok");
	return 0;
}
`

func TestFcPred(t *testing.T) {
	repo := filepath.Join("..", "..")
	incDir := filepath.Join(repo, "src")

	cc := os.Getenv("CC")
	if cc == "" {
		cc = "gcc"
	}
	if _, err := exec.LookPath(cc); err != nil {
		t.Skipf("no host C compiler (%s): %v", cc, err)
	}

	dir := t.TempDir()
	cpath := filepath.Join(dir, "fc_pred_driver.c")
	if err := os.WriteFile(cpath, []byte(fcPredDriver), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "fc_pred_driver")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	args := []string{
		"-O2", "-std=c11", "-Wall", "-Wextra", "-Werror",
		"-Wconversion", "-Wswitch-enum", "-I", incDir,
		cpath, "-o", exe, "-lm",
	}
	if out, err := exec.Command(cc, args...).CombinedOutput(); err != nil {
		t.Fatalf("compile failed: %v\n%s", err, out)
	}
	var out, errb bytes.Buffer
	cmd := exec.Command(exe)
	cmd.Stdout, cmd.Stderr = &out, &errb
	if err := cmd.Run(); err != nil {
		t.Fatalf("run failed: %v\nstdout:\n%s\nstderr:\n%s", err, out.String(), errb.String())
	}
	if got := strings.TrimSpace(strings.ReplaceAll(out.String(), "\r\n", "\n")); got != "ok" {
		t.Errorf("output = %q, want %q", got, "ok")
	}
}
