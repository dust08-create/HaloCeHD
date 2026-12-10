package main

import (
	"bytes"
	"encoding/binary"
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
	code, out, errs := e.run("put", loc, "h720dev/xbx/xlt/up.bin")
	if code != 0 || !strings.Contains(out, "MB/s") || !bytes.Equal(e.f.files["h720dev/xbx/xlt/up.bin"], data) {
		t.Fatalf("put: %d %q %q", code, out, errs)
	}
	if code, out, _ := e.run("put", "--resume", loc, "h720dev/xbx/xlt/up.bin"); code != 0 || !strings.Contains(out, "nothing to send") {
		t.Fatalf("put --resume of identical: %d %q", code, out)
	}
	if code, out, _ := e.run("put", "--dry-run", dir, "h720dev/xbx/xlt/dir"); code != 0 || !strings.Contains(out, "h720dev/xbx/xlt/dir/up.bin") || !strings.Contains(out, "nothing sent") {
		t.Fatalf("dry run: %d %q", code, out)
	}
	if code, out, _ := e.run("ls", "-R", "h720dev/xbx/xlt"); code != 0 || !strings.Contains(out, "h720dev/xbx/xlt/up.bin") {
		t.Fatalf("ls: %d %q", code, out)
	}
	if code, out, _ := e.run("hash", "--against", loc, "h720dev/xbx/xlt/up.bin"); code != 0 || !strings.Contains(out, "same as") {
		t.Fatalf("hash: %d %q", code, out)
	}
	os.WriteFile(loc, []byte("different"), 0o644)
	if code, out, _ := e.run("hash", "--against", loc, "h720dev/xbx/xlt/up.bin"); code != 1 || !strings.Contains(out, "DIFFERS") {
		t.Fatalf("hash differs: %d %q", code, out)
	}
	back := filepath.Join(dir, "back.bin")
	if code, out, errs := e.run("get", "h720dev/xbx/xlt/up.bin", back); code != 0 {
		t.Fatalf("get: %d %q %q", code, out, errs)
	}
	if got, _ := os.ReadFile(back); !bytes.Equal(got, data) {
		t.Fatal("downloaded file differs")
	}
	if code, out, errs := e.run("get", "h720dev/xbx/xlt", filepath.Join(dir, "tree")); code != 0 {
		t.Fatalf("get folder: %d %q %q", code, out, errs)
	}
	if got, _ := os.ReadFile(filepath.Join(dir, "tree", "up.bin")); !bytes.Equal(got, data) {
		t.Fatal("folder download differs")
	}
	if code, out, _ := e.run("df"); code != 0 || !strings.Contains(out, "1024.0 MiB") {
		t.Fatalf("df: %d %q", code, out)
	}
	if code, out, _ := e.run("rm", "-r", "h720dev/xbx/xlt"); code != 0 || len(e.f.files) != 0 {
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
	os.WriteFile(filepath.Join(e.builds, tag+".nm"), []byte("00417000 T main_"+tag+"\n"), 0o644)
	return img
}

// a console that reboots: silent for 300 ms, then the build whose tag the booted file carries
// (dev.xbe for a reboot, the named file for a launch), the guard's record naming the attempt
// pending at its first Present. asTag overrides the tag (a fallback boot); after is run once the
// new boot is up (an unplanned second reboot, for instance).
func (e *cmdEnv) rebooting(asTag string, after func(f *fakeXL)) {
	e.f.onBoot = func(f *fakeXL, file string) {
		if file == "" {
			file = "dev.xbe"
		}
		f.down.Store(true)
		time.Sleep(300 * time.Millisecond)
		f.mu.Lock()
		f.boot++
		f.sess = map[uint32]*fakeSess{}
		tag := "?"
		if d := f.files[file]; bytes.HasPrefix(d, []byte("TAG:")) {
			tag = strings.SplitN(string(d[4:]), "\n", 2)[0]
		}
		if asTag != "" {
			tag = asTag
		}
		f.tag = tag
		f.mu.Unlock()
		f.setRec(file+"|"+tag, 1, 4, "")
		f.down.Store(false)
		if after != nil {
			after(f)
		}
	}
}

func TestCmdDeployTrialChain(t *testing.T) {
	e := newCmdEnv(t)
	e.rebooting("", nil)
	e.f.files["dev.xbe"] = []byte("OLD DEV")
	e.f.files["good.xbe"] = []byte("GOOD")
	img1 := e.image("t630pta1", 1, "ptagent", true)
	code, out, errs := e.run("deploy", "--hold", "400ms", "t630pta1")
	if code != 0 || !strings.Contains(out, "promoted") || !bytes.Equal(e.f.files["dev.xbe"], img1) || e.f.reboots.Load() != 1 || e.f.tag != "t630pta1" {
		t.Fatalf("deploy: %d\n%s\n%s", code, out, errs)
	}
	if _, there := e.f.files["test.xbe"]; there {
		t.Fatal("test.xbe was renamed to dev.xbe: it must be gone")
	}
	if string(e.f.files["good.xbe"]) != "GOOD" {
		t.Fatal("the old dev.xbe is not a known image: good.xbe must stay")
	}
	for _, step := range []string{"hash", "put", "boot", "hold", "promote"} {
		if !strings.Contains(out, step) {
			t.Errorf("no %q timing in the report: %s", step, out)
		}
	}
	// again: nothing changed, nothing sent, no reboot
	blocks := e.f.putBlks.Load()
	if code, out, errs = e.run("deploy", "--hold", "400ms", "t630pta1"); code != 0 || !strings.Contains(out, "unchanged") || e.f.reboots.Load() != 1 || e.f.putBlks.Load() != blocks {
		t.Fatalf("unchanged deploy: %d %q %q (reboots %d)", code, out, errs, e.f.reboots.Load())
	}
	// second build: even with t630pta1 marked healthy it does NOT become good.xbe (#663)
	e.f.setRec("test.xbe|t630pta1", 0, bgHealthy, "")
	img2 := e.image("t630pta2", 2, "ptagent", true)
	if code, out, errs = e.run("deploy", "--hold", "400ms", "t630pta2"); code != 0 {
		t.Fatalf("deploy 2: %d %q %q", code, out, errs)
	}
	if string(e.f.files["good.xbe"]) != "GOOD" || bytes.Equal(e.f.files["good.xbe"], img1) || !bytes.Equal(e.f.files["dev.xbe"], img2) || e.f.reboots.Load() != 2 {
		t.Fatal("deploy must never write good.xbe; dev.xbe is the new one")
	}
	if code, out, _ := e.run("good", "show"); code != 0 || !strings.Contains(out, "t630pta2") {
		t.Fatalf("good show: %d %q", code, out)
	}
}

// Never copied to good.xbe: a build the record does not show healthy, a stale record (another
// build booted since), a build never deployed by this tool.
func TestCmdDeployNeverCopiesStaleOrUnhealthyToGood(t *testing.T) {
	cases := []struct {
		name string
		rec  func(f *fakeXL)
	}{
		{"never healthy (pending)", func(f *fakeXL) { f.setRec("test.xbe|t630pta1", 1, 4, "") }},
		{"stale record: another build booted since", func(f *fakeXL) { f.setRec("dev.xbe|someoneelse", 0, bgHealthy, "") }},
		{"healthy attempt but listed bad", func(f *fakeXL) { f.setRec("test.xbe|t630pta1", 0, bgHealthy, "test.xbe|t630pta1") }},
		{"crashed after healthy", func(f *fakeXL) { f.setRec("test.xbe|t630pta1", 3, bgHealthy, "") }},
		{"no record at all", func(f *fakeXL) { delete(f.files, "h720boot.flg") }},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			e := newCmdEnv(t)
			e.rebooting("", nil)
			e.f.files["dev.xbe"] = []byte("OLD DEV")
			e.f.files["good.xbe"] = []byte("GOOD")
			img1 := e.image("t630pta1", 1, "ptagent", true)
			if code, out, errs := e.run("deploy", "--hold", "300ms", "t630pta1"); code != 0 {
				t.Fatalf("deploy 1: %d %q %q", code, out, errs)
			}
			tc.rec(e.f)
			e.image("t630pta2", 2, "ptagent", true)
			code, out, errs := e.run("deploy", "--hold", "300ms", "t630pta2")
			if code != 0 || !bytes.Equal(e.f.files["good.xbe"], []byte("GOOD")) || bytes.Equal(e.f.files["good.xbe"], img1) {
				t.Fatalf("%s: good.xbe must stay GOOD: %d %q %q", tc.name, code, out, errs)
			}
		})
	}
}

