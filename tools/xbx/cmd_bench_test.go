package main

import (
	"bytes"
	"encoding/binary"
	"encoding/json"
	"math"
	"strings"
	"testing"
	"time"
)

func TestBenchCalcReleasePeakRAMMB(t *testing.T) {
	ok := func(want float64, tot, availMin, availNow, dvMem, dvImg uint32) {
		t.Helper()
		got, err := calcReleasePeakRAMMB(tot, availMin, availNow, dvMem, dvImg)
		if err != nil || math.Abs(got-want) > 1e-6 {
			t.Fatalf("got %.4f, %v, want %.1f", got, err, want)
		}
	}
	// 128 MiB = 32768 pages (4 KiB); 2560 free -> 118 MiB used; minus 8 MiB dev -> 110.
	ok(110, 32768, 2560, 3000, 6<<20, 2<<20)
	// dv_avail_min == 0xFFFFFFFF falls back to dv_avail_now: 124 - 4 = 120.
	ok(120, 32768, 0xFFFFFFFF, 1024, 4<<20, 0)
	// dv_avail_min == 0 is a real OOM peak (128 MiB used), NOT unset: 128 - 4 = 124.
	ok(124, 32768, 0, 4096, 4<<20, 0)
	// Impossible readings are errors, not a silent 0 MB: used <= dev, avail > tot.
	for _, c := range [][3]uint32{{0, 32768, 1 << 20}, {32768, 40000, 0}} { // tot==0 defaults to 32768
		if got, err := calcReleasePeakRAMMB(c[0], c[1], c[1], c[2], 0); err == nil {
			t.Fatalf("%v: want error, got %.2f", c, got)
		}
	}
}

type benchFake struct {
	env      *cmdEnv
	fq       *fakeQ
	telemOn  bool
	head     uint32
	frameUS  func(tag string, seq uint32) uint32
	availMin uint32 // pages
	dvMem    uint32
	dvImg    uint32
	boots    []string
}

