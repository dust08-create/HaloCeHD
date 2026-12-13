package main

import (
	"encoding/binary"
	"errors"
	"fmt"
)

// The flat kernel: oxoskrnl.exe and kernel_modules.exe (two PE files from lld-link) laid out as ONE file whose offset is its RVA, the bytes the kernel
// has in memory once loaded at its image base. Format: the loader contract (loader/probe1) and the kernel's own reader of the modules header
// (kernel_modules.h: XK_KERNEL_MODULES_HEADER, the DOS header field at 0x38). Nothing here comes from the image packer.

const (
	flatAlign         = 0x20       // the kernel's section and file alignment, and the flat file's size granule
	modulesMagic      = 0x4D4B4F58 // "XOKM", XK_KERNEL_MODULES_MAGIC
	modulesBase       = 0xB0000000 // XK_KERNEL_MODULES_BASE
	modulesMaxBytes   = 0x20000    // XK_KERNEL_MODULES_MAX_BYTES
	kernelMaxBytes    = 0x400000   // the kernel's SizeOfImage limit (it is about 0x43000): keeps the image allocation and the uint32 sums below small
	subsystemXbox     = 14         // IMAGE_SUBSYSTEM_XBOX, set on the flat file's optional header
	defaultFlashCopy  = 0xFFFFF8E0 // DOS header 0x30: where the flash copy of the initialised .data sits (unused at entry)
	dosFieldBSS       = 0x28
	dosFieldInitLen   = 0x2C
	dosFieldFlash     = 0x30
	dosFieldDataVA    = 0x34
	dosFieldModulesAt = 0x38
	ntOffsetSOI       = 0x50 // from the PE signature: SizeOfImage
	ntOffsetChecksum  = 0x58
	ntOffsetSubsystem = 0x5C
)

// pe is the part of a PE32 file the packer needs.
type pe struct {
	data     []byte
	nt       int // offset of the PE signature
	sections []peSection
	optSize  int
}

type peSection struct {
	name         string
	hdr          int // offset of the section header
	vsize, va    uint32
	rawsz, rawpt uint32
}

func parsePE(name string, d []byte) (*pe, error) {
	if len(d) < 0x40 || d[0] != 'M' || d[1] != 'Z' {
		return nil, fmt.Errorf("%s: not a PE file (no MZ)", name)
	}
	nt := int(binary.LittleEndian.Uint32(d[0x3C:]))
	if nt < 0x40 || nt+0x78 > len(d) || binary.LittleEndian.Uint32(d[nt:]) != 0x4550 {
		return nil, fmt.Errorf("%s: no PE signature at e_lfanew", name)
	}
	n := int(binary.LittleEndian.Uint16(d[nt+6:]))
	opt := int(binary.LittleEndian.Uint16(d[nt+20:]))
	first := nt + 24 + opt
	if first+40*n > len(d) || opt < 0x60 {
		return nil, fmt.Errorf("%s: section table outside the file", name)
	}
	p := &pe{data: d, nt: nt, optSize: opt}
	for i := 0; i < n; i++ {
		h := first + 40*i
		nm := d[h : h+8]
		end := 0
		for end < 8 && nm[end] != 0 {
			end++
		}
		s := peSection{name: string(nm[:end]), hdr: h,
			vsize: binary.LittleEndian.Uint32(d[h+8:]), va: binary.LittleEndian.Uint32(d[h+12:]),
			rawsz: binary.LittleEndian.Uint32(d[h+16:]), rawpt: binary.LittleEndian.Uint32(d[h+20:])}
		if uint64(s.rawpt)+uint64(s.rawsz) > uint64(len(d)) {
			return nil, fmt.Errorf("%s: section %s raw data outside the file", name, s.name)
		}
		p.sections = append(p.sections, s)
	}
	return p, nil
}

func (p *pe) u32(off int) uint32    { return binary.LittleEndian.Uint32(p.data[p.nt+off:]) }
func (p *pe) sizeOfImage() uint32   { return p.u32(ntOffsetSOI) }
func (p *pe) sizeOfHeaders() uint32 { return p.u32(0x54) }
func (p *pe) entryRVA() uint32      { return p.u32(0x28) }
func (p *pe) imageBase() uint32     { return p.u32(0x34) }
func (p *pe) timeDateStamp() uint32 { return p.u32(8) }
func alignUp(v, a uint32) uint32    { return (v + a - 1) &^ (a - 1) }

// mapImage lays the PE out at its RVAs: headers at 0, every section's raw bytes at its VirtualAddress, zero fill (BSS) after them, size SizeOfImage.
// Section headers are left as the linker wrote them. keepPadding: copy the raw data's alignment padding too (the kernel's 0xCC fill after .text); the
// kernel modules' image has only the virtual size of each section, zeros after it.
func (p *pe) mapImage(keepPadding bool) ([]byte, error) {
	size := p.sizeOfImage()
	img := make([]byte, size)
	hs := p.sizeOfHeaders()
	if int(hs) > len(p.data) || hs > size {
		return nil, errors.New("SizeOfHeaders out of range")
	}
	copy(img, p.data[:hs])
	for _, s := range p.sections {
		n := s.rawsz
		if !keepPadding && s.vsize != 0 {
			n = min(n, s.vsize)
		}
		if uint64(s.va)+uint64(n) > uint64(size) {
			return nil, fmt.Errorf("section %s ends past SizeOfImage", s.name)
		}
		copy(img[s.va:], p.data[s.rawpt:s.rawpt+n])
	}
	return img, nil
}

