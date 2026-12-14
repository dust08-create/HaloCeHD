package main

import (
	"encoding/binary"
	"fmt"
	"strings"
	"time"
)

// #857 (S2 of #772): the decoder of the save scanner's result block. The layout is src/sv_scan.h (struct svs_hdr 64 bytes, struct svs_drv 40, struct svs_rec 64,
// little endian; the C file pins the sizes with _Static_assert and tools/h7/sv_scan_test.go runs its rules); TestSavesLayoutMatchesHeader keeps these constants
// and that header together.

const (
	svsHdrSize = 64
	svsDrvSize = 40
	svsRecSize = 64
	svsNPart   = 11  // SVS_NPART: partitions 1, 2, 6 .. 14
	svsNRec    = 160 // SVS_NREC
	svsMagic   = 0x4E435353
	svsNoTData = 0xFFFF

	svfMeta    = 0x01
	svfMain    = 0x02
	svfSig     = 0x04
	svfBin     = 0x08
	svfBinData = 0x10
	svfDup     = 0x20
	svfUnchk   = 0x40
	svfDone    = 0x80
)

// svsStates are the scan states of the header (SVS_S_*).
var svsStates = map[uint32]string{0: "idle (not in the main menu yet, or not started)", 1: "running", 2: "done", 3: "refused (the menu block tail is under 16 KB)"}

type svsHeader struct {
	Magic, Ver, State, Gen, Drive, Cur, NRec, NOver, Ticks, Steps, USMax, USTotal, FreeTail, Scans uint32
}

type svsDrive struct {
	Letter, Part, State       byte
	Status                    uint32
	NFold, NProf, NGT, NDmg   uint16
	NCamp, NDup, TData, Other uint16
	NUnv                      uint16
	NewLo, NewHi              uint32
	First, NRec               uint16
}

type svsSave struct {
	Drive       byte
	Flags, Kind byte
	Name        string
	Folder      uint64 // LastWriteTime, 100 ns since 1601
	Main        uint64
	SzMeta      uint32
	SzMain      uint32
	SzBin       uint32
	Label       string
}

func decodeSvsHeader(b []byte) (svsHeader, error) {
	var h svsHeader
	if len(b) < svsHdrSize {
		return h, fmt.Errorf("header: %d bytes, want %d", len(b), svsHdrSize)
	}
	u := func(i int) uint32 { return binary.LittleEndian.Uint32(b[i*4:]) }
	h = svsHeader{u(0), u(1), u(2), u(3), u(4), u(5), u(6), u(7), u(8), u(9), u(10), u(11), u(12), u(13)}
	if h.Magic != svsMagic {
		return h, fmt.Errorf("header: magic %#x, not a scanner block (the block moved: read the address again)", h.Magic)
	}
	return h, nil
}

func decodeSvsDrive(b []byte) svsDrive {
	le := binary.LittleEndian
	return svsDrive{
		Letter: b[0], Part: b[1], State: b[2], Status: le.Uint32(b[4:]),
		NFold: le.Uint16(b[8:]), NProf: le.Uint16(b[10:]), NGT: le.Uint16(b[12:]), NDmg: le.Uint16(b[14:]),
		NCamp: le.Uint16(b[16:]), NDup: le.Uint16(b[18:]), TData: le.Uint16(b[20:]), Other: le.Uint16(b[22:]),
		NewLo: le.Uint32(b[24:]), NewHi: le.Uint32(b[28:]), First: le.Uint16(b[32:]), NRec: le.Uint16(b[34:]), NUnv: le.Uint16(b[36:]),
	}
}