func newBenchFake(t *testing.T) *benchFake {
	t.Helper()
	e := newCmdEnv(t)
	fq := newFakeQ(e.f)
	e.f.extraOps = []string{"queue", "qstat", "gblk", "gdata", "sinfo", "spull"}
	bf := &benchFake{
		env:      e,
		fq:       fq,
		availMin: 4096, // 16 MiB free -> 112 MiB used - 6 MiB dev = 106 MiB Release
		dvMem:    4 << 20,
		dvImg:    2 << 20,
		frameUS: func(_ string, seq uint32) uint32 {
			return 16000 + (seq%5)*500 // 16.0 .. 18.0 ms
		},
	}
	const (
		aTelemOn  = fakeBase + 0x200
		aAvailTot = fakeBase + 0x204
		aAvailMin = fakeBase + 0x208
		aAvailNow = fakeBase + 0x20C
		aDvMem    = fakeBase + 0x210
		aDvImg    = fakeBase + 0x214
	)
	writeRAM := func() {
		binary.LittleEndian.PutUint32(e.f.mem[aAvailTot-fakeBase:], 32768)
		binary.LittleEndian.PutUint32(e.f.mem[aAvailMin-fakeBase:], bf.availMin)
		binary.LittleEndian.PutUint32(e.f.mem[aAvailNow-fakeBase:], bf.availMin+256)
		binary.LittleEndian.PutUint32(e.f.mem[aDvMem-fakeBase:], bf.dvMem)
		binary.LittleEndian.PutUint32(e.f.mem[aDvImg-fakeBase:], bf.dvImg)
	}
	writeRAM()
	syms := rlSyms(map[string]uint32{
		"telem_on": aTelemOn, "dv_avail_tot": aAvailTot, "dv_avail_min": aAvailMin,
		"dv_avail_now": aAvailNow, "dv_mem": aDvMem, "dv_img": aDvImg, "xl_tick": fakeBase + 0x300,
	})
	e.nm("tfake", syms)
	e.nm("tbase", syms)
	e.nm("thead", syms)

	e.f.onPoke = func(addr uint32, d []byte) {
		switch addr {
		case aTelemOn:
			bf.telemOn = len(d) > 0 && d[0] != 0
		case aAvailMin:
			// Simulate console's dv_avail_sample() updating dv_avail_min on the next xl datagram.
			writeRAM()
		case rlCell(3):
			if len(d) >= 4 && binary.LittleEndian.Uint32(d) == 1 {
				name := string(bytes.TrimRight(e.f.mem[rlCell(0)-fakeBase:rlCell(0)-fakeBase+48], "\x00"))
				if strings.Contains(name, "bench_base") {
					e.f.tag = "tbase"
				} else if strings.Contains(name, "bench_head") {
					e.f.tag = "thead"
				}
				bf.boots = append(bf.boots, e.f.tag)
				e.f.boot++
				writeRAM()
			}
		}
	}

	// Minimal ctr + frame streams for sinfo (op 19) and spull (op 20).
	ctrFields := []fsField{{"telem.on", 0, xtU32, 4}, {"telem.on_last", 4, xtU32, 4}}
	frameFields := []fsField{{"type", 0, xtU8, 1}, {"seq", 4, xtU32, 4}, {"frame_us", 8, xtU32, 4}}
	streams := []struct {
		name   string
		kind   byte
		recsz  uint16
		fields []fsField
	}{
		{"ctr", xkCtr, 8, ctrFields},
		{"frame", xkRing, 16, frameFields},
	}

	origExtra := fq.handle
	e.f.extra = func(f *fakeXL, op byte, session, seq uint32, q []byte, reply func(byte, []byte) []byte) ([][]byte, bool) {
		switch op {
		case 19: // sinfo
			idx := int(le16(q, 0))
			if idx >= len(streams) {
				r := put32(nil, xsEIdx)
				r = put32(r, uint32(len(streams)))
				return [][]byte{reply(op, r)}, true
			}
			st := streams[idx]
			r := make([]byte, 36)
			binary.LittleEndian.PutUint16(r[4:], uint16(idx))
			binary.LittleEndian.PutUint16(r[6:], uint16(len(streams)))
			binary.LittleEndian.PutUint16(r[8:], st.recsz)
			r[10] = st.kind
			copy(r[12:28], st.name)
			binary.LittleEndian.PutUint16(r[28:], uint16(len(st.fields)))
			binary.LittleEndian.PutUint16(r[30:], 0)
			binary.LittleEndian.PutUint16(r[32:], uint16(len(st.fields)))
			for _, fl := range st.fields {
				r = put16(r, uint16(fl.off))
				r = append(r, byte(fl.typ), byte(fl.size), byte(len(fl.name)))
				r = append(r, fl.name...)
			}
			return [][]byte{reply(op, r)}, true
		case 20: // spull
			idx := int(le16(q, 0))
			cur := le32(q, 4)
			st := streams[idx]
			r := make([]byte, 32)
			binary.LittleEndian.PutUint16(r[4:], uint16(idx))
			binary.LittleEndian.PutUint16(r[24:], st.recsz)
			r[26] = st.kind
			binary.LittleEndian.PutUint32(r[28:], f.presents)
			if st.kind == xkCtr {
				binary.LittleEndian.PutUint16(r[6:], 1)
				var v uint32
				if bf.telemOn {
					v = 1
				}
				r = put32(r, v)
				r = put32(r, v)
				return [][]byte{reply(op, r)}, true
			}
			// frame ring: 8 records per batch; while capture is on, new batches arrive on each poll
			if cur == 0x7FFFFFFF {
				binary.LittleEndian.PutUint32(r[8:], bf.head)
				binary.LittleEndian.PutUint32(r[12:], bf.head)
				binary.LittleEndian.PutUint32(r[16:], bf.head)
				return [][]byte{reply(op, r)}, true
			}
			if bf.telemOn && bf.head <= cur {
				bf.head = cur + 2
			}
			if cur >= bf.head {
				binary.LittleEndian.PutUint32(r[8:], bf.head)
				binary.LittleEndian.PutUint32(r[12:], bf.head)
				binary.LittleEndian.PutUint32(r[16:], bf.head)
				return [][]byte{reply(op, r)}, true
			}
			first, next := cur, bf.head
			var recs []byte
			cnt := 0
			for b := first; b < next; b++ {
				for i := 0; i < 8; i++ {
					snum := b*8 + uint32(i) + 1
					rec := make([]byte, 16)
					rec[0] = 1
					binary.LittleEndian.PutUint32(rec[4:], snum)
					binary.LittleEndian.PutUint32(rec[8:], bf.frameUS(f.tag, snum))
					recs = append(recs, rec...)
					cnt++
				}
			}
			binary.LittleEndian.PutUint16(r[6:], uint16(cnt))
			binary.LittleEndian.PutUint32(r[8:], first)
			binary.LittleEndian.PutUint32(r[12:], next)
			binary.LittleEndian.PutUint32(r[16:], bf.head)
			r = append(r, recs...)
			return [][]byte{reply(op, r)}, true
		}
		return origExtra(f, op, session, seq, q, reply)
	}
	return bf
}

