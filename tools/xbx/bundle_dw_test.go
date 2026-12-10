package main

import (
	"encoding/binary"
	"hash/crc32"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"testing"
	"unsafe"
)

// mkInput builds an input.bin the way dw_input.c does (header words, map name, stream, trail).
func mkInput(stream []byte, trail []TrailEntry, diff uint32, m string) []byte {
	b := make([]byte, dwiHdr)
	w := func(i int, v uint32) { binary.LittleEndian.PutUint32(b[i*4:], v) }
	w(0, dwiMagic)
	w(1, 1)
	w(3, 30)
	w(4, 4612)
	w(5, 0x11111111)
	w(6, 0x22222222)
	w(7, 5046)
	w(8, 0x33333333)
	w(9, 0x44444444)
	w(10, uint32(len(stream)))
	w(11, uint32(len(trail)))
	w(12, crc32.ChecksumIEEE(stream))
	w(14, diff)
	copy(b[dwiMapOff:], m)
	b = append(b, stream...)
	for _, t := range trail {
		b = binary.LittleEndian.AppendUint32(b, t.Tick)
		b = binary.LittleEndian.AppendUint32(b, t.Seed0)
		b = binary.LittleEndian.AppendUint32(b, t.PosHash)
		b = binary.LittleEndian.AppendUint32(b, 0)
	}
	return b
}

// the format constants match src/dw/dw.h (one source of truth: the C header)
func TestBundleLayoutMatchesHeader(t *testing.T) {
	src, err := os.ReadFile(filepath.Join("..", "..", "src", "dw", "dw.h"))
	if err != nil {
		t.Skip("no dw.h next to the tool: " + err.Error())
	}
	def := func(name string) uint32 {
		m := regexp.MustCompile(`#define\s+` + name + `\s+(0x[0-9A-Fa-f]+)u?`).FindSubmatch(src)
		if m == nil {
			t.Fatalf("dw.h has no %s", name)
		}
		v, _ := strconv.ParseUint(string(m[1]), 0, 32)
		return uint32(v)
	}
	if def("DWI_B_MAGIC") != dwiMagic || def("DWI_B_HDR") != dwiHdr || def("DWI_B_MAP") != dwiMapOff {
		t.Error("bundle header constants differ from dw.h")
	}
	if !strings.Contains(string(src), "'D' 'W' 'I' 'B'") {
		t.Error("dw.h no longer says the magic is DWIB")
	}
}

// hand-computed records: 3 ticks; 15 = none; 14 + count; pad mask with buttons; dt
func TestDecodeStream(t *testing.T) {
	s := []byte{
		0x33, 0x01, 0x00, 0xAA, 0xBB, 0x10, 0x27, 0x00, 0x00, // 3 ticks, pad (mask bit0: buttons AA BB), dt 10000
		0x0F,       // no tick pass, all carried
		0x1E, 0x20, // 14 -> count byte 32, then pad mask follows? bit4 set below
	}
	// record 3 must be well-formed: 0x1E = ticks follow, pad changed
	s = s[:len(s)-2]
	s = append(s, 0x1E, 0x20, 0x04, 0x00, 0x7F) // count 32, mask bit2 (analog 1 -> byte 3) = 0x7F
	fr, err := DecodeStream(s)
	if err != nil {
		t.Fatal(err)
	}
	if len(fr) != 3 {
		t.Fatalf("%d frames", len(fr))
	}
	if fr[0].Ticks != 3 || fr[0].Pad[0] != 0xAA || fr[0].Pad[1] != 0xBB || fr[0].DT != 10000 || !fr[0].PadSet || !fr[0].DTSet {
		t.Errorf("frame 0: %+v", fr[0])
	}
	if fr[1].Ticks != -1 || fr[1].Pad[0] != 0xAA || fr[1].DT != 10000 || fr[1].PadSet {
		t.Errorf("frame 1 must carry the state: %+v", fr[1])
	}
	if fr[2].Ticks != 32 || fr[2].Pad[3] != 0x7F || fr[2].Pad[0] != 0xAA {
		t.Errorf("frame 2: %+v", fr[2])
	}
	if TotalTicks(fr) != 35 {
		t.Errorf("ticks %d", TotalTicks(fr))
	}
	// a record cut off in a field is an error, the frames before it stay
	fr, err = DecodeStream([]byte{0x02, 0x12, 0x01})
	if err == nil || len(fr) != 1 {
		t.Errorf("cut stream: %d frames, err %v", len(fr), err)
	}
}

