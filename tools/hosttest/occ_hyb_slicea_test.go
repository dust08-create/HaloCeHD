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

const (
	hsN                 = 4
	hyMargin            = uint32(512)
	occHybDepthBytes    = uint32(144 * 1024)
	occHybPushMinBytes  = uint32(64 * 1024)
	occHybPushMaxBytes  = uint32(128 * 1024)
)

type simSlot struct {
	va, lin, frame, gen, used uint32
}

type simHyb struct {
	frameNo       uint32
	gownGen       uint32
	gpuGetLin     uint32
	slots         [hsN]simSlot
	slotFno       uint32
	slotHits      uint32
	slotWant      bool
	slotMask      uint32
	bodyBuilt     int
	bodyTailPatch int
	bodyInUse       bool
	bodyRlin        uint32
	bodyFenceLanded bool
	zRlin           uint32
	zRlinValid    bool
	zFenceLanded  [2]bool

	depthAlloc bool
	pushAlloc  bool
	pushBytes  uint32
	pressure   bool
}

func (h *simHyb) armSlot(sid uint32, lin uint32, late bool) {
	if h.slotFno != h.frameNo {
		h.slotMask = 0
		h.slotFno = h.frameNo
		h.slotWant = h.slotHits > 0 || late || (h.frameNo&7) == 0
		if h.slotHits > 0 {
			h.slotHits--
		}
	}
	if !h.slotWant {
		return
	}
	h.slots[sid] = simSlot{va: 0x1000 + sid*0x100, lin: lin, frame: h.frameNo, gen: h.gownGen}
	h.slotMask |= 1 << sid
	h.zRlin = lin + 4
	h.zRlinValid = true
}

func (h *simHyb) selectSlot(advanceOnBuild uint32) (chosen int, ok bool) {
	bodyBuilt := false
	for sid := 0; sid < hsN; sid++ {
		s := &h.slots[sid]
		if s.va == 0 || s.frame+1 != h.frameNo || s.used != 0 {
			continue
		}
		if s.gen != h.gownGen {
			continue
		}
		if int32(s.lin-h.gpuGetLin) < int32(hyMargin) {
			continue // hs_can_fill fast-skip: zero WC writes
		}
		if !bodyBuilt {
			h.bodyBuilt++
			bodyBuilt = true
			h.gpuGetLin += advanceOnBuild // simulate GPU advancing during WC body build
		} else {
			h.bodyTailPatch++
		}
		if int32(s.lin-h.gpuGetLin) < int32(hyMargin) {
			continue // GET raced past during build; next armed slot reuses body via tail JUMP patch
		}
		s.used = 1
		h.bodyInUse = true
		h.bodyRlin = s.lin + 4
		if h.slotHits < 4 {
			h.slotHits++
		}
		return sid, true
	}
	return -1, false
}

func (h *simHyb) tryRelease(releaseDepth bool) {
	if h.bodyInUse && h.bodyFenceLanded && int32(h.gpuGetLin-h.bodyRlin) >= 0 {
		h.bodyInUse = false
	}
	if h.zRlinValid && int32(h.gpuGetLin-h.zRlin) >= 0 {
		h.zRlinValid = false
	}
	if h.pushAlloc && !h.bodyInUse {
		h.pushAlloc = false
		h.pushBytes = 0
	}
	if releaseDepth && h.depthAlloc && !h.bodyInUse && !h.zRlinValid && h.zFenceLanded[0] && h.zFenceLanded[1] {
		h.depthAlloc = false
	}
}

func TestOccHyb4SlotSelectionAndSingleBodyBuild(t *testing.T) {
	h := &simHyb{frameNo: 8, gownGen: 1, zFenceLanded: [2]bool{true, true}}
	h.slotHits = 1
	h.armSlot(0, 1000, false)
	h.armSlot(1, 2000, false)
	h.armSlot(2, 3000, false)
	h.armSlot(3, 4000, false)
	if h.slotMask != 0x0F {
		t.Fatalf("expected all 4 slots armed (0x0F), got 0x%X", h.slotMask)
	}

	// Frame 9: GET already past sid=0 (1000) and sid=1 (2000); must fast-skip both and build body once for sid=2.
	h.frameNo = 9
	h.gpuGetLin = 1900
	sid, ok := h.selectSlot(0)
	if !ok || sid != 2 {
		t.Fatalf("expected earliest reachable sid=2, got sid=%d ok=%v", sid, ok)
	}
	if h.bodyBuilt != 1 || h.bodyTailPatch != 0 {
		t.Fatalf("expected 1 body build and 0 tail patches, got builds=%d patches=%d", h.bodyBuilt, h.bodyTailPatch)
	}

	// Frame 9 arms all 4 slots again; on Frame 10, GET races past sid=0 during build -> retargets sid=1 with 1 tail patch, 0 rebuilds.
	h.armSlot(0, 5000, false)
	h.armSlot(1, 6000, false)
	h.armSlot(2, 7000, false)
	h.armSlot(3, 8000, false)
	h.frameNo = 10
	h.gpuGetLin = 4200
	h.bodyBuilt, h.bodyTailPatch = 0, 0
	sid, ok = h.selectSlot(400)
	if !ok || sid != 1 {
		t.Fatalf("expected tail-retargeted sid=1, got sid=%d ok=%v", sid, ok)
	}
	if h.bodyBuilt != 1 || h.bodyTailPatch != 1 {
		t.Fatalf("expected 1 body build + 1 tail patch, got builds=%d patches=%d", h.bodyBuilt, h.bodyTailPatch)
	}
}