func TestBenchSingleAndRAMCap(t *testing.T) {
	bf := newBenchFake(t)
	code, out, errs := bf.env.run("bench", "--scenes", "a30_sun,b30_battle", "--samples", "2", "--frames", "8", "--ram-cap-mb", "118", "--head-sha", "abc12345", "--json")
	if code != ExitOK {
		t.Fatalf("single bench failed: exit %d\nstdout: %s\nstderr: %s", code, out, errs)
	}
	var got struct {
		OK        bool         `json:"ok"`
		HeadSHA   string       `json:"head_sha"`
		Mode      string       `json:"mode"`
		BuildTag  string       `json:"build_tag"`
		MedianMS  float64      `json:"median_ms"`
		P95MS     float64      `json:"p95_ms"`
		PeakRAMMB float64      `json:"peak_ram_mb"`
		RAMOK     bool         `json:"ram_ok"`
		Scenes    []BenchScene `json:"scenes"`
	}
	if err := json.Unmarshal([]byte(out), &got); err != nil {
		t.Fatalf("bad json: %v\n%s", err, out)
	}
	if !got.OK || !got.RAMOK || got.HeadSHA != "abc12345" || got.Mode != "single" || got.BuildTag != "tfake" || len(got.Scenes) != 2 {
		t.Fatalf("unexpected result: %+v", got)
	}
	if len(bf.fq.Scenes) != 4 {
		t.Fatalf("expected 4 scene loads (2 scenes x 2 samples), got %d", len(bf.fq.Scenes))
	}
	if math.Abs(got.PeakRAMMB-106.0) > 1e-3 || got.MedianMS < 16.0 || got.P95MS < got.MedianMS {
		t.Fatalf("unexpected metrics: med=%.2f p95=%.2f ram=%.2f", got.MedianMS, got.P95MS, got.PeakRAMMB)
	}

	// Human table output.
	bf.env.prints(0, "bench single|a30_sun|b30_battle|RAM OK", "bench", "--scenes", "a30_sun,b30_battle", "--samples", "1", "--frames", "8")

	// 118 MB RAM cap exceeded: 1024 pages free (4 MiB) -> 124 MiB used - 4 MiB dev = 120 MiB > 118 MiB.
	bf.availMin = 1024
	bf.dvMem = 4 << 20
	bf.dvImg = 0
	code, out, _ = bf.env.run("bench", "--scenes", "a30_sun", "--samples", "1", "--frames", "8", "--ram-cap-mb", "118", "--json")
	if code != ExitFailed || !strings.Contains(out, `"ram_ok": false`) || !strings.Contains(out, `"ok": false`) {
		t.Fatalf("expected RAM cap failure (exit 1), got %d\n%s", code, out)
	}
	bf.env.prints(1, "RAM EXCEEDED", "bench", "--scenes", "a30_sun", "--samples", "1", "--frames", "8", "--ram-cap-mb", "118")
}

