package hosttest

import (
	"bytes"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
	"testing"
)

// #1376 Slice 2: Production hosttests compiling the REAL HIZ_PYR_BEGIN..HIZ_PYR_END block
// from src/occ_raster.c and real src/memory.c:
//  1. TestHiZDownsampleBitExact: MMX occ_hiz_build_pyr vs pure-C ref over edge u16 values
//     (0x0000, 0x0001, 0x7FFF, 0x8000, 0xFFFE, 0xFFFF, gradients, checkerboards, random noise).
//  2. TestHiZConservativeParity: 50,000 randomized AABBs (1x1..256x144, edge & silhouette straddlers)
//     vs exact brute-force L0 scan -> 0 false hides & 0 false-visible early-outs.
//  3. TestHiZL3SkyTileCompatibility: L3 (32x18) byte-for-byte parity with legacy 8x8 tile reduction
//     and open-tile (min == 0) sky mask parity.
//  4. TestHiZPyrISACleanAndMemContract: i686-elf-gcc -m32 -march=pentium3 -O2/-Os -mno-sse2
//     (0 SSE2, 0 __udivdi3, real pminsw/pmaxsw/pshufw/emms) + occ_hiz_pyr 48 KiB 4KB-aligned
//     RELOCATABLE_CPU lifecycle (0 B menu -> active 48 KiB -> mem_need(48960) -> mem_map_end/release 0 B).

