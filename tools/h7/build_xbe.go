package main

import (
	"bytes"
	"encoding/binary"
	"fmt"
	"slices"
)

// addSection adds the .cave section to the stock XBE: a port of git:archive/gate-pre-h7:gate/crates/build/src/xbe.rs `add_section`, which is a
// port of tools/xbe_add_section.py (a local replacement for grimdoomer's XboxImageXploder). The layout mirrors it byte for byte:
//
//	[image hdr][cert...][section table + NEW entry][page-ref words, renumbered sequentially][section names, NEW last]
//	[align 4][rest of the old header blob shifted; pointers into it fixed]
//
// The new section: VA = align_up(max(va+vs), 0x1000); raw = align_up(last raw end, 0x1000), inserted into the file at
// that offset (later bytes shifted). SizeOfImage becomes align(maxVA+VS)-base, which stays correct for large caves
// (the retired --image-size xploder, which added the section size, is gone).

const xbeSecSize = 0x38

// xbeHdrPtrs are the image-header fields that are VAs pointing into the header blob after the names (debug paths,
// library versions, kernel / xapi library, logo).
var xbeHdrPtrs = [...]int{0x14C, 0x150, 0x154, 0x164, 0x168, 0x16C, 0x170}

type xbeSection struct {
	words   [5]uint32 // flags, va, vs, raw, raw size
	namePtr uint32
	name    []byte
	refcnt  uint32
	digest  [20]byte
}

type secInfo struct{ va, vs, raw, rs int64 }

func alignUp(v, a int64) int64 { return (v + a - 1) &^ (a - 1) }

func u32At(d []byte, o int64) (uint32, error) {
	if o < 0 || o+4 > int64(len(d)) {
		return 0, fmt.Errorf("xbe: read of 4 bytes at 0x%x is outside the image (0x%x bytes)", o, len(d))
	}
	return binary.LittleEndian.Uint32(d[o:]), nil
}

func put32(d []byte, o int, v int64) { binary.LittleEndian.PutUint32(d[o:], uint32(v&0xFFFFFFFF)) }

func xbeSections(d []byte) (base, sh int64, secs []xbeSection, err error) {
	b, err := u32At(d, 0x104)
	if err != nil {
		return
	}
	n, err := u32At(d, 0x11C)
	if err != nil {
		return
	}
	s, err := u32At(d, 0x120)
	if err != nil {
		return
	}
	base, sh = int64(b), int64(s)-int64(b)
	for i := int64(0); i < int64(n); i++ {
		o := sh + i*xbeSecSize
		var w [7]uint32
		for k := range w {
			if w[k], err = u32At(d, o+4*int64(k)); err != nil {
				return
			}
		}
		no := int64(w[5]) - base
		if no < 0 || no >= int64(len(d)) {
			return 0, 0, nil, fmt.Errorf("xbe: section %d name is outside the image", i)
		}
		end := bytes.IndexByte(d[no:], 0)
		if end < 0 || o+0x38 > int64(len(d)) {
			return 0, 0, nil, fmt.Errorf("xbe: section %d is malformed", i)
		}
		sec := xbeSection{words: [5]uint32{w[0], w[1], w[2], w[3], w[4]}, namePtr: w[5], name: d[no : no+int64(end)], refcnt: w[6]}
		copy(sec.digest[:], d[o+0x24:o+0x38])
		secs = append(secs, sec)
	}
	return
}

// addSection adds a section whose file bytes fill its whole virtual size (H7BOOT, H7KRNL).
func addSection(d []byte, name string, size int64, flags uint32) ([]byte, secInfo, error) {
	return addSectionRS(d, name, size, size, flags)
}

