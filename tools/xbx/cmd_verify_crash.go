package main

import (
	"bytes"
	"encoding/json"
	"flag"
	"hash/crc32"
	"math"
	"os"
	"path/filepath"
	"strings"
)

// `xbx verify-crash`: offline verifier for 1,536-byte H7PK crash packets
// (1,024 B H7CR v1 + 512 B H7CP repro trailer, mirroring src/dev/crash_rec.h).
// Produces a JSON receipt entry compatible with tools/h7/check_hw_proof.go's
// `crash_dumps[]` schema and exits non-zero on any magic/version/size/CRC or
// expectation failure.

const (
	pktExtMagic   = 0x50433748 // 'H7CP' little-endian
	pktExtVersion = 1
	pktExtSize    = 512
	pktSize       = crashSize + pktExtSize // 1536
)

type CrashExt struct {
	ReportID     uint32     `json:"report_id"`
	MapName      string     `json:"map_name"`
	BuildTag     string     `json:"build_tag"`
	CamPos       [3]float32 `json:"cam_pos"`
	CamFwd       [3]float32 `json:"cam_fwd"`
	PlayerPos    [3]float32 `json:"player_pos"`
	PlayerVel    [3]float32 `json:"player_vel"`
	YawPitch     [2]float32 `json:"player_yaw_pitch"`
	BSPIdx       uint32     `json:"bsp_idx"`
	SceneFlags   uint32     `json:"scene_flags"`
	GovLv        [6]uint32  `json:"gov_lv"`
	GovAllow     uint32     `json:"gov_allow"`
	GovResSteps  uint32     `json:"gov_res_steps"`
	FrameTimesMS [16]uint32 `json:"ft_last"`
}

type CrashVerifyReport struct {
	Case      string     `json:"case"`
	File      string     `json:"file"`
	Decoded   bool       `json:"decoded"`
	CRCOk     bool       `json:"crc_ok"`
	Vector    uint32     `json:"vector"`
	ErrCode   uint32     `json:"err_code"`
	EIP       string     `json:"eip"`
	CR2       string     `json:"cr2"`
	MapName   string     `json:"map_name"`
	BuildTag  string     `json:"build_tag"`
	ReportID  uint32     `json:"report_id"`
	CamPos    [3]float32 `json:"cam_pos"`
	PlayerPos [3]float32 `json:"player_pos"`
	Crumbs    int        `json:"crumbs"`
	Errors    []string   `json:"errors,omitempty"`
}

func leF32(b []byte, o int) float32 {
	return math.Float32frombits(le32(b, o))
}

func decodeCrashExt(b []byte) (CrashExt, error) {
	var e CrashExt
	if len(b) < pktExtSize {
		return e, xef("crash ext: %d bytes, want at least %d", len(b), pktExtSize)
	}
	b = b[:pktExtSize]
	w16 := func(o int) uint16 { return uint16(b[o]) | uint16(b[o+1])<<8 }
	if m := le32(b, 0); m != pktExtMagic {
		return e, xef("crash ext: bad magic 0x%08x, want H7CP (0x%08x)", m, pktExtMagic)
	}
	if v, sz := w16(4), w16(6); v != pktExtVersion || sz != pktExtSize {
		return e, xef("crash ext: version %d size %d, want version %d size %d", v, sz, pktExtVersion, pktExtSize)
	}
	if got, want := crc32.ChecksumIEEE(b[0x10:]), le32(b, 8); got != want {
		return e, xef("crash ext: crc32 0x%08x, record says 0x%08x (torn or corrupt H7CP trailer)", got, want)
	}
	e.ReportID = le32(b, 0x0C)
	e.MapName = strings.TrimRight(string(b[0x10:0x30]), "\x00")
	e.BuildTag = strings.TrimRight(string(b[0x30:0x40]), "\x00")
	for i := range 3 {
		e.CamPos[i] = leF32(b, 0x40+4*i)
		e.CamFwd[i] = leF32(b, 0x4C+4*i)
		e.PlayerPos[i] = leF32(b, 0x58+4*i)
		e.PlayerVel[i] = leF32(b, 0x64+4*i)
	}
	e.YawPitch[0] = leF32(b, 0x70)
	e.YawPitch[1] = leF32(b, 0x74)
	e.BSPIdx = le32(b, 0x78)
	e.SceneFlags = le32(b, 0x7C)
	for i := range e.GovLv {
		e.GovLv[i] = le32(b, 0x80+4*i)
	}
	e.GovAllow = le32(b, 0x98)
	e.GovResSteps = le32(b, 0x9C)
	for i := range e.FrameTimesMS {
		e.FrameTimesMS[i] = le32(b, 0xA0+4*i)
	}
	return e, nil
}