func buildHiZPyrHarness(t *testing.T, mode string) string {
	t.Helper()
	blk := extractMarkedBlock(t, filepath.Join("src", "occ_raster.c"), "/* HIZ_PYR_BEGIN", "/* HIZ_PYR_END */")
	return `
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef uint64_t u64;
typedef uint32_t u32;
typedef uint16_t u16;
typedef uint8_t  u8;
#define OW 256
#define OH 144
#define TS 8
#define TW (OW / TS)
#define TH (OH / TS)
#define HIZ_PYR_TEXELS 12240u

` + blk + `

static __attribute__((unused)) void ref_down2(const u16 *smn, const u16 *smx, u16 *dmn, u16 *dmx, int sw, int sh)
{
    int y, x, dw = sw >> 1, dh = sh >> 1;
    for (y = 0; y < dh; y++) {
        const u16 *r0n = smn + (y * 2) * sw, *r1n = r0n + sw;
        const u16 *r0x = smx + (y * 2) * sw, *r1x = r0x + sw;
        for (x = 0; x < dw; x++) {
            int sx = x * 2;
            u16 mn = r0n[sx];
            if (r0n[sx + 1] < mn) mn = r0n[sx + 1];
            if (r1n[sx]     < mn) mn = r1n[sx];
            if (r1n[sx + 1] < mn) mn = r1n[sx + 1];
            u16 mx = r0x[sx];
            if (r0x[sx + 1] > mx) mx = r0x[sx + 1];
            if (r1x[sx]     > mx) mx = r1x[sx];
            if (r1x[sx + 1] > mx) mx = r1x[sx + 1];
            dmn[y * dw + x] = mn;
            dmx[y * dw + x] = mx;
        }
    }
}

static __attribute__((unused)) void ref_build_pyr(const u16 *zb, u16 *hmin, u16 *hmax)
{
    ref_down2(zb, zb, hmin + hiz_off[1], hmax + hiz_off[1], 256, 144);
    ref_down2(hmin + hiz_off[1], hmax + hiz_off[1], hmin + hiz_off[2], hmax + hiz_off[2], 128, 72);
    ref_down2(hmin + hiz_off[2], hmax + hiz_off[2], hmin + hiz_off[3], hmax + hiz_off[3], 64, 36);
    ref_down2(hmin + hiz_off[3], hmax + hiz_off[3], hmin + hiz_off[4], hmax + hiz_off[4], 32, 18);
}

static __attribute__((unused)) void legacy_l3_build(const u16 *zb, u16 *hz, u16 *hx)
{
    int ty, tx, y, x;
    for (ty = 0; ty < TH; ty++) {
        for (tx = 0; tx < TW; tx++) {
            u16 mn = 0xFFFFu, mx = 0u;
            for (y = ty * TS; y < ty * TS + TS; y++) {
                const u16 *row = zb + y * OW + tx * TS;
                for (x = 0; x < TS; x++) {
                    if (row[x] < mn) mn = row[x];
                    if (row[x] > mx) mx = row[x];
                }
            }
            hz[ty * TW + tx] = mn;
            hx[ty * TW + tx] = mx;
        }
    }
}

static __attribute__((unused)) int brute_l0_hidden(const u16 *zb, int x0, int y0, int x1, int y1, u32 need)
{
    int y, x;
    for (y = y0; y <= y1; y++) {
        const u16 *row = zb + y * OW;
        for (x = x0; x <= x1; x++)
            if (row[x] <= need) return 0;
    }
    return 1;
}

static u32 rng_state = 0x1376BEEFu;
static u32 xrng(void)
{
    u32 x = rng_state;
    x ^= x << 13;
    x ^= x >> 17;
    x ^= x << 5;
    rng_state = x;
    return x;
}

static __attribute__((unused)) int run_bit_exact(void)
{
    static u16 zb[OW * OH];
    static u16 got_mn[HIZ_PYR_TEXELS], got_mx[HIZ_PYR_TEXELS];
    static u16 ref_mn[HIZ_PYR_TEXELS], ref_mx[HIZ_PYR_TEXELS];
    const u16 edges[8] = { 0x0000u, 0x0001u, 0x7FFEu, 0x7FFFu, 0x8000u, 0x8001u, 0xFFFEu, 0xFFFFu };
    int pat, i, y, x;

    for (pat = 0; pat < 10; pat++) {
        if (pat == 0) {
            memset(zb, 0, sizeof(zb));
        } else if (pat == 1) {
            for (i = 0; i < OW * OH; i++) zb[i] = 0xFFFFu;
        } else if (pat == 2) {
            for (i = 0; i < OW * OH; i++) zb[i] = edges[i & 7];
        } else if (pat == 3) {
            /* Signed/unsigned sign-bit crossing in every 2x2 quad */
            for (y = 0; y < OH; y++)
                for (x = 0; x < OW; x++)
                    zb[y * OW + x] = ((x ^ y) & 1) ? 0x7FFFu : 0x8000u;
        } else if (pat == 4) {
            /* Adversarial min/max at 0x0000 vs 0xFFFF in adjacent lanes */
            for (y = 0; y < OH; y++)
                for (x = 0; x < OW; x++)
                    zb[y * OW + x] = (((x + y * 3) & 3) == 0) ? 0x0000u :
                                     (((x + y * 3) & 3) == 1) ? 0xFFFFu :
                                     (((x + y * 3) & 3) == 2) ? 0x7FFFu : 0x8000u;
        } else if (pat == 5) {
            /* Ramp gradient covering full u16 domain */
            for (i = 0; i < OW * OH; i++) zb[i] = (u16)((i * 65535u) / (OW * OH - 1u));
        } else if (pat == 6) {
            /* Single-pixel near/far spikes at every 16x16 corner */
            for (i = 0; i < OW * OH; i++) zb[i] = 0x8000u;
            for (y = 0; y < OH; y += 16)
                for (x = 0; x < OW; x += 16) {
                    zb[y * OW + x] = 0x0000u;
                    zb[(y + 15) * OW + (x + 15)] = 0xFFFFu;
                }
        } else {
            /* PRNG noise mixed with boundary u16 values */
            for (i = 0; i < OW * OH; i++) {
                u32 r = xrng();
                zb[i] = ((r & 7u) == 0u) ? edges[(r >> 3) & 7u] : (u16)(r >> 16);
            }
        }

        memset(got_mn, 0xAA, sizeof(got_mn));
        memset(got_mx, 0x55, sizeof(got_mx));
        occ_hiz_build_pyr(zb, got_mn, got_mx);
        ref_build_pyr(zb, ref_mn, ref_mx);

        for (i = 0; i < (int)HIZ_PYR_TEXELS; i++) {
            if (got_mn[i] != ref_mn[i]) {
                fprintf(stderr, "MIN mismatch pat=%d idx=%d got=0x%04x want=0x%04x\n", pat, i, got_mn[i], ref_mn[i]);
                return 1;
            }
            if (got_mx[i] != ref_mx[i]) {
                fprintf(stderr, "MAX mismatch pat=%d idx=%d got=0x%04x want=0x%04x\n", pat, i, got_mx[i], ref_mx[i]);
                return 2;
            }
        }
    }
    return 0;
}

static __attribute__((unused)) int run_conservative_parity(void)
{
    static u16 zb[OW * OH];
    static u16 hmin[HIZ_PYR_TEXELS], hmax[HIZ_PYR_TEXELS];
    int y, x, i, sc;
    u32 false_hides = 0u, false_vis = 0u, o1_hid = 0u, o1_vis = 0u, ambig = 0u;
    const u16 edge_needs[8] = { 0x0000u, 0x0001u, 0x7FFFu, 0x8000u, 0x9FFFu, 0xA000u, 0xFFFEu, 0xFFFFu };

    /* 5 distinct scenes x 10,000 randomized AABBs = 50,000 boxes total. */
    for (sc = 0; sc < 5; sc++) {
        if (sc == 0) {
            /* Sharp wall occluder + sky holes + stepped corridors */
            memset(zb, 0, sizeof(zb));
            for (y = 16; y < 128; y++)
                for (x = 24; x < 220; x++)
                    zb[y * OW + x] = 0xA000u;
            for (y = 48; y < 80; y++)
                for (x = 96; x < 144; x++)
                    zb[y * OW + x] = 0x0000u; /* window opening */
            for (y = 60; y < 110; y++)
                for (x = 150; x < 200; x++)
                    zb[y * OW + x] = 0xE000u; /* nearer pillar */
        } else if (sc == 1) {
            /* Near-opaque interior with scattered 1-texel pinholes */
            for (i = 0; i < OW * OH; i++) zb[i] = 0xC000u;
            for (i = 0; i < 64; i++) {
                u32 r = xrng();
                zb[(r % OH) * OW + ((r >> 10) % OW)] = 0x1000u;
            }
        } else if (sc == 2) {
            /* Signed/unsigned boundary depth field (0x7FFF / 0x8000 / 0xFFFF / 0x0000) */
            for (y = 0; y < OH; y++)
                for (x = 0; x < OW; x++)
                    zb[y * OW + x] = (x < 128) ? ((y < 72) ? 0x0000u : 0x7FFFu)
                                               : ((y < 72) ? 0x8000u : 0xFFFFu);
        } else if (sc == 3) {
            /* Smooth depth gradient with vertical occluder strips */
            for (y = 0; y < OH; y++)
                for (x = 0; x < OW; x++)
                    zb[y * OW + x] = ((x & 31) < 20) ? (u16)(0x4000u + x * 128u + y * 64u) : 0x0000u;
        } else {
            /* High-frequency random terrain + flat blocks */
            for (y = 0; y < OH; y++)
                for (x = 0; x < OW; x++) {
                    if (y >= 40 && y < 104 && x >= 32 && x < 160) zb[y * OW + x] = 0x9000u;
                    else zb[y * OW + x] = (u16)(xrng() >> 16);
                }
        }

        occ_hiz_build_pyr(zb, hmin, hmax);

        for (i = 0; i < 10000; i++) {
            u32 r1 = xrng(), r2 = xrng();
            int x0, y0, x1, y1, bw, bh;
            u32 need;
            if ((i & 7) == 0) {
                /* Full-range large box */
                x0 = (int)(r1 % OW);
                y0 = (int)((r1 >> 8) % OH);
                bw = 1 + (int)((r2) % (OW - x0));
                bh = 1 + (int)((r2 >> 8) % (OH - y0));
            } else {
                /* Small/medium boxes (1..32 px) straddling mip & silhouette boundaries */
                x0 = (int)(r1 % OW);
                y0 = (int)((r1 >> 8) % OH);
                bw = 1 + (int)(r2 & 31u);
                bh = 1 + (int)((r2 >> 5) & 31u);
                if (x0 + bw > OW) bw = OW - x0;
                if (y0 + bh > OH) bh = OH - y0;
            }
            x1 = x0 + bw - 1;
            y1 = y0 + bh - 1;
            need = ((r2 >> 28) == 0u) ? (u32)edge_needs[(r2 >> 24) & 7u] : (u32)(r2 >> 16);

            int q = hiz_query_pyr(x0, y0, x1, y1, need, hmin, hmax);
            int l0 = brute_l0_hidden(zb, x0, y0, x1, y1, need);
            if (q == 1 && l0 == 0) {
                false_hides++;
                if (false_hides <= 5u)
                    fprintf(stderr, "FALSE HIDE sc=%d box=[%d..%d]x[%d..%d] need=0x%04x\n", sc, x0, x1, y0, y1, need);
            }
            if (q == 0 && l0 == 1) {
                false_vis++;
                if (false_vis <= 5u)
                    fprintf(stderr, "FALSE VIS sc=%d box=[%d..%d]x[%d..%d] need=0x%04x\n", sc, x0, x1, y0, y1, need);
            }
            if (q == 1) o1_hid++;
            else if (q == 0) o1_vis++;
            else ambig++;
        }
    }
    if (false_hides != 0u || false_vis != 0u) {
        fprintf(stderr, "PARITY FAIL false_hides=%u false_vis=%u\n", false_hides, false_vis);
        return 1;
    }
    if (o1_hid < 5000u || o1_vis < 5000u || (o1_hid + o1_vis + ambig) != 50000u) {
        fprintf(stderr, "NON-TRIVIALITY FAIL o1_hid=%u o1_vis=%u ambig=%u\n", o1_hid, o1_vis, ambig);
        return 2;
    }
    printf("ok hid=%u vis=%u ambig=%u\n", o1_hid, o1_vis, ambig);
    return 0;
}

static __attribute__((unused)) int run_l3_sky_compat(void)
{
    static u16 zb[OW * OH];
    static u16 hmin[HIZ_PYR_TEXELS], hmax[HIZ_PYR_TEXELS];
    static u16 leg_hz[TH * TW], leg_hx[TH * TW];
    int pat, i, ty, tx;
    const u16 *l3_mn = hmin + hiz_off[3];
    const u16 *l3_mx = hmax + hiz_off[3];

    for (pat = 0; pat < 6; pat++) {
        if (pat == 0) {
            memset(zb, 0, sizeof(zb));
        } else if (pat == 1) {
            for (i = 0; i < OW * OH; i++) zb[i] = 0xFFFFu;
        } else if (pat == 2) {
            /* Sky silhouette: top half open (q==0), bottom half occluded (q>0), jagged horizon */
            for (int y = 0; y < OH; y++)
                for (int x = 0; x < OW; x++)
                    zb[y * OW + x] = (y > 40 + ((x * 7) & 31)) ? (u16)(0x2000u + x * 64u) : 0u;
        } else if (pat == 3) {
            /* Single open sky texel inside every third 8x8 tile */
            for (i = 0; i < OW * OH; i++) zb[i] = 0x9000u;
            for (ty = 0; ty < TH; ty++)
                for (tx = 0; tx < TW; tx++)
                    if (((ty * TW + tx) % 3) == 0)
                        zb[(ty * TS + (tx & 7)) * OW + (tx * TS + (ty & 7))] = 0u;
        } else if (pat == 4) {
            /* Boundary u16 values across tiles */
            for (i = 0; i < OW * OH; i++) zb[i] = (i & 1) ? 0x7FFFu : 0x8000u;
            zb[0] = 0u;
            zb[OW * OH - 1] = 0xFFFFu;
        } else {
            for (i = 0; i < OW * OH; i++) {
                u32 r = xrng();
                zb[i] = ((r & 15u) == 0u) ? 0u : (u16)(r >> 16);
            }
        }

        occ_hiz_build_pyr(zb, hmin, hmax);
        legacy_l3_build(zb, leg_hz, leg_hx);

        if (memcmp(l3_mn, leg_hz, sizeof(leg_hz)) != 0) {
            fprintf(stderr, "L3 min mismatch pat=%d\n", pat);
            return 1;
        }
        if (memcmp(l3_mx, leg_hx, sizeof(leg_hx)) != 0) {
            fprintf(stderr, "L3 max mismatch pat=%d\n", pat);
            return 2;
        }
        /* Verify occ_sky_rects open-tile mask (min_q == 0) is bit-identical per row */
        for (ty = 0; ty < TH; ty++) {
            u32 m_pyr = 0u, m_leg = 0u;
            for (tx = 0; tx < TW; tx++) {
                if (!l3_mn[ty * TW + tx]) m_pyr |= 1u << tx;
                if (!leg_hz[ty * TW + tx]) m_leg |= 1u << tx;
            }
            if (m_pyr != m_leg) {
                fprintf(stderr, "L3 sky row mask mismatch pat=%d ty=%d pyr=0x%08x leg=0x%08x\n", pat, ty, m_pyr, m_leg);
                return 3;
            }
        }
    }
    puts("ok");
    return 0;
}

int main(void)
{
    return ` + mode + `();
}
`
}

