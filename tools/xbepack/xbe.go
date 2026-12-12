package main

import (
	"crypto/sha1"
	"encoding/binary"
	"errors"
	"fmt"
	"unicode/utf16"
)

// A standalone .xbe writer and reader (#776). Layout from the public xbe format notes: a 0x178-byte image header, the
// certificate (0x1D0 bytes), the section headers (0x38 each), then names, the library-version list and strings; the
// section data follows on page boundaries. Entry point and kernel thunk address are stored XOR-encoded (retail keys).
// The RSA signature is left zero: like our patched game xbe, the file relies on a loader (Cerbios) that does not check it.

const (
	xbeMagic       = 0x48454258 // "XBEH"
	imageHdrSize   = 0x178
	certSize       = 0x1D0
	secHdrSize     = 0x38
	entryKeyRetail = 0xA8FC57AB
	thunkKeyRetail = 0x5B6D40B6
	pageSize       = 0x1000

	// section flags
	secWritable = 0x1
	secPreload  = 0x2
	secExec     = 0x4
)

// Section is one loadable section: Data is the raw file content, VSize the size in memory (VSize >= len(Data); the rest is zeroed).
type Section struct {
	Name  string
	VA    uint32
	Data  []byte
	VSize uint32
	Flags uint32
}

// Image is what Pack needs.
type Image struct {
	Base       uint32 // 0x10000 for a normal title
	Sections   []Section
	Entry      uint32 // virtual address
	Thunk      uint32 // virtual address of the kernel import thunk table (ordinals | 0x80000000, ends with 0)
	Title      string // up to 40 characters in the certificate
	TitleID    uint32
	InitFlags  uint32 // 1 mount the utility drive, 2 format it, 4 limit to 64 MB, 8 skip hard-disk set-up
	StackBytes uint32
	DebugPath  string
}

func put32(b []byte, o int, v uint32) { binary.LittleEndian.PutUint32(b[o:], v) }
func put16(b []byte, o int, v uint16) { binary.LittleEndian.PutUint16(b[o:], v) }
func alignUp(v, a uint32) uint32      { return (v + a - 1) &^ (a - 1) }

// SectionDigest is the SHA-1 stored in a section header: the section's raw size as 4 little-endian bytes, then the raw bytes.
func SectionDigest(data []byte) [20]byte {
	h := sha1.New()
	var n [4]byte
	binary.LittleEndian.PutUint32(n[:], uint32(len(data)))
	h.Write(n[:])
	h.Write(data)
	var d [20]byte
	copy(d[:], h.Sum(nil))
	return d
}

