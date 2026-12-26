package main

import (
	"bytes"
	"encoding/binary"
	"encoding/json"
	"fmt"
	"math"
	"os"
	"path/filepath"
	"reflect"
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
	// dv_avail_tot == 0 is a bad symbol read, never an assumed 128 MiB total.
	if got, err := calcReleasePeakRAMMB(0, 2560, 3000, 0, 0); err == nil {
		t.Fatalf("dv_avail_tot == 0: want error, got %.2f", got)
	}
	// Impossible readings are errors, not a silent 0 MB: used <= dev, avail > tot.
	for _, c := range [][3]uint32{{32768, 32768, 1 << 20}, {32768, 40000, 0}} {
		if got, err := calcReleasePeakRAMMB(c[0], c[1], c[1], c[2], 0); err == nil {
			t.Fatalf("%v: want error, got %.2f", c, got)
		}
	}
}

// benchGodAddr is the fake-memory cell the god toggle points at in bench tests
// (clear of the RAM/telem cells, the relaunch cells and the dv_hit table at +0x400).
const benchGodAddr = fakeBase + 0x380

type benchFake struct {
	env      *cmdEnv
	fq       *fakeQ
	dataDir  string // the XBX_DATA copy newBenchFake made
	godPokes int    // god-on writes (byte 1 to benchGodAddr)
	telemOn  bool
	head     uint32
	frameUS  func(tag string, seq uint32) uint32
	cpuUS    func(tag string, seq uint32) uint32
	gpuUS    func(tag string, seq uint32) uint32
	availMin uint32 // pages
	dvMem    uint32
	dvImg    uint32
	boots    []string
}