func TestParseInput(t *testing.T) {
	tr := []TrailEntry{{4620, 1, 2}, {4650, 3, 4}}
	good := mkInput([]byte{0x01, 0x02, 0x0F}, tr, 2, "a30")
	ib, err := ParseInput(good)
	if err != nil {
		t.Fatal(err)
	}
	if ib.Map != "a30" || ib.SnapSeq != 30 || ib.EndTick != 5046 || ib.Diff != 2 || len(ib.Stream) != 3 || len(ib.Trail) != 2 || ib.Trail[1].PosHash != 4 {
		t.Errorf("parsed %+v", ib)
	}
	cases := map[string]func([]byte) []byte{
		"magic":   func(b []byte) []byte { b[0] ^= 1; return b },
		"version": func(b []byte) []byte { b[4] = 2; return b },
		"size":    func(b []byte) []byte { return b[:len(b)-1] },
		"crc":     func(b []byte) []byte { b[dwiHdr] ^= 0xFF; return b },
		"short":   func(b []byte) []byte { return b[:20] },
	}
	for n, f := range cases {
		if _, err := ParseInput(f(append([]byte(nil), good...))); err == nil {
			t.Errorf("%s corruption was accepted", n)
		}
	}
}

// The hash vectors below come from the C: sn_hash of src/dw/dw_snap.c compiled and evaluated by
// clang (a constexpr copy of its body) over word i = i*0x01000193 ^ 0xA5A5A5A5, i < 0x345000/4,
// seeded 0x13579BDF (the payload, header word 5) and over the header words 0..6 below seeded
// 0x5A17C0DE (header word 7). Not computed by the Go under test.
func TestSnHashMatchesC(t *testing.T) {
	pay := make([]byte, snSize)
	for i := 0; i < snSize/4; i++ {
		binary.LittleEndian.PutUint32(pay[i*4:], uint32(i)*0x01000193^0xA5A5A5A5)
	}
	if got := snPayloadHash(pay); got != 803149530 {
		t.Errorf("payload hash %d, the C gives 803149530", got)
	}
	hd := []uint32{0x4E533748, 1, 0xC0DE5A17, 7, 0x345000, 0x12345678, 0x9999}
	if got := snHash(0x5A17C0DE, hd); got != 2292885839 {
		t.Errorf("header hash %d, the C gives 2292885839", got)
	}
	// a whole snap.bin as the console writes it: the header carries the C's payload hash
	b := make([]byte, snHdr+snSize)
	copy(b[snHdr:], pay)
	w := [8]uint32{snMagic, 1, snDone, 7, snSize, 803149530, 0x9999, 0}
	w[7] = snHash(0x5A17C0DE, w[:7])
	for i, v := range w {
		binary.LittleEndian.PutUint32(b[i*4:], v)
	}
	if _, err := SnapPayload(b); err != nil {
		t.Errorf("a snapshot with the C's hashes is refused: %v", err)
	}
}

func TestSnapPayload(t *testing.T) {
	b := make([]byte, snHdr+snSize)
	for i := snHdr; i < len(b); i += 4096 {
		b[i] = byte(i >> 12)
	}
	var w [8]uint32
	w[0], w[1], w[2], w[3], w[4], w[5] = snMagic, 1, snDone, 7, snSize, snPayloadHash(b[snHdr:])
	w[7] = snHash(0x5A17C0DE, w[:7])
	for i, v := range w {
		binary.LittleEndian.PutUint32(b[i*4:], v)
	}
	p, err := SnapPayload(b)
	if err != nil || len(p) != snSize {
		t.Fatalf("good snapshot refused: %v", err)
	}
	bad := append([]byte(nil), b...)
	bad[snHdr+5000] ^= 1
	if _, err := SnapPayload(bad); err == nil {
		t.Error("payload corruption accepted")
	}
	bad = append([]byte(nil), b...)
	bad[8] = 0
	if _, err := SnapPayload(bad); err == nil {
		t.Error("an unfinished header was accepted")
	}
	if _, err := SnapPayload(b[:100]); err == nil {
		t.Error("a short file was accepted")
	}
}

