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

// detCounterSyms: the symbols that carry detail counters of GEAA and the culler. A normal dev build (and playtest, release) leaves them off
// (#779, D-arch-259): a read would show zeros that look like results, so xbx names the build to use instead. t0d_on bits 1, 8, 16 and cv0_on bit 1 read
// back 0 on a normal build for the same reason (the console clears them); docs/modules/culler.md.
var detCounterSyms = map[string]bool{
	"ocs": true, "ocs_ph": true, "t0d_ra": true, "t0d_sco": true, "t0d_scn": true,
	"seam_slog": true, "seam_slog_n": true, "seam_sbs": true, "seam_hst": true, "seam_skip": true,
}

// detCtrTag: the build tag of a --det-ctr dev build (the c marker before an optional o, then dev, then an optional -o2 / -os / -o3).
func detCtrTag(tag string) bool {
	t := strings.TrimSuffix(strings.TrimSuffix(strings.TrimSuffix(tag, "-o2"), "-os"), "-o3")
	return strings.HasSuffix(t, "cdev") || strings.HasSuffix(t, "codev")
}

func tableLookup(t *SymTab) symLookup {
	return func(name string) (uint32, error) {
		if detCounterSyms[name] && !detCtrTag(t.Tag) {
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
func describeBytes(b []byte) string {
	s := hex.EncodeToString(b)
	if len(b) > 32 {
		s = hex.EncodeToString(b[:32]) + fmt.Sprintf("... (%d bytes)", len(b))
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

// specsOf strips the :LEN / =VALUE suffix of each argument.
func specsOf(args []string) []string {
	var out []string
	for _, a := range args {
		sp, _, _ := strings.Cut(a, ":")
		sp, _, _ = strings.Cut(sp, "=")
		out = append(out, sp)
	}
	return out
}