func TestBenchABMode(t *testing.T) {
	bf := newBenchFake(t)
	bf.frameUS = func(tag string, _ uint32) uint32 {
		if tag == "thead" {
			return 15000 // 15.0 ms (1 ms faster than base)
		}
		return 16000 // 16.0 ms
	}
	baseFile := locFile(t, "tbase.xbe", []byte("base-xbe-bytes"))
	headFile := locFile(t, "thead.xbe", []byte("head-xbe-bytes"))

	code, out, errs := bf.env.run("bench", "--scenes", "a30_sun", "--samples", "2", "--frames", "8", "--base", baseFile, "--head", headFile, "--json")
	if code != ExitOK {
		t.Fatalf("AB bench failed: exit %d\nstdout: %s\nstderr: %s", code, out, errs)
	}
	var got struct {
		OK      bool       `json:"ok"`
		Mode    string     `json:"mode"`
		Base    BenchBuild `json:"base"`
		Head    BenchBuild `json:"head"`
		DeltaMS float64    `json:"delta_ms"`
		RAMOK   bool       `json:"ram_ok"`
	}
	if err := json.Unmarshal([]byte(out), &got); err != nil {
		t.Fatalf("bad json: %v\n%s", err, out)
	}
	if !got.OK || !got.RAMOK || got.Mode != "ab" || got.Base.Tag != "tbase" || got.Head.Tag != "thead" {
		t.Fatalf("unexpected AB result: %+v", got)
	}
	if math.Abs(got.DeltaMS-(-1.0)) > 1e-3 {
		t.Fatalf("expected delta_ms = -1.0, got %.3f", got.DeltaMS)
	}
	if strings.Join(bf.boots, ",") != "tbase,thead,thead,tbase" {
		t.Fatalf("expected ABBA relaunch order, got %v", bf.boots)
	}
	bf.env.prints(0, "bench A/B|base=tbase head=thead|-1.00|RAM OK", "bench", "--scenes", "a30_sun", "--samples", "1", "--frames", "8", "--base", baseFile, "--head", headFile)
}

func TestBenchRefusals(t *testing.T) {
	e := newCmdEnv(t)
	e.warns(2, "flags only", "bench", "extra")
	e.warns(2, "--samples", "bench", "--samples", "0")
	e.warns(2, "both --base and --head", "bench", "--base", "a.xbe")
	e.warns(2, "no row", "bench", "--scenes", "unknownscene")
	// Non-.xbe or build without xl_tick must be refused before opening the console.
	notXBE := locFile(t, "foo.bin", []byte("x"))
	relXBE := locFile(t, "trel.xbe", []byte("x"))
	nosymXBE := locFile(t, "tnosym.xbe", []byte("x"))
	e.nm("trel", map[string]uint32{"some_sym": 0x1000}) // no xl_tick -> release/playtest build
	e.warns(2, ".xbe", "bench", "--scenes", "a30_sun", "--base", notXBE, "--head", relXBE)
	e.warns(2, "no-link|no xbx link", "bench", "--scenes", "a30_sun", "--base", relXBE, "--head", relXBE)
	e.warns(2, "no-link|cannot tell", "bench", "--scenes", "a30_sun", "--base", nosymXBE, "--head", nosymXBE)
	if e.f.rx.Load() != 0 {
		t.Fatalf("refused bench sent %d datagrams", e.f.rx.Load())
	}
	e.seat(false)
	e.warns(2, "seat", "bench", "--scenes", "a30_sun")
}

// #963: right after a relaunch the console is in the ui map with no menu widget; the A/B pass
// must wait for the widget (or for the map to leave ui) instead of failing the first scene load.
func TestBenchWaitMenuReady(t *testing.T) {
	seq := func(screens ...Screen) (func() (Screen, error), *int) {
		n := 0
		return func() (Screen, error) {
			sc := screens[min(n, len(screens)-1)]
			n++
			return sc, nil
		}, &n
	}
	// Widget appears after two polls in the bare ui map.
	screen, n := seq(Screen{Map: "ui"}, Screen{Map: "ui"}, Screen{Map: "ui", ID: "the_main_menu"})
	if err := waitMenuReady(screen, time.Second, time.Millisecond); err != nil || *n != 3 {
		t.Fatalf("widget appears: err=%v polls=%d, want nil after 3 polls", err, *n)
	}
	// Leaving the ui map is ready too, widget or not.
	screen, n = seq(Screen{Map: "ui"}, Screen{Map: "a10"})
	if err := waitMenuReady(screen, time.Second, time.Millisecond); err != nil || *n != 2 {
		t.Fatalf("leaves ui: err=%v polls=%d, want nil after 2 polls", err, *n)
	}
	// Stuck without a widget: a clean, bounded error naming the state and the recovery.
	screen, _ = seq(Screen{Map: "ui"})
	err := waitMenuReady(screen, 20*time.Millisecond, 5*time.Millisecond)
	if err == nil || !strings.Contains(err.Error(), stateNoMenu) || !strings.Contains(err.Error(), "xbx launch") {
		t.Fatalf("stuck in ui: err=%v, want the %q error with the xbx launch recovery", err, stateNoMenu)
	}
}