func decodeSvsSave(b []byte) svsSave {
	le := binary.LittleEndian
	label := b[44:64]
	if i := strings.IndexByte(string(label), 0); i >= 0 {
		label = label[:i]
	}
	return svsSave{
		Drive: b[0], Flags: b[1], Kind: b[2], Name: string(b[4:16]),
		Folder: uint64(le.Uint32(b[16:])) | uint64(le.Uint32(b[20:]))<<32,
		Main:   uint64(le.Uint32(b[24:])) | uint64(le.Uint32(b[28:]))<<32,
		SzMeta: le.Uint32(b[32:]), SzMain: le.Uint32(b[36:]), SzBin: le.Uint32(b[40:]),
		Label: string(label),
	}
}

// svsTime turns a 100 ns count since 1601-01-01 into a time; ok = the console's clock was plausibly set (2002-01-01 up to 2100-01-01: a console without a
// battery restarts at 2001-01-01, so an earlier or later date is not a real one).
func svsTime(ticks uint64) (t time.Time, ok bool) {
	const unixEpoch = 11644473600 // seconds from 1601 to 1970
	secs := int64(ticks / 10000000)
	t = time.Unix(secs-unixEpoch, 0).UTC()
	ok = ticks != 0 && t.Year() >= 2002 && t.Year() < 2100
	return t, ok
}

func svsTicks(lo, hi uint32) uint64 { return uint64(hi)<<32 | uint64(lo) }

// valid: the files are there and the signature matched.
func (s svsSave) valid() bool {
	return s.Flags&svfMeta != 0 && s.Flags&svfMain != 0 && s.Flags&svfSig != 0
}

// unverifiable: the files are there but this kernel has no signature key (null or all zero, D-arch-314), so nothing can be said about the signature.
func (s svsSave) unverifiable() bool {
	return s.Flags&svfMeta != 0 && s.Flags&svfMain != 0 && s.Flags&svfSig == 0 && s.Flags&svfUnchk != 0
}

func (s svsSave) kindName() string {
	switch s.Kind {
	case 1:
		return "profile"
	case 2:
		return "game type"
	}
	return "-"
}

// status is one word for the list: ok, damaged, dup (seen under an earlier drive), not verifiable (no signature key on this kernel).
func (s svsSave) status() string {
	switch {
	case s.Flags&svfDup != 0:
		return "dup"
	case s.unverifiable():
		return "not verifiable"
	case !s.valid():
		return "damaged"
	}
	return "ok"
}

func (s svsSave) campaign() bool { return s.Flags&svfBin != 0 && s.Flags&svfBinData != 0 }

// svsResult is what a read of the block gives.
type svsResult struct {
	Hdr    svsHeader
	Drives []svsDrive
	Saves  []svsSave
}

// decodeSvsBlock decodes the three parts (header, the drive table, the records kept).
func decodeSvsBlock(hdr, drv, rec []byte) (*svsResult, error) {
	h, err := decodeSvsHeader(hdr)
	if err != nil {
		return nil, err
	}
	if len(drv) < svsNPart*svsDrvSize {
		return nil, fmt.Errorf("drive table: %d bytes, want %d", len(drv), svsNPart*svsDrvSize)
	}
	n := int(h.NRec)
	if n > svsNRec || len(rec) < n*svsRecSize {
		return nil, fmt.Errorf("records: %d kept, %d bytes read", h.NRec, len(rec))
	}
	r := &svsResult{Hdr: h}
	for i := 0; i < svsNPart; i++ {
		r.Drives = append(r.Drives, decodeSvsDrive(drv[i*svsDrvSize:]))
	}
	for i := 0; i < n; i++ {
		r.Saves = append(r.Saves, decodeSvsSave(rec[i*svsRecSize:]))
	}
	return r, nil
}

func svsDate(lo, hi uint32) string {
	t, ok := svsTime(svsTicks(lo, hi))
	switch {
	case lo == 0 && hi == 0:
		return "-"
	case ok:
		return t.Format("2006-01-02 15:04")
	}
	return t.Format("2006-01-02") + " (clock not set)"
}

