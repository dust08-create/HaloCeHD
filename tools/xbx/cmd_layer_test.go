package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

// Command-layer tests: the real commands (realMain: flags, seat, symbols, exit codes, output) run
// the real client over loopback against the fake console. Nothing the tests check is stubbed.

type cmdEnv struct {
	t      *testing.T
	f      *fakeXL
	agent  string
	builds string
}

func newCmdEnv(t *testing.T) *cmdEnv {
	e := &cmdEnv{t: t, f: newFakeXL(t), agent: t.TempDir(), builds: t.TempDir()}
	t.Setenv("XBX_AGENT", e.agent)
	t.Setenv("XBX_BUILDS", e.builds)
	t.Setenv("XBX_TICKET", "")
	e.seat(true)
	linkOverride = func(port int) (net.PacketConn, linkPlan, *net.UDPAddr, *net.UDPAddr, error) {
		conn, err := net.ListenPacket("udp4", "127.0.0.1:0")
		return conn, linkPlan{CIP: loop.To4(), Conf: Config{ConsoleIP: "127.0.0.1"}}, e.f.addr(), e.f.addr(), err
	}
	t.Cleanup(func() { linkOverride = nil })
	return e
}

func (e *cmdEnv) seat(held bool) {
	p := filepath.Join(e.agent, seatFile)
	if !held {
		os.Remove(p)
		return
	}
	now := time.Now().Unix()
	b, _ := json.Marshal(Lock{Holder: "test", Ticket: "630", Taken: now, Expires: now + 3600})
	if err := os.WriteFile(p, b, 0o644); err != nil {
		e.t.Fatal(err)
	}
}

// run: xbx --ticket 630 --timeout 4s ARGS
func (e *cmdEnv) run(args ...string) (code int, out, errs string) {
	var o, er bytes.Buffer
	code = realMain(append([]string{"--ticket", "630", "--timeout", "4s"}, args...), &o, &er)
	return code, o.String(), er.String()
}

func (e *cmdEnv) nm(tag string, syms map[string]uint32) {
	var b strings.Builder
	for n, a := range syms {
		fmt.Fprintf(&b, "%08x d %s\n", a, n)
	}
	if err := os.WriteFile(filepath.Join(e.builds, tag+".nm"), []byte(b.String()), 0o644); err != nil {
		e.t.Fatal(err)
	}
}

func TestCmdToggleVerify(t *testing.T) {
	e := newCmdEnv(t)
	e.nm("tfake", map[string]uint32{"cm_req": fakeBase + 0x100, "cm_on": fakeBase + 0x104})
	// the game applies the request at the next Present: cm_on follows 120 ms later
	e.f.onPoke = func(a uint32, d []byte) {
		if a == fakeBase+0x100 {
			go func() {
				time.Sleep(120 * time.Millisecond)
				e.f.mu.Lock()
				e.f.mem[0x104] = d[0]
				e.f.mu.Unlock()
			}()
		}
	}
	if code, out, errs := e.run("toggle", "camo", "show"); code != 0 || !strings.Contains(out, "off") {
		t.Fatalf("show: %d %q %q", code, out, errs)
	}
	code, out, errs := e.run("toggle", "camo", "on")
	if code != 0 || !strings.Contains(out, "verified") {
		t.Fatalf("on: %d %q %q", code, out, errs)
	}
	if code, out, _ := e.run("toggle", "camo", "on"); code != 0 || !strings.Contains(out, "already on") || e.f.pokes.Load() != 1 {
		t.Fatalf("on again must write nothing: %d %q (%d pokes)", code, out, e.f.pokes.Load())
	}
	// a console that never applies the request: the verify fails (exit 1)
	e.f.onPoke = nil
	e.f.mem[0x104] = 0
	if code, _, errs := e.run("toggle", "camo", "on"); code != 1 || !strings.Contains(errs, "still reads") {
		t.Fatalf("an unapplied toggle must fail: %d %q", code, errs)
	}
}

