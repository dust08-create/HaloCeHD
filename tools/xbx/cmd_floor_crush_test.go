package main

import "testing"

const (
	fcOffID      = 0
	fcOffSize    = 8
	fcOffMin     = 12
	fcOffMax     = 16
	fcOffProfile = 32
)

func TestFloorCrushScan(t *testing.T) {
	raw := make(xbs, fcSlotStride*fcMaxSlots)
	put := func(i int, id, size, min uint32, prof byte) {
		o := i * fcSlotStride
		copy(raw[o+fcOffID:], appendU32(nil, id))
		copy(raw[o+fcOffSize:], appendU32(nil, size))
		copy(raw[o+fcOffMin:], appendU32(nil, min))
		raw[o+fcOffProfile] = prof
	}
	put(0, 1, 4096, 4096, 0)  // FIXED at floor
	put(1, 2, 65536, 4096, 0) // FIXED above min is not a violation (never shrinks)
	put(2, 3, 8192, 4096, 1)  // elastic above floor: violation
	put(3, 4, 4096, 4096, 2)  // elastic at floor: ok
	put(4, 0, 99999, 0, 1)    // free slot ignored
	bad := floorCrushScan(raw)
	if len(bad) != 1 || bad[0].Slot != 2 || bad[0].ID != 3 || bad[0].Size != 8192 || bad[0].Min != 4096 {
		t.Fatalf("want exactly slot 2 flagged, got %+v", bad)
	}
}

func TestFloorCrushLadder(t *testing.T) {
	want := []uint32{64, 48, 40, 32}
	for i, w := range want {
		if floorCrushCaps[i] != w {
			t.Fatalf("ladder %v, want %v", floorCrushCaps, want)
		}
	}
	if got := floorCrushFreeKB(48, 40*1024); got != 8*1024 {
		t.Fatalf("free %d", got)
	}
	if got := floorCrushFreeKB(32, 33*1024); got >= 0 {
		t.Fatalf("expected negative free, got %d", got)
	}
}

func fcPut(raw xbs, i int, id, size, min, max uint32, prof byte) {
	o := i * fcSlotStride
	copy(raw[o+fcOffID:], appendU32(nil, id))
	copy(raw[o+fcOffSize:], appendU32(nil, size))
	copy(raw[o+fcOffMin:], appendU32(nil, min))
	copy(raw[o+fcOffMax:], appendU32(nil, max))
	raw[o+fcOffProfile] = prof
}

func TestFloorCrushGrown(t *testing.T) {
	raw := make(xbs, fcSlotStride*fcMaxSlots)
	fcPut(raw, 0, 1, 1<<20, 0, 6144<<10, 1)       // seam grown
	fcPut(raw, 1, 2, 64<<10, 64<<10, 384<<10, 1)  // culler at floor
	fcPut(raw, 2, 3, 128<<10, 64<<10, 384<<10, 1) // culler grown (any slot of the group suffices)
	fcPut(raw, 3, 4, 44<<10, 0, 44<<10, 1)        // tick grown
	st := floorCrushGrown(raw)
	if len(st) != 4 || !st[0].IsGrow || !st[1].IsGrow || st[1].Live != 2 || st[1].Grown != 1 || !st[2].IsGrow || st[3].IsGrow {
		t.Fatalf("pools %+v", st)
	}
	if floorCrushAllGrown(st) {
		t.Fatal("dch missing must fail the phase")
	}
	fcPut(raw, 4, 5, 26<<10, 13<<10, 52<<10, 2)
	st = floorCrushGrown(raw)
	if !floorCrushAllGrown(st) || !floorCrushPhaseOK(150, st) || floorCrushPhaseOK(149, st) {
		t.Fatalf("all grown / frame gate wrong: %+v", st)
	}
	// crushed: every pool back at min_b -> phase 1/3 must fail
	fcPut(raw, 0, 1, 0, 0, 6144<<10, 1)
	if floorCrushAllGrown(floorCrushGrown(raw)) {
		t.Fatal("a crushed seam pool must not count as grown")
	}
	// FIXED slots with a matching max_b never count
	fcPut(raw, 0, 1, 1<<20, 0, 6144<<10, 0)
	if floorCrushGrown(raw)[0].IsGrow {
		t.Fatal("FIXED slot counted as grown")
	}
}

func TestFloorCrushCrush(t *testing.T) {
	ok := floorCrushStep{CapMB: 32, FrameDelta: 130, Reclaims: 4, FreeKB: -1}
	if r := floorCrushCrush([]floorCrushStep{ok}, 32); !r.OK || r.Violations != 0 {
		t.Fatalf("%+v", r)
	}
	bad := ok
	bad.Violations = []floorCrushFail{{Slot: 1, ID: 2, Profile: 1, Size: 8, Min: 4}}
	if r := floorCrushCrush([]floorCrushStep{ok, bad}, 32); r.OK || r.Violations != 1 {
		t.Fatalf("%+v", r)
	}
	if r := floorCrushCrush([]floorCrushStep{ok}, 0); r.OK {
		t.Fatal("never reaching negative free RAM must fail")
	}
	stall := ok
	stall.FrameDelta = 10
	if r := floorCrushCrush([]floorCrushStep{stall}, 32); r.OK {
		t.Fatal("a frame stall (crash) must fail")
	}
}