func TestOccHybL1ContractLifecycleNV2ASafeRelease(t *testing.T) {
	h := &simHyb{
		depthAlloc:      true,
		pushAlloc:       true,
		pushBytes:       occHybPushMaxBytes,
		bodyInUse:       true,
		bodyRlin:        5004,
		bodyFenceLanded: false,
		zRlin:           8004,
		zRlinValid:      true,
		zFenceLanded:    [2]bool{false, true},
		gpuGetLin:       4000,
		pressure:        true,
	}

	// Under active pressure while GPU GET < bodyRlin and fence[0] unlanded: neither buffer may be released.
	h.tryRelease(true)
	if !h.pushAlloc || !h.depthAlloc {
		t.Fatalf("premature release while NV2A active: push=%v depth=%v", h.pushAlloc, h.depthAlloc)
	}

	// #1206 P0: PFIFO GET passes bodyRlin (5004), but bodyFenceLanded is still false (PGRAPH still DMA-fetching Slice B tail vertices):
	// BOTH push and depth MUST remain pinned until the body's WAIT_FOR_IDLE fence lands!
	h.gpuGetLin = 5004
	h.tryRelease(true)
	if !h.pushAlloc || !h.depthAlloc {
		t.Fatalf("premature push release while PGRAPH vertex DMA active: push=%v depth=%v", h.pushAlloc, h.depthAlloc)
	}

	// Once bodyFenceLanded becomes true (and GET >= bodyRlin), push frees while depth stays pinned for zRlin/fence[0].
	h.bodyFenceLanded = true
	h.tryRelease(true)
	if h.pushAlloc || !h.depthAlloc {
		t.Fatalf("expected push released and depth pinned: push=%v depth=%v", h.pushAlloc, h.depthAlloc)
	}

	// GET passes zRlin and fence[0] lands: depth cleanly releases.
	h.gpuGetLin = 8004
	h.zFenceLanded[0] = true
	h.tryRelease(true)
	if h.depthAlloc {
		t.Fatalf("expected depth released once all fences and dummy-draw brackets are idle")
	}

	// #1206 Slice C: 0-frame dwell. Off the GPU path with every fence idle, the very first hyb_frame release call frees both
	// buffers; no 90-frame hold. tryRelease itself is the only gate (fences / body-in-use / z-rlin).
	h.depthAlloc, h.pushAlloc, h.pushBytes = true, true, occHybPushMinBytes
	h.pressure = false
	h.bodyInUse, h.zRlinValid = false, false
	h.zFenceLanded = [2]bool{true, true}
	h.tryRelease(true) // frame 0 off the GPU path
	if h.depthAlloc || h.pushAlloc {
		t.Fatalf("expected immediate release on first idle off-GPU frame: depth=%v push=%v", h.depthAlloc, h.pushAlloc)
	}

	// ...but a still-pending fence keeps the depth pinned (no premature free), then frees the frame it lands.
	h.depthAlloc = true
	h.zFenceLanded = [2]bool{false, true}
	h.tryRelease(true)
	if !h.depthAlloc {
		t.Fatalf("depth released with fence[0] unlanded")
	}
	h.zFenceLanded[0] = true
	h.tryRelease(true)
	if h.depthAlloc {
		t.Fatalf("expected depth released the frame the last fence landed")
	}
}

func TestMemContractsTSVHasOccHybRows(t *testing.T) {
	path := filepath.Join("..", "h7", "data", "mem_contracts.tsv")
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Skipf("mem_contracts.tsv not found at %s: %v", path, err)
	}
	want := map[string]bool{"occ_hyb_depth": false, "occ_hyb_push": false}
	for _, line := range strings.Split(string(raw), "\n") {
		line = strings.TrimSpace(line)
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		cols := strings.Split(line, "\t")
		if len(cols) != 10 {
			t.Fatalf("expected 10 TSV columns in %q, got %d", line, len(cols))
		}
		if _, ok := want[cols[0]]; ok {
			want[cols[0]] = true
		}
	}
	for k, found := range want {
		if !found {
			t.Errorf("missing %s contract row in %s", k, path)
		}
	}
}

// ---- #1206 Slice A v2: MMX/SSE1 readback (src/occ_hyb.c, block HY_RB_BEGIN..HY_RB_END) vs the scalar hy_fetch/hy_herode/hy_row it replaced ----

