package main

import (
	"encoding/binary"
	"math"
	"testing"
)

type fakeNavMem struct {
	mem map[uint32][]byte
}

func (f *fakeNavMem) put(addr uint32, b []byte) {
	if f.mem == nil {
		f.mem = map[uint32][]byte{}
	}
	cp := append([]byte(nil), b...)
	f.mem[addr] = cp
}

func (f *fakeNavMem) putU32(addr, v uint32) {
	var b [4]byte
	binary.LittleEndian.PutUint32(b[:], v)
	f.put(addr, b[:])
}

func (f *fakeNavMem) Peek(reqs xpr) (xps, error) {
	out := make(xps, len(reqs))
	for i, r := range reqs {
		res := PeekRes{Addr: r.Addr, Status: 1}
		for base, blk := range f.mem {
			if r.Addr >= base && uint64(r.Addr)+uint64(r.Len) <= uint64(base)+uint64(len(blk)) {
				off := r.Addr - base
				res.Status = 0
				res.Data = append([]byte(nil), blk[off:off+uint32(r.Len)]...)
				break
			}
		}
		out[i] = res
	}
	return out, nil
}

func putF32(b []byte, off int, v float32) {
	binary.LittleEndian.PutUint32(b[off:off+4], math.Float32bits(v))
}

