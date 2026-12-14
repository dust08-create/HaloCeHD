package main

import (
	"os"
	"strings"
	"testing"
)

const layoutPath = "../../loader/probe0/layout.h"

func loadLayout(t *testing.T) map[string]uint64 {
	t.Helper()
	b, err := os.ReadFile(layoutPath)
	if err != nil {
		t.Fatal(err)
	}
	_, v, err := LayoutDefines(string(b))
	if err != nil {
		t.Fatal(err)
	}
	return v
}

type rng struct {
	name   string
	lo, hi uint64 // inclusive
}

func overlap(a, b rng) bool { return a.lo <= b.hi && b.lo <= a.hi }

// Staging and trampoline against the forbidden ranges: every place the staging block can land, every region whose page-directory entry the
// probe sets, and every range inside the block.
func TestStagingAvoidsForbiddenRanges(t *testing.T) {
	t.Parallel()
	v := loadLayout(t)
	need := func(n string) uint64 {
		x, ok := v[n]
		if !ok {
			t.Fatalf("layout.h has no %s", n)
		}
		return x
	}
	forbidden := []rng{
		{"low 16 MB", need("FORBID_LOW_LO"), need("FORBID_LOW_HI")},
		{"2BL page directory 0xF000", need("FORBID_PD_LO"), need("FORBID_PD_HI")},
		{"kernel image 0x10000", need("FORBID_KERNEL_LO"), need("FORBID_KERNEL_HI")},
		{"top of memory", need("FORBID_TOP_LO"), need("FORBID_TOP_HI")},
	}
	// the named ranges the brief singles out are in the list
	for _, a := range []uint64{0x2000, 0xF000, 0x10000, 0x400000, 0xC00000} {
		hit := false
		for _, f := range forbidden {
			if a >= f.lo && a <= f.hi {
				hit = true
			}
		}
		if !hit {
			t.Errorf("address %#x is not covered by a forbidden range", a)
		}
	}
	win := rng{"staging window", need("STAGE_WIN_LO"), need("STAGE_WIN_HI")}
	size := need("STAGE_SIZE")
	for _, f := range forbidden {
		if overlap(win, f) {
			t.Errorf("staging window %#x-%#x overlaps %s %#x-%#x", win.lo, win.hi, f.name, f.lo, f.hi)
		}
	}
	// every 4 MB region the probe may map is inside the window (the mapping reads the whole region, so it stays clear of forbidden ranges too)
	first, last := need("STAGE_REGION_FIRST"), need("STAGE_REGION_LAST")
	if first < 4 || last > 14 || first > last {
		t.Fatalf("regions %d..%d", first, last)
	}
	for r := first; r <= last; r++ {
		reg := rng{"region", r << 22, r<<22 + 0x3FFFFF}
		if reg.lo < win.lo || reg.hi > win.hi {
			t.Errorf("region %d outside the window", r)
		}
		for _, f := range forbidden {
			if overlap(reg, f) {
				t.Errorf("region %d overlaps %s", r, f.name)
			}
		}
		// the block is allocated inside one region: its first and last possible placements
		for _, start := range []uint64{reg.lo, reg.hi + 1 - size} {
			blk := rng{"block", start, start + size - 1}
			for _, f := range forbidden {
				if overlap(blk, f) {
					t.Errorf("block at %#x overlaps %s", start, f.name)
				}
			}
		}
	}
	// inside the block: every part inside STAGE_SIZE, no two overlapping, none on page 0 of memory
	parts := []rng{
		{"parameters", need("PB_MAGIC"), need("PB_LED_PG")},
		{"GDT", need("PB_GDT"), need("PB_GDT") + 23},
		{"GDTR", need("PB_GDTR"), need("PB_GDTR") + 5},
		{"trampoline", need("TR_CODE"), need("TR_CODE") + need("TR_CODE_MAX") - 1},
		{"stack", need("PB_STACK_LOW"), need("PB_STACK_TOP") - 1},
		{"test source", need("BLK_SRC"), need("BLK_SRC") + need("BLK_LEN") - 1},
		{"test destination", need("BLK_DST"), need("BLK_DST") + need("BLK_LEN") - 1},
	}
	for i, a := range parts {
		if a.hi >= size {
			t.Errorf("%s ends at %#x, past the block (%#x)", a.name, a.hi, size)
		}
		for _, b := range parts[i+1:] {
			if overlap(a, b) {
				t.Errorf("%s and %s overlap", a.name, b.name)
			}
		}
	}
	if need("BLK_LEN")%4 != 0 || need("BLK_SRC")%4 != 0 || need("BLK_DST")%4 != 0 {
		t.Error("test block not dword aligned (the trampoline sums dwords)")
	}
}

func TestLayoutIncHasEveryDefine(t *testing.T) {
	t.Parallel()
	b, err := os.ReadFile(layoutPath)
	if err != nil {
		t.Fatal(err)
	}
	names, vals, err := LayoutDefines(string(b))
	if err != nil {
		t.Fatal(err)
	}
	if len(names) < 30 {
		t.Fatalf("only %d defines parsed", len(names))
	}
	inc, err := LayoutInc(string(b))
	if err != nil {
		t.Fatal(err)
	}
	for _, n := range names {
		if !strings.Contains(inc, "%define "+n+" ") {
			t.Errorf("%s missing from layout.inc", n)
		}
	}
	if vals["TR_CODE"] != 0x100 {
		t.Errorf("TR_CODE %#x", vals["TR_CODE"])
	}
	if _, _, err := LayoutDefines("#define A 1\n#define A 2\n"); err == nil {
		t.Error("a name defined twice was accepted")
	}
}
