package h7dump

// The full RAM dump (.h7d) of the dw module (#659 design, slice S4 #673). src/dw/dw_dump.c writes it on the boot after a crash into
// D:\crashes\<id>\dump.h7d; the layout constants are the DW_D_* / DW_PC_* macros of src/dw/dw.h (layout_test.go holds them equal).
//
//	0x00000  4 KB     header (header words below)
//	0x01000  4 KB     the control block at the crash (ring heads)
//	0x02000  4 KB     the sealed record: 16 byte header + struct dw_rec (registers, stack words)
//	0x03000  40 KB    the six rings at the crash
//	0x0D000  300 KB   the page table copy: header page, the crashed process's page directory, up to 73 page tables
//	0x58000  32 KB    the page class map: one byte per 4 KB physical page (PC*)
//	0x60000  ...      the stored pages (classes Verified, Stash, StashUnv) in ascending page order, 4 KB each
//
// A page is exact pre-crash content when its class is Verified (read from RAM, equal to the hash taken in the fatal path), Stash (the page
// the quick reboot destroys, saved in the arena and checked against its hash) or Zero. StashUnv is stored but its hash differed (a DMA wrote
// it while the stash was taken). Stale (RAM changed after the crash, no stash copy), Free (not allocated at the crash) and Unread have no data.

import (
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"os"
	"strings"
)

// The dump file layout (src/dw/dw.h).
const (
	DumpMagic    = 0x31443748 // 'H' '7' 'D' '1'
	DumpVersion  = 1
	DOffCtl      = 0x001000
	DOffRec      = 0x002000
	DOffRing     = 0x003000
	DOffPT       = 0x00D000
	DPTSize      = 0x04B000
	DOffPMap     = 0x058000
	DOffData     = 0x060000
	PMapSize     = 0x8000
	RingsSize    = 0x00A000
	OffRecord    = 0x001000 // the record's place in the arena (and in a reconstructed capture)
	PTMagic      = 0x54504D44
	DFlagDone    = 1
	PageSize     = 0x1000
	IdentityBase = 0x80000000 // kernel VA = this + physical (the contiguous identity map)
	RecHdr       = 16
	DumpKeep     = 2
)

// Page classes of the class map (DW_PC_*).
const (
	PCFree     = 0
	PCVerified = 1
	PCZero     = 2
	PCStash    = 3
	PCStale    = 4
	PCUnread   = 5
	PCStashUnv = 6
	NClass     = 7
)

// ClassNames in class order.
var ClassNames = [NClass]string{"free", "verified", "zero", "stash", "stale", "unread", "stash-unverified"}

// Header is the decoded header page.
type Header struct {
	Flags, Top, NData, FireBoot, DumpBoot, Reset, HSCycles, HashCycles uint32
	Count                                                              [NClass]uint32
	NStash, HSFlags, NHash, Bytes, MS, Mode, Fires                     uint32
	ID, Tag                                                            string
}

// Record is the sealed crash record (struct dw_rec of src/dw/dw_fire.c).
type Record struct {
	Cause, Boot, Fires, Tick, Presents, IRQL, CR0, CR2, CR3, EFlags, Streak, Drill, Have uint32
	P                                                                                    [8]uint32
	Regs                                                                                 [12]uint32 // edi esi ebx edx ecx eax ebp eip cs eflags esp ss
	Heads                                                                                [NRing]uint32
	Stack                                                                                []uint32 // the validated stack words from ESP
	Tag                                                                                  string
}

// RegNames in the order of Record.Regs.
var RegNames = [12]string{"edi", "esi", "ebx", "edx", "ecx", "eax", "ebp", "eip", "cs", "eflags", "esp", "ss"}

// Dump is an opened .h7d.
type Dump struct {
	Hdr    Header
	Arena  *Arena // the control block, record and rings put back at their arena offsets (a 0x2A000 byte capture)
	Rec    Record
	CR3    uint32
	PD     [1024]uint32
	PTs    map[int][]uint32 // page directory index -> the 1024 PTEs
	PTFull bool
	PMap   []byte
	slot   []uint32 // page -> index among the stored pages
	f      io.ReaderAt
	closer io.Closer
}

