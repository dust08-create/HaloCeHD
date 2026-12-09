package main

import (
	"bytes"
	"errors"
	"hash/crc32"
	"math/rand"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

// These tests run the real client (jobs, the put and get engines, the bundle writer and parser)
// against the fake console of fake_test.go over loopback, with datagrams lost in both directions.

func testSession(t *testing.T, f *fakeXL) *Session {
	t.Setenv("XBX_AGENT", t.TempDir())
	x := testXL(t, f)
	h, _, err := x.Hello(dl(2 * time.Second))
	if err != nil {
		t.Fatal(err)
	}
	tm, err := loadTimings()
	if err != nil {
		t.Fatal(err)
	}
	return &Session{X: x, Timeout: 5 * time.Second, Deadline: dl(5 * time.Second), Hello: h, Bulk: testBulkCfg(t), Timings: tm}
}

func randBytes(seed int64, n int) []byte {
	b := make([]byte, n)
	rand.New(rand.NewSource(seed)).Read(b)
	return b
}

func localTree(t *testing.T, files map[string][]byte) []PutFile {
	dir := t.TempDir()
	var out []PutFile
	for n, d := range files {
		p := filepath.Join(dir, filepath.FromSlash(n))
		os.MkdirAll(filepath.Dir(p), 0o755)
		if err := os.WriteFile(p, d, 0o644); err != nil {
			t.Fatal(err)
		}
		out = append(out, PutFile{Local: p, Remote: n, Size: int64(len(d)), CRC: crc32.ChecksumIEEE(d)})
	}
	return out
}

func lossy(f *fakeXL, reqEvery, repEvery int64) {
	f.dropReq = func(n int64) bool { return n%reqEvery == 3 }
	f.dropRep = func(n int64) bool { return n%repEvery == 7 }
}

func TestPutGetBundleWithLoss(t *testing.T) {
	f := newFakeXL(t)
	s := testSession(t, f)
	want := map[string][]byte{
		"xlt/big.bin":      randBytes(1, 300_000),
		"xlt/sub/a.txt":    []byte("hello bulk world"),
		"xlt/sub/zero.bin": {},
		"xlt/c.bin":        randBytes(3, 5001),
	}
	files := localTree(t, want)
	lossy(f, 10, 10)
	res, err := s.PutFiles(files, false)
	if err != nil {
		t.Fatal(err)
	}
	if res.Files != 4 || res.Stats.Resent == 0 {
		t.Fatalf("put %+v: the loss injection must have caused resends", res)
	}
	for n, d := range want {
		if !bytes.Equal(f.files[n], d) {
			t.Fatalf("%s differs on the console after the put", n)
		}
	}
	// and back
	out := t.TempDir()
	dest := map[string]string{}
	var names []string
	for n := range want {
		dest[n] = filepath.Join(out, filepath.FromSlash(n))
		names = append(names, n)
	}
	g, err := s.GetFiles(names, dest, false)
	if err != nil {
		t.Fatal(err)
	}
	if len(g.Files) != 4 || g.Stats.Resent == 0 {
		t.Fatalf("get %+v: expected resends under loss", g.Stats)
	}
	for n, d := range want {
		got, err := os.ReadFile(dest[n])
		if err != nil || !bytes.Equal(got, d) {
			t.Fatalf("%s differs after the get (%v)", n, err)
		}
	}
	if m, _ := filepath.Glob(filepath.Join(out, "*", "*.xbxpart")); len(m) != 0 {
		t.Fatalf("part files left behind: %v", m)
	}
}

func TestPutBadCRCRefusedLeavesOldFile(t *testing.T) {
	f := newFakeXL(t)
	s := testSession(t, f)
	f.files["dev.xbe"] = []byte("OLD IMAGE")
	data := randBytes(5, 20_000)
	files := localTree(t, map[string][]byte{"dev.xbe": data, "other.bin": []byte("x")})
	for i := range files {
		if files[i].Remote == "dev.xbe" {
			files[i].CRC ^= 1 // the crc the console must check is wrong: a corrupt upload
		}
	}
	_, err := s.PutFiles(files, false)
	var je *JobError
	if !errors.As(err, &je) || je.Status != stCRC {
		t.Fatalf("want a crc refusal, got %v", err)
	}
	if string(f.files["dev.xbe"]) != "OLD IMAGE" {
		t.Fatal("a refused upload must leave the old image")
	}
	if _, ok := f.files["other.bin"]; ok {
		t.Fatal("the bundle is all or nothing in the fake; nothing may be written after a crc failure")
	}
	// the same with a byte flipped on the wire
	f.corrupt.Store(true)
	files = localTree(t, map[string][]byte{"dev.xbe": data})
	_, err = s.PutFiles(files, false)
	if !errors.As(err, &je) || je.Status != stCRC || string(f.files["dev.xbe"]) != "OLD IMAGE" {
		t.Fatalf("corrupt in flight: %v / %q", err, f.files["dev.xbe"])
	}
}

func TestPutResumeContinuesJob(t *testing.T) {
	f := newFakeXL(t)
	s := testSession(t, f)
	s.Bulk.Stall = 400 * time.Millisecond
	data := randBytes(9, 400_000) // 313 blocks
	files := localTree(t, map[string][]byte{"big.bin": data})
	// the "process" dies after 100 blocks: from then on no block reaches the console
	f.stallPut = func(b int) bool { return b >= 100 }
	_, err := s.PutFiles(files, true)
	if !errors.Is(err, errTimeout) {
		t.Fatalf("a put that makes no progress ends as a timeout, got %v", err)
	}
	if loadPutState() == nil {
		t.Fatal("the interrupted put must leave its resume record")
	}
	stored := f.putBlks.Load()
	if stored < 90 || stored > 140 {
		t.Fatalf("expected about 100 blocks stored, got %d", stored)
	}
	f.stallPut = nil
	s2 := testSession2(t, f, s) // a new process: new socket, new session
	res, err := s2.PutFiles(files, true)
	if err != nil {
		t.Fatal(err)
	}
	if !res.Resumed {
		t.Fatal("the console still held the job: the second run must continue it")
	}
	if more := f.putBlks.Load() - stored; more > 313-int64(stored)+40 {
		t.Fatalf("the resumed run sent %d blocks; only %d were missing", more, 313-stored)
	}
	if !bytes.Equal(f.files["big.bin"], data) {
		t.Fatal("the resumed put did not produce the file")
	}
	if loadPutState() != nil {
		t.Fatal("a finished put clears its resume record")
	}
}

// testSession2 is another process talking to the same console (same agent folder).
func testSession2(t *testing.T, f *fakeXL, like *Session) *Session {
	x := testXL(t, f)
	h, _, err := x.Hello(dl(2 * time.Second))
	if err != nil {
		t.Fatal(err)
	}
	return &Session{X: x, Timeout: 5 * time.Second, Hello: h, Bulk: like.Bulk, Timings: like.Timings}
}

func TestResumeSkipsIdentical(t *testing.T) {
	f := newFakeXL(t)
	s := testSession(t, f)
	files := localTree(t, map[string][]byte{"a.bin": randBytes(1, 3000), "b.bin": randBytes(2, 3000)})
	if _, err := s.PutFiles(files, false); err != nil {
		t.Fatal(err)
	}
	jobs := f.execs.Load()
	res, err := s.PutFiles(files, true)
	if err != nil || res.Files != 0 || len(res.Skipped) != 2 {
		t.Fatalf("unchanged files must be skipped: %+v %v", res, err)
	}
	_ = jobs
	// one changed: only it goes
	files[0].CRC ^= 1
	files[0].Size += 0
	res, err = s.PutFiles(files[:1], true)
	var je *JobError
	if !errors.As(err, &je) {
		t.Fatalf("a changed file is sent (and the wrong crc refused here): %+v %v", res, err)
	}
	// get --resume skips identical local copies
	out := t.TempDir()
	dest := map[string]string{"a.bin": filepath.Join(out, "a.bin"), "b.bin": filepath.Join(out, "b.bin")}
	if _, err := s.GetFiles([]string{"a.bin", "b.bin"}, dest, false); err != nil {
		t.Fatal(err)
	}
	g, err := s.GetFiles([]string{"a.bin", "b.bin"}, dest, true)
	if err != nil || len(g.Files) != 0 || len(g.Skipped) != 2 {
		t.Fatalf("get --resume must skip identical files: %+v %v", g, err)
	}
	os.WriteFile(dest["a.bin"], []byte("damaged"), 0o644)
	g, err = s.GetFiles([]string{"a.bin", "b.bin"}, dest, true)
	if err != nil || len(g.Files) != 1 || len(g.Skipped) != 1 {
		t.Fatalf("get --resume must fetch the damaged one only: %+v %v", g, err)
	}
}

func TestGetMissingAndProtected(t *testing.T) {
	f := newFakeXL(t)
	s := testSession(t, f)
	_, err := s.GetFiles([]string{"nope.bin"}, map[string]string{"nope.bin": filepath.Join(t.TempDir(), "x")}, false)
	var je *JobError
	if !errors.As(err, &je) || !je.notFound() {
		t.Fatalf("want file-not-found, got %v", err)
	}
	f.files["dev.xbe"] = []byte("x")
	err = s.Rm("dev.xbe", false, dl(time.Second))
	if !errors.As(err, &je) || je.Status != stProt {
		t.Fatalf("rm of dev.xbe must be refused as protected: %v", err)
	}
}

func TestJobIDsUnique(t *testing.T) {
	a := jobID()
	b := jobID()
	if a == b || a == 0 {
		t.Fatal("ids repeat")
	}
	// a new process: the counter starts again from the clock, never from the same value
	jobSeq.Store(0)
	time.Sleep(3 * time.Millisecond)
	c := jobID()
	if c == a || c == b || c <= b {
		t.Fatalf("back-to-back commands must not reuse ids: %d %d %d", a, b, c)
	}
}

func TestLsWalkRmDfHash(t *testing.T) {
	f := newFakeXL(t)
	s := testSession(t, f)
	for n, d := range map[string]string{"xlt/a.bin": "aaa", "xlt/sub/b.bin": "bbbb", "root.txt": "r"} {
		f.files[n] = []byte(d)
	}
	es, err := s.Walk("", dl(2*time.Second))
	if err != nil || len(es) != 5 {
		t.Fatalf("walk: %v %v", es, err)
	}
	if es[0].Path != "root.txt" || es[1].Path != "xlt" || !es[1].Dir || es[4].Path != "xlt/sub/b.bin" || es[4].Size != 4 {
		t.Fatalf("walk order / fields: %+v", es)
	}
	if d, err := s.IsDir("xlt", dl(time.Second)); !d || err != nil {
		t.Fatalf("isdir folder: %v %v", d, err)
	}
	if d, err := s.IsDir("root.txt", dl(time.Second)); d || err != nil {
		t.Fatalf("isdir file: %v %v", d, err)
	}
	crc, size, ok, err := s.HashIf("xlt/a.bin", dl(time.Second))
	if err != nil || !ok || size != 3 || crc != crc32.ChecksumIEEE([]byte("aaa")) {
		t.Fatalf("hash %08x %d %v %v", crc, size, ok, err)
	}
	if _, _, ok, err := s.HashIf("missing", dl(time.Second)); ok || err != nil {
		t.Fatalf("a missing file is (false, nil): %v %v", ok, err)
	}
	free, total, err := s.Df(dl(time.Second))
	if err != nil || free != 1<<30 || total != 8<<30 {
		t.Fatalf("df %d %d %v", free, total, err)
	}
	if err := s.Rm("xlt/a.bin", false, dl(time.Second)); err != nil {
		t.Fatal(err)
	}
	if _, ok := f.files["xlt/a.bin"]; ok {
		t.Fatal("rm did not delete")
	}
}

// ls pages: more entries than one 1200-byte result.
func TestLsPaging(t *testing.T) {
	f := newFakeXL(t)
	s := testSession(t, f)
	for i := 0; i < 150; i++ {
		f.files["dir/file_with_a_long_name_"+strings.Repeat("x", 10)+string(rune('a'+i%26))+string(rune('a'+i/26))+".bin"] = []byte{1}
	}
	es, err := s.Ls("dir", dl(2*time.Second))
	if err != nil || len(es) != 150 {
		t.Fatalf("paged listing returned %d entries (%v)", len(es), err)
	}
}

func TestSmallWindowStillCompletes(t *testing.T) {
	f := newFakeXL(t)
	s := testSession(t, f)
	s.Bulk.Inflight, s.Bulk.Refill, s.Bulk.ReqBlocks, s.Bulk.WinInit, s.Bulk.WinMax = 6, 3, 2, 8, 24
	d := randBytes(4, 90_000)
	f.files["g.bin"] = d
	dest := filepath.Join(t.TempDir(), "g.bin")
	lossy(f, 1000, 9)
	if _, err := s.GetFiles([]string{"g.bin"}, map[string]string{"g.bin": dest}, false); err != nil {
		t.Fatal(err)
	}
	if got, _ := os.ReadFile(dest); !bytes.Equal(got, d) {
		t.Fatal("content differs")
	}
}

// ram capture: pipelined peeks over a range that ends in unreadable memory: the readable part
// is exact, the rest is a hole, reported.
func TestRamCaptureHoles(t *testing.T) {
	f := newFakeXL(t)
	for i := range f.mem {
		f.mem[i] = byte(i*3 + 1)
	}
	s := testSession(t, f)
	s.Bulk.RamPiece, s.Bulk.RamInfl = 300, 8
	lossy(f, 20, 20)
	path := filepath.Join(t.TempDir(), "r.bin")
	fl, err := os.Create(path)
	if err != nil {
		t.Fatal(err)
	}
	defer fl.Close()
	// 0x800 before the readable window, 0x1000 inside: the first 0x800 bytes are a hole... no: start inside
	addr := uint32(fakeBase + 0x100)
	n := 0x1000 // runs 0x100 past the end of the fake's memory
	rep, err := s.X.capture(addr, n, s.Bulk, fl, 5*time.Second)
	if err != nil {
		t.Fatal(err)
	}
	if len(rep.Holes) == 0 {
		t.Fatalf("the range runs past readable memory: expected a hole, got none")
	}
	got, _ := os.ReadFile(path)
	if len(got) != n || !bytes.Equal(got[:0xF00], f.mem[0x100:0x1000]) {
		t.Fatalf("captured %d bytes; the readable part differs", len(got))
	}
	h := rep.Holes[len(rep.Holes)-1]
	if h.Lo != fakeBase+0x1000 || h.Hi != addr+uint32(n) {
		t.Fatalf("hole %+v", h)
	}
	if rep.Resent == 0 {
		t.Fatal("loss injection must have caused resends")
	}
}

var _ = atomic.Int64{}

// --fault crc and --fault abort=N, the self-tests of the hardware proofs, work against the fake.
func TestFaultFlags(t *testing.T) {
	f := newFakeXL(t)
	s := testSession(t, f)
	f.files["dev.xbe"] = []byte("OLD")
	data := randBytes(11, 200_000)
	files := localTree(t, map[string][]byte{"dev.xbe": data})
	if err := parseFault("crc"); err != nil {
		t.Fatal(err)
	}
	_, err := s.PutFiles(files, true)
	parseFault("")
	var je *JobError
	if !errors.As(err, &je) || je.Status != stCRC || string(f.files["dev.xbe"]) != "OLD" {
		t.Fatalf("--fault crc must be refused by the console: %v", err)
	}
	if err := parseFault("abort=60"); err != nil {
		t.Fatal(err)
	}
	_, err = s.PutFiles(files, true)
	parseFault("")
	if !errors.Is(err, errFault) || loadPutState() == nil {
		t.Fatalf("--fault abort: %v", err)
	}
	s2 := testSession2(t, f, s)
	res, err := s2.PutFiles(files, true)
	if err != nil || !res.Resumed || !bytes.Equal(f.files["dev.xbe"], data) {
		t.Fatalf("resume after the abort: %+v %v", res, err)
	}
	for _, bad := range []string{"abort=0", "abort=x", "crcc", "stall"} {
		if parseFault(bad) == nil {
			t.Fatalf("--fault %q must be refused", bad)
		}
	}
	parseFault("")
}

// A deploy cut off in the middle of its put is run again: the held put job is finished first
// (before any hash job: the console runs one job at a time), then the deploy goes on.
func TestCmdDeployResumesHeldPut(t *testing.T) {
	e := newCmdEnv(t)
	e.rebooting("", nil)
	e.f.files["dev.xbe"] = []byte("OLD DEV")
	e.f.files["good.xbe"] = []byte("GOOD")
	img := e.image("t630pta1", 7, "ptagent", true)
	code, out, errs := e.run("deploy", "--fault", "abort=300", "--hold", "300ms", "t630pta1")
	if code != 1 || !strings.Contains(out+errs, "stopped on purpose") || string(e.f.files["dev.xbe"]) != "OLD DEV" {
		t.Fatalf("interrupted deploy: %d %q %q", code, out, errs)
	}
	stored := e.f.putBlks.Load()
	code, out, errs = e.run("deploy", "--hold", "300ms", "t630pta1")
	if code != 0 || !strings.Contains(out, "finished the interrupted put") || !bytes.Equal(e.f.files["dev.xbe"], img) || e.f.tag != "t630pta1" {
		t.Fatalf("resumed deploy: %d\n%s\n%s", code, out, errs)
	}
	if more := e.f.putBlks.Load() - stored; more > int64(len(img)/fakeBS)-stored+60 {
		t.Fatalf("the resumed deploy sent %d blocks, only %d were missing", more, int64(len(img)/fakeBS)-stored)
	}
}

// ResumeHeld finishes a held put without being told its files (a rerun with other arguments), and
// ends a held job whose local files changed.
func TestResumeHeldWithoutFiles(t *testing.T) {
	f := newFakeXL(t)
	s := testSession(t, f)
	data := randBytes(12, 300_000)
	files := localTree(t, map[string][]byte{"halo_hd.ini": data})
	parseFault("abort=50")
	_, err := s.PutFiles(files, true)
	parseFault("")
	if !errors.Is(err, errFault) {
		t.Fatal(err)
	}
	s2 := testSession2(t, f, s)
	res, err := s2.ResumeHeld()
	if err != nil || res == nil || !res.Resumed || !bytes.Equal(f.files["halo_hd.ini"], data) {
		t.Fatalf("ResumeHeld: %+v %v", res, err)
	}
	if r, err := s2.ResumeHeld(); r != nil || err != nil {
		t.Fatalf("nothing held now: %+v %v", r, err)
	}
	// a held job whose file changed here is ended, the slot is free again
	files = localTree(t, map[string][]byte{"x.bin": randBytes(13, 300_000)})
	parseFault("abort=50")
	_, err = s.PutFiles(files, true)
	parseFault("")
	os.WriteFile(files[0].Local, []byte("changed"), 0o644)
	if _, err := s2.ResumeHeld(); err == nil || !strings.Contains(err.Error(), "was ended") && !strings.Contains(err.Error(), "not what it was") {
		t.Fatalf("changed file: %v", err)
	}
	if _, _, _, err := s2.HashIf("x.bin", dl(time.Second)); err != nil {
		t.Fatalf("the job slot must be free: %v", err)
	}
}