const hyRbDriver = `
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
typedef unsigned char u8; typedef unsigned short u16; typedef unsigned int u32; typedef int s32;
#define OW 256
#define OH 144
#define HY_W 256u
#define HY_H 144u
#define HY_BYTES (HY_W * HY_H * 2u)
#define HF_ERODE 0x02u
#define DETCTR 1
static u16 surf[2 * HY_W * HY_H] __attribute__((aligned(64)));
#define hyb_va ((__INTPTR_TYPE__)surf)
static u32 hyb_fl;
@BLOCK@

/* the scalar code the block replaced, verbatim */
static u16 rq[OW], rh[3][OW], rout[OW];
static void ref_fetch(u32 k, u32 y, u16 *q)
{
    const u32 *src = (const u32 *)((const u8 *)surf + k * HY_BYTES + y * HY_W * 2u);
    u32 x;
    for (x = 0; x < HY_W / 2u; x++) {
        u32 v = src[x];
        q[2u * x]      = (u16)(((65535u - (v & 0xFFFFu)) * hy_F) >> 16);
        q[2u * x + 1u] = (u16)(((65535u - (v >> 16)) * hy_F) >> 16);
    }
}
static void ref_herode(const u16 *q, u16 *h)
{
    u32 x;
    h[0] = q[0] < q[1] ? q[0] : q[1];
    for (x = 1; x < OW - 1u; x++) {
        u16 a = q[x - 1u] < q[x] ? q[x - 1u] : q[x];
        h[x] = a < q[x + 1u] ? a : q[x + 1u];
    }
    h[OW - 1u] = q[OW - 2u] < q[OW - 1u] ? q[OW - 2u] : q[OW - 1u];
}
static const u16 *ref_row(u32 k, u32 y)
{
    u32 x, er = hyb_fl & HF_ERODE;
    const u16 *a, *b, *c;
    if (!er) { ref_fetch(k, y, rout); return rout; }
    if (y == 0) { ref_fetch(k, 0, rq); ref_herode(rq, rh[0]); }
    if (y + 1u < OH) { ref_fetch(k, y + 1u, rq); ref_herode(rq, rh[(y + 1u) % 3u]); }
    a = rh[(y ? y - 1u : 0u) % 3u];
    b = rh[y % 3u];
    c = rh[(y + 1u < OH ? y + 1u : y) % 3u];
    for (x = 0; x < OW; x++) {
        u16 m = a[x] < b[x] ? a[x] : b[x];
        rout[x] = m < c[x] ? m : c[x];
    }
    return rout;
}

static u32 rs = 0x12345678u;
static u32 rnd(void) { rs ^= rs << 13; rs ^= rs >> 17; rs ^= rs << 5; return rs; }
static long fails, rows;

/* #1206 Slice D: the banded collect (hy_collect_zb) must give the same rows as hy_rowto / the scalar reference, the same row spans, and tile min / max q
 * equal to a brute-force scan of the buffer it wrote (occ_hiz_build's hiz / hizx) */
static u16 czb[OW * OH] __attribute__((aligned(16))), chz[(OW / 8) * (OH / 8)], chx[(OW / 8) * (OH / 8)];
static u8 cx0[OH], cx1[OH];
static void run_collect(const char *name, u32 pat, u32 F)
{
    u32 k, er, y, x, tx, ty;
    hy_F = F;
    for (k = 0; k < 2; k++)
        for (er = 0; er < 2; er++) {
            hyb_fl = er ? HF_ERODE : 0;
            memset(czb, 0xA5, sizeof czb); memset(chz, 0xA5, sizeof chz); memset(chx, 0xA5, sizeof chx);
            hy_collect_zb(k, czb, chz, chx, cx0, cx1);
            for (y = 0; y < OH; y++) {
                const u16 *want = ref_row(k, y);
                u32 wany = 0;
                for (x = 0; x < OW; x++) wany |= want[x];
                rows++;
                if (memcmp(czb + y * OW, want, sizeof(u16) * OW)) { if (fails++ < 20) printf("FAIL collect %s%u F=%u k=%u erode=%u y=%u rows\n", name, pat, F, k, er, y); }
                if (wany ? !(cx0[y] == 0 && cx1[y] == OW - 1) : !(cx0[y] == 0xFF && cx1[y] == 0)) { if (fails++ < 20) printf("FAIL collect %s%u F=%u k=%u erode=%u y=%u span\n", name, pat, F, k, er, y); }
            }
            for (ty = 0; ty < OH / 8; ty++)
                for (tx = 0; tx < OW / 8; tx++) {
                    u32 mn = 0xFFFF, mx = 0;
                    for (y = 0; y < 8; y++) for (x = 0; x < 8; x++) {
                        u32 v = czb[(ty * 8 + y) * OW + tx * 8 + x];
                        if (v < mn) mn = v;
                        if (v > mx) mx = v;
                    }
                    if (chz[ty * (OW / 8) + tx] != mn || chx[ty * (OW / 8) + tx] != mx) { if (fails++ < 20) printf("FAIL collect %s%u F=%u k=%u erode=%u tile %u,%u got %u/%u want %u/%u\n", name, pat, F, k, er, tx, ty, chz[ty * (OW / 8) + tx], chx[ty * (OW / 8) + tx], mn, mx); }
                }
        }
}

/* #1282 (#1261 S1): single-pass fused PIII MMX hy_collect_zb_fused must match exact occ_zb + real tile min_q/max_q bit-for-bit */
static void run_hiz_only(const char *name, u32 pat, u32 F)
{
    u32 k, ty, tx, y, x;
    hy_F = F;
    hyb_fl = 0;
    for (k = 0; k < 2; k++) {
        memset(czb, 0xA5, sizeof czb); memset(chz, 0xA5, sizeof chz); memset(chx, 0xA5, sizeof chx);
        hy_collect_zb_fused(k, czb, chz, chx, cx0, cx1);
        for (y = 0; y < OH; y++) {
            const u16 *want = ref_row(k, y);
            rows++;
            if (memcmp(czb + y * OW, want, sizeof(u16) * OW)) {
                if (fails++ < 20) printf("FAIL fused %s%u F=%u k=%u y=%u zb\n", name, pat, F, k, y);
            }
            if (cx0[y] != 0 || cx1[y] != OW - 1) {
                if (fails++ < 20) printf("FAIL fused %s%u F=%u k=%u y=%u span\n", name, pat, F, k, y);
            }
        }
        for (ty = 0; ty < OH / 8; ty++)
            for (tx = 0; tx < OW / 8; tx++) {
                u32 mn = 0xFFFFu, mx = 0u;
                for (y = 0; y < 8; y++) for (x = 0; x < 8; x++) {
                    u32 v = czb[(ty * 8 + y) * OW + tx * 8 + x];
                    if (v < mn) mn = v;
                    if (v > mx) mx = v;
                }
                if (chz[ty * (OW / 8) + tx] != mn || chx[ty * (OW / 8) + tx] != mx) {
                    if (fails++ < 20) printf("FAIL fused %s%u F=%u k=%u tile %u,%u got %u/%u want %u/%u\n",
                        name, pat, F, k, tx, ty, chz[ty * (OW / 8) + tx], chx[ty * (OW / 8) + tx], mn, mx);
                }
            }
    }
}

static void fill(u32 pat)
{
    u32 i, k, x, y;
    for (i = 0; i < 2 * HY_W * HY_H; i++) {
        u32 r = rnd();
        switch (pat) {
        case 0: surf[i] = (u16)r; break;                       /* uniform */
        case 1: surf[i] = 0; break;                            /* d = 0 everywhere (q max) */
        case 2: surf[i] = 65535; break;                        /* d = 65535 everywhere (q = 0) */
        case 3: surf[i] = (r & 1) ? 65535 : 0; break;          /* extremes only */
        case 4: surf[i] = (r % 97) ? 65535 : (u16)(r >> 8); break; /* sparse near texels in an empty row set */
        case 5: surf[i] = (r % 97) ? 0 : (u16)(r >> 8); break; /* sparse far texels in a full set */
        case 6: surf[i] = 0x8000; break;                       /* the XOR-domain pivot */
        case 7: surf[i] = (u16)(0x7FFF + (r & 3)); break;      /* around the signed/unsigned pivot */
        case 8: surf[i] = (u16)(0x7FFC + (r & 7)); break;
        default: surf[i] = 65535; break;
        }
    }
    if (pat >= 9) {                                            /* single texel at the borders of an otherwise empty / full surface */
        for (k = 0; k < 2; k++) {
            static const u32 xs[] = { 0, 1, 2, 253, 254, 255 }, ys[] = { 0, 1, 2, 141, 142, 143 };
            u16 *s = surf + k * HY_W * HY_H;
            u32 fill_v = pat == 9 ? 65535 : 0, dot = pat == 9 ? 0 : 65535;
            for (i = 0; i < HY_W * HY_H; i++) s[i] = (u16)fill_v;
            for (y = 0; y < 6; y++) for (x = 0; x < 6; x++)
                if ((xs[x] ^ ys[y]) & 1 || y == x) s[ys[y] * HY_W + xs[x]] = (u16)dot;
        }
    }
}

static void run(const char *name, u32 pat, u32 F)
{
    u32 k, er, y;
    hy_F = F;
    for (k = 0; k < 2; k++)
        for (er = 0; er < 2; er++) {
            hyb_fl = er ? HF_ERODE : 0;
            for (y = 0; y < OH; y++) {
                u16 got[OW + 8];
                const u16 *want = ref_row(k, y), *via;
                u32 any = hy_rowto(k, y, got), wany = 0, x;
                for (x = 0; x < OW; x++) wany |= want[x];
                rows++;
                if (memcmp(got, want, sizeof(u16) * OW) || (any != 0) != (wany != 0)) {
                    for (x = 0; x < OW && got[x] == want[x]; x++) { }
                    if (fails++ < 20) printf("FAIL %s%u F=%u k=%u erode=%u y=%u x=%u got=%u want=%u any=%u want_any=%u\n", name, pat, F, k, er, y, x, x < OW ? got[x] : 0, x < OW ? want[x] : 0, any, wany);
                }
                via = hy_row(k, y);                            /* the DETCTR hyb_verify path (own row buffer; same sequence for the erode ring) */
                if (memcmp(via, want, sizeof(u16) * OW)) { if (fails++ < 20) printf("FAIL %s%u hy_row F=%u k=%u erode=%u y=%u\n", name, pat, F, k, er, y); }
            }
        }
}

int main(void)
{
    static const u32 Fs[] = { 0, 1, 2, 3, 99, 1000, 8191, 20866, 32767, 32768, 40000, 65535 };
    u32 pat, i;
    for (pat = 0; pat <= 10; pat++) {
        fill(pat);
        for (i = 0; i < sizeof Fs / sizeof Fs[0]; i++) run("pattern", pat, Fs[i]);
        for (i = 0; i < 6; i++) run("randF", pat, rnd() & 0xFFFF);
        for (i = 0; i < sizeof Fs / sizeof Fs[0]; i += 3) run_collect("pattern", pat, Fs[i]);
        run_collect("randF", pat, rnd() & 0xFFFF);
        for (i = 0; i < sizeof Fs / sizeof Fs[0]; i += 2) run_hiz_only("pattern", pat, Fs[i]);
        run_hiz_only("randF", pat, rnd() & 0xFFFF);
    }
    printf("rows %ld fails %ld\n", rows, fails);
    puts(fails ? "FAILURES" : "ok");
    return fails != 0;
}
`