func runHiZC(t *testing.T, code string) string {
	t.Helper()
	cc := os.Getenv("CC")
	if cc == "" {
		cc = "gcc"
	}
	if _, err := exec.LookPath(cc); err != nil {
		t.Skipf("gcc not on PATH: %v", err)
	}
	dir := t.TempDir()
	cpath := filepath.Join(dir, "hiz_test.c")
	epath := filepath.Join(dir, "hiz_test")
	if runtime.GOOS == "windows" {
		epath += ".exe"
	}
	if err := os.WriteFile(cpath, []byte(code), 0o644); err != nil {
		t.Fatal(err)
	}
	if out, err := exec.Command(cc, "-O2", "-msse", "-mno-sse2", "-Wall", "-Wextra", "-Werror", cpath, "-o", epath).CombinedOutput(); err != nil {
		t.Fatalf("gcc failed: %v\n%s", err, out)
	}
	var out, errb bytes.Buffer
	cmd := exec.Command(epath)
	cmd.Stdout, cmd.Stderr = &out, &errb
	if err := cmd.Run(); err != nil {
		t.Fatalf("test binary failed: %v\nstdout:\n%s\nstderr:\n%s", err, out.String(), errb.String())
	}
	return strings.TrimSpace(strings.ReplaceAll(out.String(), "\r\n", "\n"))
}

