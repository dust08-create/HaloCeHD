package h7dump

import (
	"encoding/binary"
	"strings"
	"testing"
)

func put(b []byte, off int, v uint32) { binary.LittleEndian.PutUint32(b[off:], v) }

// synthetic builds a capture the way dw_boot does (dw_arena.c dw_tab_init + seal), with the header's ring geometry.
func synthetic(t *testing.T) []byte {
	t.Helper()
	h := headerDefs(t)
	b := make([]byte, ClearSize)
	put(b, CVersion, Version)
	put(b, CSize, ArenaSize)
	put(b, CPhys, ArenaPhys)
	put(b, CBootSeq, 1)
	for i, n := range []string{"SCOPE", "GPU", "WAIT", "CRUMB", "FRAME", "FOP"} {
		d := CRingTab + i*RingDesc
		put(b, d, h["DW_"+n+"_OFF"])
		put(b, d+4, h["DW_"+n+"_N"])
		put(b, d+8, h["DW_"+n+"_E"])
	}
	put(b, CHdrCRC, HdrCRC(b))
	put(b, CMagic, Magic)
	return b
}

func TestParseAndWrap(t *testing.T) {
	b := synthetic(t)
	a, err := Parse(b)
	if err != nil {
		t.Fatal(err)
	}
	// 1500 scope records: the ring (1024) wraps; Records returns the newest 1024, oldest first
	rg := a.Rings[RScope]
	for i := uint32(0); i < 1500; i++ {
		off := int(rg.Off + (i&(rg.Nent-1))*rg.Esize)
		put(b, off, i)
		put(b, off+4, 0x1000+i)
	}
	put(b, CRingTab+RScope*RingDesc+12, 1500)
	a, _ = Parse(b)
	rec := a.Records(RScope)
	if len(rec) != 1024 || rec[0][0] != 476 || rec[1023][0] != 1499 || rec[1023][1] != 0x1000+1499 {
		t.Fatalf("wrapped ring: %d records, first %v last %v", len(rec), rec[0], rec[len(rec)-1])
	}
	// fewer records than the ring holds
	put(b, CRingTab+RFop*RingDesc+12, 3)
	a, _ = Parse(b)
	if n := len(a.Records(RFop)); n != 3 {
		t.Fatalf("fop ring: %d records, want 3", n)
	}
}

func TestParseRefusals(t *testing.T) {
	good := synthetic(t)
	cases := map[string]func([]byte){
		"magic":   func(b []byte) { put(b, CMagic, 0) },
		"version": func(b []byte) { put(b, CVersion, 2) },
		"crc":     func(b []byte) { put(b, CRingTab+RGPU*RingDesc+4, 128) },
		"ring":    func(b []byte) { put(b, CRingTab+RGPU*RingDesc+4, 100); put(b, CHdrCRC, HdrCRC(b)) },
	}
	for name, mut := range cases {
		b := append([]byte(nil), good...)
		mut(b)
		if _, err := Parse(b); err == nil {
			t.Errorf("%s: accepted", name)
		}
	}
	if _, err := Parse(good[:100]); err == nil {
		t.Error("short capture accepted")
	}
}

func TestHeadIsNotInCRC(t *testing.T) {
	b := synthetic(t)
	put(b, CRingTab+RFrame*RingDesc+12, 12345) // the head moves all the time: it must not break the seal
	if _, err := Parse(b); err != nil {
		t.Fatal(err)
	}
}

func TestSummaryAndCost(t *testing.T) {
	b := synthetic(t)
	put(b, CCost+RFrame*4, 100)
	put(b, CCost+RScope*4, 10)
	put(b, CRingTab+RFrame*RingDesc+12, 10)  // 10 frames this boot
	put(b, CRingTab+RScope*RingDesc+12, 500) // 500 scope records
	a, err := Parse(b)
	if err != nil {
		t.Fatal(err)
	}
	cy, fr := a.FrameCost()
	if fr != 10 || cy != (500*10+10*100)/10.0 {
		t.Fatalf("FrameCost = %v over %d frames", cy, fr)
	}
	s := a.Summary(1400)
	for _, w := range []string{"scope", "frame", "ring cost per frame: 600 cycles over 10 frames"} {
		if !strings.Contains(s, w) {
			t.Errorf("summary lacks %q:\n%s", w, s)
		}
	}
	for r := 0; r < NRing; r++ {
		if Format(r, make([]uint32, 8)) == "" {
			t.Errorf("Format(%d) empty", r)
		}
	}
}