// text is the human report: one line per drive, then the saves as a table.
func (r *svsResult) text() string {
	var b strings.Builder
	fmt.Fprintf(&b, "scan %s: %d drives tried, %d save folders kept (%d over the limit), %d frames of work, %d steps, longest slice %d us, menu block tail %d bytes free, scans done %d\n",
		svsStates[r.Hdr.State], svsNPart, r.Hdr.NRec, r.Hdr.NOver, r.Hdr.Ticks, r.Hdr.Steps, r.Hdr.USMax, r.Hdr.FreeTail, r.Hdr.Scans)
	for _, d := range r.Drives {
		if d.Letter == 0 {
			continue // not tried yet
		}
		if d.State == 1 {
			fmt.Fprintf(&b, "%c: partition %d: no UDATA\\4D530004 (status %#08x)\n", d.Letter, d.Part, d.Status)
			continue
		}
		td := "no TDATA"
		if d.TData != svsNoTData {
			td = fmt.Sprintf("TDATA %d entries", d.TData)
		}
		fmt.Fprintf(&b, "%c: partition %d: %d profiles, %d game types, %d damaged, %d with a campaign save, %d not verifiable (no signature key on this kernel), %d seen under an earlier drive, %d other entries, %s, newest %s\n",
			d.Letter, d.Part, d.NProf, d.NGT, d.NDmg, d.NCamp, d.NUnv, d.NDup, d.Other, td, svsDate(d.NewLo, d.NewHi))
	}
	if len(r.Saves) > 0 {
		fmt.Fprintln(&b, "drive\tfolder\tkind\tname\tstatus\tcampaign\tmodified")
		for _, s := range r.Saves {
			c := "-"
			if s.campaign() {
				c = "yes"
			} else if s.Flags&svfBin != 0 {
				c = "empty"
			}
			m := "-"
			if s.Main != 0 {
				m = svsDate(uint32(s.Main), uint32(s.Main>>32))
			}
			fmt.Fprintf(&b, "%c:\t%s\t%s\t%s\t%s\t%s\t%s\n", s.Drive, s.Name, s.kindName(), s.Label, s.status(), c, m)
		}
	}
	return b.String()
}

// json is the same as plain data.
func (r *svsResult) json() map[string]any {
	var ds, ss []map[string]any
	for _, d := range r.Drives {
		if d.Letter == 0 {
			continue
		}
		m := map[string]any{"drive": string(rune(d.Letter)), "partition": d.Part, "udata": d.State != 1, "status": d.Status}
		if d.State != 1 {
			t, ok := svsTime(svsTicks(d.NewLo, d.NewHi))
			m["profiles"], m["game_types"], m["damaged"], m["campaign"], m["duplicates"], m["other"] = d.NProf, d.NGT, d.NDmg, d.NCamp, d.NDup, d.Other
			m["not_verifiable"] = d.NUnv
			if d.TData != svsNoTData {
				m["tdata"] = d.TData
			}
			if d.NewLo|d.NewHi != 0 {
				m["newest"], m["clock_plausible"] = t.Format(time.RFC3339), ok
			}
		}
		ds = append(ds, m)
	}
	for _, s := range r.Saves {
		m := map[string]any{"drive": string(rune(s.Drive)), "folder": s.Name, "kind": s.kindName(), "name": s.Label, "status": s.status(),
			"campaign": s.campaign(), "size_meta": s.SzMeta, "size_main": s.SzMain, "size_campaign": s.SzBin}
		if s.Main != 0 {
			t, ok := svsTime(s.Main)
			m["modified"], m["clock_plausible"] = t.Format(time.RFC3339), ok
		}
		ss = append(ss, m)
	}
	return map[string]any{"state": svsStates[r.Hdr.State], "scans": r.Hdr.Scans, "kept": r.Hdr.NRec, "over_limit": r.Hdr.NOver, "slice_us_max": r.Hdr.USMax, "free_tail": r.Hdr.FreeTail, "drives": ds, "saves": ss}
}