// Close releases the file.
func (d *Dump) Close() error {
	if d.closer != nil {
		return d.closer.Close()
	}
	return nil
}

func cstr(b []byte) string {
	if i := strings.IndexByte(string(b), 0); i >= 0 {
		b = b[:i]
	}
	return string(b)
}

// OpenFile opens and parses a dump file.
func OpenFile(path string) (*Dump, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	d, err := Open(f)
	if err != nil {
		f.Close()
		return nil, err
	}
	d.closer = f
	return d, nil
}

// Open parses a dump from r (the data pages stay on r).
func Open(r io.ReaderAt) (*Dump, error) {
	head := make([]byte, DOffData)
	if _, err := r.ReadAt(head, 0); err != nil {
		return nil, fmt.Errorf("dump: header and sections: %w", err)
	}
	if u32(head, 0) != DumpMagic {
		return nil, fmt.Errorf("dump: magic %#x, want %#x", u32(head, 0), uint32(DumpMagic))
	}
	if u32(head, 4) != DumpVersion {
		return nil, fmt.Errorf("dump: version %d, want %d", u32(head, 4), DumpVersion)
	}
	d := &Dump{f: r}
	h := &d.Hdr
	h.Flags, h.Top, h.NData, h.FireBoot, h.DumpBoot, h.Reset, h.HSCycles, h.HashCycles = u32(head, 8), u32(head, 12), u32(head, 16), u32(head, 20), u32(head, 24), u32(head, 28), u32(head, 32), u32(head, 36)
	for i := 0; i < NClass; i++ {
		h.Count[i] = u32(head, 40+4*i)
	}
	h.NStash, h.HSFlags, h.NHash, h.Bytes, h.MS, h.Mode, h.Fires = u32(head, 68), u32(head, 72), u32(head, 76), u32(head, 80), u32(head, 84), u32(head, 88), u32(head, 92)
	h.ID, h.Tag = cstr(head[96:112]), cstr(head[112:136])
	if h.Flags&DFlagDone == 0 {
		return nil, errors.New("dump: not complete (the writer did not finish: a dump.tmp, never renamed)")
	}
	if h.Top == 0 || h.Top > 32768 {
		return nil, fmt.Errorf("dump: %d pages", h.Top)
	}
	// the arena capture: control block at 0, record at 0x1000, rings at OffRings
	cap := make([]byte, ClearSize)
	copy(cap, head[DOffCtl:DOffCtl+CtlSize])
	copy(cap[OffRecord:], head[DOffRec:DOffRec+PageSize])
	copy(cap[OffRings:], head[DOffRing:DOffRing+RingsSize])
	a, err := Parse(cap)
	if err != nil {
		return nil, fmt.Errorf("dump: control block: %w", err)
	}
	d.Arena = a
	d.Rec = decodeRecord(head[DOffRec : DOffRec+PageSize])
	// the page tables
	pt := head[DOffPT : DOffPT+DPTSize]
	d.PTs = map[int][]uint32{}
	if u32(pt, 0) == PTMagic {
		d.CR3 = u32(pt, 4)
		n := int(u32(pt, 8))
		d.PTFull = u32(pt, 12)&2 != 0
		for i := range d.PD {
			d.PD[i] = u32(pt, 0x1000+4*i)
		}
		for j := 0; j < n && 0x2000+(j+1)*0x1000 <= len(pt); j++ {
			idx := int(u32(pt, 16+4*j))
			ptes := make([]uint32, 1024)
			for k := range ptes {
				ptes[k] = u32(pt, 0x2000+j*0x1000+4*k)
			}
			d.PTs[idx] = ptes
		}
	}
	d.PMap = append([]byte(nil), head[DOffPMap:DOffPMap+PMapSize]...)
	d.slot = make([]uint32, h.Top)
	var n uint32
	for pg := uint32(0); pg < h.Top; pg++ {
		d.slot[pg] = n
		if stored(d.PMap[pg]) {
			n++
		}
	}
	if n != h.NData {
		return nil, fmt.Errorf("dump: the page map stores %d pages, the header says %d", n, h.NData)
	}
	if sz, known := readerSize(r); known {
		if want := int64(DOffData) + int64(h.NData)*PageSize; sz < want {
			return nil, fmt.Errorf("dump: truncated: %d bytes, the header needs %d", sz, want)
		}
	}
	return d, nil
}

