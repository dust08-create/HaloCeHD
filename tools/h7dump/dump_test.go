package h7dump

import (
	"bytes"
	"encoding/binary"
	"strings"
	"testing"
)

// synthDump builds a .h7d the way src/dw/dw_dump.c writes it: header, control block, record, rings, page table copy, page class map, stored pages.
// Page 0x10 (RAM 0x10000) is Verified, page 0x11 Zero, page 0x12 Stash (a page the reset destroyed), page 0x13 Stale, page 0x14 Free.
// The process maps VA 0x2E3000 to page 0x10, VA 0x2E4000 to page 0x12 and VA 0x2E5000 to page 0x13 (stale).
func synthDump(t *testing.T, flags uint32) []byte {
	t.Helper()
	arena := synthetic(t)
	f := make([]byte, DOffData)
	put(f, 0, DumpMagic)
	put(f, 4, DumpVersion)
	put(f, 8, flags)
	put(f, 12, 0x100) // 1 MiB of RAM
	put(f, 16, 2)     // two stored pages
	put(f, 20, 7)
	put(f, 24, 8)
	put(f, 28, 1)
	copy(f[96:], "C0003-ABCD")
	copy(f[112:], "t673pta1")
	copy(f[DOffCtl:], arena[:CtlSize])
	// record: header 16 bytes, then the words
	rec := f[DOffRec:]
	w := func(i int, v uint32) { put(rec, RecHdr+4*i, v) }
	w(1, 2) // cause KBCEX
	w(3, 3) // fires
	w(6, 1500)
	w(10, 0x4000) // cr3
	w(15, 1)      // regs valid
	// regs: edi esi ebx edx ecx eax ebp eip cs eflags esp ss
	w(24+6, 0x2E3F00) // ebp
	w(24+7, 0x11234)  // eip
	w(24+10, 0x2E3EF0)
	w(67, 3) // nst
	w(122, 0x11111)
	w(123, 0x22222)
	w(124, 0x33333)
	copy(rec[RecHdr+116*4:], "t673pta1")
	copy(f[DOffRing:], arena[OffRings:OffRings+RingsSize])
	// page tables: PDE 0 (VAs < 4 MB) with three mapped pages
	pt := f[DOffPT:]
	put(pt, 0, PTMagic)
	put(pt, 4, 0x4000)
	put(pt, 8, 2)
	put(pt, 16, 0)                  // dir[0] = PDE 0
	put(pt, 20, 832)                // dir[1] = PDE 832 (0xD0000000: the kernel stacks, a page table outside the identity map, hardware t673pta3)
	put(pt, 0x3000+4*0xA2, 0x10003) // VA 0xD00A2000 -> page 0x10
	put(pt, 0x1000, 0x5003)
	put(pt, 0x2000+4*0x2E3, 0x10003)
	put(pt, 0x2000+4*0x2E4, 0x12003)
	put(pt, 0x2000+4*0x2E5, 0x13003)
	pm := f[DOffPMap:]
	pm[0x10], pm[0x11], pm[0x12], pm[0x13], pm[0x14] = PCVerified, PCZero, PCStash, PCStale, PCFree
	// the stack page (0x10): ebp chain at 0x2E3F00: [next ebp = 0x2E3F40, ret = 0x11300]; 0x2E3F40: [0, 0x11400]
	p10 := make([]byte, PageSize)
	put(p10, 0xF00, 0x2E3F40)
	put(p10, 0xF04, 0x11300)
	put(p10, 0xF40, 0)
	put(p10, 0xF44, 0x11400)
	copy(p10, "map: bloodgulch")
	put(p10, 0xEF0, 0x11111) // ESP: the same words the record carries, and deeper ones
	put(p10, 0xEF4, 0x22222)
	put(p10, 0xEF8, 0x33333)
	put(p10, 0xEFC, 0x44444)
	p12 := bytes.Repeat([]byte{0xAB}, PageSize)
	return append(append(f, p10...), p12...)
}