type verifyCrashOpts struct {
	caseName     string
	file         string
	expectVector int
	expectCR2    bool
	expectMap    string
}

func verifyCrashPacket(raw []byte, opts verifyCrashOpts) (CrashVerifyReport, CrashDump, CrashExt) {
	rep := CrashVerifyReport{
		Case: opts.caseName,
		File: filepath.Base(opts.file),
	}
	if opts.file == "" {
		rep.File = ""
	}
	if rep.Case == "" && opts.file != "" {
		rep.Case = strings.TrimSuffix(filepath.Base(opts.file), filepath.Ext(opts.file))
	}
	if len(raw) != pktSize {
		rep.Errors = append(rep.Errors, xsp("packet size %d bytes, want %d (H7PK = 1024 B H7CR + 512 B H7CP)", len(raw), pktSize))
		return rep, CrashDump{}, CrashExt{}
	}
	rec, err := decodeCrashDump(raw[:crashSize])
	if err != nil {
		rep.Errors = append(rep.Errors, err.Error())
		return rep, CrashDump{}, CrashExt{}
	}
	ext, err := decodeCrashExt(raw[crashSize:])
	if err != nil {
		rep.Errors = append(rep.Errors, err.Error())
		return rep, rec, CrashExt{}
	}

	// Enforce h7_crash_packet_valid (src/dev/crumb.c:122-142) cross-half invariants:
	// 1) ext.build_tag (0x30..0x40) mirrors rec.build_tag (0x24..0x34) byte-for-byte
	// 2) ext.report_id == rec.crc32 ^ ext.ext_crc32 ^ (rec.boot_id * 0x9E3779B1)
	if !bytes.Equal(raw[0x024:0x034], raw[crashSize+0x030:crashSize+0x040]) {
		rep.Errors = append(rep.Errors, "packet seal mismatch: ext.build_tag does not match rec.build_tag bytes (spliced H7PK)")
		return rep, rec, ext
	}
	wantReportID := le32(raw, 0x008) ^ le32(raw[crashSize:], 0x008) ^ (le32(raw, 0x01C) * 0x9E3779B1)
	if ext.ReportID != wantReportID {
		rep.Errors = append(rep.Errors, xsp("packet seal mismatch: report_id 0x%08x, want 0x%08x (torn or spliced H7PK)", ext.ReportID, wantReportID))
		return rep, rec, ext
	}

	rep.Decoded = true
	rep.CRCOk = true
	rep.Vector = rec.Vector
	rep.ErrCode = rec.ErrCode
	rep.EIP = xsp("0x%08x", rec.Regs[8])
	rep.CR2 = xsp("0x%08x", rec.CR[1])
	rep.MapName = ext.MapName
	rep.BuildTag = rec.BuildTag
	if rep.BuildTag == "" {
		rep.BuildTag = ext.BuildTag
	}
	rep.ReportID = ext.ReportID
	rep.CamPos = ext.CamPos
	rep.PlayerPos = ext.PlayerPos
	rep.Crumbs = len(rec.Crumbs)

	// Reject non-finite scene floats and zero them in report so JSON emission never breaks.
	finite3 := func(label string, v *[3]float32, zeroOnErr bool) {
		for i := range 3 {
			if math.IsNaN(float64(v[i])) || math.IsInf(float64(v[i]), 0) {
				rep.Errors = append(rep.Errors, xsp("non-finite %s[%d] value in H7CP trailer", label, i))
				if zeroOnErr {
					v[i] = 0
				}
			}
		}
	}
	finite3("cam_pos", &rep.CamPos, true)
	finite3("cam_fwd", &ext.CamFwd, false)
	finite3("player_pos", &rep.PlayerPos, true)
	finite3("player_vel", &ext.PlayerVel, false)
	for i := range 2 {
		if math.IsNaN(float64(ext.YawPitch[i])) || math.IsInf(float64(ext.YawPitch[i]), 0) {
			rep.Errors = append(rep.Errors, xsp("non-finite player_yaw_pitch[%d] value in H7CP trailer", i))
		}
	}

	if opts.expectVector >= 0 && rec.Vector != uint32(opts.expectVector) {
		rep.Errors = append(rep.Errors, xsp("vector %d does not match expected %d", rec.Vector, opts.expectVector))
	}
	if opts.expectCR2 && rec.CR[1] == 0 {
		rep.Errors = append(rep.Errors, "expected non-zero CR2 faulting address, got 0x00000000")
	}
	if opts.expectMap != "" && !strings.Contains(strings.ToLower(ext.MapName), strings.ToLower(opts.expectMap)) {
		rep.Errors = append(rep.Errors, xsp("map_name %q does not contain expected %q", ext.MapName, opts.expectMap))
	}
	return rep, rec, ext
}

