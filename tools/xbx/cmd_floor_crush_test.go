package main

import "testing"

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