// readerSize reports the size of r when it can say (a file or a bytes reader).
func readerSize(r io.ReaderAt) (int64, bool) {
	switch v := r.(type) {
	case interface{ Size() int64 }:
		return v.Size(), true
	case interface{ Stat() (os.FileInfo, error) }:
		if fi, err := v.Stat(); err == nil {
			return fi.Size(), true
		}
	}
	return 0, false
}

func stored(c byte) bool { return c == PCVerified || c == PCStash || c == PCStashUnv }

func decodeRecord(b []byte) Record {
	var r Record
	w := func(i int) uint32 { return u32(b, RecHdr+4*i) }
	r.Cause, r.Boot, r.Fires, r.Tick, r.Presents, r.IRQL = w(1), w(2), w(3), w(4), w(6), w(7)
	r.CR0, r.CR2, r.CR3, r.EFlags, r.Streak, r.Drill, r.Have = w(8), w(9), w(10), w(11), w(12), w(13), w(15)
	for i := range r.P {
		r.P[i] = w(16 + i)
	}
	for i := range r.Regs {
		r.Regs[i] = w(24 + i)
	}
	for i := range r.Heads {
		r.Heads[i] = w(59 + i)
	}
	n := int(w(67))
	if n > 256 {
		n = 256
	}
	for i := 0; i < n; i++ {
		r.Stack = append(r.Stack, w(122+i))
	}
	r.Tag = cstr(b[RecHdr+116*4 : RecHdr+122*4])
	return r
}

// Class is the class of physical page pg.
func (d *Dump) Class(pg uint32) byte {
	if pg >= d.Hdr.Top {
		return PCFree
	}
	return d.PMap[pg]
}

// Phys translates a virtual address of the crashed process (or a kernel identity address) to a physical one.
func (d *Dump) Phys(va uint32) (uint32, bool) {
	if va >= IdentityBase && uint64(va-IdentityBase) < uint64(d.Hdr.Top)<<12 {
		return va - IdentityBase, true
	}
	pt, ok := d.PTs[int(va>>22)]
	if !ok {
		return 0, false
	}
	pte := pt[(va>>12)&1023]
	if pte&1 == 0 {
		return 0, false
	}
	return pte&0xFFFFF000 | va&0xFFF, true
}

// ReadPhys returns n bytes from physical address pa and a mask: ok[i] is false where the page has no data (free, stale, unread).
func (d *Dump) ReadPhys(pa uint32, n int) ([]byte, []bool) {
	out := make([]byte, n)
	ok := make([]bool, n)
	for i := 0; i < n; {
		a := pa + uint32(i)
		pg := a >> 12
		off := int(a & 0xFFF)
		c := n - i
		if c > PageSize-off {
			c = PageSize - off
		}
		switch cl := d.Class(pg); {
		case cl == PCZero:
			for k := 0; k < c; k++ {
				ok[i+k] = true
			}
		case stored(cl):
			if n, err := d.f.ReadAt(out[i:i+c], int64(DOffData)+int64(d.slot[pg])*PageSize+int64(off)); n == c && (err == nil || err == io.EOF) {
				for k := 0; k < c; k++ {
					ok[i+k] = true
				}
			}
		}
		i += c
	}
	return out, ok
}

// ReadVirt reads n bytes at virtual address va (the crashed process's map, or the identity map above 0x80000000).
func (d *Dump) ReadVirt(va uint32, n int) ([]byte, []bool) {
	out := make([]byte, n)
	ok := make([]bool, n)
	for i := 0; i < n; {
		a := va + uint32(i)
		c := n - i
		if m := PageSize - int(a&0xFFF); c > m {
			c = m
		}
		if pa, good := d.Phys(a); good {
			b, k := d.ReadPhys(pa, c)
			copy(out[i:], b)
			copy(ok[i:], k)
		}
		i += c
	}
	return out, ok
}

// U32 reads one dword at a virtual address.
func (d *Dump) U32(va uint32) (uint32, bool) {
	b, ok := d.ReadVirt(va, 4)
	for _, g := range ok {
		if !g {
			return 0, false
		}
	}
	return binary.LittleEndian.Uint32(b), true
}

