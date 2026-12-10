package main

import (
	"encoding/binary"
	"errors"
	"fmt"
	"hash/crc32"
	"strings"
)

// The S13 crash bundle (#682): D:\crashes\<id>\input.bin (the controller input log of the newest
// snapshot that still has its slot) and snap.bin (that slot's file). Layout: src/dw/dw.h DWI_*.

const (
	dwiMagic   = 0x42495744 // 'D' 'W' 'I' 'B'
	dwiHdr     = 0x80
	dwiMapOff  = 0x58
	dwiMapLen  = 32
	snHdr      = 0x1000
	snSize     = 0x345000
	snMagic    = 0x4E533748 // 'H' '7' 'S' 'N' read as little-endian words
	snDone     = 0xC0DE5A17
	dwiNone    = 0xFFFFFFFF
	dwiMaxFile = 0x10000
)

// InputBundle is a parsed input.bin.
type InputBundle struct {
	Flags     uint32 // bit 0: the stream is incomplete (frames were lost)
	SnapSeq   uint32
	SnapTick  uint32
	Seed0     uint32
	Seed1     uint32
	EndTick   uint32
	EndSeed0  uint32
	EndPos    uint32
	CrashBoot uint32
	Diff      uint32
	Map       string
	Stream    []byte
	Trail     []TrailEntry
	Raw       []byte
}

// TrailEntry is one trail record: every 30 ticks the tick, the gameplay seed and a position hash.
type TrailEntry struct{ Tick, Seed0, PosHash uint32 }

// ParseInput validates and splits input.bin: magic, version, the size sum and the stream crc32.
func ParseInput(b []byte) (*InputBundle, error) {
	if len(b) < dwiHdr {
		return nil, fmt.Errorf("input.bin is %d bytes, the header alone is %d", len(b), dwiHdr)
	}
	w := func(i int) uint32 { return binary.LittleEndian.Uint32(b[i*4:]) }
	if w(0) != dwiMagic {
		return nil, errors.New("input.bin: bad magic (want DWIB)")
	}
	if w(1) != 1 {
		return nil, fmt.Errorf("input.bin: version %d, this xbx reads 1", w(1))
	}
	sn, nt := uint64(w(10)), uint64(w(11))
	if nt > 256 {
		return nil, fmt.Errorf("input.bin: %d trail entries, the console writes at most 256", nt)
	}
	if uint64(dwiHdr)+sn+nt*16 != uint64(len(b)) {
		return nil, fmt.Errorf("input.bin: header says %d stream bytes + %d trail entries, the file is %d bytes", sn, nt, len(b))
	}
	stream := b[dwiHdr : dwiHdr+int(sn)]
	if c := crc32.ChecksumIEEE(stream); c != w(12) {
		return nil, fmt.Errorf("input.bin: stream crc %08x, header says %08x", c, w(12))
	}
	ib := &InputBundle{Flags: w(2), SnapSeq: w(3), SnapTick: w(4), Seed0: w(5), Seed1: w(6), EndTick: w(7), EndSeed0: w(8), EndPos: w(9),
		CrashBoot: w(13), Diff: w(14), Stream: stream, Raw: b}
	m := b[dwiMapOff : dwiMapOff+dwiMapLen]
	if i := strings.IndexByte(string(m), 0); i >= 0 {
		m = m[:i]
	}
	ib.Map = string(m)
	off := dwiHdr + int(sn)
	for i := 0; i < int(nt); i++ {
		e := b[off+i*16:]
		ib.Trail = append(ib.Trail, TrailEntry{binary.LittleEndian.Uint32(e), binary.LittleEndian.Uint32(e[4:]), binary.LittleEndian.Uint32(e[8:])})
	}
	return ib, nil
}

// Incomplete reports that the segment does not reach the crash frame: frames were lost at its end,
// or it is an older snapshot generation cut at the next marker.
func (ib *InputBundle) Incomplete() bool { return ib.Flags&1 != 0 }

// TrailShort reports that the shared trail filled up: the segment's tail has no trail checks.
func (ib *InputBundle) TrailShort() bool { return ib.Flags&2 != 0 }

// Frame is one decoded frame record.
type Frame struct {
	Ticks  int // -1 = no tick pass
	Pad    [18]byte
	DT     uint32
	PadSet bool
	DTSet  bool
}

var dwiFo = [13]int{0, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 14, 16}
var dwiFl = [13]int{2, 1, 1, 1, 1, 1, 1, 1, 1, 2, 2, 2, 2}