// Pack builds the file.
func Pack(img Image) ([]byte, error) {
	if img.Base == 0 {
		img.Base = 0x10000
	}
	if len(img.Sections) == 0 {
		return nil, errors.New("no sections")
	}
	if img.StackBytes == 0 {
		img.StackBytes = 0x20000
	}
	if len(utf16.Encode([]rune(img.Title))) > 39 {
		return nil, errors.New("title longer than 39 UTF-16 units")
	}
	dbg := img.DebugPath
	if dbg == "" {
		dbg = "probe.xbe"
	}

	// Header area: image header, certificate, section headers, then the small tables placed by hand.
	nsec := len(img.Sections)
	secTab := imageHdrSize + certSize
	refs := secTab + nsec*secHdrSize // two u16 reference counters (head, tail) per section
	names := refs + nsec*4
	pos := names
	nameOff := make([]int, nsec)
	for i, s := range img.Sections {
		nameOff[i] = pos
		pos += len(s.Name) + 1
	}
	pos = (pos + 3) &^ 3
	dbgA := pos
	pos += len(dbg) + 1
	pos = (pos + 1) &^ 1
	dbgW := pos
	pos += (len(dbg) + 1) * 2
	pos = (pos + 3) &^ 3
	libs := pos
	pos += 16
	if pos > pageSize {
		return nil, errors.New("header area overflows one page")
	}
	hdrSize := uint32(pageSize)

	// Sections: first VA must lie above the header page; raw data on page boundaries after the header.
	raw := make([]uint32, nsec)
	next := hdrSize
	var imageEnd uint32
	for i, s := range img.Sections {
		if s.VA < img.Base+hdrSize || s.VA%pageSize != 0 {
			return nil, fmt.Errorf("section %s: VA %#x not page aligned above the header", s.Name, s.VA)
		}
		if s.VSize < uint32(len(s.Data)) {
			return nil, fmt.Errorf("section %s: virtual size below raw size", s.Name)
		}
		raw[i] = next
		next += alignUp(uint32(len(s.Data)), pageSize)
		if e := s.VA + s.VSize; e > imageEnd {
			imageEnd = e
		}
	}
	if img.Entry < img.Base || img.Entry >= imageEnd {
		return nil, fmt.Errorf("entry %#x outside the image", img.Entry)
	}
	if img.Thunk < img.Base || img.Thunk >= imageEnd {
		return nil, fmt.Errorf("thunk table %#x outside the image", img.Thunk)
	}
	imageSize := alignUp(imageEnd-img.Base, pageSize)

	out := make([]byte, next)
	put32(out, 0x000, xbeMagic)
	// 0x004..0x103: signature, left zero
	put32(out, 0x104, img.Base)
	put32(out, 0x108, hdrSize)
	put32(out, 0x10C, imageSize)
	put32(out, 0x110, imageHdrSize)
	put32(out, 0x114, 0x5F000000) // time stamp: fixed, so the build is reproducible
	put32(out, 0x118, img.Base+imageHdrSize)
	put32(out, 0x11C, uint32(nsec))
	put32(out, 0x120, img.Base+uint32(secTab))
	put32(out, 0x124, img.InitFlags)
	put32(out, 0x128, img.Entry^entryKeyRetail)
	put32(out, 0x12C, 0) // no TLS
	put32(out, 0x130, img.StackBytes)
	put32(out, 0x134, 0x100000)
	put32(out, 0x138, 0x10000)
	put32(out, 0x13C, img.Base)
	put32(out, 0x140, imageSize)
	put32(out, 0x144, 0)
	put32(out, 0x148, 0x5F000000)
	put32(out, 0x14C, img.Base+uint32(dbgA))
	put32(out, 0x150, img.Base+uint32(dbgA))
	put32(out, 0x154, img.Base+uint32(dbgW))
	put32(out, 0x158, img.Thunk^thunkKeyRetail)
	put32(out, 0x15C, 0) // no non-kernel imports
	put32(out, 0x160, 1) // one library version: the kernel
	put32(out, 0x164, img.Base+uint32(libs))
	put32(out, 0x168, img.Base+uint32(libs))
	put32(out, 0x16C, 0)
	put32(out, 0x170, 0) // no logo
	put32(out, 0x174, 0)

	c := imageHdrSize
	put32(out, c+0x00, certSize)
	put32(out, c+0x04, 0x5F000000)
	put32(out, c+0x08, img.TitleID)
	for i, u := range utf16.Encode([]rune(img.Title)) {
		put16(out, c+0x0C+2*i, u)
	}
	put32(out, c+0x9C, 0x400003FF) // allowed media: hard disk, DVD and CD types, non-secure hard disk
	put32(out, c+0xA0, 7)          // game region: all
	put32(out, c+0xA4, 0xFFFFFFFF) // ratings
	put32(out, c+0xA8, 0)
	put32(out, c+0xAC, 1)

	for i, s := range img.Sections {
		o := secTab + i*secHdrSize
		put32(out, o+0x00, s.Flags)
		put32(out, o+0x04, s.VA)
		put32(out, o+0x08, s.VSize)
		put32(out, o+0x0C, raw[i])
		put32(out, o+0x10, uint32(len(s.Data)))
		put32(out, o+0x14, img.Base+uint32(nameOff[i]))
		put32(out, o+0x18, 0)
		put32(out, o+0x1C, img.Base+uint32(refs+i*4))
		put32(out, o+0x20, img.Base+uint32(refs+i*4+2))
		d := SectionDigest(s.Data)
		copy(out[o+0x24:], d[:])
		copy(out[nameOff[i]:], s.Name)
		copy(out[raw[i]:], s.Data)
	}
	copy(out[dbgA:], dbg)
	for i, r := range dbg {
		put16(out, dbgW+2*i, uint16(r))
	}
	copy(out[libs:], "XBOXKRNL")
	put16(out, libs+8, 1)
	put16(out, libs+10, 0)
	put16(out, libs+12, 0x0F47)
	put16(out, libs+14, 0x4001)
	return out, nil
}