// v2 (S17 C): payload first, the header page last; the second hash covers boot, map, build tag and crash link.
func TestSnapPayloadV2(t *testing.T) {
	b := make([]byte, snHdr+snSize)
	for i := 0; i < snSize; i += 4096 {
		b[i] = byte(i>>12) | 1 // a state word 0 that is not the magic
	}
	var w [28]uint32
	w[0], w[1], w[2], w[3], w[4], w[5] = snMagic, 2, snDone, 9, snSize, snPayloadHash(b[:snSize])
	w[7] = snHash(0x5A17C0DE, w[:7])
	w[8] = 5                                  // boot seq
	copy((*[32]byte)(unsafe.Pointer(&w[10]))[:], "levels\\b30\\b30") // map
	copy((*[16]byte)(unsafe.Pointer(&w[18]))[:], "g4e5apta")        // tag
	w[27] = snHash(0x7A9E5EED, w[8:27])
	for i, v := range w {
		binary.LittleEndian.PutUint32(b[snSize+i*4:], v)
	}
	p, err := SnapPayload(b)
	if err != nil || len(p) != snSize || p[0] != b[0] {
		t.Fatalf("good v2 snapshot refused: %v", err)
	}
	bad := append([]byte(nil), b...)
	bad[snSize+10*4] ^= 1 // the map name: the v2 hash breaks
	if _, err := SnapPayload(bad); err == nil {
		t.Error("a v2 header with a changed map name was accepted")
	}
	bad = append([]byte(nil), b...)
	bad[7000] ^= 1
	if _, err := SnapPayload(bad); err == nil {
		t.Error("v2 payload corruption accepted")
	}
	// the crash link set by the bundle writer: id, fires, the second hash redone
	copy((*[16]byte)(unsafe.Pointer(&w[22]))[:], "C0007-1a2b")
	w[26] = 7
	w[27] = snHash(0x7A9E5EED, w[8:27])
	for i, v := range w {
		binary.LittleEndian.PutUint32(b[snSize+i*4:], v)
	}
	if _, err := SnapPayload(b); err != nil {
		t.Errorf("a v2 snapshot with a crash link is refused: %v", err)
	}
}

func TestReplayResultExact(t *testing.T) {
	r := parseReplay([]uint32{5, 10, 400, 0, 0, 0, 0, 0, 15, 0, 4612, 0, 5046, 5046, 1, 1})
	r.FirstMismatch = dwiNone
	if !r.Exact() {
		t.Error("an exact replay is not reported exact")
	}
	r.Mismatches = 1
	if r.Exact() {
		t.Error("a drifting replay is reported exact")
	}
}

// the command refuses a damaged bundle before it touches the console
func TestBundleReplayRefusesBadBundle(t *testing.T) {
	e := newCmdEnv(t)
	dir := t.TempDir()
	in := mkInput([]byte{0x01}, nil, 2, "a30")
	in[dwiHdr] ^= 0xFF // crc broken
	os.WriteFile(filepath.Join(dir, "input.bin"), in, 0o644)
	os.WriteFile(filepath.Join(dir, "snap.bin"), make([]byte, snHdr+snSize), 0o644)
	code, _, errs := e.run("bundle", "replay", dir)
	if code != 2 || !strings.Contains(errs, "crc") {
		t.Errorf("code %d, stderr %q", code, errs)
	}
	code, _, _ = e.run("bundle", "replay", filepath.Join(dir, "nothere"))
	if code != 2 {
		t.Errorf("missing bundle: code %d", code)
	}
}