// peChecksum is the standard PE image checksum (CheckSum field counted as zero): 16-bit word sum with end-around carry, plus the file length.
func peChecksum(d []byte, checksumAt int) uint32 {
	var sum uint64
	for i := 0; i+1 < len(d); i += 2 {
		if i == checksumAt || i == checksumAt+2 {
			continue
		}
		sum += uint64(binary.LittleEndian.Uint16(d[i:]))
		sum = (sum & 0xFFFF) + (sum >> 16)
	}
	if len(d)&1 == 1 {
		sum += uint64(d[len(d)-1])
		sum = (sum & 0xFFFF) + (sum >> 16)
	}
	sum = (sum & 0xFFFF) + (sum >> 16)
	return uint32(sum) + uint32(len(d))
}

// flatKernel builds the flat kernel file from the kernel PE and the kernel modules PE.
func flatKernel(kernel, modules []byte, flashCopy uint32) ([]byte, error) {
	k, err := parsePE("kernel", kernel)
	if err != nil {
		return nil, err
	}
	m, err := parsePE("kernel modules", modules)
	if err != nil {
		return nil, err
	}
	if m.imageBase() != modulesBase {
		return nil, fmt.Errorf("kernel modules image base %#x, want %#x", m.imageBase(), modulesBase)
	}
	if m.sizeOfImage() > modulesMaxBytes {
		return nil, fmt.Errorf("kernel modules image %#x bytes, limit %#x", m.sizeOfImage(), modulesMaxBytes)
	}
	if m.entryRVA() >= m.sizeOfImage() {
		return nil, errors.New("kernel modules entry point outside the image")
	}
	var data *peSection
	for i := range k.sections {
		if k.sections[i].name == ".data" {
			data = &k.sections[i]
		}
	}
	if data == nil {
		return nil, errors.New("kernel has no .data section")
	}
	if data.rawsz > data.vsize {
		return nil, errors.New("kernel .data raw size is larger than its virtual size")
	}
	if k.sizeOfImage() > kernelMaxBytes {
		return nil, fmt.Errorf("kernel image %#x bytes, limit %#x", k.sizeOfImage(), kernelMaxBytes)
	}
	kimg, err := k.mapImage(true)
	if err != nil {
		return nil, fmt.Errorf("kernel: %w", err)
	}
	mimg, err := m.mapImage(false)
	if err != nil {
		return nil, fmt.Errorf("kernel modules: %w", err)
	}
	hdrRVA := alignUp(k.sizeOfImage(), flatAlign)
	total := alignUp(hdrRVA+20+m.sizeOfImage(), flatAlign)
	out := make([]byte, total)
	copy(out, kimg)

	// The words written below must lie inside the file: a crafted kernel can hold a section table or an optional header beyond its own SizeOfImage.
	if len(out) < 0x40 || k.nt+ntOffsetSubsystem+2 > len(out) {
		return nil, errors.New("kernel: headers outside the flat file")
	}
	for _, s := range k.sections {
		if s.hdr+24 > len(out) {
			return nil, fmt.Errorf("kernel: header of section %s outside the flat file", s.name)
		}
	}
	// Section table: file offset == RVA, raw size = the virtual size to the alignment (BSS included, zero).
	for _, s := range k.sections {
		raw := alignUp(s.vsize, flatAlign)
		if raw < s.rawsz {
			raw = s.rawsz
		}
		binary.LittleEndian.PutUint32(out[s.hdr+16:], raw)
		binary.LittleEndian.PutUint32(out[s.hdr+20:], s.va)
	}
	// The modules, behind their 20-byte header (kernel_modules.h XK_KERNEL_MODULES_HEADER).
	le := binary.LittleEndian
	le.PutUint32(out[hdrRVA:], modulesMagic)
	le.PutUint32(out[hdrRVA+4:], k.timeDateStamp())
	le.PutUint32(out[hdrRVA+8:], modulesBase)
	le.PutUint32(out[hdrRVA+12:], m.sizeOfImage())
	le.PutUint32(out[hdrRVA+16:], m.entryRVA())
	copy(out[hdrRVA+20:], mimg)

	// DOS header words 0x28..0x3B: the .data copy for quick reboots, and the modules header's RVA.
	le.PutUint32(out[dosFieldBSS:], data.vsize-data.rawsz)
	le.PutUint32(out[dosFieldInitLen:], data.rawsz)
	le.PutUint32(out[dosFieldFlash:], flashCopy)
	le.PutUint32(out[dosFieldDataVA:], k.imageBase()+data.va)
	le.PutUint32(out[dosFieldModulesAt:], hdrRVA)

	le.PutUint32(out[k.nt+ntOffsetSOI:], total)
	le.PutUint16(out[k.nt+ntOffsetSubsystem:], subsystemXbox)
	le.PutUint32(out[k.nt+ntOffsetChecksum:], 0)
	le.PutUint32(out[k.nt+ntOffsetChecksum:], peChecksum(out, k.nt+ntOffsetChecksum))
	return out, nil
}