func buildHyRbDriver(t *testing.T) (string, string) {
	t.Helper()
	raw, err := os.ReadFile(filepath.Join("..", "..", "src", "occ_hyb.c"))
	if err != nil {
		t.Fatal(err)
	}
	s := strings.ReplaceAll(string(raw), "\r\n", "\n")
	a, b := strings.Index(s, "/* HY_RB_BEGIN"), strings.Index(s, "/* HY_RB_END */")
	if a < 0 || b < a {
		t.Fatal("HY_RB_BEGIN / HY_RB_END markers not found in src/occ_hyb.c")
	}
	dir := t.TempDir()
	src := filepath.Join(dir, "hyrb.c")
	if err := os.WriteFile(src, []byte(strings.Replace(hyRbDriver, "@BLOCK@", s[a:b], 1)), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "hyrb")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	// The target is a Pentium III: build for it (-m32 -march=pentium3) when the host compiler can; a 64-bit-only host builds the same
	// MMX/SSE1 asm for x86-64 (the helpers use pointer-sized indices for that).
	variants := [][]string{
		{"-m32", "-march=pentium3", "-O2", "-fno-pic", "-fno-pie"},
		{"-O2"},
	}
	var tried strings.Builder
	for _, cc := range hostCCs() {
		env := append(os.Environ(), "PATH="+filepath.Dir(cc)+string(os.PathListSeparator)+os.Getenv("PATH"))
		for _, v := range variants {
			args := append(append([]string{}, v...), "-Wall", "-Wextra", "-o", exe, src)
			cmd := exec.Command(cc, args...)
			cmd.Env = env
			out, err := cmd.CombinedOutput()
			if err != nil {
				fmt.Fprintf(&tried, "%s %v: %v\n%s\n", cc, v, err, out)
				continue
			}
			if strings.Contains(string(out), "warning") {
				t.Errorf("%s %v: warnings building the readback block:\n%s", cc, v, out)
			}
			return exe, strings.Join(v, " ")
		}
	}
	t.Skipf("no host C compiler can build the readback driver (set H7_HOST_CC):\n%s", tried.String())
	return "", ""
}

