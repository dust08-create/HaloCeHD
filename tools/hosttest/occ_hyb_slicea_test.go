package hosttest

import (
	"os"
	"path/filepath"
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
