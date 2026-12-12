package main

import "testing"

func TestDetCtrManifestAndBits(t *testing.T) {
	norm := &SymTab{Tag: "t5cdev"} // a normal dev build whose base tag ends in c: the manifest says it is not a --det-ctr build
	if norm.isDetCtr() || norm.noManifest() != "" {
		t.Errorf("a manifest with det_ctr false must win over a tag ending in cdev")
	}
	noMan := &SymTab{Tag: "t5cdev", NoMan: true}
	if noMan.isDetCtr() || noMan.noManifest() == "" {
		t.Errorf("without a manifest xbx must not guess from the tag: it refuses and says the manifest is missing")
	}
	det := &SymTab{Tag: "x", DetCtr: true}
	if !det.isDetCtr() {
		t.Errorf("manifest det_ctr true")
	}
	if why := detBitRefusal("t0d_on", []byte{8, 0, 0, 0}, norm); why == "" {
		t.Errorf("t0d_on bit 8 must be refused on a normal build")
	}
	if why := detBitRefusal("t0d_on", []byte{8, 0, 0, 0}, noMan); why == "" {
		t.Errorf("t0d_on bit 8 without a manifest must be refused with the missing-manifest text")
	}
	if why := detBitRefusal("t0d_on", []byte{2, 0, 0, 0}, norm); why != "" {
		t.Errorf("t0d_on bit 2 (fence probe) is allowed: %s", why)
	}
	if why := detBitRefusal("cv0_on", []byte{1, 0, 0, 0}, det); why != "" {
		t.Errorf("a --det-ctr build takes cv0_on bit 1: %s", why)
	}
	if detNote("seam_rst", norm) == "" || detNote("seam_rst", det) != "" || detNote("occ_st", norm) != "" {
		t.Errorf("row notes")
	}
	if detCounterSyms["seam_wait"] || !detRowSyms["seam_wait"] || detNote("seam_wait", norm) == "" {
		t.Errorf("seam_wait[0..8] is valid in a normal build: only its detail rows are noted")
	}
	for _, n := range []string{"seam_src", "seam_flags", "seam_tcfd", "seam_nopf", "seam_mbat", "seam_mbud", "seam_slog"} {
		if !detCounterSyms[n] {
			t.Errorf("%s must be in the detail list", n)
		}
	}
	if detCounterSyms["seam_st"] {
		t.Errorf("seam_st is an overlay counter, not a detail symbol")
	}
}