func newBenchFake(t *testing.T) *benchFake {
	t.Helper()
	// Point the god toggle at benchGodAddr: copy data/ and rewrite only the god
	// row's symbol, leaving timings/scenes as shipped (testData's screen cells
	// would collide with the bench RAM/telem cells). Without this, bench's god-on
	// poke would hit the real cheat_globals address, outside the fake's memory.
	src, err := dataDir()
	if err != nil {
		t.Fatal(err)
	}
	dst := t.TempDir()
	ents, err := os.ReadDir(src)
	if err != nil {
		t.Fatal(err)
	}
	for _, en := range ents {
		b, err := os.ReadFile(filepath.Join(src, en.Name()))
		if err != nil {
			t.Fatal(err)
		}
		s := string(b)
		if en.Name() == "toggles.tsv" {
			lines := strings.Split(s, "\n")
			for i, ln := range lines {
				if cols := strings.Split(ln, "\t"); len(cols) > 1 && cols[0] == "god" {
					cols[1] = hex32(benchGodAddr)
					lines[i] = strings.Join(cols, "\t")
				}
			}
			s = strings.Join(lines, "\n")
		}
		if err := os.WriteFile(filepath.Join(dst, en.Name()), []byte(s), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	t.Setenv("XBX_DATA", dst)
	e := newCmdEnv(t)
	fq := newFakeQ(e.f)
	e.f.extraOps = []string{"queue", "qstat", "gblk", "gdata", "sinfo", "spull"}
	bf := &benchFake{
		env:      e,
		fq:       fq,
		dataDir:  dst,
		availMin: 4096, // 16 MiB free -> 112 MiB used - 6 MiB dev = 106 MiB Release
		dvMem:    4 << 20,
		dvImg:    2 << 20,
		frameUS: func(_ string, seq uint32) uint32 {
			return 16000 + (seq%5)*500 // 16.0 .. 18.0 ms
		},
		cpuUS: func(_ string, seq uint32) uint32 {
			return 8000 + (seq%5)*500 // 8.0 .. 10.0 ms CPU active
		},
		gpuUS: func(_ string, seq uint32) uint32 {
			return 11000 + (seq%5)*500 // 11.0 .. 13.0 ms GPU
		},
	}
	const (
		aTelemOn  = fakeBase + 0x200
		aAvailTot = fakeBase + 0x204
		aAvailMin = fakeBase + 0x208
		aAvailNow = fakeBase + 0x20C
		aDvMem    = fakeBase + 0x210
		aDvImg    = fakeBase + 0x214
		aTelemVP  = fakeBase + 0x218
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
		"dv_avail_now": aAvailNow, "dv_mem": aDvMem, "dv_img": aDvImg, "telem_vp": aTelemVP, "xl_tick": fakeBase + 0x300,
		"OCC_gown_chk": fakeBase + 0x224, "OCC_gown_first": fakeBase + 0x228,
	})
	e.nm("tfake", syms)
	e.nm("tbase", syms)
	e.nm("thead", syms)

	e.f.onPoke = func(addr uint32, d []byte) {
		switch addr {
		case benchGodAddr:
			if len(d) > 0 && d[0] == 1 {
				bf.godPokes++
			}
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
	frameFields := []fsField{{"type", 0, xtU8, 1}, {"seq", 4, xtU32, 4}, {"frame_us", 8, xtU32, 4}, {"cpu_us", 12, xtU32, 4}, {"gpu_us", 16, xtU32, 4}}
	streams := []struct {
		name   string
		kind   byte
		recsz  uint16
		fields []fsField
	}{
		{"ctr", xkCtr, 8, ctrFields},
		{"frame", xkRing, 20, frameFields},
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
					rec := make([]byte, 20)
					rec[0] = 1
					binary.LittleEndian.PutUint32(rec[4:], snum)
					binary.LittleEndian.PutUint32(rec[8:], bf.frameUS(f.tag, snum))
					binary.LittleEndian.PutUint32(rec[12:], bf.cpuUS(f.tag, snum))
					binary.LittleEndian.PutUint32(rec[16:], bf.gpuUS(f.tag, snum))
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
		CPUMS     float64      `json:"cpu_ms"`
		CPUP95MS  float64      `json:"cpu_p95_ms"`
		GPUMS     float64      `json:"gpu_ms"`
		GPUP95MS  float64      `json:"gpu_p95_ms"`
		PeakRAMMB float64      `json:"peak_ram_mb"`
		FreeRAMMB float64      `json:"free_ram_mb"`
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
	// #993: cpu_ms/cpu_p95_ms ride the same frame records, per scene and in total.
	if got.CPUMS < 8.0 || got.CPUMS > 10.0 || got.CPUP95MS < got.CPUMS {
		t.Fatalf("unexpected cpu metrics: cpu=%.2f cpu_p95=%.2f", got.CPUMS, got.CPUP95MS)
	}
	// #1103: gpu_ms/gpu_p95_ms and free_ram_mb ride the bench receipt.
	if got.GPUMS < 11.0 || got.GPUMS > 13.0 || got.GPUP95MS < got.GPUMS || math.Abs(got.FreeRAMMB-16.0) > 1e-3 {
		t.Fatalf("unexpected gpu/free_ram metrics: gpu=%.2f gpu_p95=%.2f free=%.2f", got.GPUMS, got.GPUP95MS, got.FreeRAMMB)
	}
	for _, sc := range got.Scenes {
		if sc.CPUMedianMS < 8.0 || sc.CPUP95MS < sc.CPUMedianMS {
			t.Fatalf("scene %s cpu metrics: cpu=%.2f cpu_p95=%.2f", sc.Scene, sc.CPUMedianMS, sc.CPUP95MS)
		}
	}

	// Human table output.
	bf.env.prints(0, "bench single|a30_sun|b30_battle|cpu_ms|RAM OK", "bench", "--scenes", "a30_sun,b30_battle", "--samples", "1", "--frames", "8")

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

// Auto head_sha (git rev-parse HEAD when --head-sha is empty, silent "" outside
// git) and --save-receipt writing the JSON receipt under $H7_STATE/receipts/<sha>.json.
func TestBenchAutoHeadSHAAndSaveReceipt(t *testing.T) {
	if sha := benchGitSHA(); strings.ContainsAny(sha, " \t\r\n") {
		t.Fatalf("benchGitSHA %q is not one trimmed token", sha)
	}
	old := benchGitSHA
	benchGitSHA = func() string { return "deadbee" }
	t.Cleanup(func() { benchGitSHA = old })
	if benchSHA("abc12345") != "abc12345" || benchSHA("") != "deadbee" {
		t.Fatalf("explicit --head-sha must win, empty must auto-detect")
	}
	benchGitSHA = func() string { return "" }
	if benchSHA("") != "" {
		t.Fatalf("outside git the auto head_sha stays empty")
	}
	benchGitSHA = func() string { return "deadbee" }

	state := t.TempDir()
	t.Setenv("H7_STATE", state)
	bf := newBenchFake(t)
	code, out, errs := bf.env.run("bench", "--scenes", "a30_sun", "--samples", "1", "--frames", "8", "--save-receipt", "--json")
	want := filepath.Join(state, "receipts", "deadbee.json")
	var got struct {
		HeadSHA     string `json:"head_sha"`
		ReceiptPath string `json:"receipt_path"`
	}
	if code != ExitOK || json.Unmarshal([]byte(out), &got) != nil || got.HeadSHA != "deadbee" || got.ReceiptPath != want {
		t.Fatalf("auto head_sha + receipt: exit %d %+v\n%s\n%s", code, got, out, errs)
	}
	b, err := os.ReadFile(want)
	var saved struct {
		HeadSHA string `json:"head_sha"`
		Mode    string `json:"mode"`
	}
	if err != nil || json.Unmarshal(b, &saved) != nil || saved.HeadSHA != "deadbee" || saved.Mode != "single" {
		t.Fatalf("saved receipt %s: %v %+v", want, err, saved)
	}
	// Human output prints the receipt line; an explicit --head-sha names the file.
	code, out, _ = bf.env.run("bench", "--scenes", "a30_sun", "--samples", "1", "--frames", "8", "--head-sha", "abc12345", "--save-receipt")
	if code != ExitOK || !strings.Contains(out, "receipt saved: "+filepath.Join(state, "receipts", "abc12345.json")) {
		t.Fatalf("human receipt line: exit %d\n%s", code, out)
	}
	// --save-receipt with no head_sha (explicit or auto-detected) refuses up front.
	benchGitSHA = func() string { return "" }
	code, out, errs = bf.env.run("bench", "--scenes", "a30_sun", "--samples", "1", "--frames", "8", "--save-receipt", "--json")
	if code != ExitRefused || !strings.Contains(out+errs, "--save-receipt requires a head_sha") {
		t.Fatalf("empty head_sha + --save-receipt: exit %d\n%s\n%s", code, out, errs)
	}
}

func TestBenchMemPressureFlag(t *testing.T) {
	oldSettle := benchMemPressSettle
	benchMemPressSettle = 0
	t.Cleanup(func() { benchMemPressSettle = oldSettle })

	// 1. Missing mem_press_force symbol fails fast.
	bf := newBenchFake(t)
	code, out, errs := bf.env.run("bench", "--scenes", "a30_sun", "--samples", "1", "--frames", "8", "--mem-pressure", "--json")
	if code == ExitOK || !strings.Contains(out+errs, "mem_press_force") {
		t.Fatalf("missing mem_press_force must fail: exit %d %s %s", code, out, errs)
	}

	// 2. With mem_press_force symbol: pokes 1 before scene, restores 0 on exit, tags JSON & saves <sha8>_mempress.json.
	state := t.TempDir()
	t.Setenv("H7_STATE", state)
	const aPress = fakeBase + 0x220
	syms := rlSyms(map[string]uint32{
		"telem_on": fakeBase + 0x200, "dv_avail_tot": fakeBase + 0x204, "dv_avail_min": fakeBase + 0x208,
		"dv_avail_now": fakeBase + 0x20C, "dv_mem": fakeBase + 0x210, "dv_img": fakeBase + 0x214,
		"telem_vp": fakeBase + 0x218, "xl_tick": fakeBase + 0x300, "mem_press_force": aPress,
		"OCC_gown_chk": fakeBase + 0x224, "OCC_gown_first": fakeBase + 0x228,
	})
	bf.env.nm("tfake", syms)
	var pokes []uint32
	origPoke := bf.env.f.onPoke
	bf.env.f.onPoke = func(addr uint32, d []byte) {
		if addr == aPress && len(d) >= 4 {
			pokes = append(pokes, binary.LittleEndian.Uint32(d))
		}
		origPoke(addr, d)
	}
	code, out, errs = bf.env.run("bench", "--scenes", "a30_sun", "--samples", "1", "--frames", "8", "--mem-pressure", "--head-sha", "abc1234567", "--save-receipt", "--json")
	want := filepath.Join(state, "receipts", "abc12345_mempress.json")
	var got struct {
		MemPressure bool   `json:"mem_pressure"`
		ReceiptPath string `json:"receipt_path"`
	}
	if code != ExitOK || json.Unmarshal([]byte(out), &got) != nil || !got.MemPressure || got.ReceiptPath != want {
		t.Fatalf("mem-pressure run: exit %d %+v\n%s\n%s", code, got, out, errs)
	}
	if !reflect.DeepEqual(pokes, []uint32{1, 0}) {
		t.Fatalf("mem_press_force pokes = %v, want [1 0]", pokes)
	}
	if _, err := os.Stat(want); err != nil {
		t.Fatalf("expected %s: %v", want, err)
	}
}

func TestSaveBenchReceiptDirs(t *testing.T) {
	la := t.TempDir()
	t.Setenv("H7_STATE", "")
	t.Setenv("LOCALAPPDATA", la)
	p, err := saveBenchReceipt("abc12345", M{"ok": true})
	want := filepath.Join(la, "h7", "state", "receipts", "abc12345.json")
	if err != nil || p != want {
		t.Fatalf("LOCALAPPDATA fallback: %q %v, want %q", p, err, want)
	}
	if b, err := os.ReadFile(p); err != nil || !strings.Contains(string(b), `"ok": true`) {
		t.Fatalf("receipt body: %s %v", b, err)
	}
	// Atomic replace: overwriting leaves only the final receipt, no temp file.
	if p, err = saveBenchReceipt("abc12345", M{"ok": false}); err != nil {
		t.Fatalf("overwrite receipt: %v", err)
	}
	if b, err := os.ReadFile(p); err != nil || !strings.Contains(string(b), `"ok": false`) {
		t.Fatalf("overwritten receipt body: %s %v", b, err)
	}
	if ents, err := os.ReadDir(filepath.Dir(p)); err != nil || len(ents) != 1 {
		t.Fatalf("receipt dir must hold only the final file: %v %v", ents, err)
	}
	t.Setenv("LOCALAPPDATA", "")
	if _, err := saveBenchReceipt("abc12345", M{}); err == nil {
		t.Fatalf("no H7_STATE or LOCALAPPDATA must error")
	}
	state := t.TempDir()
	t.Setenv("H7_STATE", state)
	for _, sha := range []string{"", " ", "a b", "a\tb", "a:b", "a\x00b", ".", "..", "../escape", `a\b`, "a/b"} {
		if _, err := saveBenchReceipt(sha, M{}); err == nil {
			t.Errorf("head_sha %q must not become a path", sha)
		}
	}
	// A failed rename (destination is a directory) cleans up its temp file.
	dir := filepath.Join(state, "receipts")
	if err := os.MkdirAll(filepath.Join(dir, "blocked.json"), 0o755); err != nil {
		t.Fatal(err)
	}
	if _, err := saveBenchReceipt("blocked", M{}); err == nil {
		t.Fatal("rename onto a directory must fail")
	}
	if ents, err := os.ReadDir(dir); err != nil || len(ents) != 1 || ents[0].Name() != "blocked.json" {
		t.Fatalf("failed receipt left temp files: %v %v", ents, err)
	}
}

func TestBenchABMode(t *testing.T) {
	bf := newBenchFake(t)
	bf.frameUS = func(tag string, _ uint32) uint32 {
		if tag == "thead" {
			return 15000 // 15.0 ms (1 ms faster than base)
		}
		return 16000 // 16.0 ms
	}
	bf.cpuUS = func(tag string, _ uint32) uint32 {
		if tag == "thead" {
			return 8000 // 8.0 ms CPU (1 ms less than base)
		}
		return 9000 // 9.0 ms CPU
	}
	baseFile := locFile(t, "tbase.xbe", []byte("base-xbe-bytes"))
	headFile := locFile(t, "thead.xbe", []byte("head-xbe-bytes"))

	code, out, errs := bf.env.run("bench", "--scenes", "a30_sun", "--samples", "2", "--frames", "8", "--base", baseFile, "--head", headFile, "--json")
	if code != ExitOK {
		t.Fatalf("AB bench failed: exit %d\nstdout: %s\nstderr: %s", code, out, errs)
	}
	var got struct {
		OK         bool       `json:"ok"`
		Mode       string     `json:"mode"`
		Base       BenchBuild `json:"base"`
		Head       BenchBuild `json:"head"`
		DeltaMS    float64    `json:"delta_ms"`
		DeltaCPUMS float64    `json:"delta_cpu_ms"`
		RAMOK      bool       `json:"ram_ok"`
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
	if math.Abs(got.DeltaCPUMS-(-1.0)) > 1e-3 || math.Abs(got.Base.CPUMedianMS-9.0) > 1e-3 ||
		math.Abs(got.Head.CPUMedianMS-8.0) > 1e-3 || math.Abs(got.Head.Scenes[0].CPUP95MS-8.0) > 1e-3 {
		t.Fatalf("expected cpu 9.0 -> 8.0 (delta -1.0), got base=%.3f head=%.3f delta=%.3f",
			got.Base.CPUMedianMS, got.Head.CPUMedianMS, got.DeltaCPUMS)
	}
	if strings.Join(bf.boots, ",") != "tbase,thead,thead,tbase" {
		t.Fatalf("expected ABBA relaunch order, got %v", bf.boots)
	}
	bf.env.prints(0, "bench A/B|base=tbase head=thead|-1.00|delta_cpu_ms|RAM OK", "bench", "--scenes", "a30_sun", "--samples", "1", "--frames", "8", "--base", baseFile, "--head", headFile)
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

const (
	hxBase = 0x10000
	hxCave = 0x200000
	hxRaw  = 0x1000
	hxSize = 0x2000
)

// hitXBE writes a minimal XBE (header + one .cave section at VA cave, with a valid digest, and
// dv_hit zero at cave+tbl) as DIR/NAME.xbe, and its symbols as DIR/NAME.nm.
func hitXBE(t *testing.T, dir, name string, cave, tbl uint32, syms map[string]uint32) (xbe, nm string) {
	t.Helper()
	le := binary.LittleEndian
	img := make([]byte, hxRaw+hxSize)
	copy(img, "XBEH")
	le.PutUint32(img[0x104:], hxBase)
	le.PutUint32(img[0x11C:], 1)
	le.PutUint32(img[0x120:], hxBase+0x200)
	h := img[0x200:]
	le.PutUint32(h[4:], cave)
	le.PutUint32(h[8:], hxSize)
	le.PutUint32(h[0xC:], hxRaw)
	le.PutUint32(h[0x10:], hxSize)
	le.PutUint32(h[0x14:], hxBase+0x300)
	copy(img[0x300:], ".cave\x00")
	for i := hxRaw; i < len(img); i++ {
		img[i] = byte(i*7 + 3) // recognisable code bytes
	}
	for i := 0; i < hitTblLen; i++ {
		img[hxRaw+int(tbl)+i] = 0 // dv_hit in BSS, zero in the file
	}
	d := hitDigest(img[hxRaw:])
	copy(h[0x24:], d[:])
	xbe, nm = filepath.Join(dir, name+".xbe"), filepath.Join(dir, name+".nm")
	var b strings.Builder
	for n, va := range syms {
		fmt.Fprintf(&b, "%08x T %s\n", va, n)
	}
	if os.WriteFile(xbe, img, 0o644) != nil || os.WriteFile(nm, []byte(b.String()), 0o644) != nil {
		t.Fatal("write fixture")
	}
	return xbe, nm
}

func TestBenchHitArm(t *testing.T) {
	syms := map[string]uint32{
		"dv_hit": hxCave + 0x1000, "dv_hit_stub": hxCave + 0x10, "dv_hit_fire": hxCave + 0x40,
		"fa": hxCave + 0x100, "fb.constprop.0": hxCave + 0x200, "fb.isra.1": hxCave + 0x280,
		"fshort": hxCave + 0x300, "fnext": hxCave + 0x303, "fout": 0x1000,
	}
	xbe, nm := hitXBE(t, t.TempDir(), "tdev", hxCave, 0x1000, syms)
	orig, _ := os.ReadFile(xbe)
	a, err := armHits(xbe, nm, []string{"fa", "fb", "fshort", "fout", "nosuch", "fa", "dv_hit_fire"})
	if err != nil {
		t.Fatal(err)
	}
	defer os.RemoveAll(filepath.Dir(a.Path))
	if now, _ := os.ReadFile(xbe); !bytes.Equal(now, orig) {
		t.Fatal("armHits changed the input file")
	}
	if filepath.Base(a.Path) != "tdev.xbe" || filepath.Dir(a.Path) == filepath.Dir(xbe) {
		t.Fatalf("armed copy at %s, want tdev.xbe in a temp dir", a.Path)
	}
	wantVA := []uint32{hxCave + 0x100, hxCave + 0x200, hxCave + 0x280}
	if !reflect.DeepEqual(a.VAs, wantVA) || !reflect.DeepEqual(a.Names, []string{"fa", "fb", "fb"}) {
		t.Fatalf("slots %x %v", a.VAs, a.Names)
	}
	if !reflect.DeepEqual(a.Unarmed, []string{"fshort", "fout", "nosuch", "dv_hit_fire"}) {
		t.Fatalf("unarmed %v", a.Unarmed)
	}
	img, _ := os.ReadFile(a.Path)
	le := binary.LittleEndian
	sec, osec := img[hxRaw:], orig[hxRaw:]
	tbl := sec[0x1000:]
	if le.Uint32(tbl) != 3 {
		t.Fatalf("dv_hit.n = %d, want 3", le.Uint32(tbl))
	}
	for i, va := range wantVA {
		o, e := va-hxCave, tbl[4+i*hitEnt:]
		rel := int32(syms["dv_hit_stub"] - (va + 5))
		if sec[o] != 0xE8 || int32(le.Uint32(sec[o+1:])) != rel {
			t.Fatalf("site %#x: % x, want E8 %08x", va, sec[o:o+5], uint32(rel))
		}
		if le.Uint32(e) != va || !bytes.Equal(e[4:9], osec[o:o+5]) || e[9] != 0 {
			t.Fatalf("entry %d: % x", i, e[:12])
		}
	}
	// Nothing else moved: undo the three sites and the table, and the section is the original.
	for i, va := range wantVA {
		copy(sec[va-hxCave:], tbl[4+i*hitEnt+4:4+i*hitEnt+9])
	}
	for i := range hitTblLen {
		tbl[i] = 0
	}
	if !bytes.Equal(sec, osec) {
		t.Fatal("bytes outside the sites and the table changed")
	}
	// The valid digest was recomputed over the armed section.
	img, _ = os.ReadFile(a.Path)
	if d := hitDigest(img[hxRaw:]); !bytes.Equal(img[0x200+0x24:0x200+0x38], d[:]) {
		t.Fatal("section digest not recomputed")
	}
}

func TestBenchHitArmCap(t *testing.T) {
	syms := map[string]uint32{"dv_hit": hxCave + 0x1000, "dv_hit_stub": hxCave + 0x10}
	var funcs []string
	for i := range hitN + 1 {
		n := fmt.Sprintf("f%03d", i)
		syms[n], funcs = hxCave+0x20+uint32(i)*8, append(funcs, n)
	}
	xbe, nm := hitXBE(t, t.TempDir(), "tdev", hxCave, 0x1000, syms)
	a, err := armHits(xbe, nm, funcs)
	if err != nil {
		t.Fatal(err)
	}
	os.RemoveAll(filepath.Dir(a.Path))
	if len(a.VAs) != hitN || !reflect.DeepEqual(a.Unarmed, []string{"f160"}) {
		t.Fatalf("armed %d, unarmed %v; want %d and [f160]", len(a.VAs), a.Unarmed, hitN)
	}
	// dv_hit outside the file's bytes (a release build, or a .cave whose RawSize was trimmed).
	syms["dv_hit"] = hxCave + hxSize - 8
	xbe, nm = hitXBE(t, t.TempDir(), "tdev", hxCave, 0x1000, syms)
	if _, err := armHits(xbe, nm, funcs); err == nil || !strings.Contains(err.Error(), "dv_hit") {
		t.Fatalf("want a dv_hit refusal, got %v", err)
	}
	// dv_hit_stub outside .cave is also refused.
	syms["dv_hit"], syms["dv_hit_stub"] = hxCave+0x1000, hxCave+hxSize
	xbe, nm = hitXBE(t, t.TempDir(), "tdev", hxCave, 0x1000, syms)
	if _, err := armHits(xbe, nm, funcs); err == nil || !strings.Contains(err.Error(), "dv_hit_stub") {
		t.Fatalf("want a dv_hit_stub refusal, got %v", err)
	}
	// Non-zero pad sentinel in dv_hit (.data, #988/#843) does not interfere with arming.
	xbe, nm = hitXBE(t, t.TempDir(), "tdev", hxCave, 0x1000, map[string]uint32{"dv_hit": hxCave + 0x1000, "dv_hit_stub": hxCave + 0x10, "fa": hxCave + 0x100})
	rawXbe, _ := os.ReadFile(xbe)
	rawXbe[hxRaw+0x1000+hitTblLen-2] = 1
	d := hitDigest(rawXbe[hxRaw:])
	copy(rawXbe[0x200+0x24:], d[:])
	os.WriteFile(xbe, rawXbe, 0o644)
	if a, err := armHits(xbe, nm, []string{"fa"}); err != nil || len(a.VAs) != 1 {
		t.Fatalf("armHits with .data pad sentinel: a=%+v err=%v", a, err)
	} else {
		os.RemoveAll(filepath.Dir(a.Path))
	}
	// Non-code (D/B) symbols are never armed; truncated section headers do not panic.
	xbe, nm = hitXBE(t, t.TempDir(), "tdev", hxCave, 0x1000, map[string]uint32{"dv_hit": hxCave + 0x1000, "dv_hit_stub": hxCave + 0x10})
	os.WriteFile(nm, []byte(fmt.Sprintf("%08x B dv_hit\n%08x T dv_hit_stub\n%08x D g_data\n", hxCave+0x1000, hxCave+0x10, hxCave+0x200)), 0o644)
	if a, err := armHits(xbe, nm, []string{"g_data"}); err != nil || len(a.VAs) != 0 || !reflect.DeepEqual(a.Unarmed, []string{"g_data"}) {
		t.Fatalf("data symbol armed: a=%+v err=%v", a, err)
	}
	b, _ := os.ReadFile(xbe)
	if secs := parseXBESections(b[:0x220]); len(secs) != 0 {
		t.Fatalf("truncated section header returned %+v", secs)
	}
	if _, err := armHits(nm, nm, funcs); err == nil || !strings.Contains(err.Error(), "XBE") {
		t.Fatalf("want a not-an-XBE refusal, got %v", err)
	}
}

func TestBenchHitCoverList(t *testing.T) {
	dir := t.TempDir()
	for _, c := range []struct{ body string }{
		{`["b","c"]`}, {`{"changed_funcs":["b","c"]}`}, {"b\n# note\n c  # why\n\n"},
	} {
		p := filepath.Join(dir, "cover")
		os.WriteFile(p, []byte(c.body), 0o644)
		got, err := hitCoverList("a, b,", p)
		if err != nil || !reflect.DeepEqual(got, []string{"a", "b", "c"}) {
			t.Fatalf("%q: %v %v", c.body, got, err)
		}
	}
	if got, _ := hitCoverList("", ""); len(got) != 0 {
		t.Fatalf("empty: %v", got)
	}
}

// End to end on the fake console: --cover-funcs arms only --head, reads dv_hit after each head
// pass, and reports hit, missed and unarmed names; the --head file itself is never changed.
func TestBenchCoverAB(t *testing.T) {
	bf := newBenchFake(t)
	const tbl = 0x400 // dv_hit at fakeBase+0x400 in both the .nm and the fake's memory
	baseFile := locFile(t, "tbase.xbe", []byte("base-xbe-bytes"))
	headFile, _ := hitXBE(t, filepath.Dir(locFile(t, "thead.xbe", nil)), "thead", fakeBase, tbl, map[string]uint32{
		"dv_hit": fakeBase + tbl, "dv_hit_stub": fakeBase + 0x10, "fa": fakeBase + 0x100, "fb": fakeBase + 0x200,
	})
	orig, _ := os.ReadFile(headFile)
	prev := bf.env.f.onPoke
	bf.env.f.onPoke = func(addr uint32, d []byte) {
		prev(addr, d)
		if addr == rlCell(3) && bf.env.f.tag == "thead" { // head booted: fa runs, fb does not
			m := bf.env.f.mem[tbl:]
			binary.LittleEndian.PutUint32(m, 2)
			binary.LittleEndian.PutUint32(m[4:], fakeBase+0x100)
			binary.LittleEndian.PutUint32(m[16:], fakeBase+0x200)
			m[4+9], m[16+9] = 1, 0
		}
	}
	code, out, errs := bf.env.run("bench", "--scenes", "a30_sun", "--samples", "1", "--frames", "8",
		"--base", baseFile, "--head", headFile, "--cover-funcs", "fa,fb,nosuch", "--json")
	if code != ExitOK {
		t.Fatalf("cover bench failed: exit %d\nstdout: %s\nstderr: %s", code, out, errs)
	}
	var got struct {
		Hit     []string `json:"hit_funcs"`
		Missed  []string `json:"missed_funcs"`
		Unarmed []string `json:"unarmed_funcs"`
	}
	if err := json.Unmarshal([]byte(out), &got); err != nil {
		t.Fatalf("bad json: %v\n%s", err, out)
	}
	if !reflect.DeepEqual(got.Hit, []string{"fa"}) || !reflect.DeepEqual(got.Missed, []string{"fb"}) || !reflect.DeepEqual(got.Unarmed, []string{"nosuch"}) {
		t.Fatalf("coverage %+v", got)
	}
	if now, _ := os.ReadFile(headFile); !bytes.Equal(now, orig) {
		t.Fatal("bench --cover-funcs changed the --head file")
	}
	bf.env.warns(2, "A/B mode", "bench", "--scenes", "a30_sun", "--cover-funcs", "fa")
}

// Bench enables god mode after every scene load (Halo may reset the cheat bytes on a
// map load), before sampling: one god-on poke per scene per sample, even when the
// load clears the byte.
func TestBenchGodOnAfterSceneLoad(t *testing.T) {
	bf := newBenchFake(t)
	bf.fq.onScene = func(fq *fakeQ, e qEntry) {
		bf.env.f.mem[benchGodAddr-fakeBase] = 0 // the map load reset the cheat byte
	}
	code, out, errs := bf.env.run("bench", "--scenes", "a30_sun,b30_battle", "--samples", "2", "--frames", "8", "--json")
	if code != ExitOK {
		t.Fatalf("bench failed: exit %d\nstdout: %s\nstderr: %s", code, out, errs)
	}
	if len(bf.fq.Scenes) != 4 || bf.godPokes != 4 {
		t.Fatalf("scene loads %d, god-on pokes %d; want 4 and 4 (2 scenes x 2 samples)", len(bf.fq.Scenes), bf.godPokes)
	}
	if bf.env.f.mem[benchGodAddr-fakeBase] != 1 {
		t.Fatal("god byte not set after the last scene load")
	}
}

// A failed god-on poke fails the scene cleanly instead of sampling without god mode:
// no telemetry capture, no further scenes.
func TestBenchGodOnFailure(t *testing.T) {
	bf := newBenchFake(t)
	// Point god at the fake's read-only region: the poke is refused (status 1).
	p := filepath.Join(bf.dataDir, "toggles.tsv")
	b, err := os.ReadFile(p)
	if err != nil {
		t.Fatal(err)
	}
	s := strings.Replace(string(b), hex32(benchGodAddr), hex32(fakeBase+0x800), 1)
	if s == string(b) {
		t.Fatal("god row not rewritten")
	}
	if err := os.WriteFile(p, []byte(s), 0o644); err != nil {
		t.Fatal(err)
	}
	code, out, errs := bf.env.run("bench", "--scenes", "a30_sun,b30_battle", "--samples", "1", "--frames", "8", "--json")
	if code == ExitOK {
		t.Fatalf("want a god failure, got exit %d\nstdout: %s\nstderr: %s", code, out, errs)
	}
	if bf.godPokes != 0 || bf.telemOn || len(bf.fq.Scenes) != 1 {
		t.Fatalf("sampled without god mode: godPokes %d, telemOn %v, scene loads %d", bf.godPokes, bf.telemOn, len(bf.fq.Scenes))
	}
}

func TestBenchLikeForLikeAndPerfGate(t *testing.T) {
	t.Parallel()
	if defaultBenchScenes != "a10_owner1,b30_warthog,dropship_shadow,c40_battle" {
		t.Fatalf("defaultBenchScenes = %q", defaultBenchScenes)
	}
	u32 := func(v uint32) *uint32 { return &v }
	if w, h, err := parseExpectRes("1280x720"); err != nil || w != 1280 || h != 720 {
		t.Fatalf("parseExpectRes(1280x720) = %d,%d,%v", w, h, err)
	}
	if _, _, err := parseExpectRes("bad"); err == nil {
		t.Fatal("parseExpectRes(bad) must fail")
	}
	env720 := &BenchEnv{ResW: u32(1280), ResH: u32(720), MS: u32(0), FPS: u32(60), GovEn: u32(1)}
	env480 := &BenchEnv{ResW: u32(854), ResH: u32(480), MS: u32(0), FPS: u32(60), GovEn: u32(1)}
	if err := checkBenchRes(env720, 1280, 720); err != nil {
		t.Fatalf("720p failed: %v", err)
	}
	if err := checkBenchRes(env480, 1280, 720); err == nil || !strings.Contains(err.Error(), "got 854x480, expected 1280x720") {
		t.Fatalf("expected res mismatch, got %v", err)
	}
	if err := checkBenchRes(nil, 1280, 720); err != nil {
		t.Fatalf("nil env must pass: %v", err)
	}
	mk := func(env *BenchEnv, sc ...BenchScene) *BenchBuild { return &BenchBuild{Tag: "t", Env: env, Scenes: sc} }
	sc := func(name string, med, cpu float64) BenchScene {
		return BenchScene{Scene: name, benchMetrics: benchMetrics{MedianMS: med, CPUMedianMS: cpu, NoiseMS: 0.20}}
	}
	base := mk(env720, sc("c40_battle", 16.0, 9.0))
	// 1. Settings mismatch fails closed.
	if ok, note := applyBenchCompare(base, mk(env480, base.Scenes...), M{}, false); ok || !strings.Contains(note, "settings mismatch") {
		t.Fatalf("expected settings mismatch, got ok=%v note=%q", ok, note)
	}
	// 2. Perf regression fails unless --no-perf-fail.
	reg := mk(env720, sc("c40_battle", 16.80, 9.60))
	if ok, note := applyBenchCompare(base, reg, M{}, false); ok || !strings.Contains(note, "perf regression") {
		t.Fatalf("expected perf regression, got ok=%v note=%q", ok, note)
	}
	if ok, _ := applyBenchCompare(base, reg, M{}, true); !ok {
		t.Fatal("expected --no-perf-fail waiver")
	}
	// 3. >= 0.50 ms win emits perf_credit_ms + perf_credit_steps; nil-env legacy baseline passes.
	win, extra := mk(env720, sc("c40_battle", 14.80, 8.10)), M{}
	if ok, note := applyBenchCompare(base, win, extra, false); !ok || !strings.Contains(note, "perf credit") {
		t.Fatalf("expected perf credit, got ok=%v note=%q", ok, note)
	}
	if ms, _ := extra["perf_credit_ms"].(float64); math.Abs(ms-1.20) > 1e-6 || extra["perf_credit_steps"] != 1 {
		t.Fatalf("bad perf credit: %v %v", extra["perf_credit_ms"], extra["perf_credit_steps"])
	}
	if ok, _ := applyBenchCompare(mk(nil, base.Scenes...), win, M{}, false); !ok {
		t.Fatal("legacy nil-env baseline must pass")
	}
	// 4. Mixed win+regression suppresses perf_credit_steps.
	mixExtra := M{}
	applyBenchCompare(mk(env720, sc("c40_battle", 16.0, 9.0), sc("a10_owner1", 16.0, 9.0)),
		mk(env720, sc("c40_battle", 14.80, 8.10), sc("a10_owner1", 17.20, 9.90)), mixExtra, true)
	if _, has := mixExtra["perf_credit_steps"]; has {
		t.Fatalf("unexpected perf credit on regressed run: %v", mixExtra["perf_credit_steps"])
	}
	// 5. loadBaselineReceipt unpacks A/B head receipt.
	tmp := filepath.Join(t.TempDir(), "ab.json")
	if err := os.WriteFile(tmp, []byte(`{"head":{"tag":"abhead","scenes":[{"scene":"c40_battle","median_ms":15.5}]}}`), 0o644); err != nil {
		t.Fatal(err)
	}
	if got, _, err := loadBaselineReceipt(tmp); err != nil || got == nil || len(got.Scenes) != 1 || got.Scenes[0].Scene != "c40_battle" {
		t.Fatalf("bad A/B unpack: %+v %v", got, err)
	}
	// 6. #1103: one-sided missing BenchEnv slot fails closed; GPU regression & one-sided missing gpu_ms fail closed.
	envMissingGov := &BenchEnv{ResW: u32(1280), ResH: u32(720), MS: u32(0), FPS: u32(60)}
	if ok, note := applyBenchCompare(base, mk(envMissingGov, base.Scenes...), M{}, false); ok || !strings.Contains(note, "missing on one side") {
		t.Fatalf("one-sided missing env slot must fail: ok=%v note=%q", ok, note)
	}
	scG := func(med, gpu float64) BenchScene {
		return BenchScene{Scene: "c40_battle", benchMetrics: benchMetrics{MedianMS: med, GPUMedianMS: gpu, GPUNoiseMS: 0.2, NoiseMS: 0.2}}
	}
	if ok, note := applyBenchCompare(mk(env720, scG(16.0, 12.0)), mk(env720, scG(15.0, 13.0)), M{}, false); ok || !strings.Contains(note, "gpu") {
		t.Fatalf("gpu regression must fail even when frame median improved: ok=%v note=%q", ok, note)
	}
	if ok, note := applyBenchCompare(mk(env720, scG(16.0, 12.0)), mk(env720, scG(15.0, 0)), M{}, false); ok || !strings.Contains(note, "gpu_ms missing") {
		t.Fatalf("one-sided missing gpu_ms must fail: ok=%v note=%q", ok, note)
	}
	// Empty cpu/gpu metrics must omit cpu_ms/gpu_ms in JSON.
	b, err := json.Marshal(summarizeBench("t", []benchTarget{{name: "a30_sun", level: "a30"}}, []sceneAcc{{frames: []float64{16}, meds: []float64{16}, peakMB: 100}}, 118))
	if err != nil || strings.Contains(string(b), "cpu_ms") || strings.Contains(string(b), "gpu_ms") {
		t.Fatalf("empty cpu/gpu must be omitted: %s %v", b, err)
	}
}

func decodeTestQueue(q []byte) []qEntry {
	if len(q) < 4 {
		return nil
	}
	n, off := int(binary.LittleEndian.Uint16(q[:2])), 4
	out := make([]qEntry, 0, n)
	for range n {
		if off+18 > len(q) {
			break
		}
		dlen := int(binary.LittleEndian.Uint16(q[off+16 : off+18]))
		if off+18+dlen > len(q) {
			break
		}
		out = append(out, qEntry{
			Frame: le32(q, off), ID: le32(q, off+4), Kind: q[off+8], Fl: q[off+9],
			A: binary.LittleEndian.Uint16(q[off+10 : off+12]), B: le32(q, off+12),
			D: append(xbs(nil), q[off+18:off+18+dlen]...),
		})
		off += 18 + dlen
	}
	return out
}

func captureMotionBatches(bf *benchFake) *[][]qEntry {
	var batches [][]qEntry
	queueOp := byte(len(fakeOps) + 1)
	orig := bf.env.f.extra
	bf.env.f.extra = func(f *fakeXL, op byte, session, seq uint32, q []byte, reply func(byte, []byte) []byte) ([][]byte, bool) {
		if op == queueOp {
			var kept []qEntry
			for _, e := range decodeTestQueue(q) {
				if e.Kind == qkFlush || (e.Kind == qkPad && (e.Fl&(qfMask|qfRelease|qfClearMask) != 0)) {
					kept = append(kept, e)
				}
			}
			if len(kept) > 0 {
				batches = append(batches, kept)
			}
		}
		return orig(f, op, session, seq, q, reply)
	}
	return &batches
}

func TestBenchMotionScriptedAndDisable(t *testing.T) {
	bf := newBenchFake(t)
	batches := captureMotionBatches(bf)

	// --frames < 6 with --motion=true must be refused cleanly before opening console.
	bf.env.warns(2, "--frames must be >= 6", "bench", "--scenes", "a30_sun", "--samples", "1", "--frames", "5")

	code, out, errs := bf.env.run("bench", "--scenes", "a30_sun", "--samples", "1", "--frames", "12", "--json")
	if code != ExitOK {
		t.Fatalf("motion bench failed: exit %d\nstdout: %s\nstderr: %s", code, out, errs)
	}
	var got struct {
		MotionProfile string   `json:"motion_profile"`
		MotionPhases  []string `json:"motion_phases"`
	}
	if err := json.Unmarshal([]byte(out), &got); err != nil {
		t.Fatalf("bad json: %v\n%s", err, out)
	}
	wantPhases := []string{"fwd", "back", "strafe_l", "strafe_r", "pan_slow", "pan_fast"}
	if got.MotionProfile != benchMotionProfile || !reflect.DeepEqual(got.MotionPhases, wantPhases) {
		t.Fatalf("motion receipt fields = (%q, %v), want (%q, %v)", got.MotionProfile, got.MotionPhases, benchMotionProfile, wantPhases)
	}
	// Normal exit queues 6 holds + scheduled rel, then unconditional defer flushes and releases before returning (runPass restores telem_vp).
	if len(*batches) != 3 || len((*batches)[0]) != 7 ||
		len((*batches)[1]) != 1 || (*batches)[1][0].Kind != qkFlush || (*batches)[1][0].Fl != qfRel ||
		len((*batches)[2]) != 1 || (*batches)[2][0].Kind != qkPad || (*batches)[2][0].Frame != 0 || (*batches)[2][0].Fl != qfRel|qfRelease {
		t.Fatalf("unexpected normal motion batches: %+v", *batches)
	}
	b0 := (*batches)[0]
	wantRaw := [6][3]int16{
		{0, 32767, 0}, {0, -32767, 0}, {-32767, 0, 0},
		{32767, 0, 0}, {0, 0, int16(math.Round(0.35 * 32767))}, {0, 0, -32767},
	}
	for i := range 6 {
		e := b0[i]
		if e.Frame != uint32(1+i*2) || e.Fl != qfRel|qfMask || e.A != 0 || e.B != 2 || len(e.D) != 18 {
			t.Fatalf("phase %d bad entry: %+v", i, e)
		}
		lx := int16(binary.LittleEndian.Uint16(e.D[10:12]))
		ly := int16(binary.LittleEndian.Uint16(e.D[12:14]))
		rx := int16(binary.LittleEndian.Uint16(e.D[14:16]))
		if [3]int16{lx, ly, rx} != wantRaw[i] {
			t.Fatalf("phase %d sticks = %v, want %v", i, [3]int16{lx, ly, rx}, wantRaw[i])
		}
	}
	if rel := b0[6]; rel.Frame != 13 || rel.Fl != qfRel|qfRelease || rel.A != 0 {
		t.Fatalf("release entry = %+v, want Frame=13 Fl=qfRel|qfRelease A=0", rel)
	}

	*batches = nil
	code, out, errs = bf.env.run("bench", "--scenes", "a30_sun", "--samples", "1", "--frames", "5", "--motion=false", "--json")
	if code != ExitOK {
		t.Fatalf("static bench failed: exit %d\nstdout: %s\nstderr: %s", code, out, errs)
	}
	if len(*batches) != 0 {
		t.Fatalf("--motion=false queued %d motion batches, want 0", len(*batches))
	}
	if strings.Contains(out, "motion_profile") || strings.Contains(out, "motion_phases") {
		t.Fatalf("--motion=false must omit motion fields, got:\n%s", out)
	}

	// Mid-PullRing failure while motion entries are still pending must flush the queue BEFORE release+unmask.
	*batches = nil
	spullOp := byte(len(fakeOps) + 6)
	origExtra := bf.env.f.extra
	bf.env.f.extra = func(f *fakeXL, op byte, session, seq uint32, q []byte, reply func(byte, []byte) []byte) ([][]byte, bool) {
		if op == spullOp && len(*batches) >= 1 { // fail on first real PullRing after motion batch is queued
			return [][]byte{reply(op, put32(nil, 0x04))}, true
		}
		return origExtra(f, op, session, seq, q, reply)
	}
	code, _, _ = bf.env.run("bench", "--scenes", "a30_sun", "--samples", "1", "--frames", "12", "--json")
	bf.env.f.extra = origExtra
	if code == ExitOK {
		t.Fatal("expected error exit on mid-PullRing failure")
	}
	if len(*batches) != 3 || (*batches)[1][0].Kind != qkFlush || (*batches)[2][0].Fl != qfRel|qfRelease {
		t.Fatalf("mid-PullRing error must flush before qfRelease, got %+v", *batches)
	}
}

func TestBenchVPadExclusiveAndGodMode(t *testing.T) {
	bf := newBenchFake(t)
	var seenDuringLoad [2]byte
	bf.fq.onScene = func(fq *fakeQ, e qEntry) {
		seenDuringLoad = [2]byte{bf.env.f.mem[0x218], bf.env.f.mem[0x219]}
	}
	code, out, errs := bf.env.run("bench", "--scenes", "a30_sun,b30_battle", "--samples", "1", "--frames", "6", "--json")
	if code != ExitOK {
		t.Fatalf("bench failed: exit %d\nstdout: %s\nstderr: %s", code, out, errs)
	}
	if seenDuringLoad != ([2]byte{0x0F, 0x0F}) {
		t.Fatalf("telem_vp during SceneLoad = %x, want 0f0f", seenDuringLoad)
	}
	if got := [2]byte{bf.env.f.mem[0x218], bf.env.f.mem[0x219]}; got != ([2]byte{0x00, 0x00}) {
		t.Fatalf("telem_vp after exit = %x, want 0000", got)
	}
	var rec struct {
		VPadExclusive bool `json:"vpad_exclusive"`
		GodMode       bool `json:"god_mode"`
	}
	if err := json.Unmarshal([]byte(out), &rec); err != nil || !rec.VPadExclusive || !rec.GodMode {
		t.Fatalf("receipt flags = %+v (err=%v), want vpad_exclusive=true god_mode=true", rec, err)
	}

	// Mid-bench failure (god-on refused) must still restore telem_vp to {0x00, 0x00}.
	p := filepath.Join(bf.dataDir, "toggles.tsv")
	b, _ := os.ReadFile(p)
	_ = os.WriteFile(p, []byte(strings.Replace(string(b), hex32(benchGodAddr), hex32(fakeBase+0x800), 1)), 0o644)
	code, _, _ = bf.env.run("bench", "--scenes", "a30_sun", "--samples", "1", "--frames", "6", "--json")
	if code == ExitOK {
		t.Fatal("expected error exit on god failure")
	}
	if got := [2]byte{bf.env.f.mem[0x218], bf.env.f.mem[0x219]}; got != ([2]byte{0x00, 0x00}) {
		t.Fatalf("telem_vp after error = %x, want 0000", got)
	}
}