func TestCmdWaitExitCodes(t *testing.T) {
	e := newCmdEnv(t)
	if code, out, errs := e.run("wait", "frame>=300", "map==b30"); code != 0 || !strings.Contains(out, "all conditions held") {
		t.Fatalf("held: %d %q %q", code, out, errs)
	}
	if code, _, errs := e.run("--timeout", "700ms", "wait", "frame>=999"); code != 1 || !strings.Contains(errs, "timed out") {
		t.Fatalf("timeout with the console answering: %d %q", code, errs)
	}
	if code, _, _ := e.run("wait", "frame~~3"); code != 2 {
		t.Fatalf("a bad condition is refused: %d", code)
	}
	// silent console: only the hello is answered
	e.f.dropReq = func(n int64) bool { return n > 1 }
	if code, _, errs := e.run("--timeout", "700ms", "wait", "frame>=300"); code != 3 {
		t.Fatalf("a silent console is exit 3: %d %q", code, errs)
	}
}

func TestCmdPokeRouting(t *testing.T) {
	e := newCmdEnv(t)
	// --code goes out as a cpoke (op 5) and shows the read-back
	code, out, errs := e.run("poke", "--code", "0x10010=hex:c3")
	if code != 0 || !strings.Contains(out, "read-back c3") || e.f.mem[0x10] != 0xC3 {
		t.Fatalf("cpoke: %d %q %q mem=%x", code, out, errs, e.f.mem[0x10])
	}
	// a plain poke into the read-only range is refused by the console (exit 1) and says use --code
	if code, out, _ := e.run("poke", "0x10810=u8:1"); code != 1 || !strings.Contains(out, "use --code") {
		t.Fatalf("read-only poke: %d %q", code, out)
	}
	if code, out, errs := e.run("poke", "0x10020=u32:0x01020304"); code != 0 || e.f.mem[0x20] != 4 || e.f.mem[0x23] != 1 {
		t.Fatalf("plain poke: %d %q %q", code, out, errs)
	}
	if code, _, _ := e.run("poke", "0x10020=u8:300"); code != 2 {
		t.Fatalf("a bad value is refused before anything is sent: %d", code)
	}
	// a poke cut off in the middle prints what was answered before the cut
	var specs []string
	for i := 0; i < 100; i++ {
		specs = append(specs, fmt.Sprintf("%#x=u8:%d", 0x10100+i, i+1))
	}
	var seen atomic.Int64
	e.f.dropReq = func(int64) bool { return seen.Add(1) > 2 } // the hello and the first datagram only
	code, _, errs = e.run(append([]string{"--timeout", "600ms", "poke"}, specs...)...)
	if code != 3 || !strings.Contains(errs, "stopped part way") || !strings.Contains(errs, "0x00010100") {
		t.Fatalf("partial poke: %d %q", code, errs)
	}
}

func TestCmdMissingNmRefused(t *testing.T) {
	e := newCmdEnv(t)
	code, _, errs := e.run("peek", "cm_on")
	if code != 2 || !strings.Contains(errs, "no symbols") {
		t.Fatalf("a symbol without the console build's .nm is refused: %d %q", code, errs)
	}
	if e.f.rx.Load() > 1 {
		t.Fatalf("nothing but the hello may be sent, console saw %d datagrams", e.f.rx.Load())
	}
	if code, out, errs := e.run("peek", "0x10000:4"); code != 0 || !strings.Contains(out, "0x00010000") {
		t.Fatalf("raw peek: %d %q %q", code, out, errs)
	}
}