func TestCmdDeployRefusesKnownBad(t *testing.T) {
	e := newCmdEnv(t)
	e.rebooting("", nil)
	e.f.files["dev.xbe"], e.f.files["good.xbe"] = []byte("OLD"), []byte("GOOD")
	e.image("t630bad", 3, "ptagent", true)
	e.f.setRec("dev.xbe|other", 0, bgHealthy, "dev.xbe|t630bad")
	code, _, errs := e.run("deploy", "t630bad")
	if code != 2 || !strings.Contains(errs, "NEW tag") || e.f.putBlks.Load() != 0 || e.f.reboots.Load() != 0 {
		t.Fatalf("a struck-out tag is refused before anything is sent: %d %q", code, errs)
	}
}

// A hold that fails promotes nothing: dev.xbe and good.xbe stay, test.xbe stays for the owner to see.
func TestCmdDeployHoldFailuresAreNotPromoted(t *testing.T) {
	for _, tc := range []string{"presents frozen", "unplanned reboot", "fallback boot with another tag", "boot record names another attempt"} {
		t.Run(tc, func(t *testing.T) {
			e := newCmdEnv(t)
			switch tc {
			case "presents frozen":
				e.rebooting("", func(f *fakeXL) { f.freeze.Store(true) })
			case "unplanned reboot":
				e.rebooting("", func(f *fakeXL) {
					time.Sleep(500 * time.Millisecond)
					f.mu.Lock()
					f.boot++
					f.mu.Unlock()
				})
			case "fallback boot with another tag":
				e.rebooting("fallback-build", nil)
			case "boot record names another attempt":
				e.rebooting("", func(f *fakeXL) { f.setRec("dev.xbe|t630pta1", 1, 4, "") }) // the guard booted dev.xbe, same tag
			}
			e.f.files["dev.xbe"], e.f.files["good.xbe"] = []byte("OLD DEV"), []byte("GOOD")
			e.image("t630pta1", 1, "ptagent", true)
			code, out, errs := e.run("deploy", "--hold", "1500ms", "t630pta1")
			if code != 1 || string(e.f.files["dev.xbe"]) != "OLD DEV" || string(e.f.files["good.xbe"]) != "GOOD" {
				t.Fatalf("%s: %d dev=%q good=%q\n%s\n%s", tc, code, e.f.files["dev.xbe"], e.f.files["good.xbe"], out, errs)
			}
			if _, there := e.f.files["test.xbe"]; !there {
				t.Fatalf("%s: test.xbe must stay on the console", tc)
			}
			if len(loadImages()) != 0 {
				t.Fatalf("%s: nothing may be recorded as deployed", tc)
			}
		})
	}
}

