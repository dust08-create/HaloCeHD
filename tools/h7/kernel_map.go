package main

import (
	"encoding/binary"
	"fmt"
	"regexp"
	"strconv"
	"strings"
)

// #825 (S4b): the linker map of the pinned kernel, stored beside it as <sha256>.map in the kernel store so `xbx sym --kernel` can name addresses in the
// running kernel. The map is local only (like the image); this file only checks that it belongs to the image it is stored for.
//
// The tie: an lld-link map says "Timestamp is XXXXXXXX" and the image's PE header carries the same TimeDateStamp: a mismatch refuses. A reproducible
// link (/Brepro) prints 00000000 in the map while the image holds a hash, so the stamp ties nothing: then the check is the load address (the image base)
// and that every symbol's address lies inside the image (base .. base + SizeOfImage); that is weaker and the result says so.

var (
	mapStampRe = regexp.MustCompile(`(?m)^\s*Timestamp is ([0-9A-Fa-f]{8})`)
	mapBaseRe  = regexp.MustCompile(`(?m)^\s*Preferred load address is ([0-9A-Fa-f]{8,16})\s*$`)
	// a Publics row: "0001:000001c8  name  0000000080010548  obj" (Rva+Base is the third column)
	mapPubRe = regexp.MustCompile(`^\s*[0-9A-Fa-f]{4}:[0-9A-Fa-f]{8}\s+(\S+)\s+([0-9A-Fa-f]{8,16})(?:\s|$)`)
)

// peHeader is what the tie needs of a PE image.
type peHeader struct {
	Stamp, Base, Size uint32
}

func parsePEHeader(b []byte) (peHeader, error) {
	if len(b) < 0x40 {
		return peHeader{}, fmt.Errorf("the kernel file is %d B: too short for a PE image", len(b))
	}
	lf := int(binary.LittleEndian.Uint32(b[0x3c:]))
	if lf < 0x40 || lf+0x80 > len(b) || string(b[lf:lf+4]) != "PE\x00\x00" {
		return peHeader{}, fmt.Errorf("the kernel file has no PE header")
	}
	return peHeader{
		Stamp: binary.LittleEndian.Uint32(b[lf+8:]),
		Base:  binary.LittleEndian.Uint32(b[lf+24+28:]),
		Size:  binary.LittleEndian.Uint32(b[lf+24+56:]),
	}, nil
}

// checkKernelMap says whether the map text belongs to the kernel image. weak is true when only the load address and the symbol range were checked.
func checkKernelMap(image []byte, text string) (weak bool, err error) {
	pe, err := parsePEHeader(image)
	if err != nil {
		return false, err
	}
	sm := mapStampRe.FindStringSubmatch(text)
	if sm == nil {
		return false, fmt.Errorf("the map has no \"Timestamp is\" line: not an lld-link map")
	}
	stamp, _ := strconv.ParseUint(sm[1], 16, 32)
	if stamp != 0 {
		if uint32(stamp) != pe.Stamp {
			return false, fmt.Errorf("the map's timestamp 0x%08x is not the image's TimeDateStamp 0x%08x: it is the map of another build", stamp, pe.Stamp)
		}
		return false, nil
	}
	bm := mapBaseRe.FindStringSubmatch(text)
	if bm == nil {
		return false, fmt.Errorf("the map has no \"Preferred load address\" line")
	}
	base, err := strconv.ParseUint(bm[1], 16, 64)
	if err != nil || base != uint64(pe.Base) {
		return false, fmt.Errorf("the map's load address %s is not the image base 0x%08x", bm[1], pe.Base)
	}
	n := 0
	for _, line := range strings.Split(text, "\n") {
		m := mapPubRe.FindStringSubmatch(line)
		if m == nil {
			continue
		}
		a, err := strconv.ParseUint(m[2], 16, 64)
		if err != nil {
			continue
		}
		if a < uint64(pe.Base) || a >= uint64(pe.Base)+uint64(pe.Size) {
			return false, fmt.Errorf("the map's symbol %s at 0x%x is outside the image (0x%08x, %d B): it is the map of another build", m[1], a, pe.Base, pe.Size)
		}
		n++
	}
	if n == 0 {
		return false, fmt.Errorf("the map has no symbol rows (Publics by Value)")
	}
	return true, nil
}
