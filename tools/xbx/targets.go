package main

import (
	"encoding/binary"
	"encoding/hex"
	"fmt"
	"math"
	"strconv"
	"strings"
)

// Targets: where on the console a command reads or writes. A spec is a raw address "0x4a6e00",
// a symbol "cm_req" (exact name, resolved in the symbol files of the console's own build) or
// either plus an offset "cm_on+0x4".

// symLookup resolves a symbol name (exact) to its address; the error lists clashes.
type symLookup func(name string) (uint32, error)

// detCounterSyms: the symbols that carry detail counters or study switches of GEAA, the culler and the hot-loop studies. A normal dev build (and
// playtest, release) leaves them off (#779, D-arch-259 / 260): a read would show zeros that look like results, so xbx names the build to use instead.
var detCounterSyms = map[string]bool{
	"ocs": true, "ocs_ph": true, "t0d_ra": true, "t0d_sco": true, "t0d_scn": true,
	"seam_slog": true, "seam_slog_n": true, "seam_sbs": true, "seam_hst": true, "seam_skip": true,
	"seam_rbk": true, "seam_hmax": true, "seam_skt": true,
	"seam_src": true, "seam_flags": true, "seam_tcfd": true, "seam_nopf": true, "seam_mbat": true, "seam_mbud": true, "seam_vbp": true, "seam_pfc": true,
	"seam_pmv": true, "seam_pmc": true, "seam_pmc1": true, "seam_hysp": true, "seam_pgoff": true,
	"s291_n": true, "s291_c": true, "s291_x": true, "s291_mod": true, "s291_run": true, "s291_cmd": true,
	"i3_n": true, "i3_c": true, "i3_m0": true, "i3_m1": true, "i3_x": true, "i3_en": true,
	"ea_skin": true, "ea_st": true,
	// #796: the test code moved out of dev and playtest (probes, the A/B contrast modes, the empty pass, the line smoothing, the frozen-tick stop)
	"seam_ctr": true, "seam_cdump": true, "seam_ccmp": true, "seam_ccmpq": true, "seam_ctr_rb": true, "seam_ctr_lb": true, "seam_ctr_lbl": true,
	"seam_p2": true, "seam_p2d": true, "seam_p2r": true, "seam_np": true, "seam_lmin": true, "seam_kb": true, "seam_ko": true,
	"geaa_ls": true, "geaa_lsa": true, "geaa_lsw": true, "geaa_lsst": true,
	"gpass_on": true, "gpass_color": true, "gpass_n": true, "gpass_va": true, "gpass_nomem": true,
	"b42_magenta": true, "b42_stop_tick": true,
	"seam_ctrevery": true, "seam_ctrrpf": true, "seam_ctrreproj": true, "seam_ctrmotion": true, "seam_ctrref": true, "seam_cfresh": true,
}

// detBitSyms: the symbols that stay on a normal build but whose detail bits the console clears each frame (they read back 0 there). A poke that sets one is refused.
var detBitSyms = map[string]uint32{"t0d_on": 0x19, "cv0_on": 0x1}

// ovlCounterSyms: release counters that are written only while an overlay is up (se_vis). With the overlay off they read 0 = not measured, so a peek checks se_vis first.
var ovlCounterSyms = map[string]bool{"seam_st": true, "seam_bst": true, "seam_rst": true, "seam_kst": true, "seam_fv": true}

// detRowSyms: arrays whose live rows stay on but whose detail-only rows (SEM_T / SC_T statements: seam_rst SR_BWAIT.., SR_CHIT.., SR_AISS.., seam_kst SK_LOD3 / SK_LODI,
// seam_cst, seam_hyc SH_CWAIT) are 0 on a normal build: a peek says so.
var detRowSyms = map[string]bool{"seam_rst": true, "seam_kst": true, "seam_cst": true, "seam_hyc": true, "seam_wait": true}

// isDetCtr: flags.det_ctr of the build manifest (false when there is none: callers that must not guess check noManifest first).
func (t *SymTab) isDetCtr() bool { return !t.NoMan && t.DetCtr }

// noManifest: the refusal text when the build manifest builds/<tag>.json is missing, "" otherwise. xbx does not guess a --det-ctr build from the tag.
func (t *SymTab) noManifest() string {
	if !t.NoMan {
		return ""
	}
	return fmt.Sprintf("the build manifest builds/%s.json is missing, so xbx cannot tell whether this console runs a --det-ctr build (detail counters): copy it next to the .nm or rebuild the tag", t.Tag)
}

