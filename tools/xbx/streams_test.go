package main

import (
	"bytes"
	"encoding/binary"
	"fmt"
	"hash/crc32"
	"math"
	"net"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"
)

// A console that speaks the stream registry's wire format (src/dev/xl/xs.c): hello, poke (for
// telem_on), sinfo and spull over a ring of batches. The ring rules are the console's: whole
// batches, matching records only, never more than one datagram, a cursor older than the ring is
// lifted to the oldest batch and the gap reported as lost, a cursor ahead is pulled down to the
// head. The client and the commands under test are the real ones.

type fsField struct {
	name      string
	off       int
	typ, size int
}

type fsStream struct {
	name    string
	kind    int
	filt    int
	recsz   int
	fields  []fsField
	snapBuf func() []byte
}

type fakeStreams struct {
	conn    *net.UDPConn
	mu      sync.Mutex
	sess    map[uint32]bool
	streams []fsStream
	batches map[uint32][][]byte // bseq -> its records
	head    uint32
	ringCap uint32
	on      bool
	pokes   int
	pulls   int
	pres    uint32
}

const (
	fsTelemOn = 0x10000
)

func newFakeStreams(t *testing.T) *fakeStreams {
	c, err := net.ListenUDP("udp4", &net.UDPAddr{IP: loop})
	if err != nil {
		t.Fatal(err)
	}
	f := &fakeStreams{conn: c, sess: map[uint32]bool{}, batches: map[uint32][][]byte{}, ringCap: 256}
	frame := []fsField{{"type", 0, xtU8, 1}, {"flags", 1, xtU8, 1}, {"seq", 4, xtU32, 4}, {"frame_us", 8, xtU32, 4}, {"cpu_us", 12, xtU32, 4},
		{"gpu_us", 20, xtU32, 4}, {"delta", 24, xtS32, 4}, {"lv", 38, xtU8, 8}, {"cam", 52, xtF32, 12}}
	cpu := []fsField{{"type", 0, xtU8, 1}, {"seq", 4, xtU32, 4}, {"map", 44, xtStr, 4}}
	var big []fsField
	for i := 0; i < 120; i++ {
		big = append(big, fsField{fmt.Sprintf("quantity_%03d", i), i * 4, xtU32, 4})
	}
	ctrNames := []string{"presents", "telem.on", "telem.on_last", "ring.n", "xl.rx"}
	var ctr []fsField
	for i, n := range ctrNames {
		ctr = append(ctr, fsField{n, i * 4, xtU32, 4})
	}
	f.streams = []fsStream{
		{name: "ctr", kind: xkCtr, recsz: 4 * len(ctrNames), fields: ctr, snapBuf: func() []byte {
			b := make([]byte, 20)
			binary.LittleEndian.PutUint32(b, f.pres)
			if f.on {
				binary.LittleEndian.PutUint32(b[4:], 1)
				binary.LittleEndian.PutUint32(b[8:], 1)
			}
			binary.LittleEndian.PutUint32(b[12:], uint32(len(f.batches)))
			binary.LittleEndian.PutUint32(b[16:], uint32(f.pulls))
			return b
		}},
		{name: "pf", kind: xkSnap, recsz: 480, fields: big, snapBuf: func() []byte {
			b := make([]byte, 480)
			for i := 0; i < 120; i++ {
				binary.LittleEndian.PutUint32(b[i*4:], uint32(i*10))
			}
			return b
		}},
		{name: "frame", kind: xkRing, filt: 1, recsz: 64, fields: frame},
		{name: "cpu", kind: xkRing, filt: 5, recsz: 64, fields: cpu},
	}
	go f.serve()
	t.Cleanup(func() { c.Close() })
	return f
}

func (f *fakeStreams) addr() *net.UDPAddr { return f.conn.LocalAddr().(*net.UDPAddr) }