func TestEveryConsoleCommandNeedsTheSeat(t *testing.T) {
	e := newCmdEnv(t)
	e.seat(false)
	dir := t.TempDir()
	loc := filepath.Join(dir, "f.bin")
	os.WriteFile(loc, []byte("x"), 0o644)
	cases := [][]string{
		{"status"}, {"peek", "0x10000"}, {"poke", "0x10000=u8:1"}, {"wait", "frame>=1"}, {"toggle", "camo", "show"}, {"reboot"},
		{"ls"}, {"rm", "a.bin"}, {"df"}, {"hash", "a.bin"}, {"put", loc, "a.bin"}, {"put", "--dry-run", loc, "a.bin"}, {"get", "a.bin", filepath.Join(dir, "o")},
		{"ram", "0x10000", "16"}, {"launch"}, {"good", "show"}, {"good", "set", "dev"}, {"link", "hello"},
	}
	for _, args := range cases {
		code, _, errs := e.run(args...)
		if code != 2 || !strings.Contains(errs, "seat") {
			t.Errorf("%v without the seat: exit %d %q", args, code, errs)
		}
	}
	if e.f.rx.Load() != 0 {
		t.Fatalf("a refused command sent %d datagrams", e.f.rx.Load())
	}
}

func TestCmdFileCommandsEndToEnd(t *testing.T) {
	e := newCmdEnv(t)
	dir := t.TempDir()
	data := randBytes(21, 120_000)
	loc := filepath.Join(dir, "up.bin")
	os.WriteFile(loc, data, 0o644)
	lossy(e.f, 25, 25)
	code, out, errs := e.run("put", loc, "xlt/up.bin")
	if code != 0 || !strings.Contains(out, "MB/s") || !bytes.Equal(e.f.files["xlt/up.bin"], data) {
		t.Fatalf("put: %d %q %q", code, out, errs)
	}
	if code, out, _ := e.run("put", "--resume", loc, "xlt/up.bin"); code != 0 || !strings.Contains(out, "nothing to send") {
		t.Fatalf("put --resume of identical: %d %q", code, out)
	}
	if code, out, _ := e.run("put", "--dry-run", dir, "xlt/dir"); code != 0 || !strings.Contains(out, "xlt/dir/up.bin") || !strings.Contains(out, "nothing sent") {
		t.Fatalf("dry run: %d %q", code, out)
	}
	if code, out, _ := e.run("ls", "-R", "xlt"); code != 0 || !strings.Contains(out, "xlt/up.bin") {
		t.Fatalf("ls: %d %q", code, out)
	}
	if code, out, _ := e.run("hash", "--against", loc, "xlt/up.bin"); code != 0 || !strings.Contains(out, "same as") {
		t.Fatalf("hash: %d %q", code, out)
	}
	os.WriteFile(loc, []byte("different"), 0o644)
	if code, out, _ := e.run("hash", "--against", loc, "xlt/up.bin"); code != 1 || !strings.Contains(out, "DIFFERS") {
		t.Fatalf("hash differs: %d %q", code, out)
	}
	back := filepath.Join(dir, "back.bin")
	if code, out, errs := e.run("get", "xlt/up.bin", back); code != 0 {
		t.Fatalf("get: %d %q %q", code, out, errs)
	}
	if got, _ := os.ReadFile(back); !bytes.Equal(got, data) {
		t.Fatal("downloaded file differs")
	}
	if code, out, errs := e.run("get", "xlt", filepath.Join(dir, "tree")); code != 0 {
		t.Fatalf("get folder: %d %q %q", code, out, errs)
	}
	if got, _ := os.ReadFile(filepath.Join(dir, "tree", "up.bin")); !bytes.Equal(got, data) {
		t.Fatal("folder download differs")
	}
	if code, out, _ := e.run("df"); code != 0 || !strings.Contains(out, "1024.0 MiB") {
		t.Fatalf("df: %d %q", code, out)
	}
	if code, out, _ := e.run("rm", "-r", "xlt"); code != 0 || len(e.f.files) != 0 {
		t.Fatalf("rm -r: %d %q files=%d", code, out, len(e.f.files))
	}
	e.f.files["dev.xbe"] = []byte("x")
	if code, out, _ := e.run("rm", "dev.xbe"); code != 1 || !strings.Contains(out, "protected") {
		t.Fatalf("rm of a protected name: %d %q", code, out)
	}
	if code, _, _ := e.run("put", loc, "../x"); code != 2 {
		t.Fatalf("a bad remote name is refused: %d", code)
	}
}