// detNote is what xbx adds under a peek of an array with detail-only rows ("" = nothing to say).
func detNote(name string, t *SymTab) string {
	if !detRowSyms[name] || t.isDetCtr() {
		return ""
	}
	if name == "seam_wait" {
		return "note: seam_wait[0..8] is the hook's wait split and is measured here; seam_wait[9..] (gather / select / the RK split) is detail-only: 0 there means not measured (#779)"
	}
	return fmt.Sprintf("note: some rows of %s are detail counters (statements of a --det-ctr build): 0 there means not measured, not zero events (docs/modules/profiling.md, Detail counters)", name)
}

// detBitRefusal: "" or the refusal text of a poke of NAME that sets a detail bit on a normal build.
func detBitRefusal(name string, data []byte, t *SymTab) string {
	mask, ok := detBitSyms[name]
	if !ok || t.isDetCtr() {
		return ""
	}
	v, ok := leValue(data)
	if !ok || v&mask == 0 {
		return ""
	}
	if m := t.noManifest(); m != "" {
		return name + " detail bits: " + m
	}
	return fmt.Sprintf("%s bits %#x need the hooks of a dev build made with --det-ctr (h7 build TAGcdev --flavour dev --det-ctr); this console runs %s, which clears them every frame (#779)", name, mask, t.Tag)
}

func tableLookup(t *SymTab) symLookup {
	return func(name string) (uint32, error) {
		if detCounterSyms[name] && t.noManifest() != "" {
			return 0, fmt.Errorf("%q is a detail counter: %s", name, t.noManifest())
		}
		if detCounterSyms[name] && !t.isDetCtr() {
			return 0, fmt.Errorf("%q is a detail counter of GEAA or the culler: it is only filled in a dev build made with --det-ctr (h7 build TAGcdev --flavour dev --det-ctr; tag ends in cdev), and this console runs %s (#779)", name, t.Tag)
		}
		hits := t.Lookup(name, true)
		if len(hits) == 0 {
			return 0, fmt.Errorf("no symbol %q in build %s (try: xbx sym %s)", name, t.Tag, name)
		}
		for _, h := range hits[1:] {
			if h.Addr != hits[0].Addr {
				return 0, fmt.Errorf("symbol %q is ambiguous in build %s: %#x (%s) and %#x (%s); use the address", name, t.Tag, hits[0].Addr, hits[0].Src, h.Addr, h.Src)
			}
		}
		return hits[0].Addr, nil
	}
}

func isNumeric(s string) bool {
	return strings.HasPrefix(strings.ToLower(s), "0x")
}

// parseAddr resolves "0xADDR", "SYM" or "SYM+0xOFF". sym may be nil: then only raw addresses work.
func parseAddr(spec string, sym symLookup) (uint32, error) {
	base, offs, hasOff := strings.Cut(spec, "+")
	var a uint64
	if isNumeric(base) {
		v, err := strconv.ParseUint(base[2:], 16, 32)
		if err != nil {
			return 0, fmt.Errorf("%q is not a 32-bit hex address", base)
		}
		a = v
	} else {
		if base == "" {
			return 0, fmt.Errorf("empty address in %q", spec)
		}
		if sym == nil {
			return 0, fmt.Errorf("%q is a symbol name (symbols need the console's build map)", base)
		}
		v, err := sym(base)
		if err != nil {
			return 0, err
		}
		a = uint64(v)
	}
	if hasOff {
		o, err := strconv.ParseUint(strings.TrimPrefix(strings.ToLower(offs), "0x"), 16, 32)
		if err != nil {
			return 0, fmt.Errorf("offset %q in %q is not hex", offs, spec)
		}
		a += o
		if a > math.MaxUint32 {
			return 0, fmt.Errorf("%q overflows 32 bits", spec)
		}
	}
	return uint32(a), nil
}

func needsSymbols(spec string) bool {
	base, _, _ := strings.Cut(spec, "+")
	return !isNumeric(base)
}

// parsePeekSpec: "SPEC" (4 bytes) or "SPEC:LEN" (LEN decimal, or 0x hex).
func parsePeekSpec(s string, sym symLookup, maxLen int) (PeekReq, error) {
	spec, ls, hasLen := strings.Cut(s, ":")
	n := 4
	if hasLen {
		v, err := strconv.ParseUint(ls, 0, 32)
		if err != nil || v == 0 {
			return PeekReq{}, fmt.Errorf("length %q in %q: want a number of bytes, 1 or more", ls, s)
		}
		if int(v) > maxLen {
			return PeekReq{}, fmt.Errorf("length %d in %q is over --max-len %d", v, s, maxLen)
		}
		n = int(v)
	}
	a, err := parseAddr(spec, sym)
	if err != nil {
		return PeekReq{}, err
	}
	return PeekReq{Addr: a, Len: n}, nil
}