// DecodeStream decodes every frame record (the same decoder as dwi_dec in dw_input.c). The pad and
// dt carry over from the frame before, so each returned Frame is the full state. A record cut off
// at the end is an error with the frames before it returned.
func DecodeStream(s []byte) ([]Frame, error) {
	var out []Frame
	var pad [18]byte
	var dt uint32
	p := 0
	for p < len(s) {
		h := s[p]
		p++
		f := Frame{}
		switch h & 15 {
		case 15:
			f.Ticks = -1
		case 14:
			if p >= len(s) {
				return out, errors.New("stream cut off in a tick count")
			}
			f.Ticks = int(s[p])
			p++
		default:
			f.Ticks = int(h & 15)
		}
		if h&0x10 != 0 {
			if p+2 > len(s) {
				return out, errors.New("stream cut off in a pad mask")
			}
			mask := uint32(s[p]) | uint32(s[p+1])<<8
			p += 2
			for k := 0; k < 13; k++ {
				if mask&(1<<k) != 0 {
					if p+dwiFl[k] > len(s) {
						return out, errors.New("stream cut off in a pad field")
					}
					copy(pad[dwiFo[k]:], s[p:p+dwiFl[k]])
					p += dwiFl[k]
				}
			}
			f.PadSet = true
		}
		if h&0x20 != 0 {
			if p+4 > len(s) {
				return out, errors.New("stream cut off in a dt")
			}
			dt = binary.LittleEndian.Uint32(s[p:])
			p += 4
			f.DTSet = true
		}
		f.Pad, f.DT = pad, dt
		out = append(out, f)
	}
	return out, nil
}

// TotalTicks sums the ticks of the frames.
func TotalTicks(fr []Frame) (n int) {
	for _, f := range fr {
		if f.Ticks > 0 {
			n += f.Ticks
		}
	}
	return
}

// snHash is sn_hash of dw_snap.c.
func snHash(h uint32, w []uint32) uint32 {
	for _, x := range w {
		h = (h<<5 | h>>27) ^ x
		h *= 0x9E3779B1
	}
	return h
}

// SnapPayload checks a snap.bin (the 0x345000 state and one 4 KB header page) and returns the payload,
// which is a scene file. Two layouts (dw_snap.c): v2 = payload first, header page last (S17 C, #716:
// core_load reads a file from offset 0); v1 = header page first (older builds). The header page is
// told apart by where the magic is: a v2 file's first word is game state.
func SnapPayload(b []byte) ([]byte, error) {
	if len(b) != snHdr+snSize {
		return nil, fmt.Errorf("snap.bin is %d bytes, want %d", len(b), snHdr+snSize)
	}
	hdr, pay, v2 := b[:snHdr], b[snHdr:], false
	if binary.LittleEndian.Uint32(b[snSize:]) == snMagic {
		hdr, pay, v2 = b[snSize:], b[:snSize], true
	}
	var w [28]uint32
	for i := range w {
		w[i] = binary.LittleEndian.Uint32(hdr[i*4:])
	}
	if w[0] != snMagic || w[2] != snDone || w[4] != snSize || w[3] == 0 || (w[1] != 1 && w[1] != 2) || (w[1] == 2) != v2 {
		return nil, errors.New("snap.bin: header is not a finished snapshot (magic, version, done mark or size)")
	}
	if w[7] != snHash(0x5A17C0DE, w[:7]) {
		return nil, errors.New("snap.bin: header hash does not match")
	}
	if v2 && w[27] != snHash(0x7A9E5EED, w[8:27]) {
		return nil, errors.New("snap.bin: v2 header hash (boot, map, build tag, crash link) does not match")
	}
	if c := snPayloadHash(pay); c != w[5] {
		return nil, fmt.Errorf("snap.bin: payload hash %08x, header says %08x", c, w[5])
	}
	return pay, nil
}

// snPayloadHash is the running hash the console keeps while it drips a snapshot (sn_crc of
// dw_snap.c: sn_hash seeded 0x13579BDF over the payload as little-endian words). It is not crc32.
func snPayloadHash(p []byte) uint32 {
	h := uint32(0x13579BDF)
	for i := 0; i+4 <= len(p); i += 4 {
		h = (h<<5 | h>>27) ^ binary.LittleEndian.Uint32(p[i:])
		h *= 0x9E3779B1
	}
	return h
}

// dwiLoadErr names the error codes of dwi_load in dw_input.c (dwi_r[15] = 0xE000 + code).
func dwiLoadErr(code uint32) string {
	switch code {
	case 1:
		return "no buffer"
	case 2:
		return "D:\replay.dwb is missing"
	case 3:
		return "replay.dwb has a bad size or cannot be read"
	case 4:
		return "replay.dwb header, sizes or stream crc are wrong"
	}
	return "unknown"
}
