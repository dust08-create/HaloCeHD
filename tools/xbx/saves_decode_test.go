package main

import (
	"encoding/binary"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// the console writes FILETIMEs: 100 ns since 1601-01-01
func ticksOf(t time.Time) uint64 { return uint64(t.Unix()+11644473600) * 10000000 }

func putRec(b []byte, drive byte, name string, kind, flags byte, label string, folder, main uint64, szMeta, szMain, szBin uint32) {
	le := binary.LittleEndian
	b[0], b[1], b[2] = drive, flags, kind
	copy(b[4:16], name)
	le.PutUint32(b[16:], uint32(folder))
	le.PutUint32(b[20:], uint32(folder>>32))
	le.PutUint32(b[24:], uint32(main))
	le.PutUint32(b[28:], uint32(main>>32))
	le.PutUint32(b[32:], szMeta)
	le.PutUint32(b[36:], szMain)
	le.PutUint32(b[40:], szBin)
	copy(b[44:64], label)
}

func TestSavesDecode(t *testing.T) {
	le := binary.LittleEndian
	hdr := make([]byte, svsHdrSize)
	for i, v := range []uint32{svsMagic, 1, 2, 7, 11, 3, 4, 0, 5, 9, 4200, 9000, 40000, 1} {
		le.PutUint32(hdr[i*4:], v)
	}
	drv := make([]byte, svsNPart*svsDrvSize)
	d6 := drv[2*svsDrvSize:] // index 2 = partition 6 = F:
	d6[0], d6[1], d6[2] = 'F', 6, 3
	for i, v := range []uint16{3, 1, 1, 1, 1, 0, 4, 2} { // nfold nprof ngt ndmg ncamp ndup tdata other
		le.PutUint16(d6[8+2*i:], v)
	}
	good := ticksOf(time.Date(2026, 12, 3, 10, 30, 0, 0, time.UTC))
	le.PutUint32(d6[24:], uint32(good))
	le.PutUint32(d6[28:], uint32(good>>32))
	le.PutUint16(d6[32:], 0)
	le.PutUint16(d6[34:], 4)
	le.PutUint16(d6[36:], 1) // nunv
	d1 := drv[0*svsDrvSize:] // E: has no UDATA
	d1[0], d1[1], d1[2] = 'E', 1, 1
	le.PutUint32(d1[4:], 0xC0000034)
	rec := make([]byte, 4*svsRecSize)
	putRec(rec[3*svsRecSize:], 'F', "0000000000AA", 1, svfMeta|svfMain|svfUnchk, "NOKEY", good, good, 60, 512, 0)
	putRec(rec[0:], 'F', "0123456789AB", 1, svfMeta|svfMain|svfSig|svfBin|svfBinData, "ALEX", good, good, 60, 512, 0x380000)
	putRec(rec[svsRecSize:], 'F', "00000000000C", 2, svfMeta|svfMain|svfSig, "SPEEDRUN", good, good, 60, 512, 0)
	putRec(rec[2*svsRecSize:], 'F', "0000000000FF", 1, svfMeta|svfMain, "", good, 0, 60, 512, 0)

	r, err := decodeSvsBlock(hdr, drv, rec)
	if err != nil {
		t.Fatal(err)
	}
	if r.Hdr.State != 2 || r.Hdr.NRec != 4 || r.Hdr.USMax != 4200 || r.Hdr.FreeTail != 40000 || len(r.Saves) != 4 {
		t.Fatalf("header %+v", r.Hdr)
	}
	if s := r.Saves[0]; s.Name != "0123456789AB" || s.Label != "ALEX" || !s.valid() || !s.campaign() || s.status() != "ok" || s.kindName() != "profile" || s.SzBin != 0x380000 {
		t.Errorf("save 0 %+v", s)
	}
	if s := r.Saves[1]; s.kindName() != "game type" || s.campaign() || s.status() != "ok" {
		t.Errorf("save 1 %+v", s)
	}
	if s := r.Saves[2]; s.valid() || s.status() != "damaged" {
		t.Errorf("save 2 %+v", s)
	}
	if s := r.Saves[3]; s.valid() || !s.unverifiable() || s.status() != "not verifiable" || s.Label != "NOKEY" {
		t.Errorf("save 3 (no key) %+v", s)
	}
	if d := r.Drives[2]; d.Letter != 'F' || d.Part != 6 || d.NProf != 1 || d.NGT != 1 || d.NDmg != 1 || d.NCamp != 1 || d.TData != 4 || d.Other != 2 || d.NRec != 4 || d.NUnv != 1 {
		t.Errorf("drive F %+v", d)
	}
	txt := r.text()
	for _, w := range []string{"E: partition 1: no UDATA\\4D530004 (status 0xc0000034)", "F: partition 6: 1 profiles, 1 game types, 1 damaged, 1 with a campaign save", "TDATA 4 entries", "newest 2026-12-03 10:30",
		"F:\t0123456789AB\tprofile\tALEX\tok\tyes\t2026-12-03 10:30", "F:\t0000000000FF\tprofile\t\tdamaged\t-", "1 not verifiable (no signature key on this kernel)", "F:\t0000000000AA\tprofile\tNOKEY\tnot verifiable\t-"} {
		if !strings.Contains(txt, w) {
			t.Errorf("report lacks %q:\n%s", w, txt)
		}
	}
	js := r.json()
	if js["state"] != "done" || len(js["saves"].([]map[string]any)) != 4 || len(js["drives"].([]map[string]any)) != 2 {
		t.Errorf("json %v", js)
	}
}

func TestSavesDecodeRefuses(t *testing.T) {
	good := make([]byte, svsHdrSize)
	binary.LittleEndian.PutUint32(good, svsMagic)
	if _, err := decodeSvsBlock(good[:10], nil, nil); err == nil {
		t.Error("a short header was accepted")
	}
	bad := make([]byte, svsHdrSize)
	if _, err := decodeSvsBlock(bad, make([]byte, svsNPart*svsDrvSize), nil); err == nil || !strings.Contains(err.Error(), "magic") {
		t.Errorf("a block without the magic: %v", err)
	}
	binary.LittleEndian.PutUint32(good[24:], 5) // nrec 5 but no record bytes
	if _, err := decodeSvsBlock(good, make([]byte, svsNPart*svsDrvSize), make([]byte, svsRecSize)); err == nil {
		t.Error("fewer record bytes than records was accepted")
	}
	if _, err := decodeSvsBlock(good, make([]byte, 40), nil); err == nil {
		t.Error("a short drive table was accepted")
	}
}

func TestSavesClockPlausible(t *testing.T) {
	for _, c := range []struct {
		t  time.Time
		ok bool
	}{
		{time.Date(2001, 1, 1, 0, 0, 0, 0, time.UTC), false}, // the clock without a battery
		{time.Date(2001, 12, 31, 23, 59, 59, 0, time.UTC), false},
		{time.Date(2002, 1, 1, 0, 0, 0, 0, time.UTC), true},
		{time.Date(2026, 12, 14, 0, 0, 0, 0, time.UTC), true},
		{time.Date(2099, 12, 31, 23, 59, 59, 0, time.UTC), true},
		{time.Date(2100, 1, 1, 0, 0, 0, 0, time.UTC), false},
	} {
		if _, ok := svsTime(ticksOf(c.t)); ok != c.ok {
			t.Errorf("%v: plausible %v, want %v", c.t, ok, c.ok)
		}
	}
	if _, ok := svsTime(0); ok {
		t.Error("time 0 is plausible")
	}
	if got := svsDate(0, 0); got != "-" {
		t.Errorf("no time = %q", got)
	}
	old := ticksOf(time.Date(2001, 1, 1, 0, 0, 0, 0, time.UTC))
	if got := svsDate(uint32(old), uint32(old>>32)); !strings.Contains(got, "clock not set") {
		t.Errorf("unset clock = %q", got)
	}
}

// the Go constants and the C header must say the same
func TestSavesLayoutMatchesHeader(t *testing.T) {
	b, err := os.ReadFile(filepath.Join("..", "..", "src", "sv_scan.h"))
	if err != nil {
		t.Fatal(err)
	}
	h := string(b)
	for _, w := range []string{
		"#define SVS_MAGIC       0x4E435353u", "#define SVS_NPART       11u", "#define SVS_NREC        160u", "#define SVS_TDATA_NONE  0xFFFFu",
		"sizeof(struct svs_rec) == 64u", "sizeof(struct svs_drv) == 40u", "sizeof(struct svs_hdr) == 64u",
		"#define SVF_META       0x01u", "#define SVF_MAIN       0x02u", "#define SVF_SIG        0x04u", "#define SVF_BIN        0x08u",
		"#define SVF_BINDATA    0x10u", "#define SVF_DUP        0x20u", "#define SVF_UNCHK      0x40u", "#define SVF_DONE       0x80u",
	} {
		if !strings.Contains(h, w) {
			t.Errorf("src/sv_scan.h lost %q (tools/xbx/saves_decode.go reads that layout)", w)
		}
	}
	if svsHdrSize != 64 || svsDrvSize != 40 || svsRecSize != 64 || svsNPart != 11 || svsNRec != 160 {
		t.Error("the decoder constants changed")
	}
}