func (r CrashVerifyReport) summary(rec CrashDump) string {
	status := "PASS"
	if len(r.Errors) > 0 {
		status = "FAIL"
	}
	s := xsp("verify-crash [%s]: case=%s file=%s report_id=0x%08x tag=%q\n", status, r.Case, r.File, r.ReportID, r.BuildTag)
	if r.Decoded {
		s += xsp("  cause: vector=%d err=0x%x eip=%s cr2=%s crumbs=%d\n", r.Vector, r.ErrCode, r.EIP, r.CR2, r.Crumbs)
		s += xsp("  regs:  eax=%08x ebx=%08x ecx=%08x edx=%08x esi=%08x edi=%08x ebp=%08x esp=%08x\n",
			rec.Regs[0], rec.Regs[1], rec.Regs[2], rec.Regs[3], rec.Regs[4], rec.Regs[5], rec.Regs[6], rec.Regs[7])
		s += xsp("  scene: map=%q cam=(%.2f,%.2f,%.2f) player=(%.2f,%.2f,%.2f)\n",
			r.MapName, r.CamPos[0], r.CamPos[1], r.CamPos[2], r.PlayerPos[0], r.PlayerPos[1], r.PlayerPos[2])
	}
	for _, e := range r.Errors {
		s += xsp("  error: %s\n", e)
	}
	return s
}

func init() {
	register(&Cmd{
		Name:  "verify-crash",
		Short: "verify a pulled 1536-byte H7PK CRASH.BIN offline and emit receipt JSON",
		Usage: "xbx verify-crash --in CRASH.BIN [--case NAME] [--expect-vector N] [--expect-cr2] [--expect-map SUBSTR] [--out receipt.json]",
		Help: `
Decodes a 1536-byte H7PK crash packet (1024 B H7CR v1 + 512 B H7CP repro trailer),
validates magic, version, size, and both IEEE CRC-32 checksums, checks optional
cause/scene expectations, prints a diagnostic + scene summary, and optionally
writes a JSON receipt entry compatible with tools/h7/check_hw_proof.go.

Offline: no seat, no console.
Example: xbx verify-crash --in CRASH.BIN --case pf_null --expect-vector 14 --expect-cr2 --out pf_null.json
Exit codes: 0 valid and expectations met; 1 invalid packet or failed expectation; 2 bad arguments.`,
		Setup: func(fs *flag.FlagSet) func(*Ctx, xss) int {
			inPath := fs.String("in", "", "path to pulled 1536-byte H7PK CRASH.BIN")
			caseName := fs.String("case", "", "logical crash case name for receipt output")
			expectVec := fs.Int("expect-vector", -1, "expected x86 exception vector (negative disables check)")
			expectCR2 := fs.Bool("expect-cr2", false, "require non-zero CR2 faulting linear address")
			expectMap := fs.String("expect-map", "", "require H7CP map_name to contain substring")
			outPath := fs.String("out", "", "optional path to write JSON receipt report")
			return func(c *Ctx, pos xss) int {
				if len(pos) > 0 || *inPath == "" {
					return c.Refuse("bad-args", "verify-crash requires --in CRASH.BIN (see: xbx verify-crash --help)")
				}
				raw, err := os.ReadFile(*inPath)
				if err != nil {
					return c.Fail(xsp("verify-crash: %v", err))
				}
				rep, rec, _ := verifyCrashPacket(raw, verifyCrashOpts{
					caseName:     *caseName,
					file:         *inPath,
					expectVector: *expectVec,
					expectCR2:    *expectCR2,
					expectMap:    *expectMap,
				})
				if *outPath != "" {
					jb, mErr := json.MarshalIndent(rep, "", "  ")
					if mErr != nil {
						return c.Fail(xsp("verify-crash: marshal receipt: %v", mErr))
					}
					if wErr := os.WriteFile(*outPath, append(jb, '\n'), 0644); wErr != nil {
						return c.Fail(xsp("verify-crash: write receipt: %v", wErr))
					}
				}
				ok := len(rep.Errors) == 0
				c.Detail = xsp("case=%s ok=%t vec=%d eip=%s map=%q", rep.Case, ok, rep.Vector, rep.EIP, rep.MapName)
				c.Emit(M{"ok": ok, "report": rep}, rep.summary(rec))
				if !ok {
					return ExitFailed
				}
				return ExitOK
			}
		},
	})
}
