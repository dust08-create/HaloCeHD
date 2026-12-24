package hosttest

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func TestGPUPreemptPackRoundTrip(t *testing.T) {
	if _, err := exec.LookPath("gcc"); err != nil {
		t.Skip("gcc not on PATH")
	}
	hdr, err := os.ReadFile(filepath.Join("..", "..", "src", "gpu_preempt.h"))
	if err != nil {
		t.Fatalf("read gpu_preempt.h: %v", err)
	}
	src, err := os.ReadFile(filepath.Join("..", "..", "src", "gpu_preempt.c"))
	if err != nil {
		t.Fatalf("read gpu_preempt.c: %v", err)
	}
	s := string(src)
	const beg, end = "/* GP_PACK_BEGIN */", "/* GP_PACK_END */"
	i0 := strings.Index(s, beg)
	i1 := strings.Index(s, end)
	if i0 < 0 || i1 < 0 || i1 <= i0 {
		t.Fatalf("GP_PACK markers not found in src/gpu_preempt.c")
	}
	block := s[i0 : i1+len(end)]

	harness := `
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
typedef uint32_t u32;
typedef uint16_t u16;
typedef uint8_t  u8;
typedef int32_t  s32;
` + string(hdr) + `
` + block + `
static void test_case(struct gp_raw_slot in) {
    struct gp_slot pk;
    struct gp_raw_slot out;
    memset(&pk, 0, sizeof pk);
    memset(&out, 0, sizeof out);
    if (!gp_pack_slot(&pk, &in)) {
        fprintf(stderr, "gp_pack_slot unexpectedly failed\n");
        exit(1);
    }
    gp_unpack_slot(&out, &pk);
    if (out.rs_zen != !!in.rs_zen || out.rs_zwrite != !!in.rs_zwrite ||
        out.rs_ablend != !!in.rs_ablend || out.rs_atest != !!in.rs_atest ||
        out.rs_fog != !!in.rs_fog || out.rs_sen != !!in.rs_sen ||
        out.rs_poff_en != !!in.rs_poff_en || out.ps_has != !!in.ps_has ||
        out.rs_ff != in.rs_ff || out.rs_cwrite != in.rs_cwrite ||
        out.rs_zfunc != in.rs_zfunc || out.rs_cull != in.rs_cull ||
        out.vs_start != in.vs_start || out.strm0_stride != in.strm0_stride ||
        out.strm0_off != in.strm0_off || out.ps_texmodes != in.ps_texmodes ||
        out.rs_poff_scale != in.rs_poff_scale || out.rs_poff_bias != in.rs_poff_bias ||
        out.frame16 != in.frame16 || out.gen8 != in.gen8 ||
        out.used != !!in.used || out.fidx != (in.fidx & 3u) || out.tag != (in.tag & 0x1Fu)) {
        fprintf(stderr, "round-trip mismatch!\n");
        exit(2);
    }
}
int main(void) {
    _Static_assert(sizeof(struct gp_slot) == 32u, "gp_slot must be 32 B");
    _Static_assert(sizeof(struct gp_frame_snap) == 128u, "gp_frame_snap must be 128 B");
    _Static_assert(GP_MAX_SLOTS * sizeof(struct gp_slot) + GP_FSNAP_MAX * sizeof(struct gp_frame_snap) + GP_MAX_ACTIVE * 12u <= 3072u, "total BSS <= 3 KB");

    struct gp_raw_slot a = {
        .rs_zen = 1, .rs_zwrite = 1, .rs_ablend = 0, .rs_atest = 1,
        .rs_fog = 1, .rs_sen = 0, .rs_poff_en = 1, .ps_has = 1,
        .rs_ff = 0x900u, .rs_cwrite = 0x01010101u, .rs_zfunc = 0x203u, .rs_cull = 0x901u,
        .vs_start = 120u, .strm0_stride = 56u, .strm0_off = 0x01234560u,
        .ps_texmodes = 0x00008421u, .rs_poff_scale = 0x3F800000u, .rs_poff_bias = 0x40000000u,
        .frame16 = 0xBEEFu, .gen8 = 0x5Au, .used = 0, .fidx = 3u, .tag = 21u
    };
    test_case(a);

    struct gp_raw_slot b = {
        .rs_zen = 0, .rs_zwrite = 0, .rs_ablend = 1, .rs_atest = 0,
        .rs_fog = 0, .rs_sen = 1, .rs_poff_en = 0, .ps_has = 0,
        .rs_ff = 0x901u, .rs_cwrite = 0x00010001u, .rs_zfunc = 0x207u, .rs_cull = 0u,
        .vs_start = 0u, .strm0_stride = 252u, .strm0_off = 0x03FFFFFCu,
        .ps_texmodes = 0u, .rs_poff_scale = 0u, .rs_poff_bias = 0u,
        .frame16 = 0x0001u, .gen8 = 0xFFu, .used = 1u, .fidx = 2u, .tag = 31u
    };
    test_case(b);

    /* Non-4-byte-aligned stride or invalid zfunc/cull must fail closed. */
    struct gp_slot pk;
    struct gp_raw_slot bad = a;
    bad.strm0_stride = 14u;
    if (gp_pack_slot(&pk, &bad)) { fprintf(stderr, "expected fail on non-4B stride\n"); exit(3); }
    bad = a; bad.rs_zfunc = 0x208u;
    if (gp_pack_slot(&pk, &bad)) { fprintf(stderr, "expected fail on invalid zfunc\n"); exit(4); }
    bad = a; bad.rs_cull = 0x902u;
    if (gp_pack_slot(&pk, &bad)) { fprintf(stderr, "expected fail on invalid cull\n"); exit(5); }

    /* Verify format codes GS_LIN_A8R8G8B8=0x12 and GS_LIN_D24S8=0x2E */
    float zs = 0.0f;
    if (gp_nv_col_fmt(0x12u) != 0x08u || gp_nv_z_fmt(0x2Eu, &zs) != 0x20u || zs < 16777214.0f) {
        fprintf(stderr, "format decode check failed\n");
        exit(6);
    }
    return 0;
}
`
	tmp := t.TempDir()
	cpath := filepath.Join(tmp, "gp_test.c")
	epath := filepath.Join(tmp, "gp_test.exe")
	if err := os.WriteFile(cpath, []byte(harness), 0o644); err != nil {
		t.Fatal(err)
	}
	if out, err := exec.Command("gcc", "-O2", "-Wall", "-Wextra", "-Werror", cpath, "-o", epath).CombinedOutput(); err != nil {
		t.Fatalf("gcc failed: %v\n%s", err, out)
	}
	if out, err := exec.Command(epath).CombinedOutput(); err != nil {
		t.Fatalf("gp_test failed: %v\n%s", err, out)
	}
}
