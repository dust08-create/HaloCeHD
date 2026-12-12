package main

import "testing"

func TestDetCtrTag(t *testing.T) {
	for tag, want := range map[string]bool{"t779cdev": true, "t779codev": true, "t779cdev-os": true, "t779dev": false, "t779odev": false, "t779cp": false, "t779": false} {
		if got := detCtrTag(tag); got != want {
			t.Errorf("detCtrTag(%q) = %v, want %v", tag, got, want)
		}
	}
	if !detCounterSyms["seam_slog"] || detCounterSyms["seam_st"] {
		t.Errorf("detail counter list")
	}
}

func TestDetCtrManifestAndBits(t *testing.T) {
	norm := &SymTab{Tag: "t5cdev"} // a normal dev build whose base tag ends in c: the manifest says it is not a --det-ctr build
	if norm.isDetCtr() == false && !norm.NoMan {
		// manifest read: DetCtr false stays false whatever the tag says
	}
	withMan := &SymTab{Tag: "t5cdev", DetCtr: false, NoMan: false}
	if withMan.isDetCtr() {
		t.Errorf("a manifest with det_ctr false must win over a tag ending in cdev")
	}
	noMan := &SymTab{Tag: "t5cdev", NoMan: true}
	if !noMan.isDetCtr() {
		t.Errorf("without a manifest the tag ending is the guess")
	}
	det := &SymTab{Tag: "x", DetCtr: true}
	if !det.isDetCtr() {
		t.Errorf("manifest det_ctr true")
	}
	if why := detBitRefusal("t0d_on", []byte{8, 0, 0, 0}, withMan); why == "" {
		t.Errorf("t0d_on bit 8 must be refused on a normal build")
	}
	if why := detBitRefusal("t0d_on", []byte{2, 0, 0, 0}, withMan); why != "" {
		t.Errorf("t0d_on bit 2 (fence probe) is allowed: %s", why)
	}
	if why := detBitRefusal("cv0_on", []byte{1, 0, 0, 0}, det); why != "" {
		t.Errorf("a --det-ctr build takes cv0_on bit 1: %s", why)
	}
	if detNote("seam_rst", withMan) == "" || detNote("seam_rst", det) != "" || detNote("occ_st", withMan) != "" {
		t.Errorf("row notes")
	}
}