func TestOpenAndRead(t *testing.T) {
	d, err := Open(bytes.NewReader(synthDump(t, DFlagDone)))
	if err != nil {
		t.Fatal(err)
	}
	if d.Hdr.ID != "C0003-ABCD" || d.Hdr.Tag != "t673pta1" || d.Rec.Tag != "t673pta1" || d.Rec.Fires != 3 || d.Rec.CR3 != 0x4000 {
		t.Fatalf("header/record: %+v %+v", d.Hdr, d.Rec)
	}
	if d.Arena == nil || d.Arena.Rings[RCrumb].Nent != 256 {
		t.Fatalf("arena not reconstructed: %+v", d.Arena)
	}
	// virtual read through the page table: the map name at VA 0x2E3000 is on page 0x10 (verified)
	b, ok := d.ReadVirt(0x2E3000, 15)
	if !allOK(ok) || string(b) != "map: bloodgulch" {
		t.Fatalf("map name: %q %v", b, ok)
	}
	// a stash page, then a stale page (no data) and a zero page
	if b, ok := d.ReadVirt(0x2E4000, 4); !allOK(ok) || !bytes.Equal(b, []byte{0xAB, 0xAB, 0xAB, 0xAB}) {
		t.Fatalf("stash page: %x %v", b, ok)
	}
	if _, ok := d.ReadVirt(0x2E5000, 4); anyOK(ok) {
		t.Fatal("a stale page must have no data")
	}
	if b, ok := d.ReadPhys(0x11000, 8); !allOK(ok) || !bytes.Equal(b, make([]byte, 8)) {
		t.Fatalf("zero page: %x %v", b, ok)
	}
	if _, ok := d.ReadPhys(0x14000, 8); anyOK(ok) {
		t.Fatal("a free page must have no data")
	}
	// a read that crosses from a good page into a stale one: the mask splits it
	b, ok = d.ReadPhys(0x12FFE, 4)
	if !(ok[0] && ok[1] && !ok[2] && !ok[3]) || b[0] != 0xAB {
		t.Fatalf("crossing read: %x %v", b, ok)
	}
	// the identity map above 0x80000000, and an address no page table holds
	if pa, good := d.Phys(0x80010000); !good || pa != 0x10000 {
		t.Fatalf("identity: %#x %v", pa, good)
	}
	if _, good := d.Phys(0x80200000); good {
		t.Fatal("identity address past RAM must not translate")
	}
	if pa, good := d.Phys(0xD00A2F00); !good || pa != 0x10F00 {
		t.Fatalf("a kernel VA outside the identity range goes through its page table: %#x %v", pa, good)
	}
	if _, good := d.Phys(0x500000); good {
		t.Fatal("a VA without a page table must not translate")
	}
	if v, good := d.U32(0x2E3F44); !good || v != 0x11400 {
		t.Fatalf("U32: %#x %v", v, good)
	}
}

func TestFramesAndStack(t *testing.T) {
	d, err := Open(bytes.NewReader(synthDump(t, DFlagDone)))
	if err != nil {
		t.Fatal(err)
	}
	f := d.Frames(16)
	want := []uint32{0x11234, 0x11300, 0x11400}
	if len(f) != len(want) {
		t.Fatalf("frames %x", f)
	}
	for i := range want {
		if f[i] != want[i] {
			t.Fatalf("frames %x, want %x", f, want)
		}
	}
	if st := d.StackWords(8); len(st) < 3 || st[0] != 0x11111 {
		t.Fatalf("stack words %x", st)
	}
}

