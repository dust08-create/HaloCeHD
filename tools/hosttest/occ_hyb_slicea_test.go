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
	memStealDwellFrames = uint32(90)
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
	bodyInUse     bool
	bodyRlin      uint32
	zRlin         uint32
	zRlinValid    bool
	zFenceLanded  [2]bool

	depthAlloc bool
	pushAlloc  bool
	pushBytes  uint32
	cpuDwell   uint32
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
	if h.bodyInUse && int32(h.gpuGetLin-h.bodyRlin) >= 0 {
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
		depthAlloc:   true,
		pushAlloc:    true,
		pushBytes:    occHybPushMaxBytes,
		bodyInUse:    true,
		bodyRlin:     5004,
		zRlin:        8004,
		zRlinValid:   true,
		zFenceLanded: [2]bool{false, true},
		gpuGetLin:    4000,
		pressure:     true,
	}

	// Under active pressure while GPU GET < bodyRlin and fence[0] unlanded: neither buffer may be released.
	h.tryRelease(true)
	if !h.pushAlloc || !h.depthAlloc {
		t.Fatalf("premature release while NV2A active: push=%v depth=%v", h.pushAlloc, h.depthAlloc)
	}

	// GET passes bodyRlin (5004), but not zRlin (8004) and fence[0] still pending: push frees, depth stays pinned.
	h.gpuGetLin = 5004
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

	// Dwell release check: stays allocated below MEM_STEAL_DWELL_FRAMES, releases at 90.
	h.depthAlloc = true
	h.pressure = false
	for i := uint32(1); i < memStealDwellFrames; i++ {
		h.cpuDwell++
	}
	if h.cpuDwell >= memStealDwellFrames {
		t.Fatalf("expected dwell < %d", memStealDwellFrames)
	}
	h.cpuDwell++
	if h.cpuDwell >= memStealDwellFrames {
		h.tryRelease(true)
	}
	if h.depthAlloc {
		t.Fatalf("expected depth released after %d CPU dwell frames", memStealDwellFrames)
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