// addBatch appends batch f.head: 8 frame records and 8 cpu records, seq continuing.
func (f *fakeStreams) addBatch() {
	b := f.head
	var recs [][]byte
	for i := 0; i < 8; i++ {
		seq := b*8 + uint32(i) + 1
		r := make([]byte, 64)
		r[0] = 1
		r[1] = byte(i)
		binary.LittleEndian.PutUint32(r[4:], seq)
		binary.LittleEndian.PutUint32(r[8:], 16000+seq%7*100)
		binary.LittleEndian.PutUint32(r[12:], 9000+seq%5*10)
		binary.LittleEndian.PutUint32(r[20:], 12000)
		binary.LittleEndian.PutUint32(r[24:], uint32(0xFFFFFFFF-seq%3)) // s32 -1, -2, -3
		for k := 0; k < 8; k++ {
			r[38+k] = byte(k)
		}
		for k, v := range []float32{1.5, -2.25, float32(seq)} {
			binary.LittleEndian.PutUint32(r[52+4*k:], math.Float32bits(v))
		}
		recs = append(recs, r)
	}
	for i := 0; i < 8; i++ {
		r := make([]byte, 64)
		r[0] = 5
		binary.LittleEndian.PutUint32(r[4:], b*8+uint32(i)+1)
		copy(r[44:], "b30")
		recs = append(recs, r)
	}
	f.batches[b] = recs
	f.head++
	if f.head > f.ringCap {
		delete(f.batches, f.head-f.ringCap-1)
	}
	f.pres += 8
}

func (f *fakeStreams) serve() {
	buf := make([]byte, 2048)
	for {
		n, from, err := f.conn.ReadFromUDP(buf)
		if err != nil {
			return
		}
		d := append([]byte(nil), buf[:n]...)
		if n < xlHdr || string(d[:4]) != "XLNK" {
			continue
		}
		op, session, seq := d[5], le32(d, 8), le32(d, 12)
		f.mu.Lock()
		r := f.handle(op, session, seq, d[xlHdr:])
		f.mu.Unlock()
		if r != nil {
			h := buildPkt(op, session, seq, r)
			binary.LittleEndian.PutUint16(h[6:], 1)
			f.conn.WriteToUDP(h, from)
		}
	}
}

var fsOps = []string{"hello", "status", "peek", "poke", "cpoke", "reboot", "job", "poll", "jobend", "getreq", "getdata", "putdata", "putsync", "queue", "qstat", "gblk", "gdata", "launch", "sinfo", "spull"}

func (f *fakeStreams) handle(op byte, session, seq uint32, q []byte) []byte {
	if op == opHello {
		f.sess[session] = true
	} else if !f.sess[session] {
		return put32(nil, xlENoSess)
	}
	r := put32(nil, 0)
	switch op {
	case opHello:
		r = put32(r, 0xB007)
		r = put16(r, 1)
		r = put16(r, 1400)
		r = put32(r, 1400)
		r = append(r, q[:4]...)
		r = put32(r, 15)
		tag := make([]byte, 24)
		copy(tag, "tfake")
		r = append(r, tag...)
		r = put16(r, uint16(len(fsOps)))
		for i, n := range fsOps {
			r = append(append(r, byte(i+1)), append([]byte(n), 0)...)
		}
		r = put16(r, 0)
		r = put16(r, 1280)
		r = put16(r, 768)
	case 4: // poke
		cnt := int(le16(q, 0))
		r = put16(r, uint16(cnt))
		r = put16(r, 0)
		o := 4
		for i := 0; i < cnt; i++ {
			a, l := le32(q, o), int(le16(q, o+4))
			if a == fsTelemOn {
				f.on = q[o+8] != 0
				f.pokes++
			}
			r = put16(r, 0)
			o += 8 + l
		}
	case 19:
		return f.sinfo(q)
	case 20:
		return f.spull(q)
	default:
		return put32(nil, xlEOp)
	}
	return r
}