// parseValue: "u8:N", "u16:N", "u32:N", "i32:N", "f32:X" (little-endian, as the console reads them) or "hex:AABB.."
func parseValue(s string) ([]byte, error) {
	kind, v, ok := strings.Cut(s, ":")
	if !ok {
		return nil, fmt.Errorf("value %q: want TYPE:VALUE with TYPE u8, u16, u32, i32, f32 or hex (for example u32:1 or hex:90909090)", s)
	}
	switch kind {
	case "hex":
		b, err := hex.DecodeString(strings.ReplaceAll(strings.TrimPrefix(v, "0x"), "_", ""))
		if err != nil || len(b) == 0 {
			return nil, fmt.Errorf("hex value %q: want an even number of hex digits", v)
		}
		return b, nil
	case "u8", "u16", "u32":
		bits := map[string]int{"u8": 8, "u16": 16, "u32": 32}[kind]
		n, err := strconv.ParseUint(v, 0, bits)
		if err != nil {
			return nil, fmt.Errorf("%s value %q: %v", kind, v, err)
		}
		return putUint(n, bits/8), nil
	case "i32":
		n, err := strconv.ParseInt(v, 0, 32)
		if err != nil {
			return nil, fmt.Errorf("i32 value %q: %v", v, err)
		}
		return putUint(uint64(uint32(int32(n))), 4), nil
	case "f32":
		f, err := strconv.ParseFloat(v, 32)
		if err != nil {
			return nil, fmt.Errorf("f32 value %q: %v", v, err)
		}
		return putUint(uint64(math.Float32bits(float32(f))), 4), nil
	}
	return nil, fmt.Errorf("value type %q: want u8, u16, u32, i32, f32 or hex", kind)
}

func putUint(n uint64, size int) []byte {
	b := make([]byte, 8)
	binary.LittleEndian.PutUint64(b, n)
	return b[:size]
}

// parsePokeSpec: "SPEC=TYPE:VALUE".
func parsePokeSpec(s string, sym symLookup) (PokeReq, error) {
	spec, val, ok := strings.Cut(s, "=")
	if !ok {
		return PokeReq{}, fmt.Errorf("%q: want SPEC=TYPE:VALUE, for example cm_req=u32:1", s)
	}
	data, err := parseValue(val)
	if err != nil {
		return PokeReq{}, err
	}
	a, err := parseAddr(spec, sym)
	if err != nil {
		return PokeReq{}, err
	}
	return PokeReq{Addr: a, Data: data}, nil
}

// leValue reads a little-endian unsigned value of 1, 2 or 4 bytes.
func leValue(b []byte) (uint32, bool) {
	switch len(b) {
	case 1:
		return uint32(b[0]), true
	case 2:
		return uint32(binary.LittleEndian.Uint16(b)), true
	case 4:
		return binary.LittleEndian.Uint32(b), true
	}
	return 0, false
}

// describeBytes: hex, plus the decimal value of a 1, 2 or 4 byte read (and its f32 reading).
func describeBytes(b []byte) string { return describeBytesN(b, false) }

// describeBytesN is describeBytes; all prints every byte (xbx peek --full), else a range over 32 bytes shows its first 32 and says how to get the rest.
func describeBytesN(b []byte, all bool) string {
	s := hex.EncodeToString(b)
	if len(b) > 32 && !all {
		s = hex.EncodeToString(b[:32]) + fmt.Sprintf("... (%d bytes, first 32 shown: --full prints all, --json has all)", len(b))
	}
	if v, ok := leValue(b); ok {
		s += fmt.Sprintf("  = %d", v)
		if len(b) == 4 {
			if f := math.Float32frombits(v); !math.IsNaN(float64(f)) && !math.IsInf(float64(f), 0) && v > 0x00800000 && v < 0x7f000000 {
				s += fmt.Sprintf(" (f32 %g)", f)
			}
		}
	}
	return s
}

// symsFor gives the symbol lookup of the console's own build if any of specs is a symbol name;
// nil (and no error) when every spec is a raw address.
func (s *Session) symsFor(specs ...string) (symLookup, error) {
	for _, sp := range specs {
		if needsSymbols(sp) {
			t, err := s.Symbols()
			if err != nil {
				return nil, err
			}
			return tableLookup(t), nil
		}
	}
	return nil, nil
}

func specOf(a string) string {
	sp, _, _ := strings.Cut(a, ":")
	sp, _, _ = strings.Cut(sp, "=")
	return sp
}

// specsOf strips the :LEN / =VALUE suffix of each argument.
func specsOf(args []string) []string {
	out := make([]string, len(args))
	for i, a := range args {
		out[i] = specOf(a)
	}
	return out
}