func TestOccHybReadbackMMXBitExact(t *testing.T) {
	exe, flags := buildHyRbDriver(t)
	cmd := exec.Command(exe)
	var out, errb bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &errb
	if err := cmd.Run(); err != nil {
		t.Fatalf("driver (%s): %v\nstdout:\n%s\nstderr:\n%s", flags, err, out.String(), errb.String())
	}
	t.Logf("built with %s: %s", flags, strings.TrimSpace(strings.ReplaceAll(out.String(), "\n", " | ")))
	if !strings.HasSuffix(strings.TrimSpace(out.String()), "ok") {
		t.Fatalf("scalar and MMX/SSE1 readback differ:\n%s", out.String())
	}
}

// ---- #1206 Slice B: all-GPU scenery occluders (src/occ_hyb.c, blocks HY_CAM / HY_ROWS / HY_SCN) ----
//
// The driver compiles hy_rows_of (the real camera -> hardware rows), hy_idx_draw / hy_scn_pack (the real WC packer) from the source and checks
//  1. the winding proof: for random cameras (R = F x U, as hy_cam_from) and triangles, hy_rows_of's screen map equals the CPU proj() map, and
//     a face the camera sees by the cache's rule (world (b-a)x(c-a).(cam-a) > 0) has screen area < 0 (y down), the opposite of the level's
//     front = +1 faces (area > 0); the NV097 state model (handlers 0x1822A0 FRONT_FACE -> 0x3A0, 0x182230 CULL -> 0x308 / 0x39C, re.exe)
//     keeps exactly area > 0 for the BSP front = +1 state, area < 0 for front = -1 and for the scenery state hy_scn_pack emits (0x39C = 0x404);
//  2. the packing: commands bottom-up vs 12 B vertices top-down never collide, every array offset points at that object's bytes, indices round
//     trip, overflow returns 0 and leaves the buffer untouched (hp.scn_ok = 0 -> the CPU raster runs).
const hyScnDriver = `
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include <math.h>
#define SC_MAX_TRI 40000
typedef unsigned char u8; typedef unsigned short u16; typedef unsigned int u32; typedef int s32;
@CAM@
@ROWS@
@SCN@

static u32 rs = 0x2468ACEu;
static u32 rnd(void) { rs ^= rs << 13; rs ^= rs >> 17; rs ^= rs << 5; return rs; }
static double r01(void) { return (rnd() >> 8) / 16777216.0; }
static long fails;
#define FAIL(...) do { if (fails++ < 20) { printf("FAIL " __VA_ARGS__); printf("\n"); } } while (0)

/* NV097 as the stock handlers program it (re.exe asm 0x1822A0 / 0x182230): RS 0x7E v -> SET_FRONT_FACE (0x3A0) = v, shadow ff = v; RS 0x7F c ->
 * c == 0: CULL_FACE_ENABLE (0x308) = 0, else 0x308 = 1 and SET_CULL_FACE (0x39C) = 0x404 + (c != ff) (0x404 FRONT, 0x405 BACK) */
static u32 nv_cull_face(u32 rs7e, u32 rs7f) { return 0x404u + (rs7f != rs7e); }
/* hardware: a triangle whose window-space area is > 0 (y down, the CPU raster's 'area') is CW; kept unless the face it is is culled */
static int nv_keeps(u32 front_face, u32 cull_face, double area)
{
    int cw = area > 0.0, frontfacing = front_face == 0x900u ? cw : !cw;
    if (cull_face == 0x404u && frontfacing) return 0;
    if (cull_face == 0x405u && !frontfacing) return 0;
    return 1;
}

static void cross(const double *a, const double *b, double *o) { o[0] = a[1]*b[2]-a[2]*b[1]; o[1] = a[2]*b[0]-a[0]*b[2]; o[2] = a[0]*b[1]-a[1]*b[0]; }
static double dot(const double *a, const double *b) { return a[0]*b[0]+a[1]*b[1]+a[2]*b[2]; }

static long wchecked, wfront, wback;
static void winding(void)
{
    u32 it;
    for (it = 0; it < 400; it++) {
        struct hy_cam c;
        double F[3], T[3], U[3], R[3], P[3], tmin, tmax, umin, umax, d;
        u32 i, k, t;
        for (i = 0; i < 3; i++) { F[i] = r01() - 0.5; T[i] = r01() - 0.5; P[i] = (r01() - 0.5) * 400.0; }
        d = sqrt(dot(F, F)); for (i = 0; i < 3; i++) F[i] /= d;
        d = dot(T, F); for (i = 0; i < 3; i++) U[i] = T[i] - d * F[i];
        d = sqrt(dot(U, U)); for (i = 0; i < 3; i++) U[i] /= d;
        cross(F, U, R);                                     /* R = F x U, as hy_cam_from */
        for (i = 0; i < 3; i++) { c.R[i] = (float)R[i]; c.U[i] = (float)U[i]; c.F[i] = (float)F[i]; c.P[i] = (float)P[i]; }
        tmin = -(0.4 + r01()); tmax = 0.4 + r01(); umin = -(0.3 + r01()); umax = 0.3 + r01();
        c.tx0 = (float)tmin; c.ty1 = (float)umax; c.sxk = (float)(256.0 / (tmax - tmin)); c.syk = (float)(144.0 / (umax - umin));
        c.nearc = 0.0625f + (float)r01() * 0.5f;
        hy_rows_of(&c);
        for (t = 0; t < 200; t++) {
            double w[3][3], v[3][3], s[3][2], f, area, e1[3], e2[3], n[3], toc[3], det;
            for (k = 0; k < 3; k++) {
                double z = 0.5 + r01() * 50.0, x = (r01() - 0.5) * 1.6 * z, y = (r01() - 0.5) * 1.2 * z, rr[4];
                int q;
                for (i = 0; i < 3; i++) w[k][i] = (double)(float)(c.P[i] + c.R[i] * x + c.U[i] * y + c.F[i] * z);
                v[k][0] = v[k][1] = v[k][2] = 0;
                for (i = 0; i < 3; i++) { double dd = w[k][i] - c.P[i]; v[k][0] += dd * c.R[i]; v[k][1] += dd * c.U[i]; v[k][2] += dd * c.F[i]; }
                for (q = 0; q < 4; q++) rr[q] = hy_rows[4*q] * w[k][0] + hy_rows[4*q+1] * w[k][1] + hy_rows[4*q+2] * w[k][2] + hy_rows[4*q+3];
                if (!(rr[3] > 0.0)) { FAIL("w <= 0"); continue; }
                s[k][0] = 128.0 * rr[0] / rr[3] + 128.53125;                       /* hardware screen, header of occ_hyb.c */
                s[k][1] = -72.0 * rr[1] / rr[3] + 72.53125;
                { double cx = (v[k][0] / v[k][2] - c.tx0) * c.sxk, cy = (c.ty1 - v[k][1] / v[k][2]) * c.syk;   /* the CPU proj() */
                  if (fabs(cx - s[k][0]) > 0.05 || fabs(cy - s[k][1]) > 0.05) FAIL("screen map differs: gpu %.4f %.4f cpu %.4f %.4f", s[k][0], s[k][1], cx, cy); }
            }
            for (i = 0; i < 3; i++) { e1[i] = w[1][i] - w[0][i]; e2[i] = w[2][i] - w[0][i]; toc[i] = c.P[i] - w[0][i]; }
            cross(e1, e2, n);
            f = dot(n, toc);                                                          /* occ_scenery.c facing rule */
            det = dot(v[0], (double[3]){ v[1][1]*v[2][2]-v[1][2]*v[2][1], v[1][2]*v[2][0]-v[1][0]*v[2][2], v[1][0]*v[2][1]-v[1][1]*v[2][0] });
            area = (s[1][0]-s[0][0]) * (s[2][1]-s[0][1]) - (s[1][1]-s[0][1]) * (s[2][0]-s[0][0]);
            if (fabs(f) < 1e-3 * (dot(n, n) + 1.0) || fabs(area) < 1e-3) continue;
            wchecked++; if (f > 0) wfront++; else wback++;
            if ((f > 0) != (det > 0)) FAIL("view det sign %g != world facing sign %g", det, f);
            if (f > 0 && !(area < 0.0)) FAIL("camera-facing scenery triangle has screen area %g (want < 0)", area);
            if (f < 0 && !(area > 0.0)) FAIL("back-facing scenery triangle has screen area %g (want > 0)", area);
            {   /* hy_state: 0x7E = 0x900; 0x7F = front > 0 ? 0x901 : 0x900. level: keep area * front > 0 (CPU raster) */
                u32 ff = 0x900u, bsp_p = nv_cull_face(0x900u, 0x901u), bsp_n = nv_cull_face(0x900u, 0x900u), scn = 0x404u /* hy_scn_pack first word pair */;
                if (bsp_p != 0x405u || bsp_n != 0x404u) FAIL("hy_state cull faces %x %x", bsp_p, bsp_n);
                if (nv_keeps(ff, bsp_p, area) != (area > 0.0)) FAIL("front=+1 state keeps the wrong faces");
                if (nv_keeps(ff, bsp_n, area) != (area < 0.0)) FAIL("front=-1 state keeps the wrong faces");
                if (nv_keeps(ff, scn, area) != (f > 0)) FAIL("scenery state (0x39C = 0x404) keeps %d, camera facing %d", nv_keeps(ff, scn, area), f > 0);
                if (nv_keeps(ff, bsp_p, area) == (f > 0)) FAIL("without the FRONT switch the front=+1 state would keep the scenery: area %g", area);
            }
        }
    }
}

static u32 *buf; /* the WC buffer under test */
static u32 off_of(const void *p) { return (u32)(__INTPTR_TYPE__)p & 0x0FFFFFFFu; }
static u32 exact_dw(const struct hy_sobj *o, u32 m)
{
    u32 i, dw = 6u;                                            /* cull FRONT, stride, final cull restore: 3 pairs */
    for (i = 0; i < m; i++) {
        u32 n = 3u * o[i].ntri, c = n / 2u;
        dw += 2u + 2u + c + (c + 0x1FEu) / 0x1FFu + (n & 1u ? 2u : 0u) + 2u;
    }
    return dw;
}

static long packs, fits, overs;
static void pack_case(u32 bbytes, u32 used_dw, u32 m, const u32 *nt, const u32 *nv, u32 cull_end)
{
    static u16 ixp[SC_MAX_TRI * 3]; static float vsp[200000];
    struct hy_sobj o[64];
    u32 i, j, w, wlim = bbytes / 4u, *end, vb = 0, vlow, cmd_end;
    u32 *base = buf;
    for (i = 0; i < wlim; i++) base[i] = 0xDEADBEEFu;
    for (i = 0; i < used_dw; i++) base[i] = 0xB5B50000u + i;
    for (i = 0; i < m; i++) {
        o[i].ntri = (u16)nt[i]; o[i].nv = (u16)nv[i];
        o[i].ix = ixp + (i ? (u32)(o[i-1].ix - ixp) + 3u * o[i-1].ntri : 0);
        o[i].vs = vsp + (i ? (u32)(o[i-1].vs - vsp) + 3u * o[i-1].nv : 0);
        for (j = 0; j < 3u * nt[i]; j++) ((u16 *)o[i].ix)[j] = (u16)(rnd() % nv[i]);
        for (j = 0; j < 3u * nv[i]; j++) ((float *)o[i].vs)[j] = (float)(r01() * 1000.0 - 500.0);
        vb += ((nv[i] * 12u) + 15u) & ~15u;
    }
    packs++;
    end = hy_scn_pack(base + used_dw, base, bbytes, o, m, cull_end);
    if (!end) {
        overs++;
        for (i = 0; i < used_dw; i++) if (base[i] != 0xB5B50000u + i) { FAIL("overflow touched the BSP words"); break; }
        for (i = used_dw; i < wlim; i++) if (base[i] != 0xDEADBEEFu) { FAIL("overflow wrote word %u", i); break; }
        return;
    }
    fits++;
    cmd_end = (u32)(end - base);
    if (cmd_end != used_dw + exact_dw(o, m)) FAIL("command words %u, expected %u", cmd_end - used_dw, exact_dw(o, m));
    vlow = wlim - vb / 4u;
    if (cmd_end + 20u > vlow) FAIL("commands %u (+20 tail) collide with the vertices from %u", cmd_end, vlow);
    for (i = cmd_end; i < vlow; i++) if (base[i] != 0xDEADBEEFu) { FAIL("gap word %u written", i); break; }
    for (i = 0; i < used_dw; i++) if (base[i] != 0xB5B50000u + i) { FAIL("BSP word %u clobbered", i); break; }
    w = used_dw;
    if (base[w] != 0x0004039Cu || base[w+1] != 0x404u) FAIL("no CULL_FACE FRONT first");
    w += 2;
    if (base[w] != 0x00041760u || base[w+1] != ((12u << 8) | 0x32u)) FAIL("stride word");
    w += 2;
    {   u32 vtop = wlim * 4u;
        for (i = 0; i < m; i++) {
            u32 nb = nv[i] * 12u, n = 3u * nt[i], got = 0, off, *src;
            vtop -= (nb + 15u) & ~15u;
            if (base[w] != 0x00041720u) { FAIL("obj %u array offset method %x", i, base[w]); return; }
            off = base[w+1]; w += 2;
            if (off != off_of((u8 *)base + vtop) || (off & 15u)) FAIL("obj %u offset %x want %x", i, off, off_of((u8 *)base + vtop));
            src = (u32 *)((u8 *)base + vtop);
            if (memcmp(src, o[i].vs, nb)) FAIL("obj %u vertices differ", i);
            if (base[w] != 0x000417FCu || base[w+1] != 5u) { FAIL("obj %u BEGIN", i); return; } w += 2;
            while ((base[w] & 0xC0001FFFu) == 0x40001800u) {
                u32 c = (base[w] >> 18) & 0x7FFu, q; w++;
                for (q = 0; q < c; q++, w++) {
                    if ((u16)base[w] != o[i].ix[got] || (got + 1u < n && (u16)(base[w] >> 16) != o[i].ix[got + 1u])) { FAIL("obj %u index %u", i, got); return; }
                    got += 2;
                }
            }
            if (got < n) { if (base[w] != 0x00041808u || (u16)base[w+1] != o[i].ix[got]) { FAIL("obj %u odd tail", i); return; } w += 2; got++; }
            if (got != n) FAIL("obj %u index count %u of %u", i, got, n);
            if (base[w] != 0x000417FCu || base[w+1] != 0u) { FAIL("obj %u END", i); return; } w += 2;
        }
    }
    if (base[w] != 0x0004039Cu || base[w+1] != cull_end) FAIL("cull restore %x", base[w+1]);
    w += 2;
    if (w != cmd_end) FAIL("walked %u words, packer says %u", w, cmd_end);
}

int main(void)
{
    static const u32 sizes[2] = { 0x10000u, 0x20000u };
    u32 it, k;
    char *raw = malloc(4u * 1024u * 1024u);
    __INTPTR_TYPE__ a = ((__INTPTR_TYPE__)raw + 0xFFFFF) & ~(__INTPTR_TYPE__)0xFFFFF;
    buf = (u32 *)a;
    /* a window that does not cross a 256 MB boundary (the array offsets keep 28 bits) */
    while ((off_of(buf) + 0x20000u) < off_of(buf)) buf = (u32 *)((u8 *)buf + 0x100000);
    winding();
    for (it = 0; it < 3000; it++) {
        u32 bb = sizes[rnd() & 1u], m = 1u + rnd() % 12u, nt[64], nv[64];
        for (k = 0; k < m; k++) { nt[k] = 1u + rnd() % (it & 1u ? 400u : 3000u); nv[k] = 3u + rnd() % (it & 2u ? 300u : 2500u); }
        pack_case(bb, rnd() % 6000u, m, nt, nv, (rnd() & 1u) ? 0x405u : 0x404u);
    }
    {   /* edge: one object at the largest size that still fits 64 KB behind 100 BSP words, then one more triangle / the vertices alone too big */
        u32 nt[1], nv[1], lo = 1, hi = 20000, best = 0, vb = ((700u * 12u) + 15u) & ~15u, slack;
        struct hy_sobj one;
        nv[0] = 700;
        while (lo <= hi) { u32 mid = (lo + hi) / 2;
            if ((100u + 6u + 20u + hy_draw_dw(3u * mid)) * 4u + vb <= 0x10000u) { best = mid; lo = mid + 1; } else hi = mid - 1; }
        nt[0] = best; pack_case(0x10000u, 100u, 1u, nt, nv, 0x405u);
        one.ntri = (u16)best;
        slack = 0x10000u - ((100u + exact_dw(&one, 1u) + 20u) * 4u + vb);
        if (slack > 256u) FAIL("fit bound is %u bytes looser than the exact layout", slack);
        nt[0] = best + 1u; pack_case(0x10000u, 100u, 1u, nt, nv, 0x405u);
        nt[0] = 10u; nv[0] = 6000u; pack_case(0x10000u, 100u, 1u, nt, nv, 0x405u);   /* 72 KB of vertices in a 64 KB buffer */
        printf("edge: largest single object %u tris\n", best);
    }
    printf("winding: %ld triangles (%ld facing, %ld away); pack: %ld cases, %ld fit, %ld overflow; fails %ld\n", wchecked, wfront, wback, packs, fits, overs, fails);
    puts(fails ? "FAILURES" : "ok");
    return fails != 0;
}
`

