package main

import (
	"bytes"
	"encoding/binary"
	"testing"
)

func TestPatchCertTitle(t *testing.T) {
	t.Parallel()
	const base = uint32(0x10000)
	const certOff = 0x200
	x := make([]byte, 0x500)
	for i := range x {
		x[i] = byte(i ^ 0xA5)
	}
	binary.LittleEndian.PutUint32(x[0x104:], base)
	binary.LittleEndian.PutUint32(x[0x118:], base+certOff)
	// Seed an old longer title name to verify NUL zero-fill to the end of the 40-wchar field.
	for i := 0; i < 40; i++ {
		binary.LittleEndian.PutUint16(x[certOff+0x0C+i*2:], uint16('Z'))
	}
	orig := bytes.Clone(x)

	if err := patchCertTitle(x); err != nil {
		t.Fatalf("patchCertTitle: %v", err)
	}
	if got := binary.LittleEndian.Uint32(x[certOff+0x08:]); got != 0x48373230 {
		t.Errorf("TitleID = 0x%08x, want 0x48373230", got)
	}
	wantName := "Halo CE HD"
	for i := 0; i < 40; i++ {
		got := binary.LittleEndian.Uint16(x[certOff+0x0C+i*2:])
		var want uint16
		if i < len(wantName) {
			want = uint16(wantName[i])
		}
		if got != want {
			t.Errorf("TitleName[%d] = 0x%04x, want 0x%04x", i, got, want)
		}
	}
	// Diff must be confined to [cert+0x08, cert+0x5C); LAN (+0xB0), signature (+0xC0), and alt keys (+0xD0) untouched.
	for i := range x {
		inPatch := i >= certOff+0x08 && i < certOff+0x5C
		if !inPatch && x[i] != orig[i] {
			t.Fatalf("byte 0x%x modified outside cert TitleID/TitleName", i)
		}
	}
	for _, off := range []int{0xB0, 0xC0, 0xD0} {
		if !bytes.Equal(x[certOff+off:certOff+off+16], orig[certOff+off:certOff+off+16]) {
			t.Errorf("cert+0x%X key modified", off)
		}
	}

	// Out-of-bounds / truncated certificate must fail cleanly.
	if err := patchCertTitle(make([]byte, 0x100)); err == nil {
		t.Error("truncated header: want error")
	}
	if err := patchCertTitle(make([]byte, 0x119)); err == nil {
		t.Error("truncated cert ptr: want error")
	}
	badCert := make([]byte, 0x300)
	binary.LittleEndian.PutUint32(badCert[0x104:], base)
	binary.LittleEndian.PutUint32(badCert[0x118:], base+0x280)
	if err := patchCertTitle(badCert); err == nil {
		t.Error("truncated cert: want error")
	}
}

func TestExtendKernelThunksErrors(t *testing.T) {
	t.Parallel()
	m := nasmMap{Equ: map[string]int64{"h7_xbe_entry": 0x3B5000, "OCC_h7_kthunk": 0x3B5100}}
	if err := extendKernelThunks(make([]byte, 0x100), secInfo{}, nasmMap{}); err == nil {
		t.Error("missing h7_xbe_entry: want error")
	}
	if err := extendKernelThunks(make([]byte, 0x100), secInfo{}, nasmMap{Equ: map[string]int64{"h7_xbe_entry": 0x3B5000}}); err == nil {
		t.Error("missing OCC_h7_kthunk: want error")
	}
	if err := extendKernelThunks(make([]byte, 0x100), secInfo{}, m); err == nil {
		t.Error("truncated xbe: want error")
	}
	x := make([]byte, 0x200)
	if err := extendKernelThunks(x, secInfo{}, m); err == nil {
		t.Error("bad entry: want error")
	}
	binary.LittleEndian.PutUint32(x[0x128:], xbeOrigEntryVA^xbeEntryKey)
	if err := extendKernelThunks(x, secInfo{}, m); err == nil {
		t.Error("bad thunk: want error")
	}
	binary.LittleEndian.PutUint32(x[0x158:], xbeOrigThunkVA^xbeThunkKey)
	binary.LittleEndian.PutUint32(x[0x104:], 0x10000)
	binary.LittleEndian.PutUint32(x[0x11C:], 1)
	binary.LittleEndian.PutUint32(x[0x120:], 0x10180)
	if err := extendKernelThunks(x, secInfo{}, m); err == nil {
		t.Error("malformed section name: want error")
	}
}