func TestCmdDeployIniKeepsOldIni(t *testing.T) {
	e := newCmdEnv(t)
	e.rebooting("", nil)
	e.f.files["dev.xbe"], e.f.files["good.xbe"] = []byte("OLD"), []byte("GOOD")
	e.f.files["halo_hd.ini"] = []byte("old ini")
	e.image("t630pta1", 1, "ptagent", true)
	ini := filepath.Join(t.TempDir(), "halo_hd.ini")
	os.WriteFile(ini, []byte("new ini"), 0o644)
	if code, out, errs := e.run("deploy", "--ini", ini, "--hold", "300ms", "t630pta1"); code != 0 {
		t.Fatalf("deploy: %d %q %q", code, out, errs)
	}
	if string(e.f.files["halo_hd.ini"]) != "new ini" || string(e.f.files["h720dev/boot/halo_hd.ini.old"]) != "old ini" {
		t.Fatalf("ini %q, old %q", e.f.files["halo_hd.ini"], e.f.files["h720dev/boot/halo_hd.ini.old"])
	}
}

func TestCmdDeployRefusals(t *testing.T) {
	e := newCmdEnv(t)
	e.rebooting("", nil)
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
}

func TestCmdPutRefusesBootFiles(t *testing.T) {
	e := newCmdEnv(t)
	loc := filepath.Join(t.TempDir(), "x.bin")
	os.WriteFile(loc, []byte("x"), 0o644)
	for _, n := range []string{"dev.xbe", "good.xbe", "test.xbe", "DEV.XBE"} {
		if code, _, errs := e.run("put", loc, n); code != 2 || !strings.Contains(errs, "boot file") {
			t.Fatalf("put to %s: %d %q", n, code, errs)
		}
	}
	if e.f.putBlks.Load() != 0 {
		t.Fatal("nothing may be sent")
	}
	if code, _, errs := e.run("put", "--boot-file", loc, "test.xbe"); code != 0 {
		t.Fatalf("--boot-file: %d %q", code, errs)
	}
}