// addSectionRS adds a section of virtual size vs with only rs bytes in the file (#843): the loader zero-fills
// [rs, vs), so a trailing zero tail costs no file bytes. vs and rs are page-rounded, rs clamped to [0x1000, vs].
func addSectionRS(d []byte, name string, vs, rs int64, flags uint32) ([]byte, secInfo, error) {
	var none secInfo
	base, sh, secs, err := xbeSections(d)
	if err != nil {
		return nil, none, err
	}
	if len(secs) == 0 {
		return nil, none, fmt.Errorf("xbe: no sections")
	}
	hdrSize64, err := u32At(d, 0x108)
	if err != nil {
		return nil, none, err
	}
	hdrSize := int64(hdrSize64)
	firstRaw := int64(secs[0].words[3])
	for _, s := range secs {
		firstRaw = min(firstRaw, int64(s.words[3]))
	}
	n := int64(len(secs))
	tblEnd := sh + n*xbeSecSize
	var namesEnd, maxVA, maxRaw int64
	for _, s := range secs {
		namesEnd = max(namesEnd, int64(s.namePtr)-base+int64(len(s.name))+1)
		maxVA = max(maxVA, int64(s.words[1])+int64(s.words[2]))
		maxRaw = max(maxRaw, int64(s.words[3])+int64(s.words[4]))
	}
	blobStart := alignUp(namesEnd, 4)
	refsStart := tblEnd + xbeSecSize
	// the page-ref words chain: a section's tail word is the next one's head word. A section the game loads and frees (executable, not preloaded: H7BOOT, #900)
	// gets a fresh head word, else its head counter is the preloaded neighbour's tail and stays 1 after XeUnloadSection (the head page is not freed)
	head, skip := make([]int64, n+1), int64(0)
	for i := range head {
		if i < len(secs) && secs[i].words[0]&6 == 4 || i == len(secs) && flags&6 == 4 {
			skip++
		}
		head[i] = int64(i) + skip
	}
	refsEnd := refsStart + (head[n]+2)*2
	nameB := append([]byte(name), 0)
	var namesBlob []byte
	for _, s := range secs {
		namesBlob = append(namesBlob, s.name...)
		namesBlob = append(namesBlob, 0)
	}
	newBlobStart := alignUp(refsEnd+int64(len(namesBlob))+int64(len(nameB)), 4)
	shift := newBlobStart - blobStart
	slice := func(a, b int64) []byte {
		a = min(max(a, 0), int64(len(d)))
		b = min(max(b, 0), int64(len(d)))
		return d[a:max(a, b)]
	}
	blob := slice(blobStart, hdrSize)
	newHdrEnd := newBlobStart + int64(len(blob))
	if over := newHdrEnd - firstRaw; over > 0 && over <= int64(len(blob)) && !slices.ContainsFunc(blob[int64(len(blob))-over:], func(b byte) bool { return b != 0 }) {
		// #806: the second added section (H7KRNL) needs 0x40 bytes more header than the stock padding leaves; the blob's trailing zero
		// bytes are padding up to the first section's raw data, so they give the room (nothing but zeros is cut, no pointer moves)
		blob = blob[:int64(len(blob))-over]
		newHdrEnd = newBlobStart + int64(len(blob))
	}
	if newHdrEnd > firstRaw {
		return nil, none, fmt.Errorf("header would overrun first section raw data (0x%x > 0x%x)", newHdrEnd, firstRaw)
	}
	va := alignUp(maxVA, 0x1000)
	raw := alignUp(maxRaw, 0x1000)
	vs = alignUp(vs, 0x1000)
	rs = min(vs, max(0x1000, alignUp(rs, 0x1000)))
	out := append([]byte(nil), slice(0, sh)...)
	pack := func(v int64) error {
		if v < 0 || v > 0xFFFFFFFF {
			return fmt.Errorf("xbe: value %d does not fit 32 bits", v)
		}
		out = binary.LittleEndian.AppendUint32(out, uint32(v))
		return nil
	}
	cur := base + refsEnd
	for i, s := range secs {
		vals := []int64{int64(s.words[0]), int64(s.words[1]), int64(s.words[2]), int64(s.words[3]), int64(s.words[4]),
			cur, int64(s.refcnt), base + refsStart + 2*head[i], base + refsStart + 2*(head[i]+1)}
		for _, v := range vals {
			if err := pack(v); err != nil {
				return nil, none, err
			}
		}
		out = append(out, s.digest[:]...)
		cur += int64(len(s.name)) + 1
	}
	for _, v := range []int64{int64(flags), va, vs, raw, rs, cur, 0, base + refsStart + 2*head[n], base + refsStart + 2*(head[n]+1)} {
		if err := pack(v); err != nil {
			return nil, none, err
		}
	}
	zeros := func(k int64) { out = append(out, make([]byte, max(k, 0))...) }
	zeros(20)
	zeros(refsEnd - refsStart)
	out = append(out, namesBlob...)
	out = append(out, nameB...)
	zeros(newBlobStart - int64(len(out)))
	out = append(out, blob...)
	zeros(firstRaw - int64(len(out)))
	put32(out, 0x11C, n+1)
	end := alignUp(newHdrEnd, 0x1000)
	if end >= firstRaw {
		put32(out, 0x108, firstRaw)
	} else {
		put32(out, 0x108, end)
	}
	for _, off := range xbeHdrPtrs {
		v, err := u32At(out, int64(off))
		if err != nil {
			return nil, none, err
		}
		if v != 0 && base+blobStart <= int64(v) && int64(v) < base+hdrSize {
			put32(out, off, int64(v)+shift)
		}
	}
	old, err := u32At(d, 0x10C)
	if err != nil {
		return nil, none, err
	}
	put32(out, 0x10C, max(int64(old), va+vs-base))
	body := slice(firstRaw, int64(len(d)))
	rel := min(max(raw-firstRaw, 0), int64(len(body)))
	out = append(out, body[:rel]...)
	zeros(rs)
	out = append(out, body[rel:]...)
	return out, secInfo{va: va, vs: vs, raw: raw, rs: rs}, nil
}