func extractBlock(t *testing.T, s, begin, end string) string {
	t.Helper()
	a, b := strings.Index(s, begin), strings.Index(s, end)
	if a < 0 || b < a {
		t.Fatalf("%s / %s markers not found in src/occ_hyb.c", begin, end)
	}
	return s[a:b]
}

func TestOccHybScenerySliceBWindingAndWCPacking(t *testing.T) {
	raw, err := os.ReadFile(filepath.Join("..", "..", "src", "occ_hyb.c"))
	if err != nil {
		t.Fatal(err)
	}
	s := strings.ReplaceAll(string(raw), "\r\n", "\n")
	drv := strings.NewReplacer(
		"@CAM@", extractBlock(t, s, "/* HY_CAM_BEGIN", "/* HY_CAM_END */"),
		"@ROWS@", extractBlock(t, s, "/* HY_ROWS_BEGIN", "/* HY_ROWS_END */"),
		"@SCN@", extractBlock(t, s, "/* HY_SCN_BEGIN", "/* HY_SCN_END */"),
	).Replace(hyScnDriver)
	dir := t.TempDir()
	src := filepath.Join(dir, "hyscn.c")
	if err := os.WriteFile(src, []byte(drv), 0o644); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, "hyscn")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	variants := [][]string{
		{"-m32", "-march=pentium3", "-O2", "-fno-pic", "-fno-pie"},
		{"-O2"},
	}
	var tried strings.Builder
	built := ""
	for _, cc := range hostCCs() {
		env := append(os.Environ(), "PATH="+filepath.Dir(cc)+string(os.PathListSeparator)+os.Getenv("PATH"))
		for _, v := range variants {
			args := append(append([]string{}, v...), "-Wall", "-Wextra", "-o", exe, src, "-lm")
			cmd := exec.Command(cc, args...)
			cmd.Env = env
			out, err := cmd.CombinedOutput()
			if err != nil {
				fmt.Fprintf(&tried, "%s %v: %v\n%s\n", cc, v, err, out)
				continue
			}
			if strings.Contains(string(out), "warning") {
				t.Errorf("%s %v: warnings building the scenery blocks:\n%s", cc, v, out)
			}
			built = strings.Join(v, " ")
			break
		}
		if built != "" {
			break
		}
	}
	if built == "" {
		t.Skipf("no host C compiler can build the scenery driver (set H7_HOST_CC):\n%s", tried.String())
	}
	cmd := exec.Command(exe)
	var out, errb bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &errb
	if err := cmd.Run(); err != nil {
		t.Fatalf("driver (%s): %v\nstdout:\n%s\nstderr:\n%s", built, err, out.String(), errb.String())
	}
	t.Logf("built with %s: %s", built, strings.TrimSpace(strings.ReplaceAll(out.String(), "\n", " | ")))
	if !strings.HasSuffix(strings.TrimSpace(out.String()), "ok") {
		t.Fatalf("scenery winding / packing check failed:\n%s", out.String())
	}
}
