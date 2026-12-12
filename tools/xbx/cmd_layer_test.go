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
		{"ram", "0x10000", "16"}, {"launch"}, {"link", "hello"},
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

func (e *cmdEnv) image(tag string, seed int64, flavour string, dev bool) []byte {
	img := append([]byte("TAG:"+tag+"\n"), randBytes(seed, 1_300_000)...)
	os.WriteFile(filepath.Join(e.builds, tag+".xbe"), img, 0o644)
	meta, _ := json.Marshal(map[string]any{"tag": tag, "dirty": false, "flags": map[string]any{"dev": dev, "flavour": flavour}})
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
	if code, _, errs := e.run("launch", "--file", "test.xbe"); code != 2 || !strings.Contains(errs, "unavailable") {
		t.Fatalf("launch --file is removed (#733): %d %q", code, errs)
	}
}

// The commands whose console side went away in #733 refuse with "unavailable ... deploy by FTP",
// send nothing and need no seat; the help names them as unavailable.
func TestRemovedCommandsAreUnavailable(t *testing.T) {
	e := newCmdEnv(t)
	e.seat(false)
	for name := range removedCmds {
		args := strings.Fields(name)
		code, out, errs := e.run(args...)
		if code != 2 || !strings.Contains(errs, "unavailable") || !strings.Contains(errs, "deploy by FTP") {
			t.Errorf("%s: exit %d %q %q", name, code, out, errs)
		}
		if _, ok := registry[name]; !ok {
			t.Errorf("%s: not registered", name)
		}
		code, out, _ = e.run(append([]string{"help"}, args...)...)
		if code != 0 || !strings.Contains(out, "UNAVAILABLE") {
			t.Errorf("help %s: exit %d %q", name, code, out)
		}
	}
	if e.f.rx.Load() != 0 {
		t.Fatalf("a removed command sent %d datagrams", e.f.rx.Load())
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
	for _, args := range [][]string{{"reboot"}, {"launch"}, {"launch", "--no-wait"}} {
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

// #764 relaunch: the request cells are poked (name, mask, drill, then rl_req last); back means a new
// boot id AND advancing presents; the LaunchData-carry flags are refused (not-supported); a console refusal
// (rl_st=2) ends the wait with its reason.
func TestCmdRelaunch(t *testing.T) {
	e := newCmdEnv(t)
	cell := func(n uint32) uint32 { return fakeBase + 0x200 + n*0x40 }
	e.nm("tfake", map[string]uint32{"rl_name": cell(0), "rl_mask": cell(1), "rl_drill": cell(2), "rl_req": cell(3), "rl_st": cell(4), "rl_err": cell(4) + 4})
	e.rebooting("tfake", nil)
	var order []uint32
	e.f.onPoke = func(a uint32, d []byte) {
		order = append(order, a)
		if a == cell(3) && d[0] == 1 {
			go e.f.onBoot(e.f, "")
		}
	}
	for _, fl := range [][]string{{"--drill", "7"}, {"--snap"}, {"--snap-gpu"}} {
		args := append([]string{"relaunch", "t764dev2.xbe"}, fl...)
		if code, _, errs := e.run(args...); code != 2 || !strings.Contains(errs, "not-supported") || !strings.Contains(errs, "carry") {
			t.Fatalf("%v must be refused as not-supported: %d %q", fl, code, errs)
		}
	}
	if len(order) != 0 {
		t.Fatalf("a refused flag sends nothing: %x", order)
	}
	e.f.files["h720dev/xbx/t764dev2.xbe"] = []byte("xbe")
	code, out, errs := e.run("relaunch", "h720dev/xbx/t764dev2.xbe")
	if code != 0 || !strings.Contains(out, "relaunched") || !strings.Contains(out, "frames advancing") {
		t.Fatalf("relaunch: %d %q %q", code, out, errs)
	}
	if len(order) != 4 || order[3] != cell(3) {
		t.Fatalf("rl_req must be poked last: %x", order)
	}
	e.f.mu.Lock()
	name := string(bytes.TrimRight(e.f.mem[cell(0)-fakeBase:cell(0)-fakeBase+48], "\x00"))
	mask, drill := e.f.mem[cell(1)-fakeBase], e.f.mem[cell(2)-fakeBase]
	e.f.mu.Unlock()
	if name != "h720dev\\xbx\\t764dev2.xbe" || mask != 0 || drill != 0 {
		t.Fatalf("cells: %q mask %#x drill %d", name, mask, drill)
	}
	if code, _, errs := e.run("relaunch", strings.Repeat("x", 60)); code == 0 || !strings.Contains(errs, "rl_name holds") {
		t.Fatalf("a long name must be refused: %d %q", code, errs)
	}
	// a hello without advancing presents is not "back"
	e.rebooting("tfake", func(f *fakeXL) { f.freeze.Store(true) })
	framesLimit = 3 * time.Second
	defer func() { framesLimit = 0 }()
	if code, out, _ := e.run("relaunch"); code == 0 || strings.Contains(out, "relaunched") {
		t.Fatalf("a boot whose presents do not advance must fail: %d %q", code, out)
	}
	e.f.freeze.Store(false)
	// refused by the console: rl_st=2, rl_err=3, no new boot
	e.f.onPoke = func(a uint32, d []byte) {
		if a == cell(3) {
			e.f.mem[cell(4)-fakeBase] = 2 // (the fake holds its lock in onPoke)
			e.f.mem[cell(4)-fakeBase+4] = 3
		}
	}
	if code, _, errs := e.run("relaunch"); code == 0 || !strings.Contains(errs, "rl_err=3") {
		t.Fatalf("refusal: %d %q", code, errs)
	}
}

// #767: a relaunch is refused before anything is poked when the xbe is not on the console, or when its size or crc32 differs from a
// local build of the same name; a name starting with a backslash is not checked; the no-reply text names the dashboard.
func TestCmdRelaunchChecksTarget(t *testing.T) {
	e := newCmdEnv(t)
	cell := func(n uint32) uint32 { return fakeBase + 0x200 + n*0x40 }
	e.nm("tfake", map[string]uint32{"rl_name": cell(0), "rl_mask": cell(1), "rl_drill": cell(2), "rl_req": cell(3), "rl_st": cell(4), "rl_err": cell(4) + 4})
	e.rebooting("tfake", nil)
	var pokes int
	e.f.onPoke = func(a uint32, d []byte) {
		pokes++
		if a == cell(3) && d[0] == 1 {
			go e.f.onBoot(e.f, "")
		}
	}
	dir := t.TempDir()
	relaunchLocalDirs = []string{dir}
	defer func() { relaunchLocalDirs = []string{"builds"} }()
	if code, _, errs := e.run("relaunch", "h720dev/xbx/nothere.xbe"); code == 0 || !strings.Contains(errs, "not on the console") || pokes != 0 {
		t.Fatalf("a missing file must be refused, nothing sent: %d %q pokes %d", code, errs, pokes)
	}
	e.f.files["h720dev/xbx/x.xbe"] = []byte("console copy")
	if err := os.WriteFile(filepath.Join(dir, "x.xbe"), []byte("other local build"), 0o644); err != nil {
		t.Fatal(err)
	}
	if code, _, errs := e.run("relaunch", "h720dev\\xbx\\x.xbe"); code == 0 || !strings.Contains(errs, "differs from the local build") || pokes != 0 {
		t.Fatalf("a size or crc mismatch must be refused, nothing sent: %d %q pokes %d", code, errs, pokes)
	}
	if err := os.WriteFile(filepath.Join(dir, "x.xbe"), []byte("console copy"), 0o644); err != nil {
		t.Fatal(err)
	}
	if code, out, errs := e.run("relaunch", "h720dev/xbx/x.xbe"); code != 0 || !strings.Contains(out, "relaunched") {
		t.Fatalf("a matching file relaunches: %d %q %q", code, out, errs)
	}
	e.f.files["h720dev/xbx/y.xbe"] = []byte("no local build")
	if code, _, errs := e.run("relaunch", "h720dev/xbx/y.xbe"); code != 0 {
		t.Fatalf("no local build of the name: no comparison: %d %q", code, errs)
	}
	before := pokes
	if code, _, errs := e.run("relaunch", "\\Device\\Harddisk0\\Partition1\\elsewhere\\z.xbe"); code != 0 || pokes == before {
		t.Fatalf("an absolute device path is not checked on the PC: %d %q", code, errs)
	}
	if !strings.Contains(noHelloHint, "dashboard") || !strings.Contains(noHelloHint, "locked") {
		t.Fatal("the no-hello text must say the console may be at the dashboard")
	}
}