func (f *fakeStreams) sinfo(q []byte) []byte {
	idx, first := int(le16(q, 0)), int(le16(q, 2))
	if idx >= len(f.streams) {
		return put32(put32(nil, xsEIdx), uint32(len(f.streams)))
	}
	s := f.streams[idx]
	r := put32(nil, 0)
	r = put16(r, uint16(idx))
	r = put16(r, uint16(len(f.streams)))
	r = put16(r, uint16(s.recsz))
	r = append(r, byte(s.kind), byte(s.filt))
	nm := make([]byte, 16)
	copy(nm, s.name)
	r = append(r, nm...)
	r = put16(r, uint16(len(s.fields)))
	r = put16(r, uint16(first))
	cntAt := len(r)
	r = put16(r, 0)
	r = put16(r, 0)
	cnt := 0
	for k := first; k < len(s.fields); k++ {
		fl := s.fields[k]
		if len(r)+5+len(fl.name) > 1396 {
			break
		}
		r = put16(r, uint16(fl.off))
		r = append(r, byte(fl.typ), byte(fl.size), byte(len(fl.name)))
		r = append(r, fl.name...)
		cnt++
	}
	binary.LittleEndian.PutUint16(r[cntAt:], uint16(cnt))
	return r
}

func (f *fakeStreams) spull(q []byte) []byte {
	idx, maxb, cursor := int(le16(q, 0)), int(le16(q, 2)), le32(q, 4)
	if idx >= len(f.streams) {
		return put32(put32(nil, xsEIdx), uint32(len(f.streams)))
	}
	s := f.streams[idx]
	f.pulls++
	var recs []byte
	var count int
	first, next, head, lost := f.pres, f.pres+1, f.pres, uint32(0)
	switch s.kind {
	case xkRing:
		if f.on {
			defer f.addBatch() // time passes: a batch lands after this answer
		}
		head = f.head
		oldest := uint32(0)
		if f.head > f.ringCap {
			oldest = f.head - f.ringCap + 1 // the oldest slot of a full ring is left out
		}
		if f.head == 0 {
			first, next = 0, 0
			break
		}
		if int32(cursor-head) > 0 {
			cursor = head
		} else if int32(cursor-oldest) < 0 {
			lost, cursor = oldest-cursor, oldest
		}
		first = cursor
		if maxb == 0 {
			maxb = 2
		}
		b := cursor
		for ; b != head && int(b-cursor) < maxb; b++ {
			var m [][]byte
			for _, r := range f.batches[b] {
				if int(r[0]) == s.filt {
					m = append(m, r)
				}
			}
			if (count+len(m))*s.recsz > 1400-spullHead {
				break
			}
			for _, r := range m {
				recs = append(recs, r...)
			}
			count += len(m)
		}
		next = b
	default:
		recs = s.snapBuf()
		count = 1
	}
	r := put32(nil, 0)
	r = put16(r, uint16(idx))
	r = put16(r, uint16(count))
	r = put32(r, first)
	r = put32(r, next)
	r = put32(r, head)
	r = put32(r, lost)
	r = put16(r, uint16(s.recsz))
	r = append(r, byte(s.kind), 0)
	r = put32(r, f.pres)
	return append(r, recs...)
}