func TestCmdLaunch(t *testing.T) {
	e := newCmdEnv(t)
	e.rebooting("tfake2", nil)
	code, out, errs := e.run("launch")
	if code != 0 || !strings.Contains(out, "tfake2") || e.f.reboots.Load() != 1 {
		t.Fatalf("launch: %d %q %q", code, out, errs)
	}
	e.rebooting("tfake3", nil)
	if code, _, errs := e.run("launch", "--tag", "wanted"); code != 1 || !strings.Contains(errs, "tfake3") {
		t.Fatalf("launch --tag with another build: %d %q", code, errs)
	}
	e.f.files["test.xbe"] = []byte("TAG:trial\nxx")
	e.rebooting("", nil)
	if code, out, errs := e.run("launch", "--file", "test.xbe"); code != 0 || !strings.Contains(out, "trial") {
		t.Fatalf("launch --file: %d %q %q", code, out, errs)
	}
}

// A seat is renewed by every command and a lapsed one is not revived.
func TestSeatRenewedByCommands(t *testing.T) {
	e := newCmdEnv(t)
	p := filepath.Join(e.agent, seatFile)
	now := time.Now().Unix()
	b, _ := json.Marshal(Lock{Holder: "test", Ticket: "630", Taken: now, Expires: now + 30})
	os.WriteFile(p, b, 0o644)
	if code, _, errs := e.run("status"); code != 0 {
		t.Fatalf("status: %d %q", code, errs)
	}
	raw, _ := os.ReadFile(p)
	var l Lock
	json.Unmarshal(raw, &l)
	if l.Expires < now+600 {
		t.Fatalf("the seat was not renewed: expires in %d s", l.Expires-now)
	}
	b, _ = json.Marshal(Lock{Holder: "test", Ticket: "630", Taken: now - 100, Expires: now - 5})
	os.WriteFile(p, b, 0o644)
	if code, _, _ := e.run("status"); code != 2 {
		t.Fatalf("a lapsed seat is refused, not revived: %d", code)
	}
}

// ram_piece fits in one peek piece, so a capture datagram is a single entry.
func TestRamPieceFitsPeekPiece(t *testing.T) {
	tm, err := loadTimings()
	if err != nil {
		t.Fatal(err)
	}
	rp, _ := tm.Int("ram_piece")
	xp, _ := tm.Int("xl_max_piece")
	if rp > xp || 8+4+rp > xlMaxP {
		t.Fatalf("ram_piece %d, xl_max_piece %d", rp, xp)
	}
}

// The launch op accepts, then the game thread finds the file missing: the status tail says 0x54
// and the launch fails at once (no boot-timeout wait, nothing rebooted).
func TestCmdLaunchFileMissingFailsAtOnce(t *testing.T) {
	e := newCmdEnv(t)
	e.rebooting("", nil)
	start := time.Now()
	code, _, errs := e.run("launch", "--file", "test.xbe")
	if code != 1 || !strings.Contains(errs, "does not open") || e.f.reboots.Load() != 0 || time.Since(start) > 5*time.Second {
		t.Fatalf("launch of a missing file: %d %q (%v, %d reboots)", code, errs, time.Since(start), e.f.reboots.Load())
	}
}

