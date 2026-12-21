package main

import (
	"encoding/binary"
	"hash/crc32"
	"math"
	"strings"
	"testing"
)

func makeTestH7PK(vector, cr2, eip uint32, mapName string) []byte {
	b := make([]byte, pktSize)
	// H7CR (0x000..0x3FF)
	binary.LittleEndian.PutUint32(b[0x000:], crashMagic)
	binary.LittleEndian.PutUint16(b[0x004:], crashVersion)
	binary.LittleEndian.PutUint16(b[0x006:], crashSize)
	binary.LittleEndian.PutUint32(b[0x010:], 1)      // trigger
	binary.LittleEndian.PutUint32(b[0x014:], vector) // vector
	binary.LittleEndian.PutUint32(b[0x018:], 2)      // err_code
	copy(b[0x024:0x034], "bo15dev")
	binary.LittleEndian.PutUint32(b[0x054:], eip) // eip (Regs[8])
	binary.LittleEndian.PutUint32(b[0x060:], cr2) // cr2 (CR[1])
	binary.LittleEndian.PutUint32(b[0x08C:], 1)   // telem[6] = crumb_head = 1
	binary.LittleEndian.PutUint32(b[0x0D0:], 42)  // crumb[0].ms
	binary.LittleEndian.PutUint32(b[0x008:], crc32.ChecksumIEEE(b[0x010:crashSize]))

	// H7CP (0x400..0x5FF)
	ext := b[crashSize:]
	binary.LittleEndian.PutUint32(ext[0x000:], pktExtMagic)
	binary.LittleEndian.PutUint16(ext[0x004:], pktExtVersion)
	binary.LittleEndian.PutUint16(ext[0x006:], pktExtSize)
	copy(ext[0x010:0x030], mapName)
	copy(ext[0x030:0x040], "bo15dev")
	binary.LittleEndian.PutUint32(ext[0x040:], math.Float32bits(1.5))
	binary.LittleEndian.PutUint32(ext[0x058:], math.Float32bits(2.5))
	recCRC := binary.LittleEndian.Uint32(b[0x008:])
	bootID := binary.LittleEndian.Uint32(b[0x01C:])
	extCRC := crc32.ChecksumIEEE(ext[0x010:pktExtSize])
	binary.LittleEndian.PutUint32(ext[0x008:], extCRC)
	binary.LittleEndian.PutUint32(ext[0x00C:], recCRC^extCRC^(bootID*0x9E3779B1))
	return b
}

func TestVerifyCrashPacket_Valid(t *testing.T) {
	pkt := makeTestH7PK(14, 0xDEADBEEF, 0x00123456, "a10")
	rep, _, _ := verifyCrashPacket(pkt, verifyCrashOpts{
		caseName:     "pf_null",
		file:         "crash/pf_null.bin",
		expectVector: 14,
		expectCR2:    true,
		expectMap:    "a10",
	})
	if len(rep.Errors) != 0 {
		t.Fatalf("expected valid packet, got errors: %v", rep.Errors)
	}
	if rep.File != "pf_null.bin" {
		t.Fatalf("expected basename pf_null.bin, got %q", rep.File)
	}
	if !rep.Decoded || !rep.CRCOk || rep.Vector != 14 || rep.EIP != "0x00123456" || rep.CR2 != "0xdeadbeef" || rep.MapName != "a10" || rep.Crumbs != 1 {
		t.Fatalf("unexpected report fields: %+v", rep)
	}
}