func TestRefusals(t *testing.T) {
	if _, err := Open(bytes.NewReader(synthDump(t, 0))); err == nil || !strings.Contains(err.Error(), "not complete") {
		t.Fatalf("an incomplete dump must be refused, got %v", err)
	}
	b := synthDump(t, DFlagDone)
	binary.LittleEndian.PutUint32(b, 0)
	if _, err := Open(bytes.NewReader(b)); err == nil || !strings.Contains(err.Error(), "magic") {
		t.Fatalf("bad magic: %v", err)
	}
	b = synthDump(t, DFlagDone)
	put(b, 16, 5) // the header says 5 stored pages, the map holds 2
	if _, err := Open(bytes.NewReader(b)); err == nil || !strings.Contains(err.Error(), "stores") {
		t.Fatalf("page count mismatch: %v", err)
	}
	if _, err := Open(bytes.NewReader(b[:100])); err == nil {
		t.Fatal("a truncated file must be refused")
	}
}

// a copy cut short of DOffData + NData*4096 is refused, and a reader that cannot report its size still never returns short data as good.
func TestTruncatedDump(t *testing.T) {
	b := synthDump(t, DFlagDone)
	cut := b[:len(b)-100]
	if _, err := Open(bytes.NewReader(cut)); err == nil || !strings.Contains(err.Error(), "truncated") {
		t.Fatalf("a truncated dump must be refused, got %v", err)
	}
	d, err := Open(noSize{bytes.NewReader(cut)})
	if err != nil {
		t.Fatal(err)
	}
	if _, ok := d.ReadPhys(0x12000, 4096); anyOK(ok) {
		t.Fatal("a short read of a stored page must not be reported as data")
	}
	if b, ok := d.ReadPhys(0x10000, 4); !allOK(ok) || len(b) != 4 {
		t.Fatalf("an intact page still reads: %v", ok)
	}
}

type noSize struct{ r *bytes.Reader }

func (n noSize) ReadAt(p []byte, off int64) (int, error) { return n.r.ReadAt(p, off) }

func TestHexDumpMask(t *testing.T) {
	s := HexDump(0x1000, []byte{0x41, 0x42, 0, 0}, []bool{true, true, false, true})
	if !strings.Contains(s, "41 42 ?? 00") || !strings.Contains(s, "AB?.") {
		t.Fatalf("hexdump: %q", s)
	}
}

func allOK(ok []bool) bool {
	for _, g := range ok {
		if !g {
			return false
		}
	}
	return true
}
func anyOK(ok []bool) bool {
	for _, g := range ok {
		if g {
			return true
		}
	}
	return false
}

// TestDumpLayoutMatchesHeader: the dump file layout and page classes are the header's macros.
func TestDumpLayoutMatchesHeader(t *testing.T) {
	h := headerDefs(t)
	want := map[string]uint32{
		"DW_D_MAGIC": DumpMagic, "DW_D_VERSION": DumpVersion, "DW_D_OFF_CTL": DOffCtl, "DW_D_OFF_REC": DOffRec, "DW_D_OFF_RING": DOffRing, "DW_D_OFF_PT": DOffPT,
		"DW_D_PT_SIZE": DPTSize, "DW_D_OFF_PMAP": DOffPMap, "DW_D_OFF_DATA": DOffData, "DW_PMAP_SIZE": PMapSize, "DW_RINGS_SIZE": RingsSize, "DW_OFF_RECORD": OffRecord,
		"DW_PT_MAGIC": PTMagic, "DW_D_FLAG_COMPLETE": DFlagDone, "DW_DUMP_KEEP": DumpKeep,
		"DW_PC_FREE": PCFree, "DW_PC_VERIFIED": PCVerified, "DW_PC_ZERO": PCZero, "DW_PC_STASH": PCStash, "DW_PC_STALE": PCStale, "DW_PC_UNREAD": PCUnread, "DW_PC_STASH_UNV": PCStashUnv,
	}
	for n, g := range want {
		hv, ok := h[n]
		if !ok {
			t.Errorf("%s: not in src/dw/dw.h", n)
		} else if hv != g {
			t.Errorf("%s: header %#x, Go %#x", n, hv, g)
		}
	}
	if DOffPT+DPTSize != DOffPMap || DOffPMap+PMapSize != DOffData {
		t.Error("dump sections are not contiguous")
	}
}