// Summary is the one-screen text of a dump.
func (d *Dump) Summary() string {
	var s strings.Builder
	h := d.Hdr
	reset := map[uint32]string{1: "quick reboot", 2: "SMC reset (the stash covers the quick reboot's loss only)"}[h.Reset]
	fmt.Fprintf(&s, "dump of crash %s build %s: fire in boot %d, dumped in boot %d (mode %d: %s), reset %s\n", h.ID, h.Tag, h.FireBoot, h.DumpBoot, h.Mode,
		map[uint32]string{1: "deferred, after the first Present", 2: "early, at kernel_init"}[h.Mode], reset)
	fmt.Fprintf(&s, "%d pages of RAM, %d hashed at the crash, %d stored (%d MiB written in %d ms)\n", h.Top, h.NHash, h.NData, h.Bytes>>20, h.MS)
	for i := 0; i < NClass; i++ {
		if h.Count[i] != 0 || i < 5 {
			fmt.Fprintf(&s, "  %-17s %6d pages (%d MiB)\n", ClassNames[i], h.Count[i], h.Count[i]>>8)
		}
	}
	fmt.Fprintf(&s, "stash %d pages, flags %#x (1 stash full, 2 page tables full, 4 SSE hash, 8 page directory unreadable); page tables copied %d; fatal-path hash %d cycles of %d\n",
		h.NStash, h.HSFlags, len(d.PTs), h.HashCycles, h.HSCycles)
	r := d.Rec
	fmt.Fprintf(&s, "record: cause %d code %#x irql %d presents %d cr3 %#x regs_valid %d\n", r.Cause, r.P[0], r.IRQL, r.Presents, r.CR3, r.Have)
	return s.String()
}

// HexDump renders bytes at va with .. for the bytes the dump has no data for.
func HexDump(base uint32, b []byte, ok []bool) string {
	var s strings.Builder
	for i := 0; i < len(b); i += 16 {
		fmt.Fprintf(&s, "%08x ", base+uint32(i))
		var asc [16]byte
		for k := 0; k < 16; k++ {
			if i+k >= len(b) {
				s.WriteString("   ")
				asc[k] = ' '
				continue
			}
			if ok[i+k] {
				fmt.Fprintf(&s, " %02x", b[i+k])
				if b[i+k] >= 32 && b[i+k] < 127 {
					asc[k] = b[i+k]
				} else {
					asc[k] = '.'
				}
			} else {
				s.WriteString(" ??")
				asc[k] = '?'
			}
		}
		n := 16
		if i+16 > len(b) {
			n = len(b) - i
		}
		fmt.Fprintf(&s, "  %s\n", asc[:n])
	}
	return s.String()
}

// Frames walks the ebp chain of the record from its registers: the return addresses, newest first (the eip itself is frame 0).
// A frame ends the walk when ebp does not move up, is unaligned, or its two words are not in the dump.
func (d *Dump) Frames(max int) []uint32 {
	r := d.Rec
	if r.Have == 0 {
		return nil
	}
	out := []uint32{r.Regs[7]}
	bp := r.Regs[6]
	for len(out) < max {
		if bp == 0 || bp&3 != 0 {
			break
		}
		next, ok1 := d.U32(bp)
		ret, ok2 := d.U32(bp + 4)
		if !ok1 || !ok2 || ret == 0 {
			break
		}
		out = append(out, ret)
		if next <= bp {
			break
		}
		bp = next
	}
	return out
}

// StackWords reads n dwords from ESP out of the dump's memory (deeper than the record's 256 words), falling back to the record's own words.
func (d *Dump) StackWords(n int) []uint32 {
	r := d.Rec
	sp := r.Regs[10]
	if r.Have == 0 {
		sp = r.P[6]
	}
	b, ok := d.ReadVirt(sp, n*4)
	var out []uint32
	for i := 0; i < n; i++ {
		if !ok[4*i] || !ok[4*i+1] || !ok[4*i+2] || !ok[4*i+3] {
			break
		}
		out = append(out, binary.LittleEndian.Uint32(b[4*i:]))
	}
	if len(out) < len(r.Stack) {
		return r.Stack
	}
	return out
}