func TestVerifyCrashPacket_Failures(t *testing.T) {
	t.Run("truncated", func(t *testing.T) {
		rep, _, _ := verifyCrashPacket(make([]byte, 100), verifyCrashOpts{expectVector: -1})
		if rep.Decoded || len(rep.Errors) == 0 || !strings.Contains(rep.Errors[0], "packet size") {
			t.Fatalf("expected size failure, got %+v", rep)
		}
	})
	t.Run("bad_h7cr_crc", func(t *testing.T) {
		pkt := makeTestH7PK(14, 0x1000, 0x00100000, "ui")
		pkt[0x020] ^= 0xFF
		rep, _, _ := verifyCrashPacket(pkt, verifyCrashOpts{expectVector: -1})
		if rep.Decoded || rep.CRCOk || !strings.Contains(rep.Errors[0], "crc32") {
			t.Fatalf("expected H7CR crc failure, got %+v", rep)
		}
	})
	t.Run("bad_h7cp_crc", func(t *testing.T) {
		pkt := makeTestH7PK(14, 0x1000, 0x00100000, "ui")
		pkt[crashSize+0x015] ^= 0xFF
		rep, _, _ := verifyCrashPacket(pkt, verifyCrashOpts{expectVector: -1})
		if rep.Decoded || rep.CRCOk || !strings.Contains(rep.Errors[0], "crc32") {
			t.Fatalf("expected H7CP crc failure, got %+v", rep)
		}
	})
	t.Run("wrong_vector", func(t *testing.T) {
		pkt := makeTestH7PK(0, 0, 0x00100000, "ui")
		rep, _, _ := verifyCrashPacket(pkt, verifyCrashOpts{expectVector: 14})
		if len(rep.Errors) == 0 || !strings.Contains(rep.Errors[0], "vector 0 does not match expected 14") {
			t.Fatalf("expected vector mismatch, got %+v", rep)
		}
	})
	t.Run("missing_cr2", func(t *testing.T) {
		pkt := makeTestH7PK(14, 0, 0x00100000, "ui")
		rep, _, _ := verifyCrashPacket(pkt, verifyCrashOpts{expectVector: 14, expectCR2: true})
		if len(rep.Errors) == 0 || !strings.Contains(rep.Errors[0], "non-zero CR2") {
			t.Fatalf("expected missing CR2 failure, got %+v", rep)
		}
	})
	t.Run("spliced_ext_build_tag", func(t *testing.T) {
		pkt := makeTestH7PK(14, 0x1000, 0x00100000, "ui")
		ext := pkt[crashSize:]
		copy(ext[0x030:0x040], "other99\x00\x00\x00\x00\x00\x00\x00\x00\x00")
		recCRC := binary.LittleEndian.Uint32(pkt[0x008:])
		bootID := binary.LittleEndian.Uint32(pkt[0x01C:])
		extCRC := crc32.ChecksumIEEE(ext[0x010:pktExtSize])
		binary.LittleEndian.PutUint32(ext[0x008:], extCRC)
		binary.LittleEndian.PutUint32(ext[0x00C:], recCRC^extCRC^(bootID*0x9E3779B1))
		rep, _, _ := verifyCrashPacket(pkt, verifyCrashOpts{expectVector: -1})
		if rep.Decoded || rep.CRCOk || len(rep.Errors) == 0 || !strings.Contains(rep.Errors[0], "ext.build_tag") {
			t.Fatalf("expected spliced ext.build_tag failure, got %+v", rep)
		}
	})
	t.Run("wrong_report_id", func(t *testing.T) {
		pkt := makeTestH7PK(14, 0x1000, 0x00100000, "ui")
		ext := pkt[crashSize:]
		binary.LittleEndian.PutUint32(ext[0x00C:], 0xABCD1234)
		rep, _, _ := verifyCrashPacket(pkt, verifyCrashOpts{expectVector: -1})
		if rep.Decoded || rep.CRCOk || len(rep.Errors) == 0 || !strings.Contains(rep.Errors[0], "report_id") {
			t.Fatalf("expected wrong report_id failure, got %+v", rep)
		}
	})
	t.Run("non_finite_float", func(t *testing.T) {
		pkt := makeTestH7PK(14, 0x1000, 0x00100000, "ui")
		ext := pkt[crashSize:]
		binary.LittleEndian.PutUint32(ext[0x040:], math.Float32bits(float32(math.NaN())))
		recCRC := binary.LittleEndian.Uint32(pkt[0x008:])
		bootID := binary.LittleEndian.Uint32(pkt[0x01C:])
		extCRC := crc32.ChecksumIEEE(ext[0x010:pktExtSize])
		binary.LittleEndian.PutUint32(ext[0x008:], extCRC)
		binary.LittleEndian.PutUint32(ext[0x00C:], recCRC^extCRC^(bootID*0x9E3779B1))
		rep, _, _ := verifyCrashPacket(pkt, verifyCrashOpts{file: "/tmp/local/pf.bin", expectVector: -1})
		if rep.File != "pf.bin" {
			t.Fatalf("expected basename pf.bin, got %q", rep.File)
		}
		if rep.CamPos[0] != 0 || len(rep.Errors) == 0 || !strings.Contains(rep.Errors[0], "non-finite") {
			t.Fatalf("expected non-finite float failure with zeroed field, got %+v", rep)
		}
	})
}