// A reboot or launch is refused while a put holds the one job slot.
func TestCmdRebootLaunchRefusedWhileJobHeld(t *testing.T) {
	e := newCmdEnv(t)
	e.rebooting("", nil)
	e.f.files["test.xbe"] = []byte("TAG:x\n")
	loc := filepath.Join(t.TempDir(), "big.bin")
	os.WriteFile(loc, randBytes(5, 300_000), 0o644)
	if code, _, errs := e.run("put", "--fault", "abort=40", loc, "h720dev/xbx/big.bin"); code != 1 {
		t.Fatalf("held put: %d %q", code, errs)
	}
	for _, args := range [][]string{{"reboot"}, {"launch"}, {"launch", "--file", "test.xbe"}, {"launch", "--no-wait"}} {
		code, _, errs := e.run(args...)
		if code != 1 || !strings.Contains(errs, "job slot") || e.f.reboots.Load() != 0 {
			t.Fatalf("%v with a put held: %d %q (%d reboots)", args, code, errs, e.f.reboots.Load())
		}
	}
}

func TestBootWaitIs60sAndShortRecordsAreTorn(t *testing.T) {
	tm, err := loadTimings()
	if err != nil {
		t.Fatal(err)
	}
	if n, _ := tm.Int("deploy_boot_s"); n != 60 {
		t.Fatalf("deploy_boot_s = %d, the 60 s rule says 60", n)
	}
	b := make([]byte, 92)
	binary.LittleEndian.PutUint32(b, bgMagic)
	if !parseBootRec(b).OK {
		t.Fatal("a 92 B record is the oldest the guard reads")
	}
	if parseBootRec(b[:88]).OK {
		t.Fatal("an 88 B record is torn for the guard: it must not be trusted")
	}
}

// #663: deploy never writes good.xbe; with no different good.xbe it refuses (exit 2), --force goes on
// and still leaves good.xbe missing.
func TestCmdDeployNoGoodWriteAndNeedsFallback(t *testing.T) {
	e := newCmdEnv(t)
	e.rebooting("", nil)
	e.f.files["dev.xbe"] = []byte("OLD DEV")
	img := e.image("t663pta1", 1, "ptagent", true)
	code, _, errs := e.run("deploy", "--hold", "300ms", "t663pta1")
	if code != 2 || !strings.Contains(errs, "good.xbe") || e.f.putBlks.Load() != 0 {
		t.Fatalf("no good.xbe: must refuse before sending: %d %q", code, errs)
	}
	e.f.files["good.xbe"] = img // equal to the new image: no different fallback
	if code, _, errs = e.run("deploy", "--hold", "300ms", "t663pta1"); code != 2 {
		t.Fatalf("good.xbe equals the image: must refuse: %d %q", code, errs)
	}
	delete(e.f.files, "good.xbe")
	if code, out, errs := e.run("deploy", "--force", "--hold", "300ms", "t663pta1"); code != 0 {
		t.Fatalf("--force: %d %q %q", code, out, errs)
	}
	if _, there := e.f.files["good.xbe"]; there {
		t.Fatal("deploy --force must not create good.xbe")
	}
}

func TestHasFallback(t *testing.T) {
	if hasFallback(false, 0, 1) || hasFallback(true, 5, 5) || !hasFallback(true, 4, 5) {
		t.Fatal("hasFallback: want exists-and-different")
	}
}

// #689: a folder named without -r fails 0xc00000ba on the console; the answer says how to delete it.
func TestCmdRmFolderWithoutRHintsAtR(t *testing.T) {
	e := newCmdEnv(t)
	e.f.files["xlt/a.bin"] = []byte("a")
	code, out, _ := e.run("rm", "xlt")
	if code != ExitFailed || !strings.Contains(out, "use -r for a folder") || !strings.Contains(out, "0xc00000ba") {
		t.Fatalf("rm of a folder without -r: %d %q", code, out)
	}
	if len(e.f.files) != 1 {
		t.Fatal("nothing may be deleted")
	}
	if code, out, _ := e.run("rm", "nothere.bin"); code != ExitFailed || strings.Contains(out, "use -r") {
		t.Fatalf("a missing file gets no folder hint: %d %q", code, out)
	}
	if code, out, _ := e.run("rm", "-r", "xlt"); code != 0 || len(e.f.files) != 0 {
		t.Fatalf("rm -r: %d %q", code, out)
	}
}