// Parsed is what Parse reads back from a file.
type Parsed struct {
	Base, HdrSize, ImageSize, Flags, Entry, Thunk uint32
	TitleID                                       uint32
	Title                                         string
	Sections                                      []ParsedSection
	KernelLib                                     string
}

// ParsedSection is a section header with its raw bytes.
type ParsedSection struct {
	Name         string
	Flags        uint32
	VA, VSize    uint32
	RawAddr      uint32
	Data         []byte
	DigestInFile [20]byte
}

func get32(b []byte, o int) (uint32, error) {
	if o < 0 || o+4 > len(b) {
		return 0, fmt.Errorf("read of 4 bytes at %#x is outside the file (%#x bytes)", o, len(b))
	}
	return binary.LittleEndian.Uint32(b[o:]), nil
}

// cstr reads a NUL-terminated string at a virtual address of the header area.
func cstr(b []byte, base, va uint32) (string, error) {
	o := int(va - base)
	if va < base || o >= len(b) {
		return "", fmt.Errorf("string at %#x is outside the file", va)
	}
	e := o
	for e < len(b) && b[e] != 0 {
		e++
	}
	return string(b[o:e]), nil
}

// Parse reads the header back the way a loader would (decoding the retail-keyed entry and thunk fields).
func Parse(b []byte) (*Parsed, error) {
	var p Parsed
	var err error
	rd := func(o int) uint32 {
		if err != nil {
			return 0
		}
		var v uint32
		v, err = get32(b, o)
		return v
	}
	if rd(0) != xbeMagic {
		if err != nil {
			return nil, err
		}
		return nil, errors.New("not an XBEH file")
	}
	p.Base, p.HdrSize, p.ImageSize = rd(0x104), rd(0x108), rd(0x10C)
	p.Flags = rd(0x124)
	p.Entry = rd(0x128) ^ entryKeyRetail
	p.Thunk = rd(0x158) ^ thunkKeyRetail
	cert := int(rd(0x118) - p.Base)
	n := int(rd(0x11C))
	secs := int(rd(0x120) - p.Base)
	if err != nil {
		return nil, err
	}
	if n <= 0 || n > 64 {
		return nil, fmt.Errorf("implausible section count %d", n)
	}
	p.TitleID = rd(cert + 8)
	var u []uint16
	for i := 0; i < 40; i++ {
		if cert+0x0C+2*i+2 > len(b) {
			return nil, errors.New("certificate outside the file")
		}
		c := binary.LittleEndian.Uint16(b[cert+0x0C+2*i:])
		if c == 0 {
			break
		}
		u = append(u, c)
	}
	p.Title = string(utf16.Decode(u))
	for i := 0; i < n; i++ {
		o := secs + i*secHdrSize
		var s ParsedSection
		s.Flags, s.VA, s.VSize = rd(o), rd(o+4), rd(o+8)
		s.RawAddr = rd(o + 0x0C)
		rawSize := rd(o + 0x10)
		nameVA := rd(o + 0x14)
		if err != nil {
			return nil, err
		}
		if o+0x38 > len(b) || int(s.RawAddr)+int(rawSize) > len(b) {
			return nil, fmt.Errorf("section %d runs outside the file", i)
		}
		copy(s.DigestInFile[:], b[o+0x24:o+0x38])
		s.Data = b[s.RawAddr : s.RawAddr+rawSize]
		if s.Name, err = cstr(b, p.Base, nameVA); err != nil {
			return nil, err
		}
		p.Sections = append(p.Sections, s)
	}
	lib := rd(0x168)
	if err != nil {
		return nil, err
	}
	if lib != 0 {
		if lo := int(lib - p.Base); lo >= 0 && lo+8 <= len(b) {
			p.KernelLib = string(b[lo : lo+8])
		}
	}
	return &p, nil
}
