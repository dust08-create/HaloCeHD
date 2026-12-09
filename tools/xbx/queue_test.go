package main

import (
	"encoding/binary"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

// A fake of the console's frame queue (xq.c): the queue, qstat and gblk/gdata ops over the same fake
// console as the other command tests. Time is a virtual Present counter running at 1000 per second;
// the entries are applied in order when their frame is due. The client under test is the real one.

const (
	fqQueue = 15
	fqQstat = 16
	fqGblk  = 17
	fqGdata = 18
)

type fqEnt struct {
	QE   qEntry
	Due  uint32
	Done bool
}

type fqPad struct {
	Port  int
	D     []byte
	Hold  uint32
	Frame uint32
	Fl    uint8
}

type fakeQ struct {
	mu      sync.Mutex
	f       *fakeXL
	t0      time.Time
	ents    []*fqEnt
	res     []QRes
	serial  uint32
	gid     uint32
	gw, gh  uint32
	gbytes  uint32
	gframe  uint32
	grab    []byte
	Pads    []fqPad
	Shots   []uint16
	Scenes  []qEntry // scene entries (load / save) as they were applied
	Maps    []qEntry
	full    bool
	onPad   func(fq *fakeQ, p fqPad)
	onScene func(fq *fakeQ, e qEntry)
}

func newFakeQ(f *fakeXL) *fakeQ {
	fq := &fakeQ{f: f, t0: time.Now()}
	f.extra = fq.handle
	f.extraOps = []string{"queue", "qstat", "gblk", "gdata"}
	return fq
}

func (fq *fakeQ) now() uint32 { return uint32(time.Since(fq.t0) / time.Millisecond) }

func (fq *fakeQ) addRes(id, st, val, frame uint32) {
	fq.serial++
	fq.res = append(fq.res, QRes{fq.serial, id, st, val, frame})
}

// settle applies every entry whose frame is due, oldest first.
func (fq *fakeQ) settle() {
	now := fq.now()
	for _, e := range fq.ents {
		if e.Done || int32(now-e.Due) < 0 {
			continue
		}
		e.Done = true
		q := e.QE
		switch q.Kind {
		case qkPad:
			if q.Fl&qfRelease != 0 {
				fq.addRes(q.ID, 0, 0, e.Due)
				break
			}
			p := fqPad{Port: int(q.A), D: q.D, Hold: q.B & 0xFFFF, Frame: e.Due, Fl: q.Fl}
			fq.Pads = append(fq.Pads, p)
			if q.A > 3 {
				fq.addRes(q.ID, 0x67, 0, e.Due)
				break
			}
			if fq.onPad != nil {
				fq.onPad(fq, p)
			}
			fq.addRes(q.ID, 0, 0, e.Due)
		case qkShot:
			w, h := uint32(640), uint32(360)
			switch q.A {
			case shotTiny:
				w, h = 320, 180
			case shotFull:
				w, h = 1280, 720
			}
			fq.Shots = append(fq.Shots, q.A)
			buf := make([]byte, w*h*3)
			for y := uint32(0); y < h; y++ {
				for x := uint32(0); x < w; x++ {
					i := 3 * (y*w + x)
					buf[i], buf[i+1], buf[i+2] = byte(x), byte(y), 128
				}
			}
			fq.gid++
			fq.grab, fq.gw, fq.gh, fq.gbytes, fq.gframe = buf, w, h, w*h*3, e.Due
			fq.addRes(q.ID, 0, fq.gid, e.Due)
		case qkScene:
			fq.Scenes = append(fq.Scenes, q)
			if fq.onScene != nil {
				fq.onScene(fq, q)
			}
			fq.addRes(q.ID, 0, 7, e.Due)
		case qkMap:
			fq.Maps = append(fq.Maps, q)
			fq.f.mapName = strings.TrimRight(string(q.D[:]), "\x00")
			if i := strings.LastIndex(fq.f.mapName, `\`); i >= 0 {
				fq.f.mapName = fq.f.mapName[i+1:]
			}
			fq.addRes(q.ID, 0, 9, e.Due)
		default:
			fq.addRes(q.ID, 0, 0, e.Due)
		}
	}
}

func decodeQueue(q []byte) []qEntry {
	n := int(le16(q, 0))
	var out []qEntry
	o := 4
	for i := 0; i < n; i++ {
		e := qEntry{Frame: le32(q, o), ID: le32(q, o+4), Kind: q[o+8], Fl: q[o+9], A: le16(q, o+10), B: le32(q, o+12)}
		dl := int(le16(q, o+16))
		e.D = append([]byte(nil), q[o+18:o+18+dl]...)
		o += 18 + dl
		out = append(out, e)
	}
	return out
}

func (fq *fakeQ) handle(f *fakeXL, op byte, session, seq uint32, q []byte, reply func(byte, []byte) []byte) ([][]byte, bool) {
	fq.mu.Lock()
	defer fq.mu.Unlock()
	switch op {
	case fqQueue:
		if fq.full {
			return [][]byte{reply(op, put32(nil, qeFull))}, true
		}
		now := fq.now()
		es := decodeQueue(q)
		for _, e := range es {
			due := e.Frame
			if e.Fl&qfRel != 0 {
				due = now + e.Frame
			}
			fq.ents = append(fq.ents, &fqEnt{QE: e, Due: due})
		}
		r := put32(nil, 0)
		r = put32(r, uint32(len(es)))
		r = put32(r, now)
		r = put32(r, uint32(len(fq.ents)))
		return [][]byte{reply(op, r)}, true
	case fqQstat:
		fq.settle()
		cur := le32(q, 0)
		r := put32(nil, 0)
		depth := uint32(0)
		for _, e := range fq.ents {
			if !e.Done {
				depth++
			}
		}
		r = put32(r, fq.now())
		r = put32(r, depth)
		for _, v := range []uint32{0, 0, fq.serial, fq.gid, 1, fq.gw, fq.gh, 0, fq.gbytes, fq.gframe, 0, 100, 200, 300} {
			r = put32(r, v)
		}
		var rs []QRes
		for _, x := range fq.res {
			if x.Serial > cur {
				rs = append(rs, x)
			}
		}
		if len(rs) > 32 {
			rs = rs[len(rs)-32:]
		}
		r = put32(r, uint32(len(rs)))
		for _, x := range rs {
			r = put32(r, x.Serial)
			r = put32(r, x.ID)
			r = put32(r, x.St)
			r = put32(r, x.Val)
			r = put32(r, x.Frame)
		}
		return [][]byte{reply(op, r)}, true
	case fqGblk:
		id, first, cnt := le32(q, 0), int(le32(q, 4)), int(le16(q, 8))
		if id != fq.gid {
			return [][]byte{reply(op, put32(nil, qeNoGrab))}, true
		}
		var out [][]byte
		for b := first; b < first+cnt; b++ {
			lo, hi := b*fakeBS, (b+1)*fakeBS
			if lo >= len(fq.grab) {
				break
			}
			if hi > len(fq.grab) {
				hi = len(fq.grab)
			}
			p := put32(nil, id)
			p = put32(p, uint32(b))
			p = put32(p, 0)
			p = append(p, fq.grab[lo:hi]...)
			h := buildPkt(fqGdata, session, seq, p)
			binary.LittleEndian.PutUint16(h[6:], 1)
			out = append(out, h)
		}
		return out, true
	}
	return nil, false
}

// ---- data fixture: a copy of the shipped data with the screen cells in the fake's memory

const (
	fakeTopCell    = fakeBase + 0x200 // pointer to the top widget
	fakeActiveCell = fakeBase + 0x204
	fakeWidget     = fakeBase + 0x240 // the widget: +4 = pointer to its name
	fakeNameStr    = fakeBase + 0x280
)

// testData copies data/ to a temp folder, points the screen cells at fake memory, and uses the given
// menus and toggles when not empty. XBX_DATA is set.
func testData(t *testing.T, menus, toggles string) string {
	t.Helper()
	src, err := dataDir()
	if err != nil {
		t.Fatal(err)
	}
	dst := t.TempDir()
	ents, err := os.ReadDir(src)
	if err != nil {
		t.Fatal(err)
	}
	for _, e := range ents {
		b, err := os.ReadFile(filepath.Join(src, e.Name()))
		if err != nil {
			t.Fatal(err)
		}
		s := string(b)
		if e.Name() == "timings.tsv" {
			s = strings.Replace(s, "screen_top_addr\t0x2E4000", "screen_top_addr\t"+hex32(fakeTopCell), 1)
			s = strings.Replace(s, "screen_active_addr\t0x2E4068", "screen_active_addr\t"+hex32(fakeActiveCell), 1)
			s = strings.Replace(s, "difficulty_addr\t0x2076FC", "difficulty_addr\t"+hex32(fakeBase+0x2C0), 1)
			s = strings.Replace(s, "screen_wait_ms\t4000", "screen_wait_ms\t600", 1)
			s = strings.Replace(s, "menu_after_press_ms\t250", "menu_after_press_ms\t20", 1)
		}
		if e.Name() == "menus.tsv" && menus != "" {
			s = "route\tstep\texpect\tpress\tafter\tnote\n" + menus
		}
		if e.Name() == "toggles.tsv" && toggles != "" {
			s = "name\tsymbol\ttype\ton\toff\tstate\tstate_type\tmode\tboot\tnote\n" + toggles
		}
		if err := os.WriteFile(filepath.Join(dst, e.Name()), []byte(s), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	t.Setenv("XBX_DATA", dst)
	return dst
}

func hex32(v uint32) string { return "0x" + strings.ToUpper(strings.TrimLeft(sprintHex(v), "0")) }

func sprintHex(v uint32) string {
	const d = "0123456789abcdef"
	b := make([]byte, 8)
	for i := 7; i >= 0; i-- {
		b[i] = d[v&15]
		v >>= 4
	}
	return string(b)
}

// setScreen puts a widget name into the fake's memory (the top widget; "" = no widget).
func (e *cmdEnv) setScreen(name string) {
	e.f.mu.Lock()
	defer e.f.mu.Unlock()
	e.setScreenLocked(name)
}

// setScreenLocked is setScreen for a caller that holds the fake console's lock (a hook).
func (e *cmdEnv) setScreenLocked(name string) {
	put := func(a uint32, v uint32) { binary.LittleEndian.PutUint32(e.f.mem[a-fakeBase:], v) }
	if name == "" {
		put(fakeTopCell, 0)
		return
	}
	put(fakeTopCell, fakeWidget)
	e.f.mem[fakeActiveCell-fakeBase] = 1
	put(fakeWidget+4, fakeNameStr)
	n := make([]byte, 48)
	copy(n, name)
	copy(e.f.mem[fakeNameStr-fakeBase:], n)
}

// newQEnv is a command env with the queue fake and the data fixture.
func newQEnv(t *testing.T, menus, toggles string) (*cmdEnv, *fakeQ) {
	t.Helper()
	testData(t, menus, toggles)
	e := newCmdEnv(t)
	t.Setenv("XBX_SHOTS", t.TempDir())
	fq := newFakeQ(e.f)
	return e, fq
}