func streamsXL(t *testing.T, f *fakeStreams) *XL {
	conn, err := net.ListenPacket("udp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	x := newXL(conn, loop.To4(), f.addr(), f.addr(), testRTO(t))
	t.Cleanup(x.Close)
	if _, _, err := x.Hello(dl(2 * time.Second)); err != nil {
		t.Fatal(err)
	}
	return x
}

func TestStreamSchemasComeFromTheConsole(t *testing.T) {
	f := newFakeStreams(t)
	x := streamsXL(t, f)
	infos, err := x.Streams(dl(3 * time.Second))
	if err != nil {
		t.Fatal(err)
	}
	if len(infos) != 4 || infos[0].Name != "ctr" || infos[2].Name != "frame" || infos[2].Kind != xkRing || infos[2].Filt != 1 {
		t.Fatalf("streams: %+v", infos)
	}
	pf := infos[1]
	if len(pf.Fields) != 120 || pf.Fields[119].Name != "quantity_119" || pf.Fields[119].Off != 476 {
		t.Fatalf("a schema longer than one datagram must arrive whole: %d fields", len(pf.Fields))
	}
	fr := infos[2]
	if cam, _ := fr.Field("cam"); cam.Count() != 3 || cam.TypeName() != "f32[3]" {
		t.Fatalf("cam: %+v", cam)
	}
	// a field the PC has never heard of is decoded like any other
	f.mu.Lock()
	f.streams[2].fields = append(f.streams[2].fields, fsField{"brand_new_counter", 28, xtU32, 4})
	f.mu.Unlock()
	infos, _ = x.Streams(dl(3 * time.Second))
	if _, ok := infos[2].Field("brand_new_counter"); !ok {
		t.Fatal("a field added on the console must show up with no change on the PC")
	}
	if _, n, err := x.StreamInfoAt(9, dl(time.Second)); err != nil || n != 4 {
		t.Fatalf("an index past the end: n=%d %v", n, err)
	}
}

func TestPullRingDecodes(t *testing.T) {
	f := newFakeStreams(t)
	for i := 0; i < 10; i++ {
		f.addBatch()
	}
	x := streamsXL(t, f)
	infos, _ := x.Streams(dl(3 * time.Second))
	fr := infos[2]
	rp, err := x.PullRing(fr, 0, 2, dl(3*time.Second))
	if err != nil {
		t.Fatal(err)
	}
	if len(rp.Recs) != 80 || rp.Next != 10 || rp.Head != 10 || rp.Lost != 0 {
		t.Fatalf("pull: %d recs next %d head %d lost %d", len(rp.Recs), rp.Next, rp.Head, rp.Lost)
	}
	// no datagram holds more than 21 records; with 8 per batch two batches are 16
	if want := 5; rp.Requests < want {
		t.Fatalf("%d requests for 80 records of 64 bytes", rp.Requests)
	}
	for i, r := range rp.Recs {
		seq, _ := fr.Num("seq", r)
		if seq != float64(i+1) {
			t.Fatalf("record %d has seq %v: lost or reordered", i, seq)
		}
	}
	r0 := rp.Recs[0]
	if v, _ := fr.Num("frame_us", r0); v != 16100 {
		t.Fatalf("frame_us %v", v)
	}
	if v, _ := fr.Num("delta", r0); v != -2 {
		t.Fatalf("an s32 field must be signed: %v", v)
	}
	f0, _ := fr.Field("lv")
	if got := FormatValue(fr.Decode(f0, r0)); got != "0,1,2,3,4,5,6,7" {
		t.Fatalf("u8 array: %q", got)
	}
	f1, _ := fr.Field("cam")
	if got := FormatValue(fr.Decode(f1, r0)); got != "1.5,-2.25,1" {
		t.Fatalf("f32 array: %q", got)
	}
	cpuI := infos[3]
	crp, err := x.PullRing(cpuI, 0, 2, dl(3*time.Second))
	if err != nil || len(crp.Recs) != 80 {
		t.Fatalf("cpu stream: %d %v", len(crp.Recs), err)
	}
	if mf, _ := cpuI.Field("map"); FormatValue(cpuI.Decode(mf, crp.Recs[0])) != "b30" {
		t.Fatal("a text field must decode to its string")
	}
	// caught up: a pull from the head returns nothing and the head
	rp2, err := x.PullRing(fr, rp.Next, 2, dl(3*time.Second))
	if err != nil || len(rp2.Recs) != 0 || rp2.Next != 10 {
		t.Fatalf("caught up: %+v %v", rp2, err)
	}
	// a cursor from an older capture (ahead of the ring) is pulled down to the head
	rp3, err := x.PullRing(fr, 5000, 2, dl(3*time.Second))
	if err != nil || len(rp3.Recs) != 0 || rp3.Next != 10 {
		t.Fatalf("a cursor ahead of the ring: %+v %v", rp3, err)
	}
}

func TestPullRingReportsWrap(t *testing.T) {
	f := newFakeStreams(t)
	f.ringCap = 8
	for i := 0; i < 30; i++ {
		f.addBatch()
	}
	x := streamsXL(t, f)
	infos, _ := x.Streams(dl(3 * time.Second))
	rp, err := x.PullRing(infos[2], 2, 2, dl(3*time.Second))
	if err != nil {
		t.Fatal(err)
	}
	// head 30, 8 slots, the oldest is left out: batches 23..29 are readable
	if rp.Lost != 21 || len(rp.Recs) != 7*8 || rp.Next != 30 {
		t.Fatalf("wrap: lost %d recs %d next %d", rp.Lost, len(rp.Recs), rp.Next)
	}
}

func TestSnapshotAndCounters(t *testing.T) {
	f := newFakeStreams(t)
	x := streamsXL(t, f)
	infos, _ := x.Streams(dl(3 * time.Second))
	r, err := x.Pull(infos[1], 0, 0, dl(2*time.Second))
	if err != nil || r.Count != 1 || len(r.Recs) != 480 {
		t.Fatalf("snapshot: %+v %v", r, err)
	}
	if v, _ := infos[1].Num("quantity_007", r.Recs); v != 70 {
		t.Fatalf("quantity_007 = %v", v)
	}
	// the build changed under the PC: the record size no longer matches the schema it holds
	f.mu.Lock()
	f.streams[1].recsz = 484
	f.streams[1].snapBuf = func() []byte { return make([]byte, 484) }
	f.mu.Unlock()
	if _, err := x.Pull(infos[1], 0, 0, dl(2*time.Second)); err == nil || !strings.Contains(err.Error(), "schema said") {
		t.Fatalf("a record size that changed must be refused: %v", err)
	}
}

// ---- the commands

func newStreamsEnv(t *testing.T) (*cmdEnv, *fakeStreams) {
	e := &cmdEnv{t: t, agent: t.TempDir(), builds: t.TempDir()}
	t.Setenv("XBX_AGENT", e.agent)
	t.Setenv("XBX_BUILDS", e.builds)
	t.Setenv("XBX_TICKET", "")
	e.seat(true)
	f := newFakeStreams(t)
	linkOverride = func(port int) (net.PacketConn, linkPlan, *net.UDPAddr, *net.UDPAddr, error) {
		conn, err := net.ListenPacket("udp4", "127.0.0.1:0")
		return conn, linkPlan{CIP: loop.To4(), Conf: Config{ConsoleIP: "127.0.0.1"}}, f.addr(), f.addr(), err
	}
	t.Cleanup(func() { linkOverride = nil })
	return e, f
}

func TestCmdTelemLs(t *testing.T) {
	e, f := newStreamsEnv(t)
	f.addBatch()
	code, out, errs := e.run("telem", "ls")
	if code != 0 || !strings.Contains(out, "frame") || !strings.Contains(out, "ring") || !strings.Contains(out, "batches 0..0") || !strings.Contains(out, "counters") {
		t.Fatalf("ls: %d %q %q", code, out, errs)
	}
	code, out, _ = e.run("telem", "ls", "frame")
	if code != 0 || !strings.Contains(out, "frame_us") || !strings.Contains(out, "f32[3]") || !strings.Contains(out, "+8") {
		t.Fatalf("ls frame: %d %q", code, out)
	}
	if code, _, errs := e.run("telem", "ls", "nope"); code != 2 || !strings.Contains(errs, "no stream") {
		t.Fatalf("an unknown stream is refused: %d %q", code, errs)
	}
}

func TestCmdTelemPullCapture(t *testing.T) {
	e, f := newStreamsEnv(t)
	e.nm("tfake", map[string]uint32{"telem_on": fsTelemOn})
	dir := filepath.Join(t.TempDir(), "cap")
	code, out, errs := e.run("telem", "pull", "--capture", "1s", "--out", dir)
	if code != 0 {
		t.Fatalf("pull: %d %q %q", code, out, errs)
	}
	if f.on || f.pokes != 2 {
		t.Fatalf("the capture must be switched on and off again: on=%v pokes=%d", f.on, f.pokes)
	}
	for _, w := range []string{"frame_us", "fps", "frames       seq 1..", "0 gaps", "counters that moved"} {
		if !strings.Contains(out, w) {
			t.Fatalf("summary lacks %q:\n%s", w, out)
		}
	}
	b, err := os.ReadFile(filepath.Join(dir, "frame.tsv"))
	if err != nil {
		t.Fatal(err)
	}
	lines := strings.Split(strings.TrimSpace(string(b)), "\n")
	if len(lines) < 9 || !strings.HasPrefix(lines[0], "type\tflags\tseq\tframe_us") {
		t.Fatalf("frame.tsv: %d lines, header %q", len(lines), lines[0])
	}
	for i, ln := range lines[1:] {
		c := strings.Split(ln, "\t")
		if got, _ := strconv.Atoi(c[2]); got != i+1 {
			t.Fatalf("row %d has seq %d: the capture lost or doubled a frame", i, got)
		}
	}
	if _, err := os.Stat(filepath.Join(dir, "pf.tsv")); err != nil {
		t.Fatal("the default streams include pf")
	}
}

func TestCmdTelemTail(t *testing.T) {
	e, f := newStreamsEnv(t)
	e.nm("tfake", map[string]uint32{"telem_on": fsTelemOn})
	code, out, errs := e.run("telem", "tail", "--capture", "--seconds", "1", "--fields", "seq,frame_us,cam")
	if code != 0 {
		t.Fatalf("tail: %d %q %q", code, out, errs)
	}
	ls := strings.Split(strings.TrimSpace(out), "\n")
	if ls[0] != "seq\tframe_us\tcam" || len(ls) < 5 {
		t.Fatalf("tail output: %q", out)
	}
	if f.on {
		t.Fatal("the capture must be off after the tail")
	}
	if code, _, errs := e.run("telem", "tail", "--fields", "nope", "frame"); code != 2 || !strings.Contains(errs, "no field") {
		t.Fatalf("an unknown field is refused: %d %q", code, errs)
	}
}

// ---- crash

func crashSlotFile(slots map[int][]byte, seqs map[int]uint32, badCRC int) []byte {
	data := make([]byte, 4*crashSlot)
	for i := range data {
		data[i] = ' '
	}
	for s, body := range slots {
		crc := crc32.ChecksumIEEE(body)
		if s == badCRC {
			crc ^= 1
		}
		mark := fmt.Sprintf("H720 CRASH OK len=%08X crc=%08X seq=%08X \r\n", len(body), crc, seqs[s])
		copy(data[s*crashSlot:], mark)
		copy(data[s*crashSlot+64:], body)
	}
	return data
}

func TestCrashDecode(t *testing.T) {
	e, _ := newStreamsEnv(t)
	nm := "003c9e80 t site_a\n003c9f00 T site_b\n003d0000 d kernel_data\n"
	if err := os.WriteFile(filepath.Join(e.builds, "tcrash.nm"), []byte(nm), 0o644); err != nil {
		t.Fatal(err)
	}
	// 1. a report with the site on its header line
	r1 := []byte("KeBugCheckEx build tcrash code=B0400076 ret=003C9E94 eflags=00000246 irql=00000000\npresents=0000012C ticks=00000100\nstack from 0012FF00 (dwords; the chain):\n 00000001 003C9F10 003D0010 80012345 003C9F20\n")
	// 2. a report with no named site: the stack decides
	r2 := []byte("BUG040 HRTF TRAP build tcrash routine=00000001 irql=00000000\nstack from 0012FF00 (dwords):\n 00000007 003C9F44 003C9E8C 00000000\n")
	// 3. a hang record: eip names the site
	r3 := []byte("HANG REC v1 build=tcrash boot=00000007\neip=003C9E84 cs=00000008 eflags=00000046 esp=0012FF00\nstack n=00000002\n003C9F00 003C9E80\nbc frame code v1 v2\n00000001 00000002 00000003 00000004\n")
	data := crashSlotFile(map[int][]byte{0: r1, 1: r2, 2: r3, 3: []byte("tampered report build tcrash ret=003C9E80\n")}, map[int]uint32{0: 4, 1: 5, 2: 6, 3: 7}, 3)
	p := filepath.Join(t.TempDir(), "crash.log")
	if err := os.WriteFile(p, data, 0o644); err != nil {
		t.Fatal(err)
	}
	code, out, errs := e.run("crash", "decode", p)
	if code != 0 {
		t.Fatalf("decode: %d %q %q", code, out, errs)
	}
	if strings.Count(out, "SITE:") != 3 {
		t.Fatalf("a slot with a bad crc must be skipped, the other three decoded:\n%s", out)
	}
	for _, w := range []string{"SITE: site_a+0x14", "SITE: site_b+0x44", "SITE: site_a+0x4", "ret in the report header", "first code address on the stack (word 1)", "[  1] 003c9f10  site_b+0x10", "build: tcrash (symbols: tcrash.nm"} {
		if !strings.Contains(out, w) {
			t.Fatalf("decode lacks %q:\n%s", w, out)
		}
	}
	// newest first: seq 6 (the hang record) is printed before seq 4
	if strings.Index(out, "seq 6") > strings.Index(out, "seq 4") {
		t.Fatalf("reports must come newest first:\n%s", out)
	}
	if strings.Contains(out, "tampered") {
		t.Fatal("the bad-crc slot was decoded")
	}
	// a plain D:\crashes report (no slot header)
	p2 := filepath.Join(t.TempDir(), "crash0001.txt")
	os.WriteFile(p2, r1, 0o644)
	if code, out, _ := e.run("crash", "decode", p2); code != 0 || !strings.Contains(out, "SITE: site_a+0x14") {
		t.Fatalf("plain report: %d %q", code, out)
	}
	// a build whose symbols are not here: raw addresses, said plainly
	p3 := filepath.Join(t.TempDir(), "crash0002.txt")
	os.WriteFile(p3, bytes.ReplaceAll(r1, []byte("tcrash"), []byte("tmissing")), 0o644)
	if code, out, _ := e.run("crash", "decode", p3); code != 0 || !strings.Contains(out, "no builds/tmissing.nm") || !strings.Contains(out, "SITE: unknown") {
		t.Fatalf("missing symbols: %d %q", code, out)
	}
	if code, _, errs := e.run("crash", "decode", filepath.Join(t.TempDir(), "nope")); code != 2 {
		t.Fatalf("a missing file is refused: %d %q", code, errs)
	}
}

func TestCrashSlotsNeedCRC(t *testing.T) {
	good := []byte("body build t1\n")
	if got := readCrashReports(crashSlotFile(map[int][]byte{1: good}, map[int]uint32{1: 9}, -1)); len(got) != 1 || got[0].Slot != 1 || got[0].Seq != 9 || !bytes.Equal(got[0].Body, good) {
		t.Fatalf("one good slot: %+v", got)
	}
	if got := readCrashReports(crashSlotFile(map[int][]byte{1: good}, map[int]uint32{1: 9}, 1)); len(got) != 0 {
		t.Fatalf("a slot whose crc fails must not be returned: %+v", got)
	}
	// the seq counter may wrap: newest first across 0xFFFFFFFF -> 0
	two := crashSlotFile(map[int][]byte{0: good, 2: good}, map[int]uint32{0: 1, 2: 0xFFFFFFFF}, -1)
	if got := readCrashReports(two); len(got) != 2 || got[0].Slot != 0 {
		t.Fatalf("wrap order: %+v", got)
	}
}