func TestNavReadPlayerAndFindObjects(t *testing.T) {
	fm := &fakeNavMem{}

	const (
		pCtrlBase = uint32(0x80100000)
		objTab    = uint32(0x80110000)
		objHdrs   = uint32(0x80120000)
		tagArr    = uint32(0x80130000)
		strBase   = uint32(0x80140000)
		datumP0   = uint32(0x80150000)
		datumHog  = uint32(0x80151000)
		datumAR   = uint32(0x80152000)
	)

	// Globals
	fm.putU32(navAddrPlayerCtrl, pCtrlBase)
	fm.putU32(navAddrObjTab, objTab)
	fm.putU32(navAddrCluster, 7)
	fm.putU32(navAddrTagArray, tagArr)
	cam := make([]byte, 0x2C)
	putF32(cam, 0x00, 10.0)
	putF32(cam, 0x04, 20.0)
	putF32(cam, 0x08, 2.0)
	putF32(cam, 0x20, 1.0) // looking +X (east)
	putF32(cam, 0x24, 0.0)
	putF32(cam, 0x28, 0.0)
	fm.put(navAddrObsBase, cam)

	// player_control_globals: local player 0 handle = salt 0x1234, slot 0
	pCtrl := make([]byte, 0x60)
	binary.LittleEndian.PutUint32(pCtrl[0x10:0x14], 0x12340000)
	fm.put(pCtrlBase, pCtrl)

	// object_header_data: max=4, hdrBase=objHdrs
	ot := make([]byte, 0x38)
	binary.LittleEndian.PutUint16(ot[0x20:0x22], 4)
	binary.LittleEndian.PutUint32(ot[0x34:0x38], objHdrs)
	fm.put(objTab, ot)

	// 4 object headers (12 B each): slot 0 = player biped, slot 1 = warthog, slot 2 = assault rifle, slot 3 = empty
	hdrs := make([]byte, 4*navObjHdrSize)
	binary.LittleEndian.PutUint16(hdrs[0:2], 0x1234)
	binary.LittleEndian.PutUint32(hdrs[8:12], datumP0)
	binary.LittleEndian.PutUint16(hdrs[12:14], 0x2222)
	binary.LittleEndian.PutUint32(hdrs[20:24], datumHog)
	binary.LittleEndian.PutUint16(hdrs[24:26], 0x3333)
	binary.LittleEndian.PutUint32(hdrs[32:36], datumAR)
	fm.put(objHdrs, hdrs)

	// Tag array (3 tags: 0=cyborg, 1=warthog, 2=assault_rifle)
	tags := make([]byte, 3*0x20)
	binary.LittleEndian.PutUint32(tags[0*0x20+0x10:], strBase+0x000)
	binary.LittleEndian.PutUint32(tags[1*0x20+0x10:], strBase+0x100)
	binary.LittleEndian.PutUint32(tags[2*0x20+0x10:], strBase+0x200)
	fm.put(tagArr, tags)
	sBuf := make([]byte, 0x300)
	copy(sBuf[0x000:], "characters\\cyborg\\cyborg\x00")
	copy(sBuf[0x100:], "vehicles\\warthog\\warthog\x00")
	copy(sBuf[0x200:], "weapons\\assault rifle\\assault rifle\x00")
	fm.put(strBase, sBuf)

	// Player datum (on foot first)
	dP0 := make([]byte, navDatumReadLen)
	binary.LittleEndian.PutUint32(dP0[0x00:], 0)
	putF32(dP0, 0x50, 10.0)
	putF32(dP0, 0x54, 20.0)
	putF32(dP0, 0x58, 1.5)
	putF32(dP0, 0x18, 0.5)
	putF32(dP0, 0x90, 0.9)
	putF32(dP0, 0x94, 1.0)
	dP0[0x64] = 0 // biped
	binary.LittleEndian.PutUint32(dP0[0xCC:], 0xFFFFFFFF)
	fm.put(datumP0, dP0)

	// Warthog datum at (20, 10, 1.5) -> dx=+10, dy=-10 -> 45 deg RIGHT of +X!
	dHog := make([]byte, navSmallDatumLen)
	binary.LittleEndian.PutUint32(dHog[0x00:], 1)
	putF32(dHog, 0x50, 20.0)
	putF32(dHog, 0x54, 10.0)
	putF32(dHog, 0x58, 1.5)
	putF32(dHog, 0x18, 4.2)
	dHog[0x64] = 1 // vehicle
	fm.put(datumHog, dHog)

	// Assault rifle at (15, 25, 1.5) -> dx=+5, dy=+5 -> 45 deg LEFT of +X, closer than warthog!
	dAR := make([]byte, navSmallDatumLen)
	binary.LittleEndian.PutUint32(dAR[0x00:], 2)
	putF32(dAR, 0x50, 15.0)
	putF32(dAR, 0x54, 25.0)
	putF32(dAR, 0x58, 1.5)
	dAR[0x64] = 2 // weapon
	fm.put(datumAR, dAR)

	tc := map[uint16]string{}
	w, err := navReadWorld(fm, 0)
	if err != nil {
		t.Fatalf("navReadWorld: %v", err)
	}
	p, err := navReadPlayer(fm, w, 0, tc)
	if err != nil {
		t.Fatalf("navReadPlayer: %v", err)
	}
	if p.InVehicle || p.Seat != -1 || p.Cluster != 7 || p.Tag != "characters\\cyborg\\cyborg" {
		t.Fatalf("unexpected on-foot player: %+v", p)
	}
	if math.Abs(float64(p.Health-0.9)) > 1e-4 || math.Abs(float64(p.Shield-1.0)) > 1e-4 {
		t.Fatalf("unexpected vitals: h=%v s=%v", p.Health, p.Shield)
	}

	// Find by tag substring "warthog"
	hogs, err := navFindObjects(fm, w, p, "warthog", 0, 8, tc)
	if err != nil || len(hogs) != 1 || hogs[0].Type != "vehicle" {
		t.Fatalf("expected 1 warthog, got %+v (%v)", hogs, err)
	}
	if math.Abs(float64(hogs[0].BearingDeg-45.0)) > 0.5 || hogs[0].BearingDir != "45 deg right" {
		t.Fatalf("expected +45 deg right bearing, got %.2f (%s)", hogs[0].BearingDeg, hogs[0].BearingDir)
	}

	// Find "all" returns sorted nearest-first (AR ~7.07 wu left, then Warthog ~14.14 wu right)
	all, err := navFindObjects(fm, w, p, "all", 0, 8, tc)
	if err != nil || len(all) != 2 || all[0].Type != "weapon" || all[1].Type != "vehicle" {
		t.Fatalf("expected [weapon, vehicle] sorted by dist, got %+v (%v)", all, err)
	}
	if all[0].BearingDir != "45 deg left" {
		t.Fatalf("expected 45 deg left for AR, got %s", all[0].BearingDir)
	}

	// Unloaded/missing query returns empty slice cleanly
	none, err := navFindObjects(fm, w, p, "scorpion", 0, 8, tc)
	if err != nil || len(none) != 0 {
		t.Fatalf("expected 0 results for scorpion, got %+v (%v)", none, err)
	}

	// Seated in Warthog (parent = 0x22220001, seat = 0)
	binary.LittleEndian.PutUint32(dP0[0xCC:], 0x22220001)
	binary.LittleEndian.PutUint16(dP0[0x2A0:], 0)
	fm.put(datumP0, dP0)
	pVeh, err := navReadPlayer(fm, w, 0, tc)
	if err != nil {
		t.Fatalf("navReadPlayer seated: %v", err)
	}
	if !pVeh.InVehicle || pVeh.Seat != 0 || pVeh.Vehicle != "vehicles\\warthog\\warthog" || math.Abs(float64(pVeh.Vel[0]-4.2)) > 1e-4 {
		t.Fatalf("unexpected seated player: %+v", pVeh)
	}
}