func TestCmdRamAndHelp(t *testing.T) {
	e := newCmdEnv(t)
	for i := range e.f.mem {
		e.f.mem[i] = byte(i)
	}
	out := filepath.Join(t.TempDir(), "r.bin")
	code, text, errs := e.run("ram", "--out", out, "0x10000", "0x400")
	if code != 0 || !strings.Contains(text, "MB/s") {
		t.Fatalf("ram: %d %q %q", code, text, errs)
	}
	if got, _ := os.ReadFile(out); !bytes.Equal(got, e.f.mem[:0x400]) {
		t.Fatal("capture differs")
	}
	if code, _, _ := e.run("ram", "0x10000", "0"); code != 2 {
		t.Fatalf("a zero length is refused: %d", code)
	}
	// every new command has help with usage, example and exit codes
	for _, c := range []string{"ls", "rm", "df", "hash", "put", "get", "ram", "deploy", "launch", "good show", "good set"} {
		var o, er bytes.Buffer
		if code := realMain(append([]string{"help"}, strings.Fields(c)...), &o, &er); code != 0 {
			t.Fatalf("help %s: %d", c, code)
		}
		h := o.String()
		if !strings.Contains(h, "Usage:") || !strings.Contains(h, "Example") || !strings.Contains(h, "Exit codes") {
			t.Errorf("help of %q lacks usage, example or exit codes:\n%s", c, h)
		}
	}
}

// ---- deploy

func (e *cmdEnv) image(tag string, seed int64, flavour string, telem bool) []byte {
	img := append([]byte("TAG:"+tag+"\n"), randBytes(seed, 1_300_000)...)
	os.WriteFile(filepath.Join(e.builds, tag+".xbe"), img, 0o644)
	meta, _ := json.Marshal(map[string]any{"tag": tag, "dirty": false, "flags": map[string]any{"telem": telem, "agent": telem, "flavour": flavour}})
	os.WriteFile(filepath.Join(e.builds, tag+".json"), meta, 0o644)
	return img
}

// a console that reboots: silent for 300 ms, then the build whose tag the new dev.xbe carries
func (e *cmdEnv) rebooting(asTag string) {
	e.f.onBoot = func(f *fakeXL) {
		f.down.Store(true)
		time.Sleep(300 * time.Millisecond)
		f.mu.Lock()
		f.boot++
		f.sess = map[uint32]*fakeSess{}
		if asTag != "" {
			f.tag = asTag
		} else if d := f.files["dev.xbe"]; bytes.HasPrefix(d, []byte("TAG:")) {
			f.tag = strings.SplitN(string(d[4:]), "\n", 2)[0]
		}
		f.mu.Unlock()
		f.down.Store(false)
	}
}