func TestHiZDownsampleBitExact(t *testing.T) {
	runHiZC(t, buildHiZPyrHarness(t, "run_bit_exact"))
}

func TestHiZConservativeParity(t *testing.T) {
	out := runHiZC(t, buildHiZPyrHarness(t, "run_conservative_parity"))
	if !strings.HasPrefix(out, "ok ") {
		t.Fatalf("unexpected output: %q", out)
	}
	t.Logf("50k AABB conservative parity: %s", out)
}

func TestHiZL3SkyTileCompatibility(t *testing.T) {
	out := runHiZC(t, buildHiZPyrHarness(t, "run_l3_sky_compat"))
	if out != "ok" {
		t.Fatalf("output = %q, want ok", out)
	}
}

func TestHiZPyrISACleanAndMemContract(t *testing.T) {
	cc := os.Getenv("CC")
	if cc == "" {
		cc = "gcc"
	}
	if _, err := exec.LookPath(cc); err != nil {
		t.Skipf("gcc not on PATH: %v", err)
	}
	rootDir, err := filepath.Abs(filepath.Join("..", ".."))
	if err != nil {
		t.Fatal(err)
	}
	srcDir := filepath.Join(rootDir, "src")
	blk := extractMarkedBlock(t, filepath.Join("src", "occ_raster.c"), "/* HIZ_PYR_BEGIN", "/* HIZ_PYR_END */")

	// Part A: Verify Pentium III ISA cleanliness (0 SSE2, 0 __udivdi3) under both -O2 and -Os.
	crossCC := "i686-elf-gcc"
	useCross := true
	if _, err := exec.LookPath(crossCC); err != nil {
		crossCC = cc
		useCross = false
	}
	isaUnit := `
#include <stdint.h>
typedef uint64_t u64;
typedef uint32_t u32;
typedef uint16_t u16;
typedef uint8_t  u8;
` + blk + `
void export_build(const u16 *zb, u16 *mn, u16 *mx) { occ_hiz_build_pyr(zb, mn, mx); }
int  export_query(int x0, int y0, int x1, int y1, u32 need, const u16 *mn, const u16 *mx) {
    return hiz_query_pyr(x0, y0, x1, y1, need, mn, mx);
}
`
	dir := t.TempDir()
	isaSrc := filepath.Join(dir, "hiz_isa.c")
	if err := os.WriteFile(isaSrc, []byte(isaUnit), 0o644); err != nil {
		t.Fatal(err)
	}
	bannedRe := regexp.MustCompile(`\b(__udivdi3|__divdi3|__umoddi3|cvttps2dq|cvtdq2ps|movdqa|movdqu|addpd|subpd|mulpd|divpd|addsd|subsd|mulsd|divsd|cvtsd2ss|cvtss2sd|pmuludq|paddq|psubq|pshufd|pslldq|psrldq|punpcklqdq)\b`)
	sse2XmmRe := regexp.MustCompile(`\b(pxor|por|pand|paddd|pminsw|pmaxsw)\b[^\n]*%xmm`)
	for _, opt := range []string{"-O2", "-Os"} {
		asmPath := filepath.Join(dir, "hiz_isa_"+opt[1:]+".s")
		var flags []string
		if useCross {
			flags = []string{"-m32", "-march=pentium3", opt, "-mno-sse2", "-ffreestanding", "-std=c11", "-Wall", "-Wextra", "-Werror", "-S", isaSrc, "-o", asmPath}
		} else {
			flags = []string{opt, "-msse", "-mno-sse2", "-std=c11", "-Wall", "-Wextra", "-Werror", "-S", isaSrc, "-o", asmPath}
		}
		if out, err := exec.Command(crossCC, flags...).CombinedOutput(); err != nil {
			t.Fatalf("%s %s asm emit failed: %v\n%s", crossCC, opt, err, out)
		}
		asmBytes, err := os.ReadFile(asmPath)
		if err != nil {
			t.Fatal(err)
		}
		asm := string(asmBytes)
		if m := bannedRe.FindString(asm); m != "" {
			t.Fatalf("occ_raster.c Hi-Z pyramid emitted banned PIII/64-bit-div op (%s): %s", opt, m)
		}
		if m := sse2XmmRe.FindString(asm); m != "" {
			t.Fatalf("occ_raster.c Hi-Z pyramid emitted SSE2 xmm integer op (%s): %s", opt, m)
		}
		for _, wantOp := range []string{"pminsw", "pmaxsw", "pshufw", "emms"} {
			if !strings.Contains(asm, wantOp) {
				t.Fatalf("expected PIII MMX-ext op %q in generated asm (%s)", wantOp, opt)
			}
		}
	}

	// Part B: Verify occ_hiz_pyr (STEPPED 0..48 KiB, no MEM_FLAG_FENCE_DEFER), occ_rng (STEPPED 0..28 KiB),
	// and occ_fxs (ARENA 6..6..8 KiB MEM_LIFE_FRAME) lifecycles against real src/memory.c.
	memDriver := `
#define H7_MEMORY_HOSTTEST 1
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "memory.c"

#define PQ_CULL 20u
#define GOV_DOM_CPU_CACHE 0u
#define HIZ_PYR_TEXELS 12240u
#define HIZ_PYR_BYTES  (HIZ_PYR_TEXELS * 4u)
#define HIZ_PYR_ALLOC  (48u << 10)
#define HIZ_L3_OFF     11520u
#define OCC_RNG_BYTES  (28u << 10)
#define OCC_FXS_BYTES  (6u << 10)

static mem_handle_t occ_h_hiz_pyr, occ_h_rng, occ_h_fxs;
static u16 *hiz_min, *hiz_max, *hiz, *hizx;
static void *rng_ptr, *fxs_ptr;
static u32 hiz_ok;

MEM_CLIENT_CHECK(MEM_PROFILE_STEPPED, MEM_LIFE_MAP, 0u, HIZ_PYR_ALLOC, HIZ_PYR_ALLOC, HIZ_PYR_ALLOC, 70u, 0u, PQ_CULL);
MEM_CLIENT_CHECK(MEM_PROFILE_STEPPED, MEM_LIFE_MAP, 0u, OCC_RNG_BYTES, OCC_RNG_BYTES, OCC_RNG_BYTES, 75u, 0u, PQ_CULL);

static void occ_hiz_pyr_rebind(void *base, uint32_t granted, void *ctx)
{
    (void)ctx;
    hiz_ok = 0;
    if (!base || granted < HIZ_PYR_BYTES) {
        hiz_min = 0; hiz_max = 0; hiz = 0; hizx = 0;
        return;
    }
    hiz_min = (u16 *)base;
    hiz_max = hiz_min + HIZ_PYR_TEXELS;
    hiz = hiz_min + HIZ_L3_OFF;
    hizx = hiz_max + HIZ_L3_OFF;
}

static void occ_hiz_pyr_sync(u32 active)
{
    if (!active) {
        if (occ_h_hiz_pyr.id) mem_release(&occ_h_hiz_pyr);
        else occ_hiz_pyr_rebind(0, 0u, 0);
        return;
    }
    if (occ_h_hiz_pyr.id && !hiz_min) mem_release(&occ_h_hiz_pyr);
    if (!occ_h_hiz_pyr.id) {
        static const mem_client_desc_t d = {
            .contract = {
                .req = { 0xC112u, 4096u, 0u, HIZ_PYR_ALLOC, HIZ_PYR_ALLOC, 70u,
                         (u8)MEM_LIFE_MAP, (u8)MEM_CLASS_CPU, (u8)MEM_OOM_DEGRADE, 0 },
                .step_bytes = HIZ_PYR_ALLOC, .profile = (u8)MEM_PROFILE_STEPPED,
                .zone = (u8)MEM_ZONE_GENERAL, .reserved = 0
            },
            .fixed_hdr_bytes = 0u, .elem_bytes = 1u, .grow_quantum = HIZ_PYR_ALLOC, .disk_max_bytes = 0u,
            .on_rebind = occ_hiz_pyr_rebind, .ctx = 0, .client_id = 0xC112u,
            .pf_stage = PQ_CULL, .domain = GOV_DOM_CPU_CACHE, .base_prio = 70u, .reserved = { 0, 0, 0 }
        };
        (void)mem_bind_client(&occ_h_hiz_pyr, &d);
    } else {
        (void)mem_need(&occ_h_hiz_pyr, HIZ_PYR_BYTES);
    }
}

static void occ_rng_rebind(void *base, uint32_t granted, void *ctx)
{
    (void)ctx;
    rng_ptr = (base && granted >= OCC_RNG_BYTES) ? base : 0;
}

static void occ_rng_sync(u32 active)
{
    if (!active) {
        if (occ_h_rng.id) mem_release(&occ_h_rng);
        else occ_rng_rebind(0, 0u, 0);
        return;
    }
    if (occ_h_rng.id && !rng_ptr) mem_release(&occ_h_rng);
    if (!occ_h_rng.id) {
        static const mem_client_desc_t d = {
            .contract = {
                .req = { 0xC115u, 64u, 0u, OCC_RNG_BYTES, OCC_RNG_BYTES, 75u,
                         (u8)MEM_LIFE_MAP, (u8)MEM_CLASS_CPU, (u8)MEM_OOM_DEGRADE, 0 },
                .step_bytes = OCC_RNG_BYTES, .profile = (u8)MEM_PROFILE_STEPPED,
                .zone = (u8)MEM_ZONE_GENERAL, .reserved = 0
            },
            .fixed_hdr_bytes = 0u, .elem_bytes = 1u, .grow_quantum = OCC_RNG_BYTES, .disk_max_bytes = 0u,
            .on_rebind = occ_rng_rebind, .ctx = 0, .client_id = 0xC115u,
            .pf_stage = PQ_CULL, .domain = GOV_DOM_CPU_CACHE, .base_prio = 75u, .reserved = { 0, 0, 0 }
        };
        (void)mem_bind_client(&occ_h_rng, &d);
    } else {
        (void)mem_need(&occ_h_rng, OCC_RNG_BYTES);
    }
}

int main(void)
{
    /* Main menu: 0 B allocated */
    occ_hiz_pyr_sync(0u);
    occ_rng_sync(0u);
    if (occ_h_hiz_pyr.id != 0u || hiz_min != 0 || occ_h_rng.id != 0u || rng_ptr != 0 || mem_stat_current()->used_bytes != 0u) return 1;

    /* Active gameplay: occ_hiz_pyr 48 KiB 4KB-aligned STEPPED + occ_rng 28 KiB STEPPED (no Z: disk, no FENCE_DEFER) */
    occ_hiz_pyr_sync(1u);
    occ_rng_sync(1u);
    if (!occ_h_hiz_pyr.id || occ_h_hiz_pyr.granted_bytes != HIZ_PYR_ALLOC) return 2;
    if (((uintptr_t)hiz_min & 4095u) != 0u) return 3;
    if (hiz != hiz_min + HIZ_L3_OFF || hizx != hiz_max + HIZ_L3_OFF) return 4;
    if ((uintptr_t)(hiz_max + HIZ_PYR_TEXELS) - (uintptr_t)hiz_min != HIZ_PYR_BYTES) return 5;
    if (!occ_h_rng.id || occ_h_rng.granted_bytes != OCC_RNG_BYTES || !rng_ptr) return 6;
    if (mem_is_disk_backed(&occ_h_hiz_pyr) || mem_is_disk_backed(&occ_h_rng)) return 7;

    /* Transient per-frame occ_fxs (MEM_LIFE_FRAME ARENA 6..6..8 KiB): acquired per frame and released before mem_frame_tick */
    {
        mem_contract_t c = {
            .req = { 0xC113u, 64u, OCC_FXS_BYTES, OCC_FXS_BYTES, 8u << 10, 0u, (u8)MEM_LIFE_FRAME, (u8)MEM_CLASS_ARENA, (u8)MEM_OOM_DEGRADE, 0 },
            .step_bytes = 0u, .profile = (u8)MEM_PROFILE_ARENA, .zone = (u8)MEM_ZONE_GENERAL, .reserved = 0
        };
        if (mem_acquire(&c, &occ_h_fxs) > (u32)MEM_ST_DEGRADED || occ_h_fxs.granted_bytes < OCC_FXS_BYTES) return 8;
        fxs_ptr = (void *)(uintptr_t)occ_h_fxs.base_addr;
        fxs_ptr = 0;
        mem_release(&occ_h_fxs);
    }
    mem_frame_tick();
    if (mem_frame_leak_count() != 0u) return 9;

    /* Steady frame: live mem_need() succeeds without losing alignment */
    hiz_ok = 1u;
    occ_hiz_pyr_sync(1u);
    occ_rng_sync(1u);
    if (!hiz_min || occ_h_hiz_pyr.granted_bytes != HIZ_PYR_ALLOC || !rng_ptr) return 10;

    /* Map unload (mem_map_end): releases both MEM_LIFE_MAP contracts to 0 B and clears pointers + hiz_ok */
    if (mem_map_end() != 2u) return 11;
    if (occ_h_hiz_pyr.id != 0u || hiz_min != 0 || hiz != 0 || hizx != 0 || hiz_ok != 0u) return 12;
    if (occ_h_rng.id != 0u || rng_ptr != 0 || mem_stat_current()->used_bytes != 0u) return 13;

    /* Re-acquire on next map, then release on main menu */
    occ_hiz_pyr_sync(1u);
    occ_rng_sync(1u);
    if (!occ_h_hiz_pyr.id || !hiz_min || !occ_h_rng.id || !rng_ptr) return 14;
    occ_hiz_pyr_sync(0u);
    occ_rng_sync(0u);
    if (occ_h_hiz_pyr.id != 0u || hiz_min != 0 || occ_h_rng.id != 0u || rng_ptr != 0 || mem_stat_current()->used_bytes != 0u) return 15;

    puts("ok");
    return 0;
}
`
	memSrc := filepath.Join(dir, "hiz_mem_test.c")
	memExe := filepath.Join(dir, "hiz_mem_test")
	if runtime.GOOS == "windows" {
		memExe += ".exe"
	}
	if err := os.WriteFile(memSrc, []byte(memDriver), 0o644); err != nil {
		t.Fatal(err)
	}
	if out, err := exec.Command(cc, "-O2", "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", srcDir, memSrc, "-o", memExe).CombinedOutput(); err != nil {
		t.Fatalf("mem contract test compile failed: %v\n%s", err, out)
	}
	var out, errb bytes.Buffer
	cmd := exec.Command(memExe)
	cmd.Stdout, cmd.Stderr = &out, &errb
	if err := cmd.Run(); err != nil {
		t.Fatalf("mem contract test failed: %v\nstdout:\n%s\nstderr:\n%s", err, out.String(), errb.String())
	}
	if got := strings.TrimSpace(strings.ReplaceAll(out.String(), "\r\n", "\n")); got != "ok" {
		t.Fatalf("mem contract output = %q, want ok", got)
	}
}