// #689: deploy --force overrides a boot-record strike of the tag and says so; without it the strike refuses.
func TestCmdDeployForceOverridesStrike(t *testing.T) {
	for _, devIsImg := range []bool{false, true} {
		e := newCmdEnv(t)
		var launched []string
		e.rebooting("", nil)
		inner := e.f.onBoot
		e.f.onBoot = func(f *fakeXL, file string) { launched = append(launched, file); inner(f, file) }
		e.f.files["dev.xbe"], e.f.files["good.xbe"] = []byte("OLD"), []byte("GOOD")
		img := e.image("t689pta1", 3, "ptagent", true)
		if devIsImg {
			e.f.files["dev.xbe"] = img
		}
		e.f.setRec("dev.xbe|other", 0, bgHealthy, "dev.xbe|t689pta1")
		if code, _, errs := e.run("deploy", "--hold", "300ms", "t689pta1"); code != 2 || !strings.Contains(errs, "--force") {
			t.Fatalf("devIsImg=%v: a strike without --force must refuse and name --force: %d %q", devIsImg, code, errs)
		}
		if len(launched) != 0 {
			t.Fatal("nothing may launch on a refusal")
		}
		code, out, errs := e.run("deploy", "--force", "--hold", "300ms", "t689pta1")
		if code != 0 || !strings.Contains(out, "overrides the strike") {
			t.Fatalf("devIsImg=%v --force: %d %q %q", devIsImg, code, out, errs)
		}
		if len(launched) != 1 || (devIsImg && launched[0] != "dev.xbe") || (!devIsImg && launched[0] != "test.xbe") {
			t.Fatalf("devIsImg=%v: launched %v: the struck tag must be launched by file", devIsImg, launched)
		}
		if string(e.f.files["good.xbe"]) != "GOOD" {
			t.Fatal("good.xbe must stay")
		}
	}
}

// #689 review: the real guard keeps the strike after a --force launch. A struck dev.xbe that is
// launched by file must fail clearly (the record names the strike); a struck tag that is promoted from
// test.xbe says in the final message that the strike stays and the next cold boot falls back.
func TestCmdDeployForceWhereGuardKeepsStrike(t *testing.T) {
	for _, devIsImg := range []bool{true, false} {
		e := newCmdEnv(t)
		e.rebooting("", nil)
		inner := e.f.onBoot
		bad := "dev.xbe|t689pta2"
		e.f.onBoot = func(f *fakeXL, file string) {
			inner(f, file)
			if file == "" {
				file = "dev.xbe"
			}
			f.setRec(file+"|t689pta2", 1, 4, bad) // the guard keeps the strike while the tag runs
		}
		e.f.files["dev.xbe"], e.f.files["good.xbe"] = []byte("OLD"), []byte("GOOD")
		img := e.image("t689pta2", 3, "ptagent", true)
		if devIsImg {
			e.f.files["dev.xbe"] = img
		}
		e.f.setRec("dev.xbe|other", 0, bgHealthy, bad)
		code, out, errs := e.run("deploy", "--force", "--hold", "300ms", "t689pta2")
		if devIsImg {
			if code == 0 || !strings.Contains(errs+out, "not promoted") || !strings.Contains(errs+out, bad) {
				t.Fatalf("a struck dev.xbe the guard keeps struck must fail naming the strike: %d %q %q", code, out, errs)
			}
			continue
		}
		if code != 0 || !strings.Contains(out, "is dev.xbe") || !strings.Contains(out, "still lists") || !strings.Contains(out, "falls back to good.xbe") {
			t.Fatalf("a promote with the strike kept must say the next cold boot falls back: %d %q %q", code, out, errs)
		}
	}
}