func TestCmdDeployChain(t *testing.T) {
	e := newCmdEnv(t)
	e.rebooting("")
	e.f.files["dev.xbe"] = []byte("OLD DEV")
	e.f.files["good.xbe"] = []byte("GOOD")
	img1 := e.image("t630pta1", 1, "ptagent", true)
	code, out, errs := e.run("deploy", "--hold", "400ms", "t630pta1")
	if code != 0 || !strings.Contains(out, "promoted") || !bytes.Equal(e.f.files["dev.xbe"], img1) || e.f.reboots.Load() != 1 || e.f.tag != "t630pta1" {
		t.Fatalf("deploy: %d\n%s\n%s", code, out, errs)
	}
	if string(e.f.files["good.xbe"]) != "GOOD" {
		t.Fatal("the old dev.xbe was not a recorded healthy build: good.xbe must stay")
	}
	for _, step := range []string{"hash", "put", "boot", "hold"} {
		if !strings.Contains(out, step) {
			t.Errorf("no %q timing in the report: %s", step, out)
		}
	}
	// again: nothing changed, nothing sent, no reboot
	jobs := e.f.putBlks.Load()
	code, out, errs = e.run("deploy", "--hold", "400ms", "t630pta1")
	if code != 0 || !strings.Contains(out, "unchanged") || e.f.reboots.Load() != 1 || e.f.putBlks.Load() != jobs {
		t.Fatalf("unchanged deploy: %d %q %q (reboots %d)", code, out, errs, e.f.reboots.Load())
	}
	// a second build: the old dev.xbe (a recorded healthy build) is kept as good.xbe first
	img2 := e.image("t630pta2", 2, "ptagent", true)
	if code, out, errs = e.run("deploy", "--hold", "400ms", "t630pta2"); code != 0 {
		t.Fatalf("deploy 2: %d %q %q", code, out, errs)
	}
	if !bytes.Equal(e.f.files["good.xbe"], img1) || !bytes.Equal(e.f.files["dev.xbe"], img2) || e.f.reboots.Load() != 2 {
		t.Fatal("good.xbe must hold the previous healthy build and dev.xbe the new one")
	}
	if code, out, _ := e.run("good", "show"); code != 0 || !strings.Contains(out, "t630pta1") || !strings.Contains(out, "t630pta2") {
		t.Fatalf("good show: %d %q", code, out)
	}
	// a corrupt upload is refused by the console and leaves the old image in place; nothing boots
	e.image("t630pta3", 3, "ptagent", true)
	e.f.corrupt.Store(true)
	code, out, errs = e.run("deploy", "--hold", "400ms", "t630pta3")
	if code != 1 || !strings.Contains(out+errs, "crc mismatch") || !bytes.Equal(e.f.files["dev.xbe"], img2) || e.f.reboots.Load() != 2 {
		t.Fatalf("corrupt upload: %d\n%s\n%s", code, out, errs)
	}
	// the interrupted deploy is simply run again
	if code, out, errs = e.run("deploy", "--hold", "400ms", "t630pta3"); code != 0 || e.f.tag != "t630pta3" {
		t.Fatalf("rerun: %d %q %q", code, out, errs)
	}
	// good set dev: dev.xbe (t630pta3, healthy) becomes good.xbe, verified
	if code, out, errs = e.run("good", "set", "dev"); code != 0 || !bytes.Equal(e.f.files["good.xbe"], e.f.files["dev.xbe"]) {
		t.Fatalf("good set dev: %d %q %q", code, out, errs)
	}
}

func TestCmdDeployRefusals(t *testing.T) {
	e := newCmdEnv(t)
	e.rebooting("")
	e.image("t630rel", 4, "release", false)
	if code, _, errs := e.run("deploy", "t630rel"); code != 2 || !strings.Contains(errs, "no xl link") {
		t.Fatalf("a release build must be refused: %d %q", code, errs)
	}
	if code, _, _ := e.run("deploy", "tnone"); code != 2 {
		t.Fatalf("a missing image is refused: %d", code)
	}
	e.image("t630pta1", 1, "ptagent", true)
	if code, _, errs := e.run("deploy", "t630pta1"); code != 2 || !strings.Contains(errs, "fall back") || e.f.putBlks.Load() != 0 {
		t.Fatalf("no good.xbe: refused before anything is sent: %d %q", code, errs)
	}
	// the wrong tag after the boot: the boot guard fell back
	e.f.files["good.xbe"] = []byte("GOOD")
	e.rebooting("some-other-build")
	if code, out, errs := e.run("deploy", "--hold", "300ms", "t630pta1"); code != 1 || !strings.Contains(out+errs, "some-other-build") {
		t.Fatalf("wrong tag after the boot: %d %q %q", code, out, errs)
	}
}

func TestCmdLaunch(t *testing.T) {
	e := newCmdEnv(t)
	e.rebooting("tfake2")
	code, out, errs := e.run("launch")
	if code != 0 || !strings.Contains(out, "tfake2") || e.f.reboots.Load() != 1 {
		t.Fatalf("launch: %d %q %q", code, out, errs)
	}
	e.rebooting("tfake3")
	if code, _, errs := e.run("launch", "--tag", "wanted"); code != 1 || !strings.Contains(errs, "tfake3") {
		t.Fatalf("launch --tag with another build: %d %q", code, errs)
	}
}
